# Architecture

## Goals
Many deployables, one toolchain, one lockfile, strict boundaries, fast CI, small images.

> Running several independent services? [services.md](services.md) covers per-service databases, contracts and
> the scaffolder. This page describes the shared architecture.

## Monorepo layout: apps vs libs
```
apps/   things you RUN (deploy target)     api · catalog · orders · billing   (FastAPI services)
                                           admin                              (rio-admin CLI)
libs/   things you IMPORT (no deploy)      core · db · native · web · auth    (platform)
                                           domain · adapters                  (the API's domain, shared with admin)
distributed-shop/   a separate uv project with its own lock, libs and services (see its README)
```
The test is simple: **if you deploy or run it, it goes in `apps/`; if you import it, it goes in `libs/`.**
Every folder under either is a uv workspace member with its own `pyproject.toml`; all share one `uv.lock`, and
`[tool.uv.sources]` marks internal dependencies as `workspace = true`.

| Project | Path | Owns | May import (internal) |
|---|---|---|---|
| `rio-core` | `libs/core` | `CoreSettings`, errors, logging, pagination | nothing |
| `rio-native` | `libs/native` | lld-linked C extension (+ pure-Python fallback) | nothing |
| `rio-db` | `libs/db` | `Database` (engine + unit of work), `new_metadata()`, `TimestampMixin` | `rio-core` |
| `rio-web` | `libs/web` | `create_service_app()`, problem+json, probes, `database_lifespan()`, `get_session` | `rio-core`, `rio-db` |
| `rio-auth` | `libs/auth` | Argon2, `JwtTokens`/`Principal` (framework-free); `principal_dependency`, `require_service_key` (FastAPI, lazy) | `rio-core`, `rio-web` |
| `rio-domain` | `libs/domain` | the API's entities, ports (Protocols), use cases (`AuthService`, `ItemService`) | `rio-core` |
| `rio-adapters` | `libs/adapters` | the API's SQLAlchemy models (own `Base`) + repositories, `build_*_service` | `rio-domain`, `rio-auth` (crypto only), `rio-db`, `rio-core` |
| `api` | `apps/api` | identity + playground: HTTP, DI wiring, startup, migrations | any lib |
| `admin` | `apps/admin` | `rio-admin create-superuser \| list-users` (no HTTP) | any lib except web ones |
| `catalog`, `orders`, `billing` | `apps/<name>` | a whole bounded context: its own domain/services/infrastructure *inside* the app | any lib |

### The dependency graph
```
   apps/api   apps/admin        apps/catalog  apps/orders  apps/billing      ← composition roots
      │  ╲      ╱   │                  ╲          │          ╱
      │  rio-adapters│                   ╲         │         ╱
      │   ╱    │   ╲ │                    rio-web + rio-auth                  ← shared platform
   rio-domain  │   rio-db ◄──────────────────────┘
       ╲       │      ╲
        ╲   rio-auth   ╲
         ╲      ╲       ╲
          └──── rio-core ┘           rio-native (standalone)                   ← bottom
```
Rules:
1. **Apps → libs only.** Apps never import each other; services talk over HTTP (e.g. `orders` → catalog through
   its `CatalogGateway` port), and shared code moves into a lib.
2. **Libs never import apps.**
3. **Dependencies point inward.** `rio-adapters` implements `rio-domain` ports; the domain never imports adapters,
   SQLAlchemy, FastAPI, PyJWT, pwdlib or rio-auth (it uses the `PasswordHasher`/`TokenIssuer` ports).
4. **No cycles.** `rio-auth` builds on `rio-web`, never the reverse; `rio-db` knows no domain.
5. **Configuration belongs to apps.** Libs take plain values (`secret=`, `expire_minutes=`), never read env.
6. **One public entry point per lib.** `from rio_domain import AuthService`, not from submodules.

### When code becomes a lib (and when it stays in the app)
A lib exists when **more than one app imports it** or when it enforces a boundary. That is why the API's domain is
in `libs/domain` + `libs/adapters`: `apps/admin` runs the very same use case as the API's startup seeding
(`AuthService.ensure_superuser`) against the same database, without FastAPI. `catalog`, `orders` and `billing`
keep their domain *inside* the app on purpose - no other app may import it (database per service), so a lib would
only invite coupling. Promote code to `libs/` when a second consumer appears, not before.

### How the rules are enforced
Each project has a `ruff.toml` next to its `pyproject.toml` that extends the root config and lists what that project
may **not** import (`flake8-tidy-imports.banned-api`, rule `TID251`). The files are **generated** from one table in
`tooling/boundaries.py` by `scripts/generate.sh` (also run by `scripts/new-service.sh`), and `generate --check`
in pre-commit and `scripts/check.sh` fails if any is stale - so a new app is banned from every other app's code
the moment it is created. A violation reads like:
```
libs/domain/.../x.py:1:1: TID251 `sqlalchemy` is banned: the domain is storage-agnostic; define a port in rio_domain.ports instead
apps/orders/.../x.py:1:8: TID251 `catalog_service` is banned: apps must not import each other; move shared code into a lib (or call the service over HTTP)
```
uv installs every member into one shared venv, so an *undeclared* (but allowed) import would still run locally;
keep each `pyproject.toml` listing what the project imports - `tooling/affected.py` builds the CI graph from it.

### Adding things
- **A new service**: `scripts/new-service.sh <name>` - scaffolds `apps/<name>`, registers it, locks, writes its first
  migration and regenerates compose/bake/Dockerfile **and every `ruff.toml`**.
- **A non-service app** (CLI, worker): create `apps/<name>/pyproject.toml` without `[tool.rio.service]` (so no image
  is built), add it to root `dependencies` + `[tool.uv.sources]`, then `scripts/lock.sh && scripts/generate.sh`.
- **A new lib**: same shape under `libs/`; add its rules to `LIBS` in `tooling/boundaries.py`, export its public API
  from `__init__.py`, then `scripts/lock.sh && scripts/generate.sh`.

## Layering inside a project
```
api/ (HTTP)         routers, DTOs (schemas), DI wiring (deps.py)  - the composition root
services/           use cases; depend only on domain ports
domain/             entities (dataclasses) + ports (Protocols)
infrastructure/     adapters: SQLAlchemy repos/models, HTTP clients
```
`catalog`/`orders`/`billing` use these folders inside `apps/<name>/src/<name>_service/`. The API uses the same layers,
split across projects: `apps/api/src/app/api/` → `libs/domain/` ← `libs/adapters/`. In every case dependencies point
inward and only composition roots (`api/deps.py`, `lifespan.py`, `rio_admin/cli.py`) choose concrete classes.

### SOLID in practice
- **S**: routers translate HTTP; services hold rules; repositories own persistence.
- **O**: new storage = new adapter implementing a port; no service change.
- **L**: any `UserRepository` satisfies the Protocol (see the fakes in `libs/domain/tests`).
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

## Native builds & lld (see [lld.md](lld.md))
Python deps are wheels almost always; when one must compile, the builder image uses `clang` + `lld`
(`LDFLAGS=-fuse-ld=lld`, `RUSTFLAGS`, `.cargo/config.toml`) for much faster links. `scripts/_lib.sh::use_lld`
applies the same flags locally when `ld.lld` is installed. Runtime images contain none of it.

## Playground (optional module)
`app/playground/` is mounted by one call (`playground.register(app)`) when `RIO_PLAYGROUND_ENABLED`; core code never
imports it, and settings *refuse to start in production* with it enabled. Its in-memory shop uses the same patterns
(DI, problem+json, pagination) so it doubles as a template for new features.

## Tooling layer
`tooling/lld` (toolchain profiles), `tooling/affected.py` (dependency-aware change detection) and `scripts/hooks`
(commit checks) are shared by local scripts, Docker and CI so all three behave identically.

## Evolution
Add `apps/worker` (queue consumer) reusing `rio-domain`/`rio-adapters`. If the API's domain grows past one team,
split it by business scope (`libs/identity`, `libs/items`). See the ADRs, notably 0009 and 0011.
