"""Tests for the `dfo` command and `login()`."""

import io
from pathlib import Path

import pytest

from dfo._client import cli as _cli
from dfo._config.credentials import read_profiles

KEY = "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe"


@pytest.fixture
def credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "dfo" / "credentials.toml"
    for name in ("DFO_API_KEY", "DFO_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DFO_CREDENTIALS_FILE", str(path))
    return path


def test_login_with_token_reads_stdin_and_stores_the_key(
    credentials: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO(f"{KEY}\n"))
    assert _cli.main(["auth", "login", "--with-token"]) == 0
    assert read_profiles(credentials) == {"default": {"key": KEY}}
    out = capsys.readouterr().out
    assert KEY not in out
    assert "dfo_k_***anxe" in out


def test_login_prompts_and_honours_the_profile(
    credentials: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DFO_PROFILE", "ci")
    monkeypatch.setattr(_cli.getpass, "getpass", lambda prompt: KEY)
    _cli.login()
    assert read_profiles(credentials) == {"ci": {"key": KEY}}


def test_login_says_when_a_key_fails_the_format_check(
    credentials: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("sk-not-a-dfo-key"))
    assert _cli.main(["auth", "login", "--with-token"]) == 0
    assert "unknown_prefix" in capsys.readouterr().out
    assert read_profiles(credentials) == {"default": {"key": "sk-not-a-dfo-key"}}


def test_login_refuses_an_empty_key(
    credentials: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("\n"))
    assert _cli.main(["auth", "login", "--with-token"]) == 1
    assert "No key given" in capsys.readouterr().err
    assert not credentials.exists()


def test_status_names_the_source_and_masks_the_key(
    credentials: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _cli.main(["auth", "status"]) == 0
    assert "anonymous" in capsys.readouterr().out
    credentials.parent.mkdir(parents=True)
    credentials.write_text(f'[default]\nkey = "{KEY}"\n')
    assert _cli.main(["auth", "status"]) == 0
    out = capsys.readouterr().out
    assert str(credentials) in out
    assert "dfo_k_***anxe" in out
    assert KEY not in out
    monkeypatch.setenv("DFO_API_KEY", KEY)
    assert _cli.main(["auth", "status"]) == 0
    assert "DFO_API_KEY environment variable" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        (None, "https://developmentfinance.org/v2"),
        ("https://dev.example.org/", "https://dev.example.org/v2"),
        ("https://dev.example.org/dfo", "https://dev.example.org/dfo"),
        ("https://dev.example.org/api/v1", None),
        ("dev.example.org/v2", None),
    ],
)
def test_status_names_where_requests_go(
    credentials: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    base_url: str | None,
    expected: str | None,
) -> None:
    if base_url is not None:
        monkeypatch.setenv("DFO_BASE_URL", base_url)
    assert _cli.main(["auth", "status"]) == (0 if expected else 1)
    captured = capsys.readouterr()
    if expected:
        source = (
            "from the DFO_BASE_URL environment variable"
            if base_url
            else "the public API"
        )
        assert f"Requests go to {expected}, {source}" in captured.out
    else:
        assert "DFO_BASE_URL" in captured.err


def test_status_reports_a_broken_file(
    credentials: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    credentials.parent.mkdir(parents=True)
    credentials.write_text("key = 'x'\n")
    assert _cli.main(["auth", "status"]) == 1
    assert "line 1" in capsys.readouterr().err


def test_cache_status_and_clear_cover_the_copies_of_every_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("DFO_CACHE_DIR", str(tmp_path))
    kept = tmp_path / "v1" / "dfo" / "cache2" / "0" / "files" / "a"
    for path in (kept, tmp_path / "v1" / "dfo" / "cache1" / "b", tmp_path / "mine"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"0" * 2**20)
    assert _cli.main(["cache", "status"]) == 0
    assert "holds 1 files, 1.0 MiB" in capsys.readouterr().out
    assert _cli.main(["cache", "clear"]) == 0
    assert _cli.main(["cache", "clear"]) == 0
    assert [path.name for path in tmp_path.rglob("*") if path.is_file()] == ["mine"]
