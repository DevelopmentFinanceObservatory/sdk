#!/usr/bin/env python3
"""Check that contract/SOURCE is an integrated apis revision with a client contract."""

import re
import subprocess
import sys
from pathlib import Path

SOURCE = Path(__file__).resolve().parent.parent / "contract" / "SOURCE"


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: scripts/check_contract_pin.py PATH_TO_APIS", file=sys.stderr)
        return 2
    source = SOURCE.read_text().strip()
    if not re.fullmatch("[0-9a-f]{40}", source):
        return 1
    git = ["git", "-C", sys.argv[1]]
    if subprocess.run(
        [*git, "merge-base", "--is-ancestor", source, "HEAD"], check=False
    ).returncode:
        print(
            f"The checked-out apis revision does not yet include {source}",
            file=sys.stderr,
        )
        return 1
    for path in (
        "contract/openapi.json",
        "contract/client/served/SOURCE.json",
        "contract/client/scenario-source.json",
        "contract/client/strict-fields.json",
    ):
        subprocess.run([*git, "cat-file", "-e", f"{source}:{path}"], check=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
