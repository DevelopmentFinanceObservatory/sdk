"""Find the API branch for a direct or stacked SDK pull request."""

import json
import subprocess
import sys
from collections.abc import Callable


def parents(repository: str, branch: str) -> list[str]:
    """Look up open pull requests for a branch in the same repository."""
    owner = repository.split("/", maxsplit=1)[0]
    result = subprocess.run(
        [
            "gh",
            "api",
            "--method",
            "GET",
            f"repos/{repository}/pulls",
            "-f",
            "state=open",
            "-f",
            f"head={owner}:{branch}",
        ],
        capture_output=True,
        check=True,
        text=True,
    )
    return [pr["base"]["ref"] for pr in json.loads(result.stdout)]


def target(
    repository: str, branch: str, lookup: Callable[[str, str], list[str]] = parents
) -> str:
    """Follow a stack to its target, rejecting a missing or ambiguous chain."""
    seen: set[str] = set()
    while branch not in {"main", "v2", "v2-both"}:
        if branch in seen:
            raise ValueError(f"Cycle in the pull request stack at {branch}")
        seen.add(branch)
        bases = lookup(repository, branch)
        if len(bases) != 1:
            raise ValueError(
                f"Expected one open parent PR for {branch}, found {len(bases)}"
            )
        branch = bases[0]
    return branch


if __name__ == "__main__":
    try:
        print(target(sys.argv[1], sys.argv[2]))
    except ValueError as error:
        sys.exit(str(error))
