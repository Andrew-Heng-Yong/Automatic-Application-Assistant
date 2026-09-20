from __future__ import annotations

import os
from pathlib import Path


class SecretSettingsError(ValueError):
    pass


def load_local_environment(path: str | Path) -> None:
    """Load supported local secrets without overriding an existing process environment."""
    target = Path(path)
    if not target.exists():
        return
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.strip() == "OPENAI_API_KEY":
            os.environ.setdefault("OPENAI_API_KEY", value.strip().strip('"').strip("'"))


def current_api_key(path: str | Path) -> str:
    load_local_environment(path)
    return os.environ.get("OPENAI_API_KEY", "")


def save_api_key(path: str | Path, api_key: str) -> None:
    """Update OPENAI_API_KEY in a Git-ignored local environment file."""
    if "\n" in api_key or "\r" in api_key or "\x00" in api_key:
        raise SecretSettingsError("API key contains invalid characters")
    target = Path(path)
    existing = target.read_text(encoding="utf-8").splitlines() if target.exists() else []
    preserved = [line for line in existing if not line.lstrip().startswith("OPENAI_API_KEY=")]
    cleaned = api_key.strip()
    if cleaned:
        preserved.append(f"OPENAI_API_KEY={cleaned}")
        os.environ["OPENAI_API_KEY"] = cleaned
    else:
        os.environ.pop("OPENAI_API_KEY", None)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(preserved).rstrip() + ("\n" if preserved else ""), encoding="utf-8")
