from __future__ import annotations

import json
from pathlib import Path

from backend.domain import JobPreferences


class PreferencesError(ValueError):
    pass


def load_preferences(path: str | Path) -> JobPreferences:
    preferences_path = Path(path)
    if not preferences_path.exists():
        raise PreferencesError(
            f"Preferences not found: {preferences_path}. Copy preferences.example.json "
            "to preferences.json and customize it."
        )
    try:
        return JobPreferences.model_validate_json(preferences_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise PreferencesError(f"Preferences are invalid: {exc}") from exc


def save_preferences(preferences: JobPreferences, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(preferences.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
