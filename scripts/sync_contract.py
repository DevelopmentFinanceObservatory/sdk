#!/usr/bin/env python3
"""Sync client data and the `/v2` contract from the apis commit in contract/SOURCE.

Use --from PATH_TO_APIS to record a clean local revision.
"""

import argparse
import http.client
import io
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Callable
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "contract"
MARKER = ".synced"
REQUIRED = (
    "README.md",
    "actions.json",
    "actions.schema.json",
    "client-codes.json",
    "dataset-ref.schema.json",
    "provenance.schema.json",
    "provenance/provenance-no-ref.json",
    "proxy-codes.json",
    "refs/ref-answer-member.json",
    "refs/ref-derived-grouped-root.json",
    "refs/ref-derived-member.json",
    "refs/ref-one-member.json",
    "refs/ref-party-totals-both.json",
    "refs/ref-party-totals.json",
    "refs/ref-without-party-totals.json",
    "route-tombstones.json",
    "rules/base-url.json",
    "rules/cache-dir.json",
    "rules/client-identity.json",
    "rules/credentials-file.json",
    "rules/credentials-path.json",
    "rules/key-format.json",
    "rules/key-lookup.json",
    "rules/output-comparison.json",
    "rules/reading-order.json",
    "rules/role-keys.json",
    "rules/timeout-and-retries.json",
    "saved-file.schema.json",
    "saved-files/saved-answer-party-totals-left-out.json",
    "saved-files/saved-minimal.json",
    "stored-versions.schema.json",
    "v2/openapi.strict.json",
    "warning-codes.json",
)
ARCHIVE = "https://github.com/DevelopmentFinanceObservatory/apis/archive/{rev}.tar.gz"


# The apis directory of the contract's data files, which keep their names in the copy.
DATA = PurePosixPath("packages/client-contract/src/dfo_client_contract")
DOCUMENTS = {
    "README.md": PurePosixPath("packages/client-contract/README.md"),
    "v2/openapi.strict.json": PurePosixPath("contract/v2/openapi.strict.json"),
}
SOURCES = (str(DATA), *map(str, DOCUMENTS.values()))
OWN_FILES = frozenset({"README.md", "SOURCE", MARKER})
CODE_SUFFIXES = frozenset({".py", ".pyc", ".typed"})
IGNORED_NAMES = frozenset({".DS_Store"})
TIMEOUT_SECONDS = 60
FETCH_COMMAND = "uv run --no-project --python '>=3.12' scripts/sync_contract.py"
SHA_RE = re.compile(r"[0-9a-f]{40}")


class FetchError(Exception):
    pass


def git(checkout: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(checkout), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def is_contract_file(path: PurePosixPath) -> bool:
    return (
        path.name not in IGNORED_NAMES
        and path.suffix not in CODE_SUFFIXES
        and "__pycache__" not in path.parts
        and path.as_posix() not in OWN_FILES
    )


def tracked_files(apis: Path, rev: str) -> set[PurePosixPath]:
    listing = git(apis, "ls-tree", "-r", "--name-only", rev, "--", *SOURCES)
    return {PurePosixPath(line) for line in listing.splitlines()}


def apis_path(name: str) -> PurePosixPath:
    return DOCUMENTS.get(name) or DATA / name


def destination(path: PurePosixPath) -> PurePosixPath | None:
    for name, source in DOCUMENTS.items():
        if path == source:
            return PurePosixPath(name)
    if not path.is_relative_to(DATA):
        return None
    relative = path.relative_to(DATA)
    return relative if is_contract_file(relative) else None


def recorded(name: str) -> str | None:
    path = CONTRACT / name
    return path.read_text().strip() if path.is_file() else None


def source_rev() -> str:
    if not (rev := recorded("SOURCE")):
        raise FetchError(f"{CONTRACT / 'SOURCE'} is missing or empty")
    if not SHA_RE.fullmatch(rev):
        raise FetchError(f"{CONTRACT / 'SOURCE'} must hold a full commit SHA: {rev!r}")
    return rev


def is_current(rev: str) -> bool:
    return recorded(MARKER) == rev and all(
        (CONTRACT / name).is_file() for name in REQUIRED
    )


def install(rev: str, fill: Callable[[Path], int]) -> int:
    """Build a copy with `fill`, which returns its file count, and swap it in for
    `contract/`."""
    with tempfile.TemporaryDirectory(dir=CONTRACT.parent, prefix=".contract-") as tmp:
        staged = Path(tmp) / "contract"
        staged.mkdir()
        count = fill(staged)
        for required in REQUIRED:
            if not (staged / required).is_file():
                raise FetchError(f"The apis contract at {rev} lacks {required}")
        (staged / "SOURCE").write_text(f"{rev}\n")
        (staged / MARKER).write_text(f"{rev}\n")
        previous = Path(tmp) / "previous"
        replacing = CONTRACT.exists()
        try:
            if replacing:
                CONTRACT.rename(previous)
            staged.rename(CONTRACT)
        except BaseException:
            if previous.exists() and not CONTRACT.exists():
                previous.rename(CONTRACT)
            raise
    return count


def extract(archive: tarfile.TarFile, target: Path) -> int:
    count = 0
    for member in archive.getmembers():
        landing = destination(PurePosixPath(member.name.partition("/")[2]))
        if landing is None or not member.isfile():
            continue
        renamed = member.replace(name=landing.as_posix(), deep=False)
        archive.extract(renamed, target, filter="data")
        count += 1
    return count


def fetch(rev: str) -> int:
    url = ARCHIVE.format(rev=rev)

    def fill(target: Path) -> int:
        try:
            with (
                urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response,
                tempfile.TemporaryFile() as download,
            ):
                shutil.copyfileobj(response, download)
                download.seek(0)
                with tarfile.open(fileobj=download, mode="r:gz") as archive:
                    count = extract(archive, target)
        except (OSError, http.client.HTTPException, tarfile.TarError) as error:
            raise FetchError(
                f"could not fetch the client contract from {url}: {error}"
            ) from error
        return count

    return install(rev, fill)


def ensure_current() -> int | None:
    """Fetch `contract/` unless it already has the commit SOURCE names.

    Returns the number of files fetched, or None when the copy is current.
    """
    try:
        rev = source_rev()
        if is_current(rev):
            return None
        print(f"fetching contract/ from apis at {rev}", file=sys.stderr)
        return fetch(rev)
    except FetchError as error:
        raise FetchError(
            f"{error}; run `{FETCH_COMMAND}` from the repository root to retry"
        ) from error


def require_current() -> None:
    try:
        ensure_current()
    except FetchError as error:
        sys.exit(str(error))


def copy_checkout(apis: Path, rev: str, *, dirty: bool = False) -> int:
    def fill(target: Path) -> int:
        if not dirty:
            tracked = tracked_files(apis, rev)
            data = subprocess.run(
                [
                    *("git", "-C", str(apis), "archive", "--prefix=apis/", rev, "--"),
                    *sorted(str(path) for path in tracked if destination(path)),
                ],
                check=True,
                stdout=subprocess.PIPE,
            ).stdout
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                return extract(archive, target)

        paths = [
            *sorted((apis / DATA).rglob("*")),
            *(apis / source for source in DOCUMENTS.values()),
        ]
        count = 0
        for path in paths:
            landing = destination(PurePosixPath(path.relative_to(apis).as_posix()))
            if landing is None or not path.is_file():
                continue
            (target / landing).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target / landing)
            count += 1
        return count

    return install(rev, fill)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument(
        "--from",
        dest="checkout",
        type=Path,
        metavar="PATH_TO_APIS",
        help="copy from an apis checkout and write its HEAD to SOURCE",
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="with --from, copy a checkout with uncommitted changes to the contract",
    )
    args = parser.parse_args(argv)

    if args.checkout is None:
        if args.allow_dirty:
            parser.error("--allow-dirty applies to --from only")
        try:
            count = ensure_current()
        except FetchError as error:
            print(error, file=sys.stderr)
            return 1
        rev = source_rev()
        if count is None:
            print(f"contract/ is current at {rev}")
        else:
            print(f"fetched {count} files at {rev}")
        return 0

    apis = args.checkout
    if not (apis / DATA).is_dir():
        parser.error(f"{apis} does not hold {DATA}")
    dirty = git(apis, "status", "--porcelain", "--", *SOURCES)
    if dirty and not args.allow_dirty:
        parser.error(
            f"the client contract in {apis} has uncommitted changes, so SOURCE would "
            "name a revision that does not hold them; commit first or pass "
            f"--allow-dirty\n{dirty}"
        )
    rev = git(apis, "rev-parse", "HEAD")
    try:
        count = copy_checkout(apis, rev, dirty=bool(dirty))
    except FetchError as error:
        print(error, file=sys.stderr)
        return 1
    print(f"copied {count} files at {rev}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
