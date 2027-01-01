"""Tests for the code generators in `scripts/`."""

import http.client
import io
import json
import sys
import tarfile
from pathlib import Path
from typing import Self

import check_contract_pin
import contract_target
import gen_errors
import gen_sync
import pytest
import sync_contract

_WARNING_CODES = {
    "format_version": 1,
    "codes": [{"code": "a_notice", "class": "DfoWarning", "condition": "C."}],
}
_PROXY_CODES = {
    "format_version": 1,
    "codes": [{"code": "a_limit", "status": 429, "condition": "D."}],
}
_REPORT_ACTIONS = {"format_version": 1, "codes": [{"code": "c", "action": "report"}]}
_REPORT_SCHEMA = {
    "properties": {
        "codes": {
            "items": {
                "properties": {
                    "action": {"enum": ["report"]},
                    "gap_kind": {"enum": []},
                }
            }
        }
    }
}


def test_the_token_map_rewrites_async_source() -> None:
    generator = gen_sync.Generator()
    source = (
        "from dfo._http.transport import AsyncTransport\n"
        "async def run(transport: AsyncTransport) -> None:\n"
        "    async with transport:\n"
        "        await transport.sleep(1)\n"
    )
    assert generator.convert(source, "x.py") == (
        "from dfo._sync._http.transport import Transport\n"
        "def run(transport: Transport) -> None:\n"
        "    with transport:\n"
        "        transport.sleep(1)\n"
    )
    assert generator.problems == []


def test_tokens_match_whole_names_only() -> None:
    generator = gen_sync.Generator()
    assert generator.convert("MyAsyncClientFactory = aclosed\n", "x.py") == (
        "MyAsyncClientFactory = aclosed\n"
    )


@pytest.mark.parametrize(
    "line",
    [
        "import asyncio",
        "from asyncio import gather",
        "import anyio.abc",
        "from trio import open_nursery",
    ],
)
def test_async_source_may_not_import_an_event_loop_library(line: str) -> None:
    generator = gen_sync.Generator()
    generator.convert(f'"""Doc."""\n{line}\n', "src.py")
    assert generator.problems
    assert generator.problems[0].startswith("src.py:2: imports")


@pytest.mark.parametrize(
    ("line", "module"),
    [
        ("from dfo._datasets import cards", "dfo._datasets.cards"),
        ("from dfo._http import hooks, transport", "dfo._http.transport"),
    ],
)
def test_async_source_may_not_import_an_async_module_from_its_package(
    line: str, module: str
) -> None:
    generator = gen_sync.Generator()
    generator.convert(f'"""Doc."""\n{line}\n', "src.py")
    assert [problem.split(";")[0] for problem in generator.problems] == [
        f"src.py:2: imports {module} from its package"
    ]


@pytest.mark.parametrize(
    "source",
    [
        "async for item in items:\n    pass\n",
        "x = httpx2.AsyncByteStream\n",
        "await response.aread()\n",
        "def __aiter__(self): ...\n",
        "backend = httpcore2.AnyIOBackend()\n",
        "pool.handle_async_request(request)\n",
    ],
)
def test_an_async_name_left_in_the_output_is_refused(source: str) -> None:
    generator = gen_sync.Generator(subs=())
    generator.convert(source, "src.py")
    assert generator.problems
    assert "has no sync token" in generator.problems[0]


def test_async_names_in_strings_and_comments_pass() -> None:
    generator = gen_sync.Generator(subs=())
    generator.convert('x = "await the async result"  # async\n', "src.py")
    assert generator.problems == []


def test_an_unused_token_is_reported() -> None:
    generator = gen_sync.Generator(subs=(("aclose", "close"), ("aread", "read")))
    generator.convert("client.aclose()\n", "src.py")
    assert generator.unused() == [
        "SUBS token 'aread' is unused; remove it or fix the renamed name"
    ]


def test_the_error_map_takes_its_literals_from_the_schema() -> None:
    actions = {
        "format_version": 1,
        "codes": [
            {"code": "a_code", "action": "fix_request"},
            {"code": "b_code", "action": "choose", "gap_kind": "choice"},
        ],
    }
    schema = {
        "properties": {
            "codes": {
                "items": {
                    "properties": {
                        "action": {"enum": ["fix_request", "choose", "new_action"]},
                        "gap_kind": {"enum": ["choice"]},
                    }
                }
            }
        }
    }
    client_codes = {
        "format_version": 1,
        "codes": [
            {
                "code": "a_failure",
                "class": "ServerError",
                "retryable": True,
                "condition": "A.",
            },
            {
                "code": "no_code",
                "class": "by_status",
                "retryable": "by_status",
                "condition": "B.",
            },
        ],
    }
    source = gen_errors.render(
        actions, schema, client_codes, _WARNING_CODES, _PROXY_CODES
    )
    namespace: dict[str, object] = {}
    exec(compile(source, "_error_map.py", "exec"), namespace)
    assert namespace["ACTIONS"] == {"a_code": "fix_request", "b_code": "choose"}
    assert namespace["GAP_KINDS"] == {"b_code": "choice"}
    assert '"new_action"' in source
    assert namespace["CLIENT_CODES"] == {"a_failure": ("ServerError", True)}
    assert namespace["NO_CODE"] == "no_code"
    assert namespace["WARNING_CODES"] == {"a_notice": "DfoWarning"}
    assert namespace["PROXY_STATUSES"] == {"a_limit": 429}
    assert namespace["PROXY_CLASSES"] == {}


_FAILURE = {"code": "a_failure", "class": "ServerError", "condition": "A."}
_BY_STATUS = {"code": "no_code", "class": "by_status", "condition": "B."}


@pytest.mark.parametrize(
    ("rows", "match"),
    [
        ([{**_FAILURE, "retryable": False}], "by_status row"),
        (
            [
                {**_FAILURE, "retryable": "by_status"},
                {**_BY_STATUS, "retryable": "by_status"},
            ],
            "a_failure has retryable",
        ),
        (
            [{**_FAILURE, "retryable": False}, {**_BY_STATUS, "retryable": True}],
            "no_code has retryable",
        ),
    ],
    ids=["no-by-status-row", "flag-by-status", "by-status-flag-bool"],
)
def test_the_error_map_refuses_client_codes_it_cannot_generate(
    rows: list[dict[str, object]], match: str
) -> None:
    client_codes = {"format_version": 1, "codes": rows}
    with pytest.raises(SystemExit, match=match):
        gen_errors.render(
            _REPORT_ACTIONS, _REPORT_SCHEMA, client_codes, _WARNING_CODES, _PROXY_CODES
        )


_CLIENT_CODES = {
    "format_version": 1,
    "codes": [{**_BY_STATUS, "retryable": "by_status"}],
}
_LIMIT = {"code": "a_limit", "status": 429, "condition": "D."}


@pytest.mark.parametrize(
    ("rows", "match"),
    [
        ([_LIMIT, _LIMIT], "a_limit is listed twice"),
        ([{**_LIMIT, "code": "c", "class": "ContractError"}], "c names a class"),
    ],
    ids=["twice", "has-action"],
)
def test_the_error_map_refuses_proxy_codes_it_cannot_generate(
    rows: list[dict[str, object]], match: str
) -> None:
    proxy_codes = {"format_version": 1, "codes": rows}
    with pytest.raises(SystemExit, match=match):
        gen_errors.render(
            _REPORT_ACTIONS, _REPORT_SCHEMA, _CLIENT_CODES, _WARNING_CODES, proxy_codes
        )


def test_the_error_map_holds_the_class_a_proxy_row_names() -> None:
    gone = {
        "code": "a_gone",
        "status": 410,
        "class": "ContractError",
        "condition": "D.",
    }
    shared = {**_LIMIT, "code": "c"}
    proxy_codes = {"format_version": 1, "codes": [gone, shared]}
    schema = json.loads(json.dumps(_REPORT_SCHEMA))
    schema["properties"]["codes"]["items"]["properties"]["gap_kind"]["enum"] = ["x"]
    client_codes = {
        "format_version": 1,
        "codes": [*_CLIENT_CODES["codes"], {**_FAILURE, "retryable": False}],
    }
    source = gen_errors.render(
        _REPORT_ACTIONS, schema, client_codes, _WARNING_CODES, proxy_codes
    )
    namespace: dict[str, object] = {}
    exec(compile(source, "_error_map.py", "exec"), namespace)
    assert namespace["PROXY_CLASSES"] == {"a_gone": "ContractError"}
    assert namespace["PROXY_STATUSES"] == {"a_gone": 410, "c": 429}


_REV = "a" * 40
_OTHER_REV = "b" * 40
_ESCAPE = f"{sync_contract.CLIENT.data}/../../ESCAPED.txt"


class _CutOffResponse:
    """A response whose connection drops mid-stream, as a cut chunked body does."""

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        raise http.client.IncompleteRead(b"partial")


@pytest.fixture(params=sync_contract.LAYOUTS, ids=["client", "package"])
def layout(request: pytest.FixtureRequest) -> sync_contract.Layout:
    """Each place an apis revision can keep the client contract."""
    return request.param


def _source_file(
    checkout: Path, name: str, layout: sync_contract.Layout = sync_contract.CLIENT
) -> Path:
    return checkout / sync_contract.apis_path(name, layout)


def _commit(checkout: Path) -> str:
    sync_contract.git(checkout, "add", ".")
    sync_contract.git(
        checkout,
        "-c",
        "user.name=Tester",
        "-c",
        "user.email=test@example.org",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-m",
        "fixture",
    )
    return sync_contract.git(checkout, "rev-parse", "HEAD")


def _apis_archive(
    tmp_path: Path,
    rev: str,
    extra: dict[str, bytes] | None = None,
    layout: sync_contract.Layout = sync_contract.CLIENT,
) -> str:
    """Write an apis archive at `rev` and return a URL template that reaches it.

    `extra` maps member paths below the archive's top directory to file content.
    """
    top = tmp_path / f"apis-{rev}"
    package = top / layout.data
    (package / "rules").mkdir(parents=True)
    (package / "rules" / "paths.json").write_text("{}")
    (package / "actions.json").write_text("[]")
    (top / "contract/v2").mkdir(parents=True)
    (top / "contract/v2/openapi.strict.json").write_text('{"openapi":"3.1.0"}')
    (package / "__init__.py").write_text("")
    (package / "py.typed").write_text("")
    (top / layout.readme).write_text("# Rules\n")
    (top / "README.md").write_text("# apis\n")
    for name in sync_contract.REQUIRED:
        file = _source_file(top, name, layout)
        file.parent.mkdir(parents=True, exist_ok=True)
        if not file.exists():
            file.write_text("{}")
    with tarfile.open(tmp_path / f"{rev}.tar.gz", "w:gz") as archive:
        archive.add(top, arcname=top.name)
        for name, content in (extra or {}).items():
            member = tarfile.TarInfo(f"{top.name}/{name}")
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return (tmp_path / "{rev}.tar.gz").as_uri().replace("%7Brev%7D", "{rev}")


def test_the_fetch_copies_the_contract_files_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, layout: sync_contract.Layout
) -> None:
    contract = tmp_path / "repo" / "contract"
    contract.mkdir(parents=True)
    (contract / "SOURCE").write_text(f"{_REV}\n")
    (contract / "stale.json").write_text("{}")
    monkeypatch.setattr(sync_contract, "CONTRACT", contract)
    archive = _apis_archive(tmp_path, _REV, layout=layout)
    monkeypatch.setattr(sync_contract, "ARCHIVE", archive)

    assert sync_contract.ensure_current() == len(sync_contract.REQUIRED) + 1

    files = sorted(
        path.relative_to(contract).as_posix()
        for path in contract.rglob("*")
        if path.is_file()
    )
    assert files == sorted(
        [".synced", "SOURCE", "rules/paths.json", *sync_contract.REQUIRED]
    )
    document = (contract / "v2/openapi.strict.json").read_text()
    assert document == '{"openapi":"3.1.0"}'
    assert (contract / "README.md").read_text() == "# Rules\n"
    (tmp_path / f"{_REV}.tar.gz").unlink()
    assert sync_contract.ensure_current() is None
    assert (contract / ".synced").read_text() == f"{_REV}\n"


@pytest.mark.parametrize(
    ("source", "extra", "cut_off", "match"),
    [
        (_OTHER_REV, None, False, rf"{_OTHER_REV}\.tar\.gz"),
        (_REV, {_ESCAPE: b"x"}, False, r"ESCAPED\.txt"),
        (_REV, None, True, rf"{_REV}\.tar\.gz: IncompleteRead"),
        ("dev", None, False, "full commit SHA"),
    ],
    ids=["missing-archive", "escaping-member", "cut-off-response", "branch-name"],
)
def test_a_failed_fetch_leaves_the_copy_and_names_the_command(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    source: str,
    extra: dict[str, bytes] | None,
    cut_off: bool,
    match: str,
) -> None:
    contract = tmp_path / "contract"
    contract.mkdir()
    (contract / "SOURCE").write_text(f"{source}\n")
    (contract / "actions.json").write_text("[]")
    monkeypatch.setattr(sync_contract, "CONTRACT", contract)
    monkeypatch.setattr(sync_contract, "ARCHIVE", _apis_archive(tmp_path, _REV, extra))
    if cut_off:
        monkeypatch.setattr(
            sync_contract.urllib.request,
            "urlopen",
            lambda *args, **kwargs: _CutOffResponse(),
        )

    with pytest.raises(sync_contract.FetchError, match=match) as error:
        sync_contract.ensure_current()

    assert sync_contract.FETCH_COMMAND in str(error.value)
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        f"{_REV}.tar.gz",
        f"apis-{_REV}",
        "contract",
    ]
    assert sorted(path.name for path in contract.iterdir()) == [
        "SOURCE",
        "actions.json",
    ]


@pytest.mark.parametrize("required", sync_contract.REQUIRED)
def test_incomplete_checkout_preserves_previous_contract(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    required: str,
    layout: sync_contract.Layout,
) -> None:
    contract = tmp_path / "contract"
    monkeypatch.setattr(sync_contract, "CONTRACT", contract)
    archive_url = _apis_archive(tmp_path, _REV, layout=layout)
    monkeypatch.setattr(sync_contract, "ARCHIVE", archive_url)
    sync_contract.fetch(_REV)
    checkout = tmp_path / f"apis-{_REV}"
    _source_file(checkout, required, layout).unlink()
    sync_contract.git(checkout, "init")
    _commit(checkout)
    with tarfile.open(tmp_path / f"{_OTHER_REV}.tar.gz", "w:gz") as archive:
        archive.add(checkout, arcname=checkout.name)
    with pytest.raises(sync_contract.FetchError, match=required):
        sync_contract.fetch(_OTHER_REV)
    assert sync_contract.source_rev() == _REV
    assert sync_contract.is_current(_REV)
    assert sync_contract.main(["--from", str(checkout)]) == 1
    assert required in capsys.readouterr().err
    assert sync_contract.source_rev() == _REV
    assert sync_contract.is_current(_REV)
    (contract / required).unlink()
    assert sync_contract.ensure_current() == len(sync_contract.REQUIRED) + 1
    assert sync_contract.is_current(_REV)


def test_checkout_uses_the_same_tracked_files_as_an_archive(
    tmp_path, monkeypatch, layout
):
    _apis_archive(tmp_path, _REV, layout=layout)
    checkout = tmp_path / f"apis-{_REV}"
    sync_contract.git(checkout, "init")
    (checkout / ".gitignore").write_text("junk.json\n")
    rev = _commit(checkout)
    (checkout / layout.data / "rules/junk.json").write_text("{}")
    monkeypatch.setattr(sync_contract, "CONTRACT", tmp_path / "contract")
    assert sync_contract.main(["--from", str(checkout)]) == 0
    assert sync_contract.is_current(rev)
    assert not (sync_contract.CONTRACT / "rules/junk.json").exists()

    _source_file(checkout, "actions.json", layout).write_text("[1]")
    with pytest.raises(SystemExit):
        sync_contract.main(["--from", str(checkout)])
    assert sync_contract.main(["--from", str(checkout), "--allow-dirty"]) == 0
    assert (sync_contract.CONTRACT / "actions.json").read_text() == "[1]"
    assert (sync_contract.CONTRACT / "README.md").read_text() == "# Rules\n"


def _move_to_the_package(checkout: Path) -> None:
    """Keep the client contract in the package alone, with no copy in contract/client."""
    package = checkout / sync_contract.PACKAGE.data
    package.parent.mkdir(parents=True)
    (checkout / sync_contract.CLIENT.data).rename(package)
    (package / "README.md").rename(checkout / sync_contract.PACKAGE.readme)


def test_a_revision_with_both_copies_is_read_from_contract_client(
    tmp_path, monkeypatch
):
    package_file = sync_contract.PACKAGE.data / "only-in-the-package.json"
    extra = {
        str(package_file): b"{}",
        str(sync_contract.PACKAGE.data / "actions.json"): b"[2]",
        str(sync_contract.PACKAGE.readme): b"# Package",
    }
    archive = _apis_archive(tmp_path, _REV, extra)
    contract = tmp_path / "contract"
    monkeypatch.setattr(sync_contract, "CONTRACT", contract)
    monkeypatch.setattr(sync_contract, "ARCHIVE", archive)
    sync_contract.fetch(_REV)
    assert (contract / "actions.json").read_text() == "[]"
    assert (contract / "README.md").read_text() == "# Rules\n"
    assert not (contract / package_file.name).exists()


def test_the_pin_holds_across_the_move_to_the_package(tmp_path, monkeypatch):
    _apis_archive(tmp_path, _REV)
    checkout = tmp_path / f"apis-{_REV}"
    sync_contract.git(checkout, "init")
    source = _commit(checkout)
    _move_to_the_package(checkout)
    moved = _commit(checkout)
    monkeypatch.setattr(check_contract_pin, "source_rev", lambda: source)
    check_contract_pin.check_pin(checkout, moved)
    monkeypatch.setattr(check_contract_pin, "source_rev", lambda: moved)
    check_contract_pin.check_pin(checkout, moved)

    name = "dataset-ref.schema.json"
    _source_file(checkout, name, sync_contract.PACKAGE).unlink()
    removed = _commit(checkout)
    with pytest.raises(sync_contract.FetchError, match=f"client_contract/{name}"):
        check_contract_pin.check_pin(checkout, removed)


def test_interrupted_swap_preserves_contract(tmp_path, monkeypatch):
    contract = tmp_path / "contract"
    monkeypatch.setattr(sync_contract, "CONTRACT", contract)
    monkeypatch.setattr(sync_contract, "ARCHIVE", _apis_archive(tmp_path, _REV))
    sync_contract.fetch(_REV)
    rename = Path.rename

    def interrupt(path, target):
        if target == contract and path.name == "contract":
            raise KeyboardInterrupt
        return rename(path, target)

    monkeypatch.setattr(Path, "rename", interrupt)
    with pytest.raises(KeyboardInterrupt):
        sync_contract.fetch(_REV)
    assert sync_contract.is_current(_REV)
    assert sync_contract.source_rev() == _REV


@pytest.mark.parametrize(
    "fixture", ["refs/ref-one-member.json", "rules/reading-order.json"]
)
def test_pin_requires_examples_only_at_source(tmp_path, monkeypatch, fixture):
    _apis_archive(tmp_path, _REV)
    checkout = tmp_path / f"apis-{_REV}"
    sync_contract.git(checkout, "init")
    source = _commit(checkout)
    contract = tmp_path / "contract"
    contract.mkdir()
    monkeypatch.setattr(sync_contract, "CONTRACT", contract)
    (contract / "SOURCE").write_text(source)

    _source_file(checkout, fixture).unlink()
    removed = _commit(checkout)
    check_contract_pin.check_pin(checkout)
    check_contract_pin.check_pin(checkout, removed)

    (contract / "SOURCE").write_text(removed)
    with pytest.raises(sync_contract.FetchError, match="lacks") as error:
        check_contract_pin.check_pin(checkout)
    assert fixture in str(error.value)


@pytest.mark.parametrize(
    "name",
    ["v2/openapi.strict.json", "dataset-ref.schema.json"],
)
def test_pin_rejects_a_reverted_core_contract(tmp_path, monkeypatch, name):
    _apis_archive(tmp_path, _REV)
    checkout = tmp_path / f"apis-{_REV}"
    sync_contract.git(checkout, "init")
    source = _commit(checkout)
    monkeypatch.setattr(check_contract_pin, "source_rev", lambda: source)
    _source_file(checkout, name).unlink()
    removed = _commit(checkout)
    with pytest.raises(sync_contract.FetchError, match=removed):
        check_contract_pin.check_pin(checkout, removed)


def test_pin_requires_history_and_contract_on_both_revisions(
    tmp_path, monkeypatch, capsys
):
    _apis_archive(tmp_path, _REV)
    checkout = tmp_path / f"apis-{_REV}"
    sync_contract.git(checkout, "init")
    source = _commit(checkout)
    contract = tmp_path / "contract"
    contract.mkdir()
    monkeypatch.setattr(sync_contract, "CONTRACT", contract)
    monkeypatch.setattr(sys, "argv", ["check_contract_pin.py", str(checkout)])
    for bad in (source[:8], _OTHER_REV):
        (contract / "SOURCE").write_text(bad)
        assert check_contract_pin.main() == 1
        assert bad in capsys.readouterr().err
    (contract / "SOURCE").write_text(source)
    assert check_contract_pin.main() == 0
    _source_file(checkout, "proxy-codes.json").unlink()
    removed = _commit(checkout)
    assert check_contract_pin.main() == 1
    assert "proxy-codes.json" in capsys.readouterr().err
    with pytest.raises(sync_contract.FetchError, match=r"proxy-codes\.json"):
        check_contract_pin.check_pin(checkout, removed)
    (contract / "SOURCE").write_text(removed)
    with pytest.raises(sync_contract.FetchError, match="does not include"):
        check_contract_pin.check_pin(checkout, source)
    assert check_contract_pin.main() == 1
    assert removed in capsys.readouterr().err


@pytest.mark.parametrize("base", ["v2", "v2-both", "main"])
def test_stack_targets_root_branch(base):
    stack = {"feat/two": ["feat/one"], "feat/one": [base]}
    assert contract_target.target("org/sdk", "feat/two", lambda _, b: stack[b]) == base


@pytest.mark.parametrize("parents", [[], ["v2", "main"], ["feat/one"]])
def test_stack_without_one_target_fails(parents):
    with pytest.raises(ValueError):
        contract_target.target("org/sdk", "feat/one", lambda *_: parents)
