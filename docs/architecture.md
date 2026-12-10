# Architecture

## Goals
Many deployables, one toolchain, one lockfile, strict boundaries, fast CI, small images.

## Monorepo layout: apps vs libs
```
apps/      deployables: things you run      api (FastAPI service), admin (rio-admin CLI)
libs/      importable code, no deploy target core, db, domain, adapters
```
A quick test: **if you deploy or run it, it goes in `apps/`; if you import it, it goes in `libs/`.**
Every folder under either one is a uv workspace member with its own `pyproject.toml`. All members share
one `uv.lock`, and `[tool.uv.sources]` marks internal dependencies as `workspace = true`.

| Project | Path | Layer | Owns | May import |
|---|---|---|---|---|
| `rio-core` | `libs/core` | shared kernel | settings, errors, logging, pagination | nothing internal |
| `rio-db` | `libs/db` | DB plumbing | `Base`, `TimestampMixin`, `Database` | `rio-core` |
| `rio-domain` | `libs/domain` | domain | entities, ports (Protocols), use-case services | `rio-core` |
| `rio-adapters` | `libs/adapters` | infrastructure | SQLAlchemy models/repos, Argon2, JWT, `build_*_service` | `rio-domain`, `rio-db`, `rio-core` |
| `api` | `apps/api` | app (HTTP) | routers, DTOs, DI wiring, middleware, startup, Alembic migrations | any lib |
| `admin` | `apps/admin` | app (CLI) | `rio-admin` commands | any lib |

### The dependency graph
```
        apps/api        apps/admin          ← composition roots: read Settings, wire libs
            │  ╲          ╱  │
            │   rio-adapters │              ← concrete: SQLAlchemy, Argon2, JWT
            │   ╱     │     ╲│
            rio-domain    rio-db            ← domain: pure rules + ports │ plumbing
                  ╲        ╱
                   rio-core                 ← shared kernel
```
Rules:
1. **Apps → libs only.** Apps never import each other (`api` ✗ `rio_admin`). Shared code moves to a lib.
2. **Libs never import apps.**
3. **Dependencies point inward.** `rio-adapters` implements `rio-domain` ports; the domain never imports
   adapters, SQLAlchemy, FastAPI, PyJWT or pwdlib.
4. **No cycles.** If two libs need each other, they are one lib or a third one is missing.
5. **Configuration belongs to apps.** Libs take plain values (`secret=`, `expire_minutes=`), never read env.
6. **One public entry point per lib.** Import `from rio_domain import AuthService`, not from submodules.

### How the rules are enforced
Each project has a `ruff.toml` next to its `pyproject.toml` that extends the root config and lists what that
project may **not** import (`flake8-tidy-imports.banned-api`, rule `TID251`). `scripts/lint.sh`, pre-commit and
CI therefore fail on a boundary violation with a message explaining the fix, for example:
```
libs/domain/.../x.py:1:1: TID251 `sqlalchemy` is banned: the domain is storage-agnostic; define a port in rio_domain.ports instead
```
uv installs every member into one shared venv, so an *undeclared* import would still run locally. The bans
catch the cases that matter (wrong direction); keep each `pyproject.toml` listing what the project imports.

### Why the split pays off here
`apps/admin` runs the same use case as the API's startup seeding (`AuthService.ensure_superuser`) against the
same database, with no FastAPI in sight. That only works because the rules and adapters live in libs rather
than inside `apps/api`. Domain tests (`libs/domain/tests`) run against in-memory fakes and need nothing but
`rio-core`.

### Adding things
- **A new app** (`apps/worker`): create `apps/worker/pyproject.toml` (+ `src/<pkg>`, `tests/`, a `ruff.toml`
  banning other apps), add it to root `dependencies` + `[tool.uv.sources]`, run `scripts/lock.sh`.
- **A new lib**: same shape under `libs/`; give it a `ruff.toml` with its bans and export its public API from
  `__init__.py`. Create one when a second app needs the code or you want to enforce a boundary, not before.
- **A new feature**: see the vertical-slice recipe in [development.md](development.md).

## Service layering (inside the libs)
```
apps/api/app/api/     HTTP only: routers, DTOs (schemas), DI wiring (deps.py)
libs/domain/          entities (dataclasses) + ports (Protocols) + services (use cases)
libs/adapters/        SQLAlchemy repos/models, Argon2, JWT, build_*_service factories
```
Dependencies point inward. `api → domain ← adapters`; only the apps' composition roots
(`app/api/deps.py`, `app/lifespan.py`, `rio_admin/cli.py`) choose concrete classes.

### SOLID in practice
- **S**: routers translate HTTP; services hold rules; repositories own persistence.
- **O**: new storage = new adapter implementing a port; no service change.
- **L**: any `UserRepository` satisfies the Protocol (see `tests/unit` fakes).
- **I**: small, role-specific ports (`PasswordHasher`, `TokenIssuer`, repos).
- **D**: services receive ports via constructor; FastAPI `Depends` is the injector.

## Request lifecycle
`RequestContextMiddleware` (id, timing, headers) → CORS/TrustedHost/GZip → router → dependencies
(`get_session` opens one transaction/unit of work; commit on success, rollback on error) → service → repo.
`AppError` subclasses map to `application/problem+json` in one handler.

## Data
Async SQLAlchemy 2. SQLite (aiosqlite) for dev/test, Postgres (asyncpg) for compose/staging/prod.
Schema changes ship as Alembic migrations (`scripts/migrate.sh revision -m ...`); CI fails on drift
(`alembic check`). `RIO_AUTO_CREATE_TABLES` exists only for dev/test.

## Configuration
12-factor env vars, prefix `RIO_`, validated at boot. Staging/production refuse to start with the default secret
or `debug=true`.

## Observability
Structured JSON logs (`RIO_LOG_JSON`), `X-Request-ID` correlation, `/health/live` & `/health/ready`.

## Security
Argon2id, short-lived JWT, non-root read-only container with dropped capabilities, security headers,
upload size cap, docs disabled in prod, secrets only via env.

## Native builds & lld
Python deps are wheels almost always; when one must compile, the builder image uses `clang` + `lld`
(`LDFLAGS=-fuse-ld=lld`, `RUSTFLAGS`, `.cargo/config.toml`) for much faster links. `scripts/_lib.sh::use_lld`
applies the same flags locally when `ld.lld` is installed. Runtime images contain none of it.

## Evolution
Add `apps/worker` (queue consumer) reusing `rio-domain`/`rio-adapters`. Split a lib by business scope
(e.g. `libs/identity`, `libs/catalog`) once it grows past one team's ownership. See ADRs.
