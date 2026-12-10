# Changelog
## Unreleased
- **apps/libs layout:** `packages/` renamed to `libs/`. Domain (entities, ports, services) extracted from
  `apps/api` into `libs/domain` (`rio-domain`); SQLAlchemy/Argon2/JWT adapters into `libs/adapters`
  (`rio-adapters`). `apps/api` is now a thin HTTP shell. See ADR 0005.
- New app `apps/admin`: `rio-admin create-superuser | list-users`, built on the same libs as the API.
- `AuthService.ensure_superuser` shared by API startup seeding and the CLI.
- Import boundaries enforced per project via `ruff.toml` (`TID251` banned-api).

## 0.1.0
- Initial monorepo: uv workspace, FastAPI service, shared packages, Alembic, scripts, mise, Docker (dev/staging/prod), CI, docs, BMAD artifacts.
