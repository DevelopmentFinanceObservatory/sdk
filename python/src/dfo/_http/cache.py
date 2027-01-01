"""The copies of dataset versions a client keeps on disk.

A stored version never changes, so a copy of its facts and its Parquet file never
goes out of date. Nothing else is kept. The copies of each base URL sit apart, since
two servers can give one id different rows:

    <root>/v1/dfo/cache2/<base URL hash>/facts/<dataset>/<version>
    <root>/v1/dfo/cache2/<base URL hash>/files/<sha256>

A file is named by its digest and checked against it on every read, and a facts entry
opens with the digest of the rest. An entry that fails its check is removed and reads
as absent. An entry is written under a temporary name and renamed into place, so
processes share a cache with no lock. A file's modification time is when it left the
server, and its access time is set when a fetch uses it.

The directory is readable by its owner alone, and one that another user owns is left
unused. A read or write the disk refuses is logged to the `dfo` logger and counts as
absent, so the fetch downloads.
"""

import contextlib
import json
import logging
import os
import re
import tempfile
import time
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from dfo._config.paths import cache_root

logger = logging.getLogger("dfo")

# The bytes the cache holds, over all base URLs. The least recently used go first.
MAX_BYTES = 2 * 2**30

_SHA256 = re.compile(r"[0-9a-f]{64}")


def app_directory() -> Path | None:
    """The absolute directory the caches of every release of this client sit in, or
    None when its path starts at a home directory the platform does not know, or at
    a working directory that is gone."""
    root = cache_root(home=os.path.expanduser("~"))  # Path.home raises
    if root.startswith("~"):
        return None
    try:
        return Path(root).absolute() / "v1" / "dfo"
    except OSError:
        return None


def cache_directory() -> Path | None:
    """The absolute directory this release keeps its copies in, or None."""
    return None if (app := app_directory()) is None else app / "cache2"


@dataclass(frozen=True, slots=True)
class KeptFile:
    """A file read from disk, whose bytes match its digest."""

    data: bytes
    fetched_at: datetime


class VersionCache:
    """The copies of one base URL's versions in `directory`."""

    def __init__(self, base_url: str, directory: Path) -> None:
        self.directory = directory
        self._copies = directory / sha256(base_url.encode()).hexdigest()[:16]

    def facts(self, dataset: str, version: str) -> Mapping[str, Any] | None:
        """The facts kept for the version a request named, or None."""
        path = self._facts_path(dataset, version)
        if (facts := self._load(path)) is not None:
            _touch(path)
        return facts

    def _load(self, path: Path) -> Mapping[str, Any] | None:
        if (entry := self._read(path)) is None:
            return None
        digest, _, body = entry.partition(b"\n")
        if digest != sha256(body).hexdigest().encode():
            _remove(path)
            return None
        return json.loads(body)

    def file(self, digest: str) -> KeptFile | None:
        """The file whose SHA-256 hex is `digest`, or None."""
        if _SHA256.fullmatch(digest) is None:
            return None
        path = self._copies / "files" / digest
        if (data := self._read(path)) is None:
            return None
        if sha256(data).hexdigest() != digest:
            _remove(path)
            return None
        try:
            fetched = datetime.fromtimestamp(int(path.stat().st_mtime), UTC)
        except OSError:
            return None
        _touch(path)
        return KeptFile(data, fetched)

    def keep_facts(self, dataset: str, version: str, facts: Mapping[str, Any]) -> None:
        """Keep the facts served for the version a request named, and remove the
        least recently used copies past `MAX_BYTES`."""
        body = json.dumps(facts).encode()
        entry = sha256(body).hexdigest().encode() + b"\n" + body
        path = self._facts_path(dataset, version)
        if self._read(path) == entry:
            _touch(path)
            return
        self._write(path, entry)
        self._trim()

    def keep_file(self, digest: str, data: bytes, fetched_at: datetime) -> None:
        """Keep a file already checked against `digest`, its SHA-256 hex, and remove
        the least recently used copies past `MAX_BYTES`."""
        if len(data) > MAX_BYTES:
            return
        self._write(self._copies / "files" / digest, data, fetched_at)
        self._trim()

    def forget(self, taken_down: Collection[tuple[str, str]]) -> None:
        """Remove the facts kept under each dataset and version in `taken_down`, those
        kept under any other id DFO moved to one, and the files no other version
        here has."""
        gone: set[str] = set()
        kept: set[str] = set()
        for path in (self._copies / "facts").glob("*/*"):
            if (facts := self._load(path)) is None:
                continue
            files = {file.get("sha256") for file in facts["files"].values()}
            ids = {(path.parent.name, path.name), (facts["dataset"]["id"], facts["id"])}
            if ids.isdisjoint(taken_down):
                kept |= files
            else:
                gone |= files
                _remove(path)
        for path in (self._copies / "files").glob("*"):
            if path.name in gone - kept:
                _remove(path)

    def _facts_path(self, dataset: str, version: str) -> Path:
        return self._copies / "facts" / dataset / version

    def _owned(self) -> bool:
        """Whether this user owns the directory. Another user could write false
        facts into one of theirs."""
        return not hasattr(os, "getuid") or self.directory.stat().st_uid == os.getuid()

    def _read(self, path: Path) -> bytes | None:
        try:
            return path.read_bytes() if self._owned() else None
        except FileNotFoundError:
            return None
        except OSError as error:
            logger.debug("dfo cache: could not read %s: %s", path, error)
            return None

    def _write(
        self, path: Path, data: bytes, fetched_at: datetime | None = None
    ) -> None:
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if not self._owned():
                return
            path.parent.mkdir(parents=True, exist_ok=True)
            handle, name = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
            temporary = Path(name)
            try:
                with os.fdopen(handle, "wb") as file:
                    file.write(data)
                if fetched_at is not None:
                    os.utime(temporary, (time.time(), fetched_at.timestamp()))
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        except OSError as error:
            logger.debug("dfo cache: could not write %s: %s", path, error)

    def _trim(self) -> None:
        entries = sorted(disk_entries(self.directory))
        total = sum(size for _, size, _ in entries)
        for _, size, path in entries:
            if total <= MAX_BYTES:
                return
            _remove(path)
            total -= size


def disk_entries(directory: Path) -> list[tuple[float, int, Path]]:
    """When each file under `directory` was last used, its bytes and its path."""
    entries = []
    for folder, _, names in os.walk(directory):
        for name in names:
            path = Path(folder, name)
            with contextlib.suppress(OSError):  # another process removed it
                stat = path.stat()
                used = max(stat.st_atime, stat.st_mtime)
                entries.append((used, stat.st_size, path))
    return entries


def _touch(path: Path) -> None:
    with contextlib.suppress(OSError):
        os.utime(path, (time.time(), path.stat().st_mtime))


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as error:
        logger.debug("dfo cache: could not remove %s: %s", path, error)
