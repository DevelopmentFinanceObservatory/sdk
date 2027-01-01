import json
from typing import Any

from tests._data import CONTRACT


def vectors(rule: str) -> list[dict[str, Any]]:
    suite = json.loads(
        (CONTRACT / "rules" / f"{rule}.json").read_text(encoding="utf-8")
    )
    assert suite["rule"] == rule
    assert suite["vectors"], f"{rule} has no vectors"
    return suite["vectors"]


def ids(rule: str) -> list[str]:
    return [vector["name"] for vector in vectors(rule)]
