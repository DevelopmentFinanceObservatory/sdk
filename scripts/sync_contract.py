#!/usr/bin/env python3
"""Sync client data and the served schema from the apis commit in contract/SOURCE.

Use --from PATH_TO_APIS to record a clean local revision. The scenario source
identifies the recording, which can predate the served schema. The copy also holds
the strict `/v2` contract document, which the test suites validate served replies
against.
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
# Both clients use these named inputs, including individual replay fixtures.
REQUIRED = (
    "README.md",
    "actions.json",
    "actions.schema.json",
    "client-codes.json",
    "dataset-ref.schema.json",
    "provenance.schema.json",
    "proxy-codes.json",
    "refs/ref-answer-member.json",
    "refs/ref-derived-grouped-root.json",
    "refs/ref-derived-member.json",
    "refs/ref-one-member.json",
    "refs/ref-party-totals-both.json",
    "refs/ref-party-totals.json",
    "refs/ref-without-party-totals.json",
    "rules/base-url.json",
    "rules/cache-dir.json",
    "rules/cache-layout.json",
    "rules/client-identity.json",
    "rules/credentials-file.json",
    "rules/credentials-path.json",
    "rules/file-selector.json",
    "rules/key-format.json",
    "rules/key-lookup.json",
    "rules/output-comparison.json",
    "rules/reading-order.json",
    "rules/role-keys.json",
    "rules/series-left-out.json",
    "rules/timeout-and-retries.json",
    "saved-file.schema.json",
    "saved-files/saved-minimal.json",
    "scenario-source.json",
    "scenario.schema.json",
    "scenarios/analysis-rank-partitioned.json",
    "scenarios/answer-candidates-choose-fetch.json",
    "scenarios/answer-catalogue.json",
    "scenarios/answer-declined.json",
    "scenarios/answer-definite-fetch.json",
    "scenarios/answer-definite-fetch.parquet",
    "scenarios/answer-mixed-fetch-partial.json",
    "scenarios/answer-mixed-fetch-raises.json",
    "scenarios/answer-several-readings-folded-2.parquet",
    "scenarios/answer-several-readings-folded.json",
    "scenarios/answer-several-readings-folded.parquet",
    "scenarios/choose-beside-followed-source.json",
    "scenarios/choose-candidate-echoes-assumptions.json",
    "scenarios/choose-candidate-two-parts.json",
    "scenarios/choose-option-beside-definite.json",
    "scenarios/choose-place-one-part.json",
    "scenarios/choose-place-two-parts.json",
    "scenarios/choose-refused-shared-label.json",
    "scenarios/fetch-ref-signed-url-refused.json",
    "scenarios/fetch-ref.json",
    "scenarios/fetch-ref.parquet",
    "scenarios/fetch-spec-async-build.json",
    "scenarios/fetch-spec-frame-layout.json",
    "scenarios/fetch-spec-frame-layout.parquet",
    "scenarios/fetch-spec-group-origin-rebound.json",
    "scenarios/fetch-spec-known-sentence.json",
    "scenarios/fetch-spec-known-sentence.parquet",
    "scenarios/fetch-spec-narrowed.json",
    "scenarios/fetch-spec-narrowed.parquet",
    "scenarios/fetch-spec-party-totals-kept.json",
    "scenarios/fetch-spec-party-totals-left-out.json",
    "scenarios/operation-resume.json",
    "scenarios/resubmit-candidates-sibling.json",
    "scenarios/resubmit-placeholder-without-restatement.json",
    "scenarios/search-place-ambiguous.json",
    "scenarios/search-sources-offered.json",
    "scenarios/search-warning-top5.json",
    "scenarios/stored-versions.json",
    "served/SOURCE.json",
    "served/openapi.json",
    "stored-versions.schema.json",
    "strict-fields.json",
    "v2/openapi.strict.json",
    "warning-codes.json",
)
ARCHIVE = "https://github.com/DevelopmentFinanceObservatory/apis/archive/{rev}.tar.gz"
PACKAGE_DATA = PurePosixPath("contract/client")
PACKAGE_README = PurePosixPath("contract/client/README.md")
# The apis files outside the package directory, by their name in the copy.
DOCUMENTS = {
    "served/openapi.json": PurePosixPath("contract/openapi.json"),
    "v2/openapi.strict.json": PurePosixPath("contract/v2/openapi.strict.json"),
}
OWN_FILES = frozenset({"README.md", "SOURCE", MARKER})
CODE_SUFFIXES = frozenset({".py", ".pyc", ".typed"})
IGNORED_NAMES = frozenset({".DS_Store"})
TIMEOUT_SECONDS = 60
FETCH_COMMAND = "uv run --no-project --python '>=3.12' scripts/sync_contract.py"
SHA_RE = re.compile(r"[0-9a-f]{40}")


class FetchError(Exception):
    """`contract/` could not be brought to the commit SOURCE names."""


def git(checkout: Path, *args: str) -> str:
    """Run git in `checkout` and return its stripped stdout."""
    result = subprocess.run(
        ["git", "-C", str(checkout), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def is_contract_file(path: PurePosixPath) -> bool:
    """Whether a package file is contract data and belongs in the copy."""
    return (
        path.name not in IGNORED_NAMES
        and path.suffix not in CODE_SUFFIXES
        and "__pycache__" not in path.parts
        and path.as_posix() not in OWN_FILES
    )


def apis_path(name: str) -> PurePosixPath:
    """The path in apis of the file the copy holds as `name`."""
    return DOCUMENTS.get(name) or PACKAGE_DATA / name


def destination(path: PurePosixPath) -> PurePosixPath | None:
    """Where an apis file lands in the copy, or None when it stays out."""
    for name, source in DOCUMENTS.items():
        if path == source:
            return PurePosixPath(name)
    if path == PACKAGE_README:
        return PurePosixPath("README.md")
    if not path.is_relative_to(PACKAGE_DATA):
        return None
    relative = path.relative_to(PACKAGE_DATA)
    return relative if is_contract_file(relative) else None


def recorded(name: str) -> str | None:
    """The commit a file in `contract/` records, or None when it is missing."""
    path = CONTRACT / name
    return path.read_text().strip() if path.is_file() else None


def source_rev() -> str:
    """The apis commit `contract/SOURCE` names.

    Raises:
        FetchError: SOURCE is missing, or does not hold a full commit SHA.
    """
    if not (rev := recorded("SOURCE")):
        raise FetchError(f"{CONTRACT / 'SOURCE'} is missing or empty")
    if not SHA_RE.fullmatch(rev):
        raise FetchError(f"{CONTRACT / 'SOURCE'} must hold a full commit SHA: {rev!r}")
    return rev


def is_current(rev: str) -> bool:
    """Whether `contract/` holds the copy of the commit `rev`."""
    return recorded(MARKER) == rev and all(
        (CONTRACT / name).is_file() for name in REQUIRED
    )


def install(rev: str, fill: Callable[[Path], int]) -> int:
    """Build a copy with `fill`, record `rev` in it, and swap it in for `contract/`.

    Returns:
        The number of files `fill` wrote.
    """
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
    """Extract the contract files of an apis archive into `target`."""
    count = 0
    for member in archive:
        # The archive holds one top-level directory, `apis-<rev>/`.
        _, _, inner = member.name.partition("/")
        landing = destination(PurePosixPath(inner))
        if landing is None or not member.isfile():
            continue
        renamed = member.replace(name=landing.as_posix(), deep=False)
        archive.extract(renamed, target, filter="data")
        count += 1
    return count


def fetch(rev: str) -> int:
    """Replace `contract/` with the contract files of apis at `rev`.

    Returns:
        The number of files fetched, the README included.

    Raises:
        FetchError: the download or the extraction failed, or found no files.
    """
    url = ARCHIVE.format(rev=rev)

    def fill(target: Path) -> int:
        try:
            with (
                urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as response,
                tarfile.open(fileobj=response, mode="r|gz") as archive,
            ):
                count = extract(archive, target)
        except (OSError, http.client.HTTPException, tarfile.TarError) as error:
            raise FetchError(
                f"could not fetch the client contract from {url}: {error}"
            ) from error
        return count

    return install(rev, fill)


def ensure_current() -> int | None:
    """Fetch `contract/` unless it already holds the commit SOURCE names.

    Returns:
        The number of files fetched, or None when the copy is current.

    Raises:
        FetchError: SOURCE or the fetch failed; the message names the command to
            rerun.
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
    """Make `contract/` current for a script, exiting with the error when it fails."""
    try:
        ensure_current()
    except FetchError as error:
        sys.exit(str(error))


def copy_checkout(apis: Path, rev: str, *, dirty: bool = False) -> int:
    """Replace `contract/` with the contract files of an apis checkout.

    Returns:
        The number of files copied, the README included.
    """

    def fill(target: Path) -> int:
        if not dirty:
            for name, source in DOCUMENTS.items():
                if not (apis / source).is_file():
                    raise FetchError(f"The apis contract at {rev} lacks {name}")
            data = subprocess.run(
                [
                    "git",
                    "-C",
                    str(apis),
                    "archive",
                    "--prefix=apis/",
                    rev,
                    "--",
                    *map(str, DOCUMENTS.values()),
                    str(PACKAGE_DATA),
                ],
                check=True,
                stdout=subprocess.PIPE,
            ).stdout
            with tarfile.open(fileobj=io.BytesIO(data)) as archive:
                return extract(archive, target)

        count = 0
        for path in [
            *(apis / source for source in DOCUMENTS.values()),
            *sorted((apis / PACKAGE_DATA).rglob("*")),
        ]:
            landing = destination(PurePosixPath(path.relative_to(apis).as_posix()))
            if landing is None or not path.is_file():
                continue
            (target / landing).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target / landing)
            count += 1
        return count

    return install(rev, fill)


def main(argv: list[str] | None = None) -> int:
    """Fetch or copy `contract/` and return the exit status."""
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
        help="with --from, copy a checkout with uncommitted changes to the package",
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
    if not (apis / PACKAGE_DATA).is_dir():
        parser.error(f"{apis / PACKAGE_DATA} is not a directory")
    documents = [str(source) for source in DOCUMENTS.values()]
    dirty = git(apis, "status", "--porcelain", "--", str(PACKAGE_DATA), *documents)
    if dirty and not args.allow_dirty:
        parser.error(
            f"{PACKAGE_DATA}, {' or '.join(documents)} has uncommitted changes, so "
            "SOURCE would name a revision that does not hold them; commit first or "
            "pass --allow-dirty"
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
