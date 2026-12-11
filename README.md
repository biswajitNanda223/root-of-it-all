# root-of-it-all

A production-grade **FastAPI monorepo**: four independent services and an operator CLI built on shared libraries.
It runs on one **uv** workspace with one lockfile, generated Docker/Compose config, enforced import boundaries,
encrypted configuration (**dotenvx**), and native code linked with **lld**.

[![ci](https://github.com/biswajitNanda223/root-of-it-all/actions/workflows/ci.yml/badge.svg)](https://github.com/biswajitNanda223/root-of-it-all/actions/workflows/ci.yml)
[![distributed-shop](https://github.com/biswajitNanda223/root-of-it-all/actions/workflows/distributed-shop.yml/badge.svg)](https://github.com/biswajitNanda223/root-of-it-all/actions/workflows/distributed-shop.yml)

## Layout: apps vs libs

**Anything you deploy or run lives in `apps/`. Anything you import lives in `libs/`.**

```
.
├── apps/                    things you RUN                                port   database
│   ├── api/                 identity (register/login, JWT) + playground    :8000  own DB + Alembic
│   ├── catalog/             products, stock reservation                    :8001  own DB + Alembic
│   ├── orders/              order saga + transactional outbox → catalog    :8002  own DB + Alembic
│   ├── billing/             invoices (made with scripts/new-service.sh)    :8003  own DB + Alembic
│   └── admin/               rio-admin CLI: create-superuser, list-users    (no HTTP, not containerised)
├── libs/                    things you IMPORT
│   ├── core/                rio-core      settings, errors, logging, pagination
│   ├── db/                  rio-db        async SQLAlchemy engine + unit of work, per-service metadata
│   ├── web/                 rio-web       create_service_app(): middleware, problem+json, probes, DB lifespan
│   ├── auth/                rio-auth      Argon2, JWT Principal (framework-free) + FastAPI auth deps (lazy)
│   ├── domain/              rio-domain    the API's entities, ports, use cases (framework-free)
│   ├── adapters/            rio-adapters  the API's SQLAlchemy models/repos + service wiring
│   └── native/              rio-native    lld-linked C extension with a pure-Python fallback
├── tests/e2e/               identity → catalog → orders across real apps
├── distributed-shop/        separate uv project: event-driven system on Redis (own lock, own CI)
├── tooling/                 service registry + generators, import-boundary rules, scaffolder, lld profiles
├── scripts/                 *.sh entry points (service-aware) + git hooks
├── docs/                    architecture, services, ADRs, OpenAPI contracts, guides
├── Dockerfile               one file for every service · targets dev | test | staging | prod
└── compose*.yaml            GENERATED from apps/*/pyproject.toml [tool.rio.service]
```

### The dependency rules

1. Apps import libs. Libs never import apps.
2. Apps never import each other. Services talk over HTTP; shared code moves into a lib.
3. The domain never imports infrastructure. `rio-domain` only imports `rio-core`, and `rio-adapters` implements its ports.
4. There are no cycles, and configuration belongs to apps.

Each project has a **generated `ruff.toml`** that bans the imports it must not make (rule `TID251`), so breaking a
rule fails lint, pre-commit and CI with a message explaining the fix. Code moves into `libs/` only when a second app
needs it. That's why the API's domain is a lib (the admin CLI reuses it), while `catalog`, `orders` and `billing` keep
their domain inside the app. See [Architecture](docs/architecture.md) and [ADR 0011](docs/adr/0011-apps-libs-layout.md).

## Quick start

```bash
mise install              # python 3.13, uv, node, dotenvx   (or install uv yourself)
scripts/bootstrap.sh      # uv sync --frozen, git hooks
uv run poe                # list every task
uv run poe dev:all        # every service: :8000 identity, :8001 catalog, :8002 orders, :8003 billing (each has /docs)
uv run poe dev catalog    # ...or just one
uv run poe check          # lint (rules, complexity, line length, import rules) + mypy --strict + tests + drift checks
uv run poe check:all      # ...plus the whole distributed-shop gate
uv run poe shop demo      # any distributed-shop task from the root
uv run rio-admin create-superuser --email ops@example.com   # operator CLI (asks for the password)
```

**One toolchain for the whole repo.** uv everywhere (same minimum version, same ruff and Poe pins in both lockfiles),
**Poe** as the task runner (`uv run poe <task>` at the root, `uv run poe shop <task>` for distributed-shop), and **one
ruff config** in the root `pyproject.toml` that every project inherits: lint rules, complexity limits and line length.

| Limit (ruff) | Value | Rule |
|---|---|---|
| Cyclomatic complexity per function | 10 | `C901` |
| Branches / return statements / statements per function | 12 / 6 / 50 | `PLR0912` / `PLR0911` / `PLR0915` |
| Positional / total arguments | 5 / 10 | `PLR0917` / `PLR0913` |
| Line length | formatter wraps at 100; lint fails anything over 120 (strings, comments, docstrings) | `E501` |
| Import boundaries | generated per project | `TID251` |

| Poe task (script) | What it does |
|---|---|
| `dev [svc]` · `dev:all` · `start [svc]` (`scripts/dev.sh` …) | reload server(s) / production server (workers, proxy headers) |
| `service:new <name>` (`scripts/new-service.sh`) | scaffold a service: workspace member, Alembic, compose, bake and import rules ([services.md](docs/services.md)) |
| `generate` (`scripts/generate.sh`) | regenerate compose, bake, Dockerfile manifests and every `ruff.toml` from the registry |
| `lint` · `fmt` · `types` · `test` (`scripts/lint.sh` …) | ruff (rules, complexity, line length, import rules), ruff fix, mypy strict, pytest (`COV=1` for the coverage gate) |
| `migrate [svc\|all] …` (`scripts/migrate.sh`) | Alembic per service: `upgrade head`, `revision -m "msg"`, `check` |
| `env init\|set\|get\|decrypt\|check` (`scripts/env.sh`) | encrypted env files via dotenvx ([secrets.md](docs/secrets.md)) |
| `docker <dev\|staging\|prod> <up\|down\|logs\|build>` (`scripts/docker.sh`) | Compose stacks (Postgres with a database per service) |
| `openapi [svc]` (`scripts/export-openapi.sh`) | write `docs/openapi/<svc>.json` contracts (CI fails if stale) |
| `affected` (`scripts/affected.sh`) | which workspace projects the current change touches (CI builds only those) |
| `lld` (`scripts/lld-doctor.sh` + `native.sh`) | prove lld links / rebuild the C extension under a profile |
| `lock [--upgrade]` (`scripts/lock.sh`) | refresh `uv.lock` |

Run them as `uv run poe <task> [args]`, as the script directly, or as a mise task (`mise run check`): all three call
the same script.

## What's inside

- **Services**: each one is a complete FastAPI project with its own settings, database and `Base`, Alembic history
  (with a per-service version table), DI composition root, tests, container image and OpenAPI contract. Orders runs
  a saga with compensation and a transactional outbox against catalog's idempotent stock reservation.
- **FastAPI coverage**: every topic of the official docs has a runnable example (see the
  [coverage map](docs/fastapi-coverage.md)), plus a playground (`/api/v1/playground`, off in production) with an
  end-to-end shop that uses idempotency keys, callbacks and webhooks.
- **Platform**: RFC 7807 `application/problem+json` errors, request IDs, security headers, health/readiness
  probes, Argon2 + short-lived JWTs shared by every service, a service-key guard for `/internal/*`, SSE and WebSockets.
- **Delivery**: one Dockerfile for every service with per-service dependency layers, layered lld, bake (multi-arch,
  SBOM), non-root read-only containers, image-size budgets, and a CI that builds only affected services.
- **Hygiene**: Conventional Commits, secret scanning, shellcheck, hadolint, migration drift checks, generated-file
  freshness and import boundaries, enforced the same way in pre-commit, `scripts/check.sh` and CI.
- **[`distributed-shop/`](distributed-shop/README.md)**: a self-contained event-driven system (gateway, orders,
  inventory, payments and notifications over Redis Streams) with an outbox, inbox, sagas, a dead-letter queue, a
  circuit breaker and chaos tests. Run it with `cd distributed-shop && uv sync && uv run poe demo`.

## Docs
[Architecture](docs/architecture.md) · [Services guide](docs/services.md) · [Development](docs/development.md) ·
[Deployment & Docker](docs/deployment.md) · [Secrets (dotenvx)](docs/secrets.md) · [lld](docs/lld.md) ·
[Git workflow & hooks](docs/git-workflow.md) · [API guide](docs/api.md) · [FastAPI coverage](docs/fastapi-coverage.md) ·
[ADRs](docs/adr/) · [BMAD artifacts](docs/bmad/README.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) ·
[Security](SECURITY.md)
