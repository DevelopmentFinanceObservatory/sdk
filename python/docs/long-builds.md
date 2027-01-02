# Wait for a large build

DFO builds a dataset version the first time someone asks for it. `fetch` waits for the build and has no deadline unless you set one. A deadline or a cancelled task leaves the build running, and the same fetch run again joins it.

Each example on this page runs on its own. The first run of a large build on the server takes minutes. Once it is built, the same fetch returns in seconds.

## Fetch a large table

A fetch of every donor's spending on economic infrastructure since 1995 builds about 200,000 rows:

```python
import dfo

answer = dfo.search(
    "ODA disbursements from every donor to every recipient for economic infrastructure and services, 1995 to 2024"
)
data = dfo.fetch(answer.datasets[0])
print(data)
```

Search notes that the question named no donor and no recipient, so the answer covers every one with data, which is the reading wanted here. `answer.fetch()` repeats that note as a `SearchWarning`, and `dfo.fetch(dataset)` fetches the reading without it. Both wait for the build the same way.

The client asks the server to hold each request for up to 60 seconds while the build runs, then asks again. With no `timeout` it waits until the server ends the build, which the server always does. `fetch` raises the reason when a build fails.

## Report the progress

`on_progress=` takes a function that receives a `dfo.types.BuildProgress` each time the server reports on the build. `rows_estimated` is None until the server has an estimate:

```python
import dfo


def show(progress: dfo.types.BuildProgress) -> None:
    print(progress.rows_written, "of", progress.rows_estimated or "?")


(dataset,) = dfo.search("ODA to Ethiopia from each donor, 2015 to 2022").datasets
data = dfo.fetch(dataset, on_progress=show)
```

`AsyncClient` also takes an async function and awaits it. A version DFO has built already reports nothing. With `on_progress` the client asks again every 5 seconds.

## Set a deadline

`timeout=` bounds the whole fetch in seconds, downloads included, on the call or for every call on the client. When it passes, `fetch` raises `DfoTimeoutError` with the code `deadline_exceeded`, and the build carries on:

```python
import dfo
from dfo.errors import DfoTimeoutError

(dataset,) = dfo.search(
    "ODA disbursements from every donor to every recipient for economic infrastructure and services, 1995 to 2024"
).datasets
try:
    data = dfo.fetch(dataset, timeout=10)
except DfoTimeoutError as error:
    print(error)
    data = dfo.fetch(dataset)  # joins the build the first call started
print(data)
```

A second fetch of the same dataset, from this process or another, joins the running build and waits for the rest of it. A build that finished returns at once.

In the synchronous client, platform name resolution can run past the bound. The asynchronous client can cancel it.

## Cancel in async code

In `dfo.AsyncClient`, a cancelled fetch leaves the build running too, so `asyncio.wait_for`, `asyncio.timeout`, and a task group's cancellation are safe to use around it:

```python
import asyncio

import dfo

QUESTION = "ODA disbursements from every donor to every recipient for economic infrastructure and services, 1995 to 2024"


async def main() -> None:
    async with dfo.AsyncClient() as client:
        (dataset,) = (await client.search(QUESTION)).datasets
        try:
            data = await asyncio.wait_for(client.fetch(dataset), timeout=10)
        except TimeoutError:
            print("Cancelled; the build keeps running.")
            data = await client.fetch(dataset)
        print(len(data))


asyncio.run(main())
```

## Limits

Without a key, a build can hold up to 300,000 rows, and the server refuses a larger one with `AuthenticationError` and the code `unauthenticated`. [Store a key](keys.md) to build it. The server refuses a build above its own row limit with the code `too_many_rows`, key or not. Narrow the fetch with `window` or `entities`, as [Fetch and keep a dataset](datasets.md) shows.

The client's own timeouts sit underneath:

- `Client(timeout=...)` bounds every call that passes no `timeout` of its own, so `Client(timeout=300)` lets each fetch wait five minutes. None, the default, leaves `fetch` waiting for the whole build and `search` stopping after 60 seconds.
- A call's `timeout=` overrides the client's, and `timeout=None` on the call waits without a bound.
- `Client(attempt_timeout=30.0)` bounds one request attempt, and `max_retries=2` sets the further attempts after a failure that can clear. A request that waits for a build gets up to 60 seconds on top.

[Settings](settings.md#timeouts) lists both options with the others.

## Next

- [Fetch and keep a dataset](datasets.md) shows how to save a table and read it back.
- [Errors](errors.md) covers `DfoTimeoutError` and the other errors a build can raise.
