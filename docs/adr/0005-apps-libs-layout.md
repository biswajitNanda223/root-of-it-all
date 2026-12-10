# ADR 0005 – apps/ and libs/ layout with enforced boundaries
Status: accepted

**Context** ADR 0001 split the repo into `apps/*` and `packages/*`, but the domain, use cases and adapters all
lived inside `apps/api`, so nothing else could reuse them. An operator CLI needed the same "create a superuser"
rule the API runs at startup, and the apps→packages direction relied on discipline alone.

**Decision**
- Rename `packages/` to `libs/`: *apps are what you run, libs are what you import.*
- Extract `rio-domain` (entities, ports, services; imports only `rio-core`) and `rio-adapters` (SQLAlchemy,
  Argon2, JWT; implements the ports) from `apps/api`. Apps are the composition roots and own configuration.
- Add `apps/admin` (`rio-admin`) as the second consumer that justifies the split.
- Enforce the dependency rules per project with a `ruff.toml` banned-api list (`TID251`). This uses tooling the
  repo already runs in pre-commit and CI, so it adds no new dependency.

**Consequences** Use cases are testable with fakes and no framework; a new app (worker, CLI) reuses them by
importing libs. Boundary violations fail lint with a fix-it message. Ruff bans block wrong-direction imports
but do not detect *undeclared* deps (uv installs all members in one venv). If that becomes a problem, adopt
`import-linter` contracts. Migrations stay in `apps/api` because that app owns schema deployment.
