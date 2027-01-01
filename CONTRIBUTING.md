# Contributing

## Layout

- `python/` holds the `development-finance` package, which imports as `dfo`.
- `typescript/` holds the `@developmentfinance/client` package.
- `contract/` holds the client contract, a copy of the client files and `contract/v2/openapi.strict.json` from the apis repository at the commit `contract/SOURCE` names. Git tracks only `SOURCE`; `scripts/sync_contract.py` fetches the rest. Both clients generate code from the copy, and their tests check replies against it.
- `scripts/` holds the tools shared by the clients.

The root holds `.pre-commit-config.yaml` and `.github/workflows/`, which cover both packages.

## Package layout

Both packages group their modules into the same seven layers. A module imports at runtime only from its own layer and the layers below it. A type-only import, under `if TYPE_CHECKING:` in Python or `import type` in TypeScript, may name any layer.

| Layer, top first | Python            | TypeScript       | Holds                                                                                                 |
| ---------------- | ----------------- | ---------------- | ----------------------------------------------------------------------------------------------------- |
| client           | `dfo/_client/`    | `src/client.ts`  | the client, the module functions and the CLI                                                          |
| search           | `dfo/_search/`    | `src/search/`    | Search, answers, choices, answer text, and graph and code lookups                                     |
| datasets         | `dfo/_datasets/`  | `src/datasets/`  | fetch, ref resolution, edits, datasets, Parquet and Arrow, bundles, cards and shares                  |
| http             | `dfo/_http/`      | `src/http/`      | the transport, its hooks, and the versions Python keeps on disk                                          |
| config           | `dfo/_config/`    | `src/config/`    | the API key, the credentials file, paths and the environment                                          |
| core             | `dfo/_core/`      | `src/core/`      | errors and warnings, refusal mapping, the public data classes, wire parsing and the DatasetRef format |
| generated        | `dfo/_generated/` | `src/generated/` | literals and types the generators write from the contract                                             |

The public names sit above every layer. In Python they are `dfo/__init__.py` and the task modules beside it, `dfo/errors.py`, `dfo/types.py`, `dfo/lookup.py`, `dfo/analysis.py`, `dfo/cards.py` and `dfo/auth.py`. Each layer's `__init__.py` holds only a docstring. In TypeScript they are the entry points at the `src/` root (`index.ts`, `index.node.ts`, `types.ts`, `errors.ts`, `wire.ts` and `arrow.ts`), which re-export from the layers. `_version.py` and `src/version.ts` hold the version constant and sit below every layer. The sync twin of each Python async module, under `dfo/_sync/`, sits in the layer of its source.

Two checks enforce the rule, and each fails on a runtime import from a higher layer:

- Python: import-linter, through the `Layers` contract in `[tool.importlinter]` in `python/pyproject.toml`. Run `uv run --directory python lint-imports`. A layer module must not `import dfo`, because the package root imports every layer.
- TypeScript: `@typescript-eslint/no-restricted-imports` in `typescript/eslint.config.js`, one rule per layer directory, run by `pnpm --dir typescript lint`.

CI and the pre-commit hooks run both.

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

The package uses pnpm, at the version `packageManager` in `typescript/package.json` names, Node 22.18 or later, which runs the TypeScript sources, tests and scripts directly, and uv. `pnpm test`, `pnpm test:e2e`, `pnpm generate` and `pnpm generate:check` first run `scripts/fetch-contract.ts`, also `pnpm fetch-contract`, which brings `contract/` to `SOURCE` by running `scripts/sync_contract.py` through uv on Python 3.12 or later, so a machine whose `python3` is older still works. The fetch does nothing when the copy is current. When uv is missing or the fetch fails, it stops the command and says what to run. Run the checks from the root:

```bash
pnpm --dir typescript install
pnpm --dir typescript lint
pnpm --dir typescript typecheck
pnpm --dir typescript test
pnpm --dir typescript build
pnpm --dir typescript generate:check
```

`pnpm build` writes JavaScript and declaration files to `typescript/dist/`. The package is ESM only. Its `.` export has a `node` condition, whose entry point reads the credentials file from the file system. Every other platform loads the entry point without it.

### Generated code

`typescript/src/generated/` is never edited by hand. After a contract sync, regenerate it and commit the result:

```bash
pnpm --dir typescript generate
```

- `scripts/generate-wire.ts` writes `openapi.ts`, the wire types, from `contract/v2/openapi.strict.json` with openapi-typescript. It leaves out the `/internal/` paths and the components only they reach. It opens every string enum into a union with any other string and keeps any other enum, such as an integer `format_version`, as its closed literal union. It joins `UnknownPart` to the union of parts discriminated on `status`. It exports one type per schema, and prefixes `Field` to a schema whose name starts with an underscore.
- `scripts/generate-contract.ts` writes `actions.ts` from `contract/actions.json`, `client-codes.ts`, `warning-codes.ts` and `proxy-codes.ts` from the matching JSON files, and `reading-order.ts` and `role-keys.ts` from `contract/rules/`.

`pnpm generate:check` exits non-zero when a generated file differs from what the contract generates. CI and the pre-commit hooks run it.

## Syncing the contract

Git tracks only `contract/SOURCE`, the apis commit the clients follow. The rest of `contract/` is fetched from the public apis repository at that commit, and git ignores it:

```bash
uv run --no-project --python '>=3.12' scripts/sync_contract.py
```

The script downloads the GitHub archive of the commit, extracts the package data into `contract/`, the strict `/v2` document to `contract/v2/openapi.strict.json` and the package's README, which states the contract's rules, to `contract/README.md`, and records the commit in `contract/.synced`. It skips the download when `.synced` names `SOURCE` and all inputs in the fetcher's `REQUIRED` list are present. It builds the copy in a scratch directory and swaps it in, so a failed download leaves the old copy in place. The Python tests, `scripts/gen_wire.py`, `scripts/gen_errors.py` and the TypeScript package scripts that read `contract/` run the fetch themselves when the copy is missing or `.synced` differs from `SOURCE`, and stop with the error when the fetch fails.

To move the clients to a new contract, change it in apis, push the change, and write the new commit to `contract/SOURCE`. For a change that is not pushed yet, copy it from an apis checkout:

```bash
uv run --no-project --python '>=3.12' scripts/sync_contract.py --from ../apis
```

The client files come from `contract/client` at a commit that has that directory, and from the package `packages/client-contract` at one that does not. `contract/` has the same file names either way.

The `--from` form reads tracked files from a Git archive of the checkout and writes the checkout's commit to `SOURCE`. It refuses a checkout with uncommitted changes to the client files or the strict `/v2` document, because `SOURCE` would then name a commit that does not hold them; `--allow-dirty` overrides the refusal, and the copy it writes stays in place until `SOURCE` changes or `contract/.synced` is deleted.

CI runs `scripts/check_contract_pin.py` on every pull request and push to `v2` or `main`. A stack follows its parent pull requests to the target branch. For a pull request into `v2`, merge the API change into apis `v2` first. The pinned revision must be reachable from that branch. Pull requests into `main` and release builds require that revision on apis `main`, the production deployment branch. Wait for the `contract` and `ci` jobs to pass before merging. Preserve commits when merging upstream changes or repin and regenerate the clients. The release preflight also checks the deployed API commit, which `GET /v2` answers in `x-dfo-commit`, and exercises production endpoints. The pinned commit must contain every required file. The target must still contain the strict `/v2` document, schemas, actions and code lists. Replacing Parquet fixtures upstream does not invalidate an existing pin. The TypeScript build includes the pin in `dist/contract-source` so consumers can verify vendored clients.

## Generated code

These Python files are generated, and CI fails when one differs from what its generator writes. Do not edit them by hand. Change the source and run the generator from `python/`:

```bash
uv run python ../scripts/gen_sync.py
uv run python ../scripts/gen_errors.py
uv run python ../scripts/gen_wire.py
```

- `scripts/gen_sync.py` writes the sync twin of each async module at the same path under `python/src/dfo/_sync/`, so `_http/transport.py` becomes `_sync/_http/transport.py`, and each test under `python/tests/_sync/` from its twin under `python/tests/_async/`, so the sync client passes the same tests as the async one. `ASYNC_MODULES` in the script lists the async modules.
- `scripts/gen_errors.py` writes `python/src/dfo/_generated/error_map.py` from `contract/actions.json`, `contract/client-codes.json` and `contract/warning-codes.json`: each refusal code's caller action, each no_data reason's gap kind, and the class and retryable flag of each code the client raises or warns with itself.
- `scripts/gen_wire.py` writes `python/src/dfo/_generated/wire.py`, the enums of `contract/v2/openapi.strict.json` that `dfo` imports, and the reading order of columns and the role keys, `reading_order.py` and `role_keys.py` beside it. Name an enum in `NAMED_ENUMS` in the script to add it.

The files in `_generated/` hold literals and types only and import nothing from `dfo`. `dfo._core.codes` builds the `ClientCode` and `WarningCode` constants from the error map. A code the contract adds fails `python/tests/core/test_errors.py` until `dfo._core.codes` has a constant for it.

Each generator takes `--check`, which writes nothing and exits 1 on a difference.

## Async source rules

The async modules are the source of both clients, and `scripts/gen_sync.py` derives the sync ones by replacing tokens. A module stays convertible when it follows these rules, and the generator refuses one that breaks them:

- No import of `asyncio`, `anyio` or `trio`, and so no `asyncio.gather`, `TaskGroup`, `asyncio.timeout` or `wait_for`. The members of a dataset build one after another, and deadlines come from the transport's clock.
- Sleep and the clock come from the transport (`dfo._http.hooks`), so a test can inject them.
- Import other async modules by absolute name, such as `from dfo._http.transport import AsyncTransport`. The generator points the sync module at `dfo._sync._http.transport`, and refuses `from dfo._http import transport`, which it cannot repoint.
- An async name the token map lacks (`async`, `await`, an `Async*` class, `__aenter__`, `aclose`, `aread`, `aiter_*`) fails the run. Add the pair to `SUBS` in the script. A pair no source uses also fails the run, so a renamed name in httpx2 shows up there.
- Code that does no I/O, such as the Parquet and Arrow code, is plain sync code in a module both clients call.
- An async test uses `pytestmark = pytest.mark.anyio` and a sync `def` handler for `httpx2.MockTransport`, which serves both clients.

## Docs examples

`scripts/check_docs_examples.py` runs every `python` block in `README.md`, `python/README.md`, and `python/docs/*.md`, and every `ts` or `typescript` block in `typescript/README.md` and `typescript/docs/*.md`, against the API `DFO_BASE_URL` names. It needs the network and spends Search calls, so pull requests do not run it. `.github/workflows/docs-examples.yml` runs it every night, and on demand from the Actions tab, against the dev API through the dev website's `/v2` proxy, one job per language, and attaches the Markdown report to the run. Run it yourself against dev after a docs change. The website proxy needs no credentials:

```bash
cd python
DFO_BASE_URL=https://dfo-dev-website-staging-zms5lj4zhq-nn.a.run.app/v2 \
  uv run python ../scripts/check_docs_examples.py --report docs-check.md
```

To reach the dev API directly, which is private, start a local proxy that signs each request as your gcloud account, which needs `run.routes.invoke` on the service:

```bash
gcloud run services proxy dfo-dev-apis --region northamerica-northeast1 --project dev-fin-observatory --port 8083
```

Then, in a second terminal:

```bash
cd python
DFO_BASE_URL=http://localhost:8083/v2 \
  uv run python ../scripts/check_docs_examples.py --report docs-check.md
```

It prints a line per block, with `file:line`, `pass`, `fail` or `skip`, and the error or the reason, then the counts. A failure names the docs line the error came from. A Python block that passes but shows a warning prints the warning with the docs line that caused it, and the report lists each such block under Warnings, so a recipe that warns shows up without failing the run. Read each one. A warning a reader would learn to ignore means the example should change, either to a question Search answers as asked or to `dfo.fetch(dataset)` after the answer is read. The script exits 1 when a block fails, a process fails after its last block, or none ran. Name files, such as `python/docs/errors.md`, to check only those. A name that matches no file stops the script with exit 2, and pass `--language python` or `--language typescript` to check one client. `--list` prints each block and how it will run, offline. `--timeout` bounds each Python file and each TypeScript program, 1,800 seconds by default. `python/tests/test_check_docs_examples.py` tests the parsing and planning offline.

The Python blocks of a file run in order in one process and one namespace, as a notebook runs them, so a block can use the names an earlier block set. The TypeScript blocks of a file form programs. A block that holds an `import` statement starts a program, and each block after it without one continues it. The script joins a program's blocks into one module, so a later block sees what the earlier ones declared. Imports of `@developmentfinance/client` load the TypeScript source, so no build is needed, but Node 22.18 or later and `pnpm --dir typescript install` are.

Each file runs in its own working directory under one scratch directory, with no API key, no credentials file, `DFO_PROFILE` and `DFO_OFFLINE` unset, and the search status line off. A client built without a base URL uses `DFO_BASE_URL`, and each process checks that before its first block. The script exits 2 when `DFO_BASE_URL` names developmentfinance.org, the public API, or a subdomain, unless `--allow-production` is passed. A block's request to the public API fails, checked on the request's URL as the SDK sends it, so a proxy does not hide it.

To skip a block that cannot run there, such as one that needs a key or reads a file no earlier block writes, put a marker on the last line before its fence that is not blank:

```markdown
<!-- docs-check: skip: needs a key -->
```

The reason after `skip:` is optional. A skipped TypeScript block that starts a program skips the blocks that continue it. Any other `docs-check:` directive, a marker that does not sit before a Python or TypeScript block, or a Python or TypeScript fence that is indented or sits in a list or quote, stops the script with exit 2. Put such a block at the start of a line, between list items if need be.

## Releases

A release is a tag on `main`:

- `python-v<version>` publishes `development-finance` to PyPI. The tag must equal `python-v` plus the version in `python/pyproject.toml`.
- `typescript-v<version>` publishes `@developmentfinance/client` to npm. The tag must equal `typescript-v` plus the version in `typescript/package.json`.

`.github/workflows/release.yml` runs on the tag and publishes only when three checks pass. `preflight` refuses a tagged commit that is not on `main` and runs `scripts/release_preflight.py`, which checks that production serves what the release calls. Its share check needs a DFO key in `DFO_PREFLIGHT_API_KEY`, since a page has an owner who can withdraw it only when a key makes it. The workflow sets no key, so the script prints that the share check did not run. The `ci` job runs `.github/workflows/ci.yml` in full on the tagged commit, with the path filters off, the newest-dependency legs left out, and every test job required to pass. A build job with read-only permissions builds the sdist and wheel, or the npm tarball, and uploads it.

A separate publish job, in the `pypi` or `npm` GitHub environment, downloads that artifact and publishes it. It holds the `id-token: write` permission that OIDC trusted publishing needs, and it checks out no code and installs no dependencies, so no repository or dependency script can mint a publishing token. PyPI receives PEP 740 attestations from `pypa/gh-action-pypi-publish`, and npm receives provenance. The repository stores no token.

## Live journeys

`python/tests/e2e/test_journey.py` and `typescript/test/e2e/journey.e2e.ts` run the clients against the `/v2` that `DFO_BASE_URL` names, with no key. `.github/workflows/e2e.yml` runs them every day against the dev API and the dev website. `DFO_E2E_DIR` names a directory the two share, so each fetches a ref the other wrote. `python/tests/e2e/test_compute_live.py` and `typescript/test/e2e/compute.e2e.ts` run beside them and check each calculation of `dfo.analysis` against the rows it read. Their card and pin tests need an account key in `DFO_API_KEY` and skip without one:

```bash
export DFO_BASE_URL=https://<host>/v2 DFO_E2E_DIR=/tmp/dfo-refs
uv run --directory python pytest -m live --no-cov -rs tests/e2e/test_journey.py tests/e2e/test_compute_live.py
pnpm --dir typescript test:e2e
```

`scripts/local-stack-journeys.sh` runs the calculation, card, share and pin journeys against the local stack of an apis checkout, which needs Docker and `just`. `python`, `typescript` or `both` picks the client, and `proxy` puts the website checkout `DFO_WEBSITE_DIR` names in front of the stack:

```bash
DFO_APIS_DIR=../apis scripts/local-stack-journeys.sh both
```

The script seeds the stack and signs an account token for each run with a throwaway key, since a page and a pin need an owner.

## Replies served in tests

Every reply the client receives from a test's double for a `/v2`, `/v` or `/internal` path is checked against `contract/v2/openapi.strict.json`: the operation by method and path template, the status, the media type, a JSON body against the schema, the declared headers (a double may leave out the required ones that `UNREAD_HEADERS` lists, which the SDK never reads), and a problem's status and action against the document's `x-problem-registry`. The check sits on the client's one transport entry, so it applies however the double was made: `python/tests/conftest.py` wraps `_send` on both Python transports and notes each reply as the connection pool receives it, through `python/tests/_replies.py`, and `pnpm test` imports `typescript/test/setup.ts`, which wraps the fetch of every TypeScript transport with `served` from `typescript/test/served.ts`. A reply the client then refuses, such as one past its size limit, is checked too. A TypeScript test file run without `--import ./test/setup.ts` goes unchecked. Tests marked `live` in Python and the TypeScript e2e tests, which talk to a running service, are left unchecked. `python/tests/_v2_bodies.py` and `typescript/test/v2-bodies.ts` build problems, ETags, components and version facts in the contract's shape.

A test that serves a reply off the contract on purpose, such as an enum value the client must tolerate or a malformed body, says so with a reason: `@pytest.mark.off_contract("<reason>", paths=(...))` in Python, whose `paths` name the requests it exempts as `"METHOD path"` patterns, each with its method and the start of its first path segment spelled out, or `"*"` for every reply of the test, with the exemptions of several markers added up, `offContract("<reason>", response)` in TypeScript. `DFO_REPLY_CHECK` sets the mode: `enforce`, the default, fails a test with violations; `report` writes them as JSON lines to the file `DFO_REPLY_CHECK_REPORT` names and fails nothing; `off` skips the check.

## Workflow checks

CI's `workflow-lint` job runs actionlint and zizmor over `.github/`. The pre-commit hooks run both. To run them by hand:

```bash
pre-commit run actionlint --all-files
pre-commit run zizmor --all-files
```

Every action is pinned to a full commit SHA with its tag in a comment. Dependabot proposes updates weekly for the actions, the uv project in `python/` and the pnpm project in `typescript/`, after a release has been out for 7 days.

CI's `ci` job waits for every other job and passes when each one passed or was skipped by the path filters. It is the check to require on `main`.

## Dependency ranges

A runtime dependency in `python/pyproject.toml` takes a lower bound and no upper bound, so the package installs beside the newest releases of what it uses. `uv.lock` pins the versions the tests run against.

CI tests both ends of each range. `python-lowest` in `.github/workflows/ci.yml` installs the package, its extras and the test tools in one `uv pip install --resolution lowest-direct` call on Python 3.12, with the test tools pinned to their `uv.lock` versions, so only the package's own direct dependencies go to their floors and a shared dependency such as `typing-extensions` lands on the package's floor. Raise a floor in `pyproject.toml` when this job fails at it. `.github/workflows/python-newest.yml` resolves every dependency to its newest release on Python 3.14 (`uv sync --upgrade`), runs on each pull request that touches Python, and runs weekly on `main`, since an unbounded range lets a new release break users with no change here. `typescript-arrow` runs the TypeScript tests with the optional `apache-arrow` peer at `21.0.0` and at the newest 21.x. `fzstd` and the two `hyparquet` packages are exact pins, so they have no range to test.

Both package managers refuse a release younger than 7 days, the same span as the Dependabot cooldown. The settings are `exclude-newer = "7 days"` under `[tool.uv]` in `python/pyproject.toml` and `minimumReleaseAge` in `typescript/pnpm-workspace.yaml`. A security fix younger than that fails to resolve until it is named in `exclude-newer-package` or `minimumReleaseAgeExclude`, with the advisory beside it. Remove the entry once the release is 7 days old. The `python-newest` job and the newest `apache-arrow` leg lift the gate, since their purpose is to test the newest releases. A release run skips both and tests only the locked versions.
