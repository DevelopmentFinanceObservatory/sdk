"""Fetched members built from a version's facts and its file, and the files earlier
clients saved, for the dataset tests.

`tests/data/fetched.parquet` holds four rows of aid from Germany to Nigeria. The
`saved-v1-*.parquet` files were written by the 0.12.0 client over DFO's `/api/v1`,
whose datasets a client opens and cannot fetch: `answer` holds two readings with
every provenance member filled and two gaps, `derived` a growth over a quotient
that left three series out, `rank` a ranking, and `rank-per` one split per column.
"""

import dataclasses
import io
import json
from datetime import UTC, datetime
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from dfo._core.refs import DatasetRef, RefMember
from dfo._datasets.build import sha256_digest
from dfo._datasets.bundle import load as load_saved
from dfo._datasets.dataset import Dataset, FetchedMember, build_dataset
from dfo._datasets.publication import Card
from dfo._datasets.version_facts import member_from_facts
from tests._data import CONTRACT, DATA
from tests._v2_bodies import version_facts

PARQUET = DATA / "fetched.parquet"
SPEC_ID = "spec_cb5baa4161de718f18583060674dbca6"
VERSION = "cv_bf242138f8d0a892c97da9373d1626f4"
SENTENCE = (
    "Germany's gross ODA disbursements to Nigeria for basic health care, 2020 to "
    "2023. Current US dollars · OECD Creditor Reporting System (CRS)."
)
# The columns of the recorded member's dataset, in reading order.
COLUMNS = [
    "time_period",
    "financingProvider_label",
    "financingRecipient_label",
    "crsPurpose_label",
    "value",
    "unit_label",
    "crsTypeOfFlow_label",
    "provenance_label",
    "financingProvider",
    "financingProvider_kind",
    "financingRecipient",
    "financingRecipient_kind",
    "crsCooperationModality",
    "crsCooperationModality_label",
    "crsPurpose",
    "crsTypeOfFinance",
    "crsTypeOfFinance_label",
    "crsTypeOfFlow",
    "unit",
    "currency",
    "price_basis",
    "base_year",
    "measurementMethod",
    "measurementMethod_label",
    "provenance",
    "stat_var",
]
FETCHED = datetime(2026, 11, 13, 9, 14, 5, tzinfo=UTC)


def recorded_member(**changes: Any) -> FetchedMember:
    """The recorded version as a fetched member, held until 11 January 2027, with
    any field replaced."""
    source = {
        "source": "OECD Creditor Reporting System (CRS)",
        "licence": "OECD Terms and Conditions",
        "url": "https://data-explorer.oecd.org/",
    }
    facts = version_facts(SPEC_ID, VERSION, sentence=SENTENCE, citation=[source])
    data = PARQUET.read_bytes()
    member = member_from_facts(
        facts, data, digest=sha256_digest(data), fetched_at=FETCHED
    )
    return dataclasses.replace(member, **changes)


def other_member(**changes: Any) -> FetchedMember:
    """A second member with another spec, version and column set than the recorded one.

    Its table drops the provider columns and adds `observationAbout`, so stacking
    it with the recorded member exercises the column union.
    """
    table = pq.read_table(PARQUET).replace_schema_metadata(None)
    table = table.drop_columns(
        [name for name in table.column_names if name.startswith("financingProvider")]
    )
    table = table.append_column(
        "observationAbout", pa.array(["country/KEN"] * table.num_rows)
    )
    sink = io.BytesIO()
    pq.write_table(table, sink)
    data = sink.getvalue()
    source = {"source": "World Development Indicators", "licence": "CC BY 4.0"}
    facts = version_facts(
        "spec_" + "1" * 32,
        "cv_" + "2" * 32,
        sentence="GDP in Kenya, 2020 to 2023. Current US dollars.",
        citation=[source],
    )
    member = member_from_facts(
        facts, data, digest=sha256_digest(data), fetched_at=FETCHED
    )
    return dataclasses.replace(member, **changes)


def dataset() -> Dataset:
    """The recorded member's dataset."""
    return build_dataset([recorded_member()])


def saved_v1(name: str) -> Dataset:
    """The dataset `tests/data/saved-v1-<name>.parquet` holds."""
    return load_saved(DATA / f"saved-v1-{name}.parquet")


def v1_ref(name: str = "ref-one-member") -> DatasetRef:
    """A ref of one version of DFO's `/api/v1`, as `contract/refs/<name>.json` holds."""
    stored = json.loads((CONTRACT / "refs" / f"{name}.json").read_text())
    ref = DatasetRef.from_json(json.dumps(stored["ref"]))
    assert isinstance(ref.members[0], RefMember)
    return ref


def card(name: str = "1") -> Card:
    """A stored line card of the recorded member's version."""
    return Card(f"comp_{name:0>26}", 1, "line", dataset().ref, None)
