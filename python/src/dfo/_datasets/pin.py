"""Making a Dataset's exact versions permanent, and linking to their files.

`pin` cites each member's version, one after another, which makes the version
permanent. It cannot be undone. A call that fails part-way leaves the members before
the failing one pinned, and its error names their versions in `pinned` and in its
message. A frame an earlier release computed is refused before any request.

`file_url` gives a member's file as a link a pipeline can commit and read with any
HTTP client, `GET /v2/datasets/{id}/versions/{cv}/data`. It reads the version's
facts once and changes nothing. The facts do not say how long DFO holds the version,
so the link is given whether or not the version is permanent.
"""

from dataclasses import replace

from dfo._core.codes import INVALID_ARGUMENT
from dfo._core.errors import DfoError, client_error, with_hint
from dfo._core.refs import (
    DerivedMember,
    DerivedRefMember,
    Member,
    RefMember,
    VersionRefMember,
)
from dfo._datasets.components import cite_version
from dfo._datasets.dataset import V2_RENDERING, Dataset
from dfo._datasets.v2 import version_file_url
from dfo._http.transport import AsyncTransport


async def pin(transport: AsyncTransport, data: Dataset) -> Dataset:
    """Keep `data`'s versions fetchable with no time limit, and return it pinned.

    Raises:
        InvalidRequestError: `data` is not a Dataset, names no version, or holds
            frames DFO computed (`invalid_argument`); no request is sent.
        QuotaExceededError: The caller's daily pin allowance is spent
            (`allowance_exhausted`).
        ContractError: DFO answered for another version (`contract_violation`).
        DfoError: Whatever the failing pin raised, with `pinned` naming the
            versions pinned before it, which stay pinned.
    """
    members = _dataset_members(data, transport.caller)
    deadline = transport.deadline(transport.timeout)
    for index, member in enumerate(members):
        try:
            await cite_version(
                transport,
                member.spec.spec_id,
                member.content_version,
                deadline=deadline,
            )
        except DfoError as error:
            if index == 0:
                raise
            raise _part_way(error, members[:index]) from error
    return replace(
        data,
        members=tuple(
            replace(member, pinned=True, held_until=None) for member in data.members
        ),
    )


def _part_way(error: DfoError, pinned: tuple[Member, ...]) -> DfoError:
    """`error`, naming the members a pin pinned before it failed."""
    named = ", ".join(f"{m.spec.spec_id} at {m.content_version}" for m in pinned)
    hinted = with_hint(error, f"Pinned before it failed, and still pinned: {named}.")
    hinted.pinned = tuple(member.content_version for member in pinned)
    return hinted


def _dataset_members(data: object, caller: str) -> tuple[Member, ...]:
    if not isinstance(data, Dataset):
        raise client_error(
            INVALID_ARGUMENT,
            f"pin takes a Dataset, such as {caller}.fetch(spec), not "
            f"{type(data).__name__}",
        )
    if not data.members:
        raise client_error(
            INVALID_ARGUMENT,
            "A website bundle opened from a folder names no version to pin; fetch "
            "the dataset, then pin it",
        )
    derived = next((m for m in data.members if isinstance(m, DerivedMember)), None)
    if derived is not None:
        raise client_error(
            INVALID_ARGUMENT,
            f"pin keeps dataset versions, and {derived.spec.spec_id} at "
            f"{derived.content_version} is a frame an earlier release computed. "
            "data.save(path) keeps its rows",
        )
    return tuple(member for member in data.members if isinstance(member, Member))


async def file_url(transport: AsyncTransport, member: object) -> str:
    """The URL of a version's file in the member's format, for as long as DFO holds
    the version. A Parquet member in the frame layout, as every ref of a `/v2`
    version is, links the Parquet file a fetch reads.

    Raises:
        VersionUnavailableError: The version expired or was withdrawn.
        InvalidRequestError: `member` is no member of a Dataset or a ref, or names a
            frame DFO computed (`invalid_argument`), and no request is sent.
        NotFoundError: DFO never stored the version, or it has no file in the
            member's format.
        DfoError: Whatever else reading the version's facts raised.
    """
    if isinstance(member, VersionRefMember):
        dataset, version, rendering = member.dataset, member.version, V2_RENDERING
    else:
        reading = _reading(member, transport.caller)
        dataset, version = reading.spec.spec_id, reading.content_version
        rendering = reading.rendering
    return await version_file_url(
        transport,
        dataset,
        version,
        rendering,
        deadline=transport.deadline(transport.timeout),
    )


def _reading(member: object, caller: str) -> Member | RefMember:
    """`member`, refused unless it is a dataset version's member."""
    if isinstance(member, DerivedMember | DerivedRefMember):
        raise client_error(
            INVALID_ARGUMENT,
            f"file_url links to dataset versions, and {member.spec.spec_id} at "
            f"{member.content_version} is a frame DFO computed, which has no "
            "stored file to link to. data.save(path) keeps its rows",
        )
    if not isinstance(member, Member | RefMember):
        raise client_error(
            INVALID_ARGUMENT,
            "file_url takes a member of a Dataset, such as data.members[0] or "
            f"data.ref.members[0] after data = {caller}.fetch(spec), not "
            f"{type(member).__name__}",
        )
    return member
