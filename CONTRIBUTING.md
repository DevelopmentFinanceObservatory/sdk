# Contributing

## Layout

- `python/` holds the `development-finance` package, which imports as `dfo`.
- `typescript/` holds the `@developmentfinance/client` package.
- `contract/` holds the client contract, a copy from the apis repository at the commit `contract/SOURCE` names. Both clients generate code from the copy, and their tests check replies against it.
- `scripts/` holds the tools shared by the clients.

`.pre-commit-config.yaml` and `.github/workflows/` cover both packages.

## Package layout

Both packages group their modules into the same seven layers. A module imports at runtime only from its own layer and the layers below it. A type-only import, under `if TYPE_CHECKING:` in Python or `import type` in TypeScript, may name any layer.

| Layer, top first | Python            | TypeScript       | Holds                                                                                                 |
| ---------------- | ----------------- | ---------------- | ----------------------------------------------------------------------------------------------------- |
| client           | `dfo/_client/`    | `src/client.ts`  | the client, the module functions and the CLI                                                          |
| search           | `dfo/_search/`    | `src/search/`    | Search, answers, choices, answer text, and graph and code lookups                                     |
| datasets         | `dfo/_datasets/`  | `src/datasets/`  | fetch, ref resolution, edits, datasets, Parquet and Arrow, bundles, cards and shares                  |
| http             | `dfo/_http/`      | `src/http/`      | the transport, its hooks, and the versions Python keeps on disk                                       |
| config           | `dfo/_config/`    | `src/config/`    | the API key, the credentials file, paths and the environment                                          |
| core             | `dfo/_core/`      | `src/core/`      | errors and warnings, refusal mapping, the public data classes, wire parsing and the DatasetRef format |
| generated        | `dfo/_generated/` | `src/generated/` | literals and types the generators write from the contract                                             |

The public names sit above every layer: `dfo/__init__.py` and the modules beside it without a leading underscore in Python, and the entry points at the `src/` root in TypeScript. `_version.py` and `src/version.ts` sit below every layer. The sync twin of a Python async module, under `dfo/_sync/`, sits in the layer of its source. A Python layer module must not `import dfo`, because the package root imports every layer.

import-linter checks the rule in Python (the `Layers` contract in `python/pyproject.toml`), and `@typescript-eslint/no-restricted-imports` in TypeScript (`typescript/eslint.config.js`).

The Python tests follow the package: `python/tests/<layer>/` tests the modules of a layer, `python/tests/_async/<layer>/` its async modules, and `python/tests/_sync/<layer>/` is generated from those.

## Setup

```bash
uv sync --directory python
pre-commit install
```

Run the Python checks from the root:

```bash
uv run --directory python pytest
uv run --directory python ruff check
uv run --directory python ruff format --check
uv run --directory python ty check
uv run --directory python lint-imports
pre-commit run --all-files
```

## TypeScript

The package needs uv, pnpm at the version `packageManager` in `typescript/package.json` names, and Node 22.18 or later, which runs the TypeScript sources directly. Run the checks from the root:

```bash
pnpm --dir typescript install
pnpm --dir typescript lint
pnpm --dir typescript typecheck
pnpm --dir typescript test
pnpm --dir typescript build
pnpm --dir typescript generate:check
```

The package is ESM only. Its `.` export has a `node` condition, whose entry point reads the credentials file from the file system. Every other platform loads the entry point without it.

Do not edit `typescript/src/generated/` by hand. After a contract sync, run `pnpm --dir typescript generate` and commit the result. CI and the pre-commit hooks fail when a generated file differs from what the contract generates.

## Syncing the contract

Git tracks only `contract/SOURCE`. This command fetches the rest from the public apis repository:

```bash
uv run --no-project --python '>=3.12' scripts/sync_contract.py
```

The Python tests, `scripts/gen_wire.py`, `scripts/gen_errors.py` and the TypeScript package scripts that read `contract/` run the fetch themselves when the copy is missing or out of date, and stop with the error when it fails. A failed download leaves the old copy in place.

To move the clients to a new contract, change it in apis, push the change, write the new commit to `contract/SOURCE`, and regenerate both clients. For a change that is not pushed yet, copy it from an apis checkout:

```bash
uv run --no-project --python '>=3.12' scripts/sync_contract.py --from ../apis
```

This form writes the checkout's commit to `SOURCE`. It refuses a checkout with uncommitted changes to the contract, because `SOURCE` would then name a commit that lacks them. `--allow-dirty` overrides the refusal, and the copy it writes stays in place until `SOURCE` changes or `contract/.synced` is deleted.

CI runs `scripts/check_contract_pin.py` on every pull request and push to `v2` or `main`. A stacked pull request is checked against the branch its parents lead to.

- For a pull request into `v2`, merge the API change into apis `v2` first. The pinned commit must be reachable from that branch.
- Pull requests into `main` and release builds need the pinned commit on apis `main`, the production deployment branch.
- Preserve commits when merging upstream changes, or repin and regenerate the clients.
- Wait for the `contract` and `ci` jobs to pass before merging.

The pinned commit must contain every required file, and the target branch the strict `/v2` document, schemas, actions and code lists. Replacing Parquet fixtures upstream does not invalidate an existing pin. The TypeScript build writes the pin to `dist/contract-source`, so consumers can verify a vendored client.

## Generated code

Do not edit these Python files by hand. Change the source and run the generator from `python/`. CI fails when a file differs from what its generator writes, and `--check` reports a difference without writing:

```bash
uv run python ../scripts/gen_sync.py
uv run python ../scripts/gen_errors.py
uv run python ../scripts/gen_wire.py
```

- `gen_sync.py` writes the sync twin of each async module to `python/src/dfo/_sync/`, and of each test under `python/tests/_async/` to `python/tests/_sync/`. List a new async module in `ASYNC_MODULES`.
- `gen_errors.py` writes `_generated/error_map.py` from the contract's actions and code lists. A code the contract adds fails `python/tests/core/test_errors.py` until `dfo._core.codes` has a constant for it.
- `gen_wire.py` writes `wire.py`, `reading_order.py` and `role_keys.py` in `_generated/`. Name an enum in `NAMED_ENUMS` to add it.

The files in `_generated/` import nothing from `dfo`.

## Async source rules

The async modules are the source of both clients, and `scripts/gen_sync.py` derives the sync ones by replacing tokens. The generator refuses a module that breaks these rules:

- No import of `asyncio`, `anyio` or `trio`, and so no `asyncio.gather`, `TaskGroup`, `asyncio.timeout` or `wait_for`. The members of a dataset build one after another, and deadlines come from the transport's clock.
- Import other async modules by absolute name, such as `from dfo._http.transport import AsyncTransport`. The generator cannot repoint `from dfo._http import transport`.
- An async name the token map lacks (`async`, `await`, an `Async*` class, `__aenter__`, `aclose`, `aread`, `aiter_*`) fails the run. Add the pair to `SUBS` in the script. A pair no source uses also fails the run, so a renamed name in httpx2 shows up there.

Follow these as well:

- Sleep and the clock come from the transport (`dfo._http.hooks`), so a test can inject them.
- Code that does no I/O, such as the Parquet and Arrow code, is plain sync code in a module both clients call.
- An async test uses `pytestmark = pytest.mark.anyio` and a sync `def` handler for `httpx2.MockTransport`, which serves both clients.

## Docs examples

`scripts/check_docs_examples.py` runs every `python` block in `README.md`, `python/README.md` and `python/docs/*.md`, and every `ts` or `typescript` block in `typescript/README.md` and `typescript/docs/*.md`, against the API `DFO_BASE_URL` names. It needs the network and spends Search calls, so `.github/workflows/docs-examples.yml` runs it every night and on demand, and pull requests do not. Run it against dev after a docs change. The dev website's proxy needs no credentials:

```bash
cd python
DFO_BASE_URL=https://dfo-dev-website-staging-zms5lj4zhq-nn.a.run.app/v2 \
  uv run python ../scripts/check_docs_examples.py --report docs-check.md
```

To reach the dev API directly, which is private, start a local proxy that signs each request as your gcloud account, which needs `run.routes.invoke` on the service, and set `DFO_BASE_URL=http://localhost:8083/v2` in a second terminal:

```bash
gcloud run services proxy dfo-dev-apis --region northamerica-northeast1 --project dev-fin-observatory --port 8083
```

Name files, such as `python/docs/errors.md`, to check only those. `--language` checks one client, `--list` prints each block and how it will run, offline, and `--timeout` bounds each Python file and each TypeScript program, 1,800 seconds by default. TypeScript blocks need `pnpm --dir typescript install` and no build. The script exits 1 when a block fails, a process fails after its last block, or none ran, and 2 on a usage or marker error.

Read each warning the report lists. A warning a reader would learn to ignore means the example should change, either to a question Search answers as asked or to `dfo.fetch(dataset)` after the answer is read.

- The Python blocks of a file run in order in one process and one namespace, as a notebook runs them.
- A TypeScript block with an `import` statement starts a program, and each block after it without one continues it.
- Each file runs in a scratch directory with no API key and no credentials file.
- The script exits 2 when `DFO_BASE_URL` names developmentfinance.org or a subdomain, unless `--allow-production` is passed, and a block's request to the public API fails.
- A Python or TypeScript fence that is indented or sits in a list or quote stops the script with exit 2. Put the block at the start of a line, between list items if need be.

To skip a block that cannot run there, such as one that needs a key, put a marker on the last line before its fence that is not blank. The reason is optional. Skipping a block that starts a TypeScript program skips the blocks that continue it:

```markdown
<!-- docs-check: skip: needs a key -->
```

## Releases

A release is a tag on `main`:

- `python-v<version>` publishes `development-finance` to PyPI. The tag must equal `python-v` plus the version in `python/pyproject.toml`.
- `typescript-v<version>` publishes `@developmentfinance/client` to npm. The tag must equal `typescript-v` plus the version in `typescript/package.json`.

`.github/workflows/release.yml` runs on the tag and publishes only when these pass:

1. `preflight` refuses a tagged commit that is not on `main`, and runs `scripts/release_preflight.py`, which checks that production serves what the release calls and that the deployed API commit includes the contract. Its share check needs a DFO key in `DFO_PREFLIGHT_API_KEY`, since only a page a key made has an owner who can withdraw it. The workflow sets no key, so the script prints that the share check did not run.
2. `ci` runs `.github/workflows/ci.yml` in full on the tagged commit, without the newest-dependency legs.
3. A build job with read-only permissions builds the sdist and wheel, or the npm tarball.

A separate publish job, in the `pypi` or `npm` GitHub environment, downloads the artifact and publishes it through OIDC trusted publishing. It has the `id-token: write` permission, so it checks out no code and installs no dependencies, and no repository or dependency script can mint a publishing token. The repository stores no token.

## Live journeys

`python/tests/e2e/test_journey.py` and `typescript/test/e2e/journey.e2e.ts` run the clients against the `/v2` that `DFO_BASE_URL` names, with no key. `test_compute_live.py` and `compute.e2e.ts` beside them check each calculation of `dfo.analysis` against the rows it read. Their card and pin tests need an account key in `DFO_API_KEY` and skip without one. `.github/workflows/e2e.yml` runs all four every day against the dev API and the dev website. `DFO_E2E_DIR` names a directory the two clients share, so each fetches a ref the other wrote:

```bash
export DFO_BASE_URL=https://<host>/v2 DFO_E2E_DIR=/tmp/dfo-refs
uv run --directory python pytest -m live --no-cov -rs tests/e2e/test_journey.py tests/e2e/test_compute_live.py
pnpm --dir typescript test:e2e
```

`scripts/local-stack-journeys.sh` runs the calculation, card, share and pin journeys against the local stack of an apis checkout, which needs Docker and `just`. `python`, `typescript` or `both` picks the client, and `proxy` puts the website checkout `DFO_WEBSITE_DIR` names in front of the stack:

```bash
DFO_APIS_DIR=../apis scripts/local-stack-journeys.sh both
```

## Replies served in tests

Every reply a test's double serves for a `/v2`, `/v` or `/internal` path is checked against `contract/v2/openapi.strict.json`: the operation, the status, the media type, a JSON body, the declared headers, and a problem's status and action. A double may leave out the required headers `UNREAD_HEADERS` lists, which the SDK never reads. The check is in `python/tests/_replies.py` and `typescript/test/served.ts`. A TypeScript test file run without `--import ./test/setup.ts` goes unchecked, and so do the live tests. `python/tests/_v2_bodies.py` and `typescript/test/v2-bodies.ts` build replies in the contract's shape.

A test that serves a reply off the contract on purpose, such as an enum value the client must tolerate or a malformed body, says so with a reason:

- Python: `@pytest.mark.off_contract("<reason>", paths=(...))`. `paths` names the requests it exempts as `"METHOD path"` patterns, each with its method and the start of its first path segment spelled out, or is `"*"` for every reply of the test. Several markers add up.
- TypeScript: `offContract("<reason>", response)`.

`DFO_REPLY_CHECK` sets the mode. `enforce`, the default, fails a test with violations. `report` writes them as JSON lines to the file `DFO_REPLY_CHECK_REPORT` names and fails nothing. `off` skips the check.

## Workflow checks

CI and the pre-commit hooks run actionlint and zizmor over `.github/`. To run them by hand:

```bash
pre-commit run actionlint --all-files
pre-commit run zizmor --all-files
```

Pin every action to a full commit SHA with its tag in a comment. Dependabot proposes updates weekly for the actions and both packages.

`ci` is the check to require on `main`. It waits for every other job and passes when each one passed or was skipped by the path filters.

## Dependency ranges

A runtime dependency in `python/pyproject.toml` takes a lower bound and no upper bound, so the package installs beside the newest releases of what it uses. CI tests both ends of each range:

- `python-lowest` in `.github/workflows/ci.yml` installs the package's direct dependencies at their floors on Python 3.12. Raise a floor in `pyproject.toml` when this job fails at it.
- `.github/workflows/python-newest.yml` resolves every dependency to its newest release, on each pull request that touches Python and weekly on `main`, since a new release can break users with no change here.
- `typescript-arrow` runs the TypeScript tests with the optional `apache-arrow` peer at `21.0.0` and at the newest 21.x.

`fzstd` and the two `hyparquet` packages are exact pins, so they have no range to test.

Both package managers refuse a release younger than 7 days, the same span as the Dependabot cooldown: `exclude-newer` under `[tool.uv]` in `python/pyproject.toml` and `minimumReleaseAge` in `typescript/pnpm-workspace.yaml`. A security fix younger than that fails to resolve until it is named in `exclude-newer-package` or `minimumReleaseAgeExclude`, with the advisory beside it. Remove the entry once the release is 7 days old. The `python-newest` job and the newest `apache-arrow` leg lift the gate.
