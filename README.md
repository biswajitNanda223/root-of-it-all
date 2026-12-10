# root-of-it-all

Production-grade **FastAPI monorepo** managed with **uv workspaces**, **mise**, plain `.sh` entry points,
and a light multi-stage **Docker** build (dev → staging → prod) that links native code with **lld**.

```
.
├── apps/                deployables (things you run)
│   ├── api/             FastAPI service: HTTP, DI wiring, startup, migrations
│   └── admin/           rio-admin CLI: operator commands, no HTTP
├── libs/                importable code (no deploy target)
│   ├── core/            rio-core:     settings, errors, logging, pagination
│   ├── db/              rio-db:       async SQLAlchemy Base / Database
│   ├── domain/          rio-domain:   entities, ports, use-case services (framework-free)
│   └── adapters/        rio-adapters: SQLAlchemy repos, Argon2, JWT
├── scripts/             *.sh wrappers around `uv run` (the only commands you need)
├── docs/                architecture, ADRs, BMAD artifacts, guides
├── Dockerfile           targets: dev | staging | prod
├── compose*.yaml        base + per-environment overrides
├── mise.toml            tool pins, env, tasks
└── pyproject.toml       uv workspace root + ruff / mypy / pytest config
```

**apps vs libs:** apps import libs, libs never import apps, apps never import each other, and the domain
never imports adapters. Each project's `ruff.toml` enforces this. See [Architecture](docs/architecture.md).

## Quick start

```bash
mise install            # python 3.13 + uv   (or: install uv yourself)
scripts/bootstrap.sh    # uv sync --frozen, .env, git hooks
scripts/dev.sh          # http://localhost:8000/docs
scripts/check.sh        # lint + mypy --strict + tests(+coverage) + migration drift
```

| Script | What it does |
|---|---|
| `scripts/dev.sh` / `start.sh` | reload server / production server (workers, proxy headers) |
| `scripts/lint.sh` `format.sh` `typecheck.sh` `test.sh` | ruff, ruff fix, mypy strict, pytest (`COV=1` for coverage gate) |
| `scripts/migrate.sh` | Alembic: `upgrade head`, `revision -m "msg"`, `check` |
| `scripts/docker.sh <dev\|staging\|prod> <up\|down\|logs\|build>` | compose stacks |
| `scripts/export-openapi.sh` | write `docs/openapi.json` contract |
| `scripts/lock.sh [--upgrade]` | refresh `uv.lock` |
| `uv run rio-admin <create-superuser\|list-users>` | operator CLI (`apps/admin`), same libs as the API |

Each is also a mise task (`mise run check`, `mise run docker:staging`, …).

## FastAPI features demonstrated
App factory + lifespan · settings (pydantic-settings) · routers & versioning (`/api/v1`) · dependency injection
(`Annotated` aliases, per-request unit of work) · OAuth2 password flow + JWT · Argon2 hashing · typed
request/response models · pagination · RFC 7807 `application/problem+json` errors · custom exception handlers ·
pure-ASGI middleware (request-id, timing, security headers) · CORS / GZip / TrustedHost · `BackgroundTasks` ·
streaming uploads with size cap · Server-Sent Events · WebSockets · OpenAPI tags/metadata · health/readiness probes ·
`TestClient` integration tests.

## Docs
[Architecture](docs/architecture.md) · [Development](docs/development.md) · [Deployment & Docker](docs/deployment.md) ·
[API guide](docs/api.md) · [ADRs](docs/adr/) · [BMAD artifacts](docs/bmad/README.md) ·
[Contributing](CONTRIBUTING.md) · [Security](SECURITY.md)
