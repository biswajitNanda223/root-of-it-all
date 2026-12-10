"""Import boundaries: one generated `ruff.toml` per workspace project (rule TID251, banned-api).

Written by `python3 tooling/service.py generate` (scripts/generate.sh, and scripts/new-service.sh) together with
compose/bake files, and verified by `generate --check` in pre-commit and scripts/check.sh. Adding an app or a
lib therefore updates every project's bans; nobody edits these ruff.toml files by hand.

Rules (docs/architecture.md):
  - libs never import apps; apps never import each other (talk over HTTP / move code into a lib)
  - rio-domain imports only rio-core; rio-adapters implements its ports and never touches HTTP
  - rio-core / rio-native sit at the bottom; rio-db knows no domain; rio-web knows no domain or auth
"""

from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

LIB_MSG = "libs must never import apps"
APP_MSG = (
    "apps must not import each other; move shared code into a lib (or call the service over HTTP)"
)
Ban = tuple[str, str]


def _web(who: str) -> list[Ban]:
    msg = f"{who} is transport-agnostic; HTTP lives in apps (and rio-web)"
    return [("fastapi", msg), ("starlette", msg)]


def _auth_web(who: str) -> list[Ban]:
    msg = f"{who} must not use the FastAPI auth dependencies"
    return [
        (m, msg)
        for m in ("rio_auth.deps", "rio_auth.principal_dependency", "rio_auth.require_service_key")
    ]


# libs/<dir> -> (header, bans in addition to "no apps"). A lib missing here only gets the app bans.
LIBS: dict[str, tuple[str, list[Ban]]] = {
    "core": (
        "rio-core: the shared kernel, bottom of the graph. Imports no other workspace project and no framework.",
        [
            (m, "rio-core is the bottom layer: it depends on no other lib")
            for m in ("rio_db", "rio_domain", "rio_adapters", "rio_auth", "rio_web", "rio_native")
        ]
        + _web("rio-core")
        + [("sqlalchemy", "rio-core is storage-agnostic")],
    ),
    "native": (
        "rio-native: a standalone C extension. Depends on nothing in the workspace.",
        [
            (m, "rio-native is standalone")
            for m in ("rio_core", "rio_db", "rio_domain", "rio_adapters", "rio_auth", "rio_web")
        ],
    ),
    "db": (
        "rio-db: generic async SQLAlchemy plumbing. Knows nothing about the domain, auth or HTTP.",
        [
            ("rio_domain", "rio-db is generic plumbing; domain-aware code belongs in rio-adapters"),
            ("rio_adapters", "rio-db sits below rio-adapters, not beside it"),
            ("rio_auth", "rio-db is generic plumbing"),
            ("rio_web", "rio-db sits below rio-web"),
            *_web("rio-db"),
        ],
    ),
    "domain": (
        "rio-domain: the API's entities, ports and use cases. May import only rio-core.\n"
        "# Anything concrete (DB, HTTP, crypto) is reached through a port and implemented in rio-adapters.",
        [
            (
                "rio_adapters",
                "dependencies point inward: adapters implement domain ports, never the reverse",
            ),
            ("rio_db", "the domain is storage-agnostic; define a port in rio_domain.ports instead"),
            (
                "sqlalchemy",
                "the domain is storage-agnostic; define a port in rio_domain.ports instead",
            ),
            (
                "rio_auth",
                "use the PasswordHasher / TokenIssuer ports; rio-adapters plugs in rio-auth",
            ),
            ("jwt", "use the TokenIssuer port"),
            ("pwdlib", "use the PasswordHasher port"),
            ("rio_web", "the domain is transport-agnostic"),
            *_web("the domain"),
        ],
    ),
    "adapters": (
        "rio-adapters: concrete implementations of rio-domain ports (SQLAlchemy + rio-auth crypto). No HTTP.",
        [
            ("rio_web", "adapters are transport-agnostic"),
            *_web("rio-adapters"),
            *_auth_web("rio-adapters"),
        ],
    ),
    "auth": (
        "rio-auth: shared Argon2/JWT/Principal plus FastAPI auth dependencies. Knows no service's domain or storage.",
        [
            (m, "rio-auth must not know any service's domain or storage")
            for m in ("rio_domain", "rio_adapters", "rio_db")
        ],
    ),
    "web": (
        "rio-web: shared FastAPI plumbing (app factory, errors, health, DB lifespan). Knows no domain.",
        [
            ("rio_domain", "rio-web must not know any service's domain"),
            ("rio_adapters", "rio-web must not know any service's domain"),
            ("rio_auth", "rio-auth builds on rio-web, not the reverse"),
        ],
    ),
}

# apps/<dir> -> (header, bans in addition to "no other apps").
APPS: dict[str, tuple[str, list[Ban]]] = {
    "admin": (
        "apps/admin: operator CLI. May import any lib, never another app, and has no HTTP layer.",
        [
            ("fastapi", "the CLI has no HTTP layer"),
            ("starlette", "the CLI has no HTTP layer"),
            ("rio_web", "the CLI has no HTTP layer"),
            *_auth_web("the CLI"),
        ],
    ),
}


def _module(project: Path) -> str:
    """Top-level import name of a project: the hatch wheel package, else the directory name."""
    data = tomllib.loads((project / "pyproject.toml").read_text())
    wheel = (
        data.get("tool", {}).get("hatch", {}).get("build", {}).get("targets", {}).get("wheel", {})
    )
    pkgs = wheel.get("packages", [])
    return Path(pkgs[0]).name if pkgs else project.name.replace("-", "_")


def app_modules() -> dict[str, str]:
    """import name -> apps/<dir> name, for every app in the workspace."""
    return {
        _module(pp.parent): pp.parent.name
        for pp in sorted((ROOT / "apps").glob("*/pyproject.toml"))
    }


def _render(header: str, bans: list[Ban]) -> str:
    lines = [
        f"# {header}",
        "# GENERATED by tooling/boundaries.py (scripts/generate.sh) - do not edit. Enforced by ruff (TID251).",
        'extend = "../../pyproject.toml"',
        "",
        "[lint.flake8-tidy-imports.banned-api]",
        *(f'"{module}".msg = "{msg}"' for module, msg in bans),
    ]
    return "\n".join(lines) + "\n"


def outputs() -> dict[str, str]:
    apps = app_modules()
    files: dict[str, str] = {}
    for pp in sorted((ROOT / "libs").glob("*/pyproject.toml")):
        name = pp.parent.name
        header, extra = LIBS.get(name, (f"libs/{name}: shared lib.", []))
        files[f"libs/{name}/ruff.toml"] = _render(header, [(m, LIB_MSG) for m in apps] + extra)
    for module, name in apps.items():
        header, extra = APPS.get(name, (f"apps/{name}: may import any lib, never another app.", []))
        others = [(m, APP_MSG) for m in apps if m != module]
        files[f"apps/{name}/ruff.toml"] = _render(header, others + extra)
    return files
