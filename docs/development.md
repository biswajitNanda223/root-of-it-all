# Development

## Prerequisites
- [mise](https://mise.jdx.dev) (pins Python 3.13 + uv) **or** `uv` ≥ 0.11 and Python ≥ 3.12
- Optional, for native builds: `clang` and `lld` (`apt install clang lld` / `brew install llvm lld`)
- Docker with Compose v2 for the container workflows

## Services
`scripts/dev-all.sh` runs everything; `scripts/dev.sh catalog` one service; `scripts/migrate.sh orders upgrade head` /
`scripts/migrate.sh all check`; `scripts/new-service.sh billing` adds a project. Service name is always the first argument
(default `api`). See [services.md](services.md).

## Daily loop
```bash
scripts/bootstrap.sh     # once
scripts/dev.sh           # run
scripts/format.sh && scripts/check.sh
```
Everything runs through `uv run`, so there is no venv to activate. Run ad-hoc commands with
`uv run --package api python -m app`, `uv run rio-admin list-users` or `uv run pytest libs/domain -k auth`.

## Configuration
`scripts/dev.sh` runs under `dotenvx run` with `.env.local` + `.env.development`; see [secrets.md](secrets.md).

## Native code & lld
`scripts/*.sh` load the layered lld toolchain automatically. `scripts/lld-doctor.sh` proves it, `scripts/native.sh release`
rebuilds the C extension under another profile. Details: [lld.md](lld.md).

## Commit checks
Hooks (pre-commit, commit-msg, pre-push) are installed by `scripts/bootstrap.sh`; Conventional Commits are enforced.
Details: [git-workflow.md](git-workflow.md).

## Dependencies
```bash
uv add --package api httpx            # runtime dep of one app
uv add --dev pytest-xdist             # workspace-wide dev dep
uv add --package rio-adapters boto3   # shared library
scripts/lock.sh --upgrade             # bump everything
```
Commit `uv.lock`. Docker and CI use `--frozen`.

## Adding a feature (vertical slice)
In the `api` (whose domain is shared with `admin` through libs):
1. Entity/port in `libs/domain/src/rio_domain/`; rule in `services/`; export it from `rio_domain/__init__.py`.
2. Adapter in `libs/adapters/src/rio_adapters/`; model change → `scripts/migrate.sh api revision -m "add x"`.
3. DTO in `apps/api/src/app/api/schemas.py`, router in `api/v1/`, wiring in `api/deps.py`, register in `api/router.py`.
4. Unit test with fakes in `libs/domain/tests`; adapter tests in `libs/adapters/tests`; HTTP test with `TestClient` in `apps/api/tests`.
5. `uv run poe lint` fails if a layer imports something it must not (see each project's `ruff.toml`), or if a function
   breaks the repo-wide limits (complexity 10, 12 branches, 6 returns, 50 statements, 5 positional args, lines over 120).

## Lint rules and limits are global
There is **one** ruff config: `[tool.ruff]` in the root `pyproject.toml`. `apps/*` and `libs/*` inherit it through their
generated `ruff.toml` (which only adds import bans) and `distributed-shop/` through `extend = "../pyproject.toml"`.
To change a rule or a limit, edit the root file; every project (and both CI workflows) picks it up. If a function
genuinely needs an exception, add a targeted `# noqa: <code>` with a reason rather than loosening the limit.

In `catalog` / `orders` / `billing` the same four layers live inside `apps/<name>/src/<name>_service/`
(`domain/`, `services/`, `infrastructure/`, `api/`), and migrations run with `scripts/migrate.sh <name> ...`.

## Database
`scripts/migrate.sh` (default `upgrade head`). Point at Postgres with `RIO_DATABASE_URL=postgresql+asyncpg://…`.

## Testing
`scripts/test.sh` · `COV=1 scripts/test.sh` enforces ≥ 85 % coverage. Tests use a per-test SQLite file; playground
endpoints are covered end-to-end in `tests/integration/test_playground.py`.
