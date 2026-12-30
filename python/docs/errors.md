# Errors

Every error the client raises ends with its code and the trace id of the response, and its message names the next step:

```text
Search declined the question: it asks for an argument and names no data to show.
  Next: ask for a figure DFO publishes; dfo.lookup.stat_vars() lists the indicators DFO holds.
[answer_declined trace=ebc1967a88fb4655a42b421f736a425e]
```

The classes live in `dfo.errors` and derive from `DfoError`. Each class stands for one next step: fix the request, check an id, choose a reading, wait, or report. Catch the classes your code can act on and let the rest stop the program, so their message and trace id reach you.

## In a notebook

In a notebook, catch nothing. `print(answer)` shows what Search understood and the line to type next, and a failed `fetch` raises with the same text.

```text
Answered 0 of 1 part of your question.
  missing  "GDP": 2 readings
    [0] Democratic Republic of the Congo's GDP, 1960 to 2025. Current US dollars · World Development Indicators
        Note: No years were given, so the answer covers every year with data.
    [1] Republic of the Congo's GDP, 1960 to 2025. Current US dollars · World Development Indicators
        Note: No years were given, so the answer covers every year with data.
  Choose: answer.choose(0).fetch()
```

```python
import dfo

answer = dfo.search("GDP of Congo")
print(answer)
```

Type the line it names:

```python
data = answer.choose(0).fetch()
```

[Answers and choices](answers.md) covers choosing and the other gaps an answer can hold.

## In a script

A script that runs a list of questions settles two failures itself, a question with a part Search could not read and a question Search declined. Everything else stops the script.

```text
'GDP of Kenya': 66 rows
'debt service paid by Kenya and the price of tea in Kenya': 56 rows
skipped 'what is the meaning of life': answer_declined
```

```python
import dfo
from dfo.errors import DeclinedError, IncompleteAnswerError

questions = [
    "GDP of Kenya",
    "debt service paid by Kenya and the price of tea in Kenya",
    "what is the meaning of life",
]
for question in questions:
    answer = dfo.search(question)
    try:
        data = answer.fetch()
    except IncompleteAnswerError:
        data = answer.fetch(partial=True)
    except DeclinedError as error:
        print(f"skipped {question!r}: {error.code}")
        continue
    print(f"{question!r}: {len(data)} rows")
```

`fetch(partial=True)` builds the parts that have a reading and lists the others in `data.missing`. It raises `IncompleteAnswerError` again when no part has a reading, as with "GDP of Congo", which waits for a choice.

## In a service

A web service answers its own caller. A question the caller can rephrase is the caller's to fix, a rate limit or a slow build asks the caller to come back, an outage upstream is a 502 with the trace id in your logs, and anything else is a fault in your code or configuration.

```text
(200, {'rows': 66})
(422, {'error': 'answer_declined', 'message': 'Search declined the question: it asks for no published statistic about a place, a population or a financial flow.\n  Next: ask for a figure DFO publishes; dfo.lookup.stat_vars() lists the indicators DFO holds.\n[answer_declined trace=201b1583fbc045d08668fc45479e9d6b]'})
```

```python
import asyncio

import dfo
from dfo.errors import (
    DeclinedError,
    DfoError,
    IncompleteAnswerError,
    NetworkError,
    QuotaExceededError,
    RateLimitError,
    ServerError,
)

client = dfo.AsyncClient()


async def respond(question: str) -> tuple[int, dict]:
    try:
        async with asyncio.timeout(50):
            answer = await client.search(question)
            data = await answer.fetch()
    except (IncompleteAnswerError, DeclinedError) as error:
        return 422, {"error": error.code, "message": str(error)}
    except (RateLimitError, QuotaExceededError) as error:
        return 503, {"error": error.code, "retry_after": error.retry_after}
    except TimeoutError:
        return 503, {"error": "deadline_exceeded"}
    except (ServerError, NetworkError) as error:
        return 502, {"error": error.code, "trace_id": error.trace_id}
    except DfoError as error:
        return 500, {"error": error.code, "trace_id": error.trace_id}
    return 200, {"rows": len(data)}


async def main() -> None:
    print(await respond("GDP of Kenya"))
    print(await respond("what is the meaning of life"))
    await client.aclose()


asyncio.run(main())
```

`asyncio.timeout(50)` bounds the search and the fetch together, so the handler answers inside the limit of a platform that ends requests at 60 seconds. Cancelling the async client stops the wait at once and leaves the build running on the server, and the same question on the next request joins it. [Long builds](long-builds.md) covers the pattern.

## Retrying

The client retries a failure that can clear before it raises: a dropped connection, a 408, 429, 500, 502, 503, or 504, and any refusal whose body says it is retryable. A spent daily allowance (`allowance_exhausted`) raises at once. The client makes `max_retries` further attempts, 2 by default, and waits for the response's `Retry-After`, else 0.5 seconds doubling to 8. A `Retry-After` past 60 seconds, or one that would pass the call's deadline, raises at once with `retry_after` set. To retry more on every call, build the client with more attempts:

```python
import dfo

with dfo.Client(max_retries=5) as client:
    data = client.search("GDP of Kenya").fetch()
```

`error.retryable` says whether the same call can succeed later. A job that runs unattended can wait longer than the client does:

```python
import time

import dfo
from dfo.errors import DfoError


def fetch_with_retries(answer, attempts=4):
    for attempt in range(attempts):
        try:
            return answer.fetch()
        except DfoError as error:
            if not error.retryable or attempt == attempts - 1:
                raise
            time.sleep(error.retry_after or 2**attempt * 10)


data = fetch_with_retries(dfo.search("GDP of Kenya"))
```

A `DfoTimeoutError` is retryable, and the retry joins the build the first attempt started.

## Reading the code and the trace id

The bracket at the end of every message holds the code, then `trace=` and the trace id when a response carried one. Its wording can change in any release, so read the attributes. `error.code` holds the code, for code that branches on it, and `error.trace_id` the trace id, to quote when you report a fault. `error.problem` holds the server's `detail` and what it names as the next step:

```python
import dfo
from dfo.errors import NotFoundError

try:
    dfo.fetch("spec_00000000000000000000000000000000")
except NotFoundError as error:
    print(error)
    print(error.code, error.status, error.trace_id)
    print(error.problem["detail"])
```

An error the client raises before any request, such as `invalid_argument`, has a code and no trace id.

`dfo.lookup.error_code` returns the entry of DFO's code registry for a code, which prints the code and what it means. It raises `NotFoundError` with the code `code_not_found` for a code the registry does not hold, such as `dataset_unknown`:

```python
print(dfo.lookup.error_code("rate_coverage_gap"))
```

## What each refusal tells you

| Class                     | Means                                                                                     | What you do                                                              |
| ------------------------- | ----------------------------------------------------------------------------------------- | ------------------------------------------------------------------------ |
| `IncompleteAnswerError`   | A part of the question has no reading, or awaits a choice                                 | `answer.choose(...)`, `answer.fetch(partial=True)`, or reword the part   |
| `DeclinedError`           | Search declined the question                                                              | Ask for a published statistic about a place, a population, or a flow     |
| `InvalidRequestError`     | The arguments break a rule, on the client or the server                                   | Fix the member the message names. `error.problem` holds the rest         |
| `NotFoundError`           | A dataset, version, node, code, or share is unknown                                       | Check the id                                                             |
| `VersionUnavailableError` | A stored version expired and cannot be made again, or was withdrawn or replaced           | Call `dfo.fetch(ref, latest=True)`.                                      |
| `AuthenticationError`     | A key is missing, unknown, revoked, expired, or malformed, or the credentials file is bad | Run `dfo auth login`, or fix the file the message names                  |
| `PermissionDeniedError`   | The key lacks a scope the call needs, or did not make the card or share                   | Ask for the scope, or use the key that made it                           |
| `RateLimitError`          | Over the rate limit after the client's retries                                            | Wait `retry_after` seconds                                               |
| `QuotaExceededError`      | The day's allowance of pins, cards, or shares is spent (`allowance_exhausted`)            | Wait `retry_after` seconds, until the allowance resets                   |
| `ServerError`             | The server failed after the client's retries, or a download failed its check              | Report the trace id                                                      |
| `ContractError`           | A response lacks a member the client acts on, or has a form it does not know              | Upgrade `development-finance`, and report it if the newest release fails |
| `NetworkError`            | The connection failed, or `DFO_OFFLINE=1` blocks a call that needs the server             | Retry later, or load a saved file with `dfo.load`                        |
| `DfoTimeoutError`         | The call's `timeout` passed                                                               | Call again to join the build, or raise `timeout`                         |

`NetworkError` is also a `ConnectionError`, and `DfoTimeoutError` a `TimeoutError`, so code that catches those keeps working.

The message of a server refusal names the request member at fault, and `error.problem` holds the whole problem document, with its `cause` and `params` where the code has them:

```python
import dfo
from dfo.errors import InvalidRequestError

(dataset,) = dfo.search("ODA from Germany to Kenya").datasets
try:
    dfo.fetch(dataset, currency="EUR", price_basis="constant", base_year=1900)
except InvalidRequestError as error:
    print(error)
    print(error.problem["cause"])
```

### A calculation DFO cannot run

A `dfo.analysis` recipe with a step its inputs cannot take raises `InvalidRequestError` with the code `derive_step_invalid`. The message names the call at fault, and `error.problem["cause"]` holds the reason:

```python
from dfo import analysis

(by_donor,) = dfo.search("ODA to Ethiopia from each donor, 2015 to 2022").datasets
early = dfo.edit(by_donor, window=(2015, 2017))
late = dfo.edit(by_donor, window=(2020, 2022))
try:
    dfo.fetch(analysis.compare(late, early))
except InvalidRequestError as error:
    print(error)
    print(error.problem["cause"])  # comparison_periods_disjoint
```

| Cause                                                    | What you do                                                                        |
| -------------------------------------------------------- | ---------------------------------------------------------------------------------- |
| `share_of_key_unknown`                                   | State `match="keyed"` or `match="pooled"`                                          |
| `role_ambiguous`                                         | Open the party the step reads, or put an `aggregate` step before it                |
| `period_ends_before_it_starts`                           | Choose an earlier start or a later end, counted from the years the data has         |
| `cross_frame_unit_mismatch`                              | Convert both datasets to one unit, with `currency` and `price_basis` of `dfo.edit` |
| `comparison_periods_disjoint`, `share_of_grain_mismatch` | Use datasets that have years in common                                             |
| `share_part_outside`                                     | Divide by a `total` that holds every row of `data`                                 |
| `series_counted_twice`                                   | Add datasets that share no amounts                                                 |

A `period` whose two years are written in the wrong order is refused before the calculation is stored, with the code `request_invalid`, and `error.problem["pointer"]` names the member at fault.

`error.problem["next"]`, when the server sends it, is a request that settles the refusal, such as the edit that opens a party a step reads. [Open a party before grouping by it](compute.md#open-a-party-before-grouping-by-it) shows that edit.

## Reference

### What an error carries

| Attribute     | Holds                                                                       |
| ------------- | --------------------------------------------------------------------------- |
| `code`        | The server's refusal code, or one of the client codes below                 |
| `status`      | The HTTP status, or None when no response arrived                           |
| `detail`      | The server's explanation of this occurrence, or None                        |
| `trace_id`    | The response's trace id, or None                                            |
| `retryable`   | Whether the same call can succeed later                                     |
| `retry_after` | The wait the response's `Retry-After` header asked for, in seconds, or None |
| `problem`     | The parsed problem document, or None                                        |
| `docs_url`    | The page that documents the code, or None                                   |

Three classes carry more:

- `IncompleteAnswerError.answer` is the answer whose fetch raised it, or None for a server refusal, and `.gaps` lists each part without a reading.
- `VersionUnavailableError.newest_version` is the version a rebuild of an expired one returned in its place, or None. `dfo.fetch(ref, latest=True)` reads the newest version.
- `ContractError.pointer` is the JSON Pointer of the member at fault, or None.

A problem document's `cause` and `params` stay in `error.problem`. `error.problem["cause"]` of `derive_step_invalid` holds the step's former code. That of `model_unavailable` is `spend_share_spent` or `spend_in_flight`, and that of `unauthenticated` is `build_over_anonymous_cap`, with `rows_estimated` and `cap` in `error.problem["params"]`. A problem's `parameter` (a query parameter) is named in the message as `?name`, when the problem has no `pointer`.

### Server codes

A server refusal carries a code from the platform's registry, and the client raises the class for the step the code calls for. `python/tests/core/test_errors.py` checks this table against `contract/actions.json` and `contract/proxy-codes.json`:

| Class                     | Server codes                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                              |
| ------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `InvalidRequestError`     | `binding_invalid`, `breakdown_label_ambiguous`, `capability_unavailable`, `children_anchor_ambiguous`, `children_anchor_required`, `collection_probe_ceiling`, `column_not_droppable`, `column_unknown`, `compare_no_key_matched`, `comparison_periods_disjoint`, `composed_unit_sum_unsupported`, `conflicting_requested_options`, `constraint_violation`, `coverage_insufficient`, `cross_frame_facet_mismatch`, `cross_frame_unit_mismatch`, `cross_frame_unit_unbound`, `default_facet_undefined`, `definition_not_reproducible`, `derive_step_invalid`, `derived_input_ordinal`, `derived_input_unusable`, `derived_membership_requires_version`, `directional_children_unsupported`, `edit_changes_shape`, `edit_conflict`, `exact_binding_unsupported`, `excel_illegal_character`, `excel_limit`, `excluded_by_registry`, `facet_binding_unsupported`, `facet_heterogeneous`, `facet_not_available`, `facet_probe_ceiling`, `filter_predicate_type_mismatch`, `filter_unit_conversion_unsupported`, `frame_not_refreshable`, `frame_too_large`, `growth_gap_year`, `idempotency_key_reused`, `invalid_role_ref`, `join_no_common_key_columns`, `join_output_collision`, `left_out_group_without_members`, `left_out_member_absent`, `left_out_member_held`, `member_not_resolvable`, `merge_unverified`, `mixed_peers_anchor_types`, `mixed_time_grain`, `no_family`, `non_finite_result`, `observations_unavailable`, `op_spec_invalid`, `open_role_unavailable`, `operation_uncovered`, `option_target_invalid`, `over_ceiling`, `parquet_size_bound`, `payload_too_large`, `pinned_variable`, `pivot_not_homogeneous`, `pivot_not_unique`, `pivot_over_cell_cap`, `pivot_over_column_cap`, `place_levels_mixed`, `placement_error`, `population_empty`, `precondition_required`, `provider_ambiguous`, `publish_conflict`, `query_too_long`, `quotient_of_no_key_matched`, `quotient_of_side_unit_unsupported`, `quotient_of_zero_denominator`, `rate_coverage_gap`, `recipe_frozen`, `recipe_not_declared`, `render_target_mismatch`, `rendering_not_recorded`, `request_invalid`, `requested_option_unavailable`, `resolution_ambiguous`, `resource_exhausted`, `role_ambiguous`, `role_incompatible`, `role_signature_incompatible`, `rolling_anchor_unresolved`, `rolling_grain_unsupported`, `rolling_populations_differ`, `rollup_not_summable`, `schema_invalid`, `scope_too_broad`, `select_limit_exceeded`, `several_members`, `shape_mismatch`, `share_id_taken`, `share_not_convertible`, `share_not_replaceable`, `share_of_grain_mismatch`, `share_of_key_unknown`, `share_of_key_unmatched`, `share_of_zero_denominator`, `spec_id_mismatch`, `spec_not_exportable`, `stat_var_unresolved`, `sum_of_no_key_matched`, `too_many_rows`, `unit_heterogeneous`, `unit_request_unsupported`, `unsupported_children_anchor_type`, `unsupported_media_type`, `unsupported_peers_anchor_type`, `version_required`, `write_token_required` |
| `NotFoundError`           | `artifact_not_found`, `code_not_found`, `component_withdrawn`, `dataset_not_carried_over`, `dataset_unknown`, `frame_not_served`, `frame_unavailable`, `node_not_held`, `not_found`, `operation_not_found`, `recipe_not_found`, `skill_not_found`, `skill_resource_not_found`, `snapshot_not_found`, `spec_not_found`, `version_unknown`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `IncompleteAnswerError`   | `binding_mismatch`, `denominator_not_available`, `entity_ambiguous`, `entity_not_resolved`, `entity_role_not_admitted`, `entity_set_too_large`, `no_matching_slice`, `no_observations`, `qualifier_not_bound`, `role_not_resolved`, `source_ambiguous`, `source_code_ambiguous`, `source_code_not_held`, `source_code_shares_variable`, `source_not_resolved`, `timed_out`, `unit_not_resolved`, `variable_not_resolved`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                  |
| `VersionUnavailableError` | `artifact_expired`, `frame_expired`, `snapshot_revoked`, `version_expired`, `version_replaced`, `version_withdrawn`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `AuthenticationError`     | `invalid_api_key`, `unauthenticated`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                      |
| `PermissionDeniedError`   | `forbidden`, `licence_not_redistributable`, `origin_not_allowed`, `provenance_unavailable`, `publish_not_permitted`, `refresh_not_permitted`, `share_import_not_permitted`, `subject_inactive`, `verify_not_permitted`, `write_refused`, `write_token_invalid`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `RateLimitError`          | `rate_limited`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                            |
| `QuotaExceededError`      | `allowance_exhausted`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                     |
| `DfoTimeoutError`         | `deadline_exceeded`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                       |
| `ServerError`             | `caller_over_share`, `capacity_exhausted`, `door_not_implemented`, `identity_collision`, `identity_quarantined`, `internal_error`, `members_not_held`, `model_unavailable`, `operation_failed`, `recipe_not_migrated`, `service_unavailable`, `timeout`, `transient_unavailable`, `upstream_error`, `upstream_unavailable`, `upstream_version_changed`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                    |
| `ContractError`           | `method_not_allowed`, `release_mismatch`, `route_removed`, `unsupported_schema_version`                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                                   |

`invalid_api_key`, `origin_not_allowed`, `route_removed`, `rate_limited` and `transient_unavailable` come from the website's proxy, which answers them with 401, 403, 410, 429 and 502. `origin_not_allowed` refuses a publishable key sent without an allowed `Origin`, or another key sent from a web page on another site. `invalid_api_key` and `transient_unavailable` take the class of that status at any status, `rate_limited` takes the class its action names, and `route_removed` raises `ContractError`, since the route is gone and the problem names the requests that replace it. `invalid_api_key` refuses a key the proxy does not know, or one disabled, expired or malformed, and is not retryable. A code outside this table raises by its HTTP status: 401 `AuthenticationError`, 403 `PermissionDeniedError`, 404 and 410 `NotFoundError`, 408 `DfoTimeoutError`, 429 `RateLimitError`, any other 4xx `InvalidRequestError`, and 5xx `ServerError`. A refusal with no code takes the code `refusal_without_code` and the class of its status.

### Client codes

The client raises these codes itself, for a fault it finds before a request or in a response. Every DFO client shares the same codes. No call of this release raises `match_unresolved`, `version_not_pinned` or `version_unavailable`.

| Code                          | Class                     | Retryable | Raised when                                                                                                                                                                                                         |
| ----------------------------- | ------------------------- | --------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `answer_declined`             | `DeclinedError`           | no        | Fetching an answer Search declined                                                                                                                                                                                  |
| `answer_incomplete`           | `IncompleteAnswerError`   | no        | Fetching an answer with a part that has no reading, when the fetch is not partial or no part has a reading                                                                                                          |
| `base_url_invalid`            | `InvalidRequestError`     | no        | A base URL is empty, is not an absolute http or https URL, carries userinfo, a query, a fragment, a dot segment or a backslash, names a port that is not 1 to 65535, or has a path that ends in `/api` or `/api/v1` |
| `choice_invalid`              | `InvalidRequestError`     | no        | A choice whose part or option names no gap, several gaps, or no option, or a choice that cannot post back a part                                                                                                    |
| `contract_violation`          | `ContractError`           | no        | A response lacks a member the client acts on, or holds one that contradicts the request                                                                                                                             |
| `credentials_file_invalid`    | `AuthenticationError`     | no        | The credentials file breaks the format (the message names the line)                                                                                                                                                 |
| `credentials_file_unreadable` | `AuthenticationError`     | no        | The credentials file exists but cannot be read                                                                                                                                                                      |
| `deadline_exceeded`           | `DfoTimeoutError`         | yes       | The call's deadline passed before it finished                                                                                                                                                                       |
| `definition_spec_id_mismatch` | `FormatError`             | no        | A stored DatasetRef member's definition names a spec_id other than the member's spec                                                                                                                                |
| `digest_mismatch`             | `ServerError`             | no        | A downloaded file does not hash to the digest its version names                                                                                                                                                     |
| `download_failed`             | `ServerError`             | yes       | The signed URL a files route names refused, or its fetch failed, after the route was asked once more                                                                                                                |
| `format_invalid`              | `FormatError`             | no        | Stored JSON for a DatasetRef, a saved dataset or a bundle breaks its format, or a bundle's descriptor lists a file outside the bundle                                                                               |
| `hash_mismatch`               | `BundleError`             | no        | A bundle's file hashes to another value than its descriptor gives                                                                                                                                                   |
| `header_invalid`              | `InvalidRequestError`     | no        | A header's name is not an HTTP token, its value holds a character outside visible ASCII, spaces, and tabs, or it frames the message                                                                                 |
| `insecure_transport`          | `InvalidRequestError`     | no        | A key would travel over plain http to a host that is not loopback                                                                                                                                                   |
| `invalid_argument`            | `InvalidRequestError`     | no        | A call's arguments break a rule the client checks before any request                                                                                                                                                |
| `key_empty`                   | `AuthenticationError`     | no        | The `api_key` argument, or what its callable returns, is an empty string                                                                                                                                            |
| `key_invalid`                 | `AuthenticationError`     | no        | The key holds a character outside visible ASCII, or `api_key` is neither a string nor an `ApiKey`                                                                                                                   |
| `match_unresolved`            | `InvalidRequestError`     | no        | A lookup match whose status is not resolved is passed as an entity                                                                                                                                                  |
| `missing_file`                | `BundleError`             | no        | A bundle lacks a file its descriptor lists                                                                                                                                                                          |
| `network_error`               | `NetworkError`            | yes       | The connection failed before a response arrived                                                                                                                                                                     |
| `no_data_resource`            | `BundleError`             | no        | A bundle's descriptor names no data table                                                                                                                                                                           |
| `no_descriptor`               | `BundleError`             | no        | A bundle holds data with no datapackage.json                                                                                                                                                                        |
| `not_a_bundle`                | `BundleError`             | no        | A path holds neither a saved dataset nor part of a bundle, or a Parquet file or ZIP too damaged to read                                                                                                             |
| `offline`                     | `NetworkError`            | no        | `DFO_OFFLINE=1` is set, and the call needs the server                                                                                                                                                               |
| `profile_not_found`           | `AuthenticationError`     | no        | `DFO_PROFILE` names a profile the credentials file lacks                                                                                                                                                            |
| `profile_without_key`         | `AuthenticationError`     | no        | The chosen profile in the credentials file has no key                                                                                                                                                               |
| `proxy_invalid`               | `InvalidRequestError`     | no        | A proxy URL read from the environment has a scheme other than http, https, socks5 or socks5h                                                                                                                        |
| `ref_unavailable`             | `InvalidRequestError`     | no        | A dataset read from a bundle folder, which names no version, is asked for its ref                                                                                                                                   |
| `refusal_without_code`        | by status                 | by status | A refusal whose body has no problem document, or a problem document without a code                                                                                                                                  |
| `repeated_spec_id`            | `FormatError`             | no        | A stored DatasetRef holds one spec_id in two members                                                                                                                                                                |
| `resource_limit`              | `BundleError`             | no        | A bundle passes a bound its reader sets on its descriptor, entries, resources, bytes or workbooks                                                                                                                   |
| `response_too_large`          | `ServerError`             | no        | A decoded response body passes its size cap                                                                                                                                                                         |
| `unexpected_response`         | `ContractError`           | no        | A response the call does not act on, such as a redirect it does not follow, a body that is not JSON, or a status the route does not answer                                                                          |
| `version_not_pinned`          | `VersionNotPinnedError`   | no        | A file URL is asked for a stored version that is not pinned                                                                                                                                                         |
| `version_unavailable`         | `VersionUnavailableError` | no        | A stored version can no longer be fetched, and no refusal names why                                                                                                                                                 |

### Errors about your files

Two errors in `dfo.errors` concern files and text on your side. Both derive from `DfoError` and from `ValueError`, and their `code` equals their `reason`. `FormatError` means `DatasetRef.from_json` or `dfo.load` read JSON that breaks its format, or a saved file from a later format version, with `reason` (`format_invalid`, `definition_spec_id_mismatch` or `repeated_spec_id`) and a `pointer` to the bad value. `BundleError` means `dfo.load` opened a file or folder that is not a saved dataset or a complete bundle, or a Parquet file or ZIP too damaged to read, with `reason` (`not_a_bundle`, `no_descriptor`, `no_data_resource`, `missing_file`, `hash_mismatch` or `resource_limit`) naming why. A path that does not exist raises `FileNotFoundError`.

A few refusals of a bad argument are also the builtin that 0.1.0 raised, so `except ValueError` or `except TypeError` written for 0.1.0 still catches them: `ApiKey("")`, `ApiKey` of a non-string, `BundleLimits` with a limit below 1, `DatasetRef(...)` with a member of the wrong kind, `data.ref` on a bundle opened from a folder (`ref_unavailable`), and a proxy URL of another scheme (`proxy_invalid`). Catch the `dfo.errors` class in new code.

```python
import dfo
from dfo.errors import FormatError

try:
    dfo.DatasetRef.from_json('{"format_version": 1, "members": []}')
except FormatError as error:
    print(error.reason, error.pointer)  # format_invalid /members
```

### Warnings

Warnings derive from `dfo.errors.DfoWarning`, a `UserWarning`, and point at the line in your code that caused them. `SearchWarning` says Search's reading differs from the question, and `DataWarning` carries a warning the server attached to the data, with its `code` and `severity`. Both carry the `trace_id` of the response. `fetch(strict=True)` raises them as errors.

The clients share these warning codes. No call of this release issues `ref_digest_changed` or `series_left_out`:

| Code                    | Class                   | Issued when                                                                                                                       |
| ----------------------- | ----------------------- | --------------------------------------------------------------------------------------------------------------------------------- |
| `key_checksum_mismatch` | `DfoWarning`            | The key's body is empty or its checksum differs (the client sends it anyway)                                                      |
| `key_not_base62`        | `DfoWarning`            | A character of the key after its prefix is outside base62 (the client sends it anyway)                                            |
| `key_unknown_prefix`    | `DfoWarning`            | The key starts with neither `dfo_k_` nor `dfo_p_` (the client sends it anyway)                                                    |
| `name_deprecated`       | `DfoDeprecationWarning` | A call uses a name a later release removes, such as `lookup.code`. The message names the replacement                              |
| `ref_digest_changed`    | `DfoWarning`            | A ref's version served a file whose digest differs, because the server rendered the same data again (the client returns the data) |
| `route_deprecated`      | `DfoDeprecationWarning` | A response carries a `Deprecation` or `Sunset` header, once per process for each pair of values                                   |
| `series_left_out`       | `SeriesLeftOutWarning`  | A derived Dataset left series out for missing data, once per fetch (the client returns the data)                                  |
| `server_warning`        | `DfoWarning`            | A response carries an `x-dfo-warning` header, once per process per message                                                        |

To turn every DFO warning into an error for a test run:

```python
import warnings

from dfo.errors import DfoWarning

warnings.simplefilter("error", DfoWarning)
```

## Next

- [Answers and choices](answers.md) covers settling the gaps an `IncompleteAnswerError` lists.
- [Keys and credentials](keys.md) covers fixing an `AuthenticationError`.
