# ADR 0011 – apps/ and libs/ layout with enforced boundaries
Status: accepted (amends ADR 0001 and ADR 0009: `packages/` is now `libs/`)

**Context** ADR 0001 split the repo into `apps/*` and `packages/*`; ADR 0009 added independent services that share
only `packages/*`. Two problems remained. The API's domain, use cases and adapters lived inside `apps/api`, so an
operator CLI could not reuse the "create a superuser" rule the API runs at startup. And the dependency rules
(apps → packages, never app → app, domain never imports infrastructure) relied on discipline alone.

**Decision**
- Rename `packages/` to `libs/`: *apps are what you run, libs are what you import*.
- Extract the API's domain into `rio-domain` (entities, ports, services; imports only `rio-core`) and its adapters
  into `rio-adapters` (SQLAlchemy models with the API's own `Base`, repositories, `build_*_service`; crypto from
  `rio-auth`). Other services keep their domain inside the app: nothing else may import it (ADR 0009).
- Add `apps/admin` (`rio-admin`), the second consumer that justifies the extraction. It is an app without
  `[tool.rio.service]`, so the registry, compose and CI image matrix skip it.
- `rio-auth` loads its FastAPI dependencies lazily, so its crypto (`Argon2Hasher`, `JwtTokens`, `Principal`) is
  usable from framework-free code.
- Enforce the rules with a generated `ruff.toml` per project (`flake8-tidy-imports.banned-api`, `TID251`), written
  from one table in `tooling/boundaries.py` by `tooling/service.py generate` and verified by `generate --check`.
  This reuses tools the repo already runs in pre-commit and CI; no new dependency.

**Consequences** Use cases are testable with fakes and no framework; a new app reuses them by importing libs. A new
service is banned from importing every other app the moment `scripts/new-service.sh` creates it. Ruff bans catch
wrong-direction imports but not *undeclared* ones (uv installs all members in one venv); if that bites, adopt
`import-linter` contracts. Migrations stay in each app because the app owns its schema deployment.
