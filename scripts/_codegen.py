import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _ruff() -> list[str]:
    if found := shutil.which("ruff"):
        return [found]
    return [sys.executable, "-m", "ruff"]


def _format_python(source: str, path: Path) -> str:
    ruff = _ruff()
    for args in (
        ["check", "--fix-only", "--select", "I", "--exit-zero"],
        ["format"],
    ):
        source = subprocess.run(
            [*ruff, *args, "--stdin-filename", str(path), "-"],
            input=source,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    return source


def write_or_check(path: Path, source: str, *, check: bool) -> bool:
    """Write the formatted `source` to `path`, or only compare them in check mode.

    Returns whether the file differed before any write.
    """
    text = _format_python(source, path)
    current = path.read_text(encoding="utf-8") if path.exists() else None
    if current == text:
        return False
    if not check:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    return True


def relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()
