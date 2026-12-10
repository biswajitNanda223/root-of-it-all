# ADR 0001 – uv workspace monorepo
Status: accepted; amended by [ADR 0005](0005-apps-libs-layout.md) (`packages/` renamed `libs/`)
**Context** Multiple services share code and must evolve together. **Decision** One repo, uv workspace
(`apps/*`, `packages/*`), single lockfile, root dev group. **Consequences** Atomic cross-package changes, fast
resolver, simple CI; need discipline on the apps→packages dependency direction.
