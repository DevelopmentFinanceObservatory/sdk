"""Tests for the cache directory: its size bound, and processes that share it."""

import os
import subprocess
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

import pytest

import dfo
from dfo._http import cache as _cache
from dfo._http.cache import VersionCache

WRITER = """
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from dfo._http.cache import VersionCache

cache = VersionCache("https://api.example.org/v2", Path(sys.argv[1]))
data = b"x" * 4_000_000
digest = sha256(data).hexdigest()
while True:
    cache.keep_file(digest, data, datetime(2026, 12, 1, tzinfo=UTC))
    print("kept", flush=True)
"""


def test_a_reader_sees_whole_files_while_two_processes_write_them(
    tmp_path: Path,
) -> None:
    writers = [
        subprocess.Popen(
            [sys.executable, "-c", WRITER, str(tmp_path / "cache")],
            stdout=subprocess.PIPE,
            env=dict(os.environ),
        )
        for _ in range(2)
    ]
    try:
        for writer in writers:
            assert writer.stdout is not None
            assert writer.stdout.readline() == b"kept\n"
        cache = VersionCache("https://api.example.org/v2", tmp_path / "cache")
        digest = sha256(b"x" * 4_000_000).hexdigest()
        for _ in range(100):
            file = cache.file(digest)
            assert file is not None
            assert file.fetched_at == datetime(2026, 12, 1, tzinfo=UTC)
    finally:
        for writer in writers:
            writer.kill()
            writer.communicate()


def test_the_least_recently_used_files_go_first_over_all_base_urls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_cache, "MAX_BYTES", 2500)
    caches = [VersionCache(f"https://{host}/v2", tmp_path) for host in ("a", "b")]
    files = [letter * 1000 for letter in (b"1", b"2", b"3")]
    digests = [sha256(data).hexdigest() for data in files]
    fetched = datetime(2026, 12, 1, tzinfo=UTC)
    for age, cache in enumerate(caches):
        digest, data = digests[age], files[age]
        cache.keep_file(digest, data, fetched)
        for path in tmp_path.rglob(digest):
            os.utime(path, (fetched.timestamp() + age,) * 2)
    assert caches[0].file(digests[0]) is not None
    caches[1].keep_file(digests[2], files[2], fetched)
    caches[1].keep_file("0" * 64, b"0" * 2501, fetched)
    kept = {path.name for path in tmp_path.rglob("*") if path.is_file()}
    assert kept == {digests[0], digests[2]}


def test_facts_alone_are_trimmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_cache, "MAX_BYTES", 2500)
    cache = VersionCache("https://a/v2", tmp_path)
    for version in "123":
        cache.keep_facts("spec_a", version, {"sentence": "x" * 1000})
    assert len([path for path in tmp_path.rglob("*") if path.is_file()]) == 2


def test_a_takedown_keeps_a_file_another_version_has(tmp_path: Path) -> None:
    cache = VersionCache("https://a/v2", tmp_path)
    digests = [sha256(data).hexdigest() for data in (b"1", b"2")]
    fetched = datetime(2026, 12, 1, tzinfo=UTC)
    for version, held in (("1", digests), ("2", digests[1:])):
        files = {str(i): {"sha256": digest} for i, digest in enumerate(held)}
        facts = {"dataset": {"id": "spec_a"}, "id": version, "files": files}
        cache.keep_facts("spec_a", version, facts)
    for digest, data in zip(digests, (b"1", b"2"), strict=True):
        cache.keep_file(digest, data, fetched)
    cache.forget({("spec_a", "1")})
    assert cache.file(digests[0]) is None
    assert cache.file(digests[1]) is not None


@pytest.mark.skipif(os.name != "posix", reason="Windows keeps the directory in use")
def test_a_relative_directory_with_no_working_directory_keeps_no_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    monkeypatch.setenv("DFO_CACHE_DIR", "cache")
    with dfo.Client(api_key=False) as client:
        assert client._session.transport.cache is None
