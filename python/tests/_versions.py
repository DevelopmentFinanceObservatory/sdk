"""A `/v2` dataset version as the tests serve it: its facts, its canonical Parquet
file, and a server of any version a request names."""

import hashlib
import io
import re
from collections.abc import Mapping
from typing import Any

import httpx2
import pyarrow as pa
import pyarrow.parquet as pq

from tests._fetch_support import json_response, parquet, redirect
from tests._v2_bodies import problem

DATASET = "spec_0c41acf54a7c0d2e74ef665e261f5cfa"
VERSION = "cv_e41f0eed4c2657bedc73118f49f188cd"
SENTENCE = (
    "Germany's gross ODA disbursements to Nigeria for basic health care, 2020 to "
    "2023. Current US dollars · OECD Creditor Reporting System (CRS)."
)


def canonical_parquet() -> bytes:
    """A canonical frame of four rows: one column per axis, node ids, no label."""
    table = pa.table(
        {
            "time_period": ["2020", "2021", "2022", "2023"],
            "financingProvider": ["country/DEU"] * 4,
            "financingRecipient": ["country/NGA"] * 4,
            "value": [12.5, 14.0, 9.25, 11.0],
            "unit": ["USDollar"] * 4,
            "provenance": ["provenance/OECDCreditorReportingSystem"] * 4,
            "stat_var": ["dcid:Amount_FinancialFlow_Gross_Disbursement"] * 4,
        }
    )
    sink = io.BytesIO()
    pq.write_table(table, sink)
    return sink.getvalue()


FILE = canonical_parquet()


def facts(
    data: bytes = FILE,
    *,
    dataset: str = DATASET,
    severity: str = "info",
) -> dict[str, Any]:
    """The facts of `VERSION`, as a build and a stored read answer them. Their
    warning is at `severity`, and only one above `info` is issued."""
    parquet_file: dict[str, Any] = {
        "href": f"/v2/datasets/{dataset}/versions/{VERSION}/data?format=parquet",
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "state": "stored",
    }
    body: dict[str, Any] = {
        "id": VERSION,
        "dataset": {"id": dataset, "href": f"/v2/datasets/{dataset}"},
        "built_at": "2026-12-12T11:30:00Z",
        "release": "a" * 64,
        "sentence": SENTENCE,
        "rows_sha256": "0" * 64,
        "coverage": {"places": 1, "from": 2020, "to": 2023, "series": 1, "rows": 4},
        "series": [],
        "series_total": 1,
        "citation": [
            {
                "source": "OECD Creditor Reporting System (CRS)",
                "level": "processed",
                "licence": "OECD Terms and Conditions",
                "url": "https://data-explorer.oecd.org/",
            }
        ],
        "warnings": [
            {
                "code": "coverage_below_scope",
                "severity": severity,
                "detail": "The served coverage falls short of the requested scope.",
                "dataset": {"id": dataset, "href": f"/v2/datasets/{dataset}"},
            }
        ],
        "files": {"parquet": parquet_file},
        "cite_as": f"https://developmentfinance.org/v/{VERSION}",
        "retention": "temporary",
        "expires_at": "2027-01-11T11:30:00Z",
    }
    return body


def member_parquet(dataset: str) -> bytes:
    """A canonical frame of two rows whose `stat_var` names `dataset`, so each
    version's rows differ."""
    table = pa.table(
        {
            "time_period": ["2022", "2023"],
            "value": [1.5, 2.5],
            "stat_var": [f"dcid:{dataset}"] * 2,
        }
    )
    sink = io.BytesIO()
    pq.write_table(table, sink)
    return sink.getvalue()


_VERSION_PATH = re.compile(
    r"/v2/datasets/((?:spec|ops)_\w+)/versions(?:/(o?cv_\w+))?(/data)?"
)


def dataset_body(dataset: str, version: str | None) -> dict[str, Any]:
    """The dataset `GET /v2/datasets/{id}` answers, at its latest `version`."""
    href = f"/v2/datasets/{dataset}/versions"
    latest = version and {
        "id": version,
        "built_at": "2026-12-12T11:30:00Z",
        "retention": "permanent",
        "href": f"{href}/{version}",
    }
    return {
        "id": dataset,
        "kind": "base",
        "latest_version": latest,
        "links": {"versions": href},
    }


class VersionServer:
    """Serves the facts and canonical Parquet of any version a request names, at
    its exact id or through the version request, which answers `latest`. A version
    in `moved` is answered with a 308 to the one it maps to, and an `ocv_` one, as the
    API does, with a 308 to the dataset alone. Any other request gets a 404 problem."""

    def __init__(
        self,
        latest: str = VERSION,
        moved: Mapping[tuple[str, str], tuple[str, str]] | None = None,
    ) -> None:
        self.latest = latest
        self.moved = moved or {}
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        url = request.url
        if url.host == "storage.googleapis.com":
            dataset = url.path.rsplit("/", 2)[-2]
            return parquet(member_parquet(dataset))
        if url.path in {f"/v2/datasets/{kept[0]}" for kept in self.moved.values()}:
            return json_response(200, dataset_body(url.path.rsplit("/", 1)[-1], None))
        found = _VERSION_PATH.fullmatch(url.path)
        if found is None:
            return problem("not_found")
        dataset, version, rows = found.groups()
        if (kept := self.moved.get((dataset, version))) is not None:
            location = f"/v2/datasets/{kept[0]}"
            if not version.startswith("ocv_"):
                location += f"/versions/{kept[1]}"
            return httpx2.Response(308, headers={"location": location})
        if rows:
            return redirect(
                f"https://storage.googleapis.com/bucket/{dataset}/{version}"
            )
        body = facts(member_parquet(dataset), dataset=dataset)
        body["id"] = version or self.latest
        body["sentence"] = f"The rows of {dataset}."
        body["citation"][0]["source"] = f"The source of {dataset}"
        body["files"]["parquet"]["href"] = (
            f"/v2/datasets/{dataset}/versions/{body['id']}/data?format=parquet"
        )
        return json_response(200, body)
