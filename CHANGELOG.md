# Changelog
## Unreleased
### One toolchain for the whole repo
- **Poe the Poet at the root**: `uv run poe <task>` wraps every `scripts/*.sh`; `uv run poe shop <task>` forwards to
  distributed-shop and `uv run poe check:all` runs both gates. Root CI now runs its gate through Poe.
- **One ruff config**: distributed-shop extends the root `pyproject.toml` instead of keeping its own copy.
- **Complexity and length limits** for every project: McCabe 8 (`C901`), branches 12, returns 6, statements 50,
  positional args 5, total args 10 (`PLR09xx`); line length enforced (`E501`) at 120 with the formatter at 100.
- uv: same `required-version = ">=0.11"` in both projects; ruff 0.17.6 and poethepoet 0.49.0 pinned in both locks.
- Fixes for the new limits: keyword-only args for the playground query demo and the event bus handler; seven
  over-long strings/comments rewrapped (API description text unchanged when rendered). Five functions split into
  helpers to fit complexity 8: both event-bus `consume` loops, the notifications SSE `stream`, the orders saga
  reactions (one shared `_advance`) and the dotenvx hook's `check` - behaviour unchanged.

### apps/libs layout, every open PR merged
- **apps/libs layout** (PR #13): `packages/` is now `libs/`. The API's domain (entities, ports, services) moved from
  `apps/api` to `libs/domain` (`rio-domain`) and its SQLAlchemy models/repositories to `libs/adapters`
  (`rio-adapters`); `apps/api` is a thin HTTP shell. `rio-native`, `rio-web` and `rio-auth` moved to `libs/` too.
  See ADR 0011.
- **New app `apps/admin`**: `rio-admin create-superuser | list-users`, built on the same libs as the API (not a
  container service). `AuthService.ensure_superuser` is shared by API startup seeding and the CLI.
- **Import boundaries enforced**: a generated `ruff.toml` per project (`tooling/boundaries.py`, rule `TID251`) bans
  libs → apps, app → app and domain → infrastructure imports; `generate --check` keeps them fresh.
- `rio-auth` loads its FastAPI dependencies lazily, so its hashing/JWT/`Principal` are framework-free.
- **Billing service** and the standalone **`distributed-shop/`** project (event-driven gateway, orders, inventory,
  payments, notifications on Redis), from PR #5.
- Fix: the gateway's catch-all proxy now has one stable `operationId` per method, so its OpenAPI contract is
  deterministic (the "contracts are fresh" CI step failed randomly).
- Fix: Dockerfile passes hadolint at the warning threshold (apt pinning documented, `set --` before sourcing,
  pip removal no longer masks `groupadd`/`useradd` failures).
- CI builds images only for registered services, so non-service apps (the CLI) never enter the image matrix.
- Dependencies: alembic 1.20.1, pydantic 2.14.2, pydantic-settings 2.16.2, pytest-asyncio 1.4.1.post1,
  ruff 0.17.3; GitHub Actions checkout v7, setup-uv v7, build-push-action v7, setup-buildx-action v4.

## 0.4.0 - multi-project monorepo
- **Services**: new `catalog` (products, categories, atomic idempotent stock reservation) and `orders` (saga with compensation, state machine, transactional outbox) next to the identity `api`; each with its own DB, `Base`/metadata, Alembic (per-service version table), DI composition root, settings and tests.
- **Shared packages**: `rio-web` (`create_service_app`, `database_lifespan`, DI backbone, problem+json, probes), `rio-auth` (Argon2, JWT `Principal`, service-key guard); `CoreSettings` base with per-service DB env vars; `rio_db.Base` replaced by per-service metadata.
- **Tooling**: `[tool.rio.service]` registry; generators for `compose*.yaml`, `docker-bake.services.hcl`, Dockerfile manifests; `scripts/new-service.sh` scaffolder; service-aware `dev/start/migrate/export-openapi` + `dev-all`.
- **Docker**: single Dockerfile parameterised by `SERVICE`, per-service dependency layers, layered lld for `packages/native:apps/<svc>`, bake matrix; Postgres with a database per service; CI builds affected services only.
- **Tests**: 3-service end-to-end flow in one event loop; fakes-based saga unit tests. OpenAPI contracts now per service in `docs/openapi/`.

## 0.3.0
- **dotenvx**: encrypted `.env.staging|production|ci`, plaintext `.env.development`, `scripts/env.sh` (init/set/get/decrypt/encrypt/check/run), automatic decryption in dev/start/migrate/docker scripts, hygiene hook + CI check, mise tool pin, docs/secrets.md, ADR 0008.

## 0.2.0
- **lld**: layered toolchain (`tooling/lld`: base -> dev/release -> per-project), `LDSHARED` fix, `lld-doctor.sh`, `native.sh`; new `packages/native` C extension (ThinLTO, ICF, GC, hidden symbols), used by uploads.
- **Git**: Conventional Commits hook, secret scan, shellcheck, migration-drift, no-commit-to-main, affected-only pre-push; CI mirrors them; `tooling/affected.py`.
- **Docker**: bind-mounted manifests, per-project lld in builder, strip, cache mounts (apt/uv/ThinLTO), allow-list `.dockerignore`, `test` target, bake file (multi-arch, SBOM, provenance), `init`, graceful shutdown, image-size/non-root CI budgets.
- **FastAPI/Swagger**: playground covering the whole docs (params, bodies, responses, forms, errors, deps, security/scopes, advanced, webhooks, callbacks, mounts, templates, WebSockets) + end-to-end shop; richer OpenAPI (description, contact, stable operation ids, examples, 422 problem+json, tags); committed `docs/openapi.json`.
- Docs: coverage map, lld, git workflow, deployment, API guide.

## 0.1.0
- Initial monorepo: uv workspace, FastAPI service, shared packages, Alembic, scripts, mise, Docker (dev/staging/prod), CI, docs, BMAD artifacts.
