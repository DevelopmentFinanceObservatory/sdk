#!/usr/bin/env python3
"""Verify the API pin against the integration branch or deployed revision."""

import subprocess
import sys
from pathlib import Path

from sync_contract import REQUIRED, FetchError, git, source_rev

# Recordings and examples belong to the pinned revision. The integration
# branch must still carry the contract even if it has replaced those fixtures.
CORE_FILES = (
    "served/openapi.json",
    "actions.json",
    "client-codes.json",
    "proxy-codes.json",
    "warning-codes.json",
    *(name for name in REQUIRED if name.endswith(".schema.json")),
)


def check_pin(checkout: Path, target: str = "HEAD") -> None:
    """Reject missing history, an unrelated revision or a reverted contract."""
    source = source_rev()
    for ref in (source, target):
        try:
            git(checkout, "rev-parse", "--verify", f"{ref}^{{commit}}")
        except subprocess.CalledProcessError as error:
            raise FetchError(f"Cannot resolve {ref} in the apis checkout") from error
    if subprocess.run(
        ["git", "-C", str(checkout), "merge-base", "--is-ancestor", source, target],
        check=False,
    ).returncode:
        raise FetchError(f"The apis revision {target} does not include {source}")
    for ref, required in ((source, REQUIRED), (target, CORE_FILES)):
        files = set(
            git(
                checkout, "ls-tree", "-r", "--name-only", ref, "--", "contract"
            ).splitlines()
        )
        for name in required:
            path = (
                "contract/openapi.json"
                if name == "served/openapi.json"
                else f"contract/client/{name}"
            )
            if path not in files:
                raise FetchError(f"apis at {ref} lacks {path}")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: scripts/check_contract_pin.py PATH_TO_APIS", file=sys.stderr)
        return 2
    try:
        check_pin(Path(sys.argv[1]))
    except FetchError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
