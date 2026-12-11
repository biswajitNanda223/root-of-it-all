"""Guard dotenvx hygiene: no private keys / local files committed, and committed secret env files are encrypted.

usage: check_dotenvx.py <files...>     (pre-commit passes staged .env* files; CI passes `git ls-files '.env*'`)
"""

from __future__ import annotations

import sys
from pathlib import Path

PLAIN_OK = {".env.example", ".env.development"}  # non-secret by contract
MUST_ENCRYPT = {".env.staging", ".env.production", ".env.ci"}
NEVER = {".env.keys", ".env.local", ".env"}


def check(path: Path) -> list[str]:
    name = path.name
    if name in NEVER or name.startswith(".env.keys"):
        return [f"{path}: must never be committed (private keys / local overrides)"]
    if name in PLAIN_OK:
        return []
    if name not in MUST_ENCRYPT:
        return [
            f"{path}: unknown env file; allowed plaintext: {sorted(PLAIN_OK)}, encrypted: {sorted(MUST_ENCRYPT)}"
        ]
    return _unencrypted_values(path)


def _unencrypted_values(path: Path) -> list[str]:
    """Every value in a must-encrypt file has to be an `encrypted:` blob, under a DOTENV_PUBLIC_KEY header."""
    lines = path.read_text().splitlines()
    errors = []
    for n, raw in enumerate(lines, 1):
        key, sep, value = raw.strip().partition("=")
        if not sep or key.startswith(("#", "DOTENV_PUBLIC_KEY")):
            continue
        if not value.strip().strip("\"'").startswith("encrypted:"):
            errors.append(f"{path}:{n}: {key} is NOT encrypted - run scripts/env.sh encrypt <env>")
    if not any(ln.startswith("DOTENV_PUBLIC_KEY") for ln in lines):
        errors.append(f"{path}: no DOTENV_PUBLIC_KEY header - file was never encrypted")
    return errors


def main(argv: list[str]) -> int:
    errors = [e for a in argv if Path(a).exists() for e in check(Path(a))]
    errors += [
        f"{a}: must never be committed"
        for a in argv
        if Path(a).name in NEVER and not Path(a).exists()
    ]
    for e in errors:
        print(f"dotenvx: {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
