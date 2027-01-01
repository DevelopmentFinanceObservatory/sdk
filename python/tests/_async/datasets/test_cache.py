"""Tests for the versions a client keeps on disk: what a second fetch reads from
there, and when the server's word goes before it.

`scripts/gen_sync.py` derives `tests/_sync/datasets/test_cache.py` from this file.
"""

import errno
import io
import tempfile
from pathlib import Path
from typing import Any

import httpx2
import pyarrow.parquet as pq
import pytest

from dfo._client.client import AsyncClient
from dfo._core.errors import DfoError, InvalidRequestError, NetworkError
from dfo._core.refs import DatasetRef, VersionRefMember
from dfo._datasets.dataset import Dataset
from dfo._http import cache as _cache
from dfo._http.cache import cache_directory
from dfo._http.transport import AsyncTransport, Session
from tests._fetch_support import BASE
from tests._v2_bodies import problem
from tests._versions import DATASET, VERSION, VersionServer, member_parquet

pytestmark = pytest.mark.anyio

KEY = "dfo_k_4f8Kq2ZtR7mWx1NcB9vLp3YhD6sGa0Ue2wanxe"
OTHER = "spec_774d6c001a6250aa67ca676ab067895e"
OLD = ("spec_cb5baa4161de718f18583060674dbca6", "cv_bf242138f8d0a892c97da9373d1626f4")
REF = DatasetRef((VersionRefMember(dataset=DATASET, version=VERSION),))
FACTS = f"/v2/datasets/{DATASET}/versions/{VERSION}"


@pytest.fixture(autouse=True)
def online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DFO_OFFLINE", raising=False)


async def fetch(
    handler: Any, target: DatasetRef | str = REF, **options: Any
) -> Dataset:
    options = {"base_url": BASE, "cache": True, "max_retries": 0, **options}
    transport = AsyncTransport(
        api_key=KEY, http_transport=httpx2.MockTransport(handler), **options
    )
    async with AsyncClient._over(Session(transport)) as client:
        return await client.fetch(target)


def unplugged(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("no route to host")


def refusing(code: str) -> Any:
    return lambda _: problem(code)


def paths(server: VersionServer) -> list[str]:
    return [request.url.path for request in server.requests]


def kept_files() -> list[Path]:
    directory = cache_directory()
    assert directory is not None
    return [path for path in directory.rglob("files/*") if path.is_file()]


@pytest.mark.parametrize("offline", [True, False])
async def test_a_ref_reads_again_in_full_with_no_connection(
    offline: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    ref = DatasetRef((*REF.members, VersionRefMember(dataset=OLD[0], version=OLD[1])))
    first = await fetch(VersionServer(moved={OLD: (OTHER, VERSION)}), ref)
    if offline:
        monkeypatch.setenv("DFO_OFFLINE", "1")
    for again in (ref, first.ref):
        second = await fetch(unplugged, again)
        assert second.to_arrow().equals(first.to_arrow())
        assert second.fetched_at == first.fetched_at
        assert (second.ref, second.sentence, second.sources) == (
            first.ref,
            first.sentence,
            first.sources,
        )


async def test_a_latest_version_is_kept_for_its_ref_and_asked_for_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = await fetch(VersionServer(), DATASET)
    newer = "cv_bf242138f8d0a892c97da9373d1626f4"
    server = VersionServer(latest=newer)
    assert (await fetch(server, DATASET)).members[0].content_version == newer
    assert paths(server) == [f"/v2/datasets/{DATASET}/versions"]

    monkeypatch.setenv("DFO_OFFLINE", "1")
    with pytest.raises(NetworkError) as caught:
        await fetch(unplugged, DATASET)
    assert caught.value.code == "offline"
    assert "client.fetch(data.ref)" in str(caught.value)
    assert (await fetch(unplugged, first.ref)).ref == first.ref


async def test_a_ref_with_copies_tries_the_network_once() -> None:
    ref = DatasetRef((*REF.members, VersionRefMember(dataset=OTHER, version=VERSION)))
    await fetch(VersionServer(), ref)
    attempts: list[float] = []

    def hanging(request: httpx2.Request) -> httpx2.Response:
        attempts.append(request.extensions["timeout"]["connect"])
        raise httpx2.ConnectTimeout("no answer")

    assert (await fetch(hanging, ref, max_retries=2)).ref == ref
    assert attempts == [5.0]


@pytest.mark.parametrize("fetched_as", ["its own id", "both", "the old id"])
async def test_a_takedown_removes_the_copies_under_every_id(
    fetched_as: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = DatasetRef((VersionRefMember(dataset=OLD[0], version=OLD[1]),))
    served = VersionServer(moved={OLD: (DATASET, VERSION)})
    for name, ref in (("its own id", REF), ("the old id", old)):
        if fetched_as in (name, "both"):
            await fetch(served, ref)

    def withdrawn(request: httpx2.Request) -> httpx2.Response:
        moves = request.url.path.startswith(f"/v2/datasets/{OLD[0]}/")
        return served(request) if moves else problem("version_withdrawn")

    asked = REF if fetched_as == "the old id" else old
    with pytest.raises(DfoError):
        await fetch(withdrawn, asked)
    directory = cache_directory()
    assert directory is not None
    assert [path for path in directory.rglob("*") if path.is_file()] == []


async def test_a_second_fetch_online_reads_the_facts_alone() -> None:
    await fetch(VersionServer())
    server = VersionServer()
    await fetch(server)
    assert paths(server) == [FACTS]


@pytest.mark.parametrize(
    ("code", "serves"),
    [
        ("version_expired", True),
        ("service_unavailable", True),
        ("version_withdrawn", False),
        ("version_replaced", False),
        ("version_unknown", False),
    ],
)
async def test_a_copy_serves_unless_dfo_refuses_the_version(
    code: str, serves: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    await fetch(VersionServer())
    if serves:
        assert (await fetch(refusing(code))).ref == REF
        return
    with pytest.raises(DfoError) as caught:
        await fetch(refusing(code))
    assert caught.value.code == code
    taken_down = code != "version_unknown"
    assert (kept_files() == []) is taken_down
    if taken_down:
        monkeypatch.setenv("DFO_OFFLINE", "1")
        with pytest.raises(NetworkError, match="holds no copy"):
            await fetch(unplugged)


@pytest.mark.parametrize("damage", [b"", b"PAR1 another file"])
async def test_a_damaged_file_is_downloaded_again(damage: bytes) -> None:
    await fetch(VersionServer())
    (path,) = kept_files()
    path.write_bytes(damage)
    server = VersionServer()
    data = await fetch(server)
    assert data.to_arrow().equals(pq.read_table(io.BytesIO(member_parquet(DATASET))))
    assert len(server.requests) == 3
    assert path.read_bytes() == member_parquet(DATASET)


async def test_damaged_facts_are_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    await fetch(VersionServer())
    directory = cache_directory()
    assert directory is not None
    (path,) = directory.rglob(VERSION)
    path.write_bytes(path.read_bytes().replace(b"The rows", b"Any rows"))
    monkeypatch.setenv("DFO_OFFLINE", "1")
    with pytest.raises(NetworkError, match="holds no copy"):
        await fetch(unplugged)


@pytest.mark.parametrize("fault", [errno.ENOSPC, errno.EROFS, "a file", "not owned"])
async def test_a_disk_that_takes_no_copy_leaves_a_download(
    fault: int | str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(**_: Any) -> None:
        raise OSError(fault, "refused")

    if fault == "a file":
        (tmp_path / "file").touch()
        monkeypatch.setenv("DFO_CACHE_DIR", str(tmp_path / "file"))
    elif fault == "not owned":
        monkeypatch.setattr(_cache.os, "getuid", lambda: -1, raising=False)
    else:
        monkeypatch.setattr(tempfile, "mkstemp", refuse)
    for _ in range(2):
        server = VersionServer()
        assert (await fetch(server)).ref == REF
        assert len(server.requests) == 3


async def test_cache_false_reads_and_writes_nothing() -> None:
    await fetch(VersionServer(), cache=False)
    assert kept_files() == []
    await fetch(VersionServer())
    server = VersionServer()
    await fetch(server, cache=False)
    assert len(server.requests) == 3
    with pytest.raises(InvalidRequestError, match="DFO_CACHE_DIR"):
        AsyncClient(api_key=False, cache="/data/cache")  # ty: ignore[invalid-argument-type]


async def test_two_base_urls_keep_their_copies_apart() -> None:
    await fetch(VersionServer())
    with pytest.raises(NetworkError) as caught:
        await fetch(unplugged, base_url="https://dev.example.org/v2")
    assert caught.value.code == "network_error"


async def test_the_cache_is_private_and_holds_no_key_or_signed_url() -> None:
    await fetch(VersionServer())
    directory = cache_directory()
    assert directory is not None
    if _cache.os.name == "posix":
        assert directory.stat().st_mode & 0o777 == 0o700
    for path in directory.rglob("*"):
        text = str(path).encode() + (path.read_bytes() if path.is_file() else b"")
        assert KEY.encode() not in text
        assert b"storage.googleapis.com" not in text
