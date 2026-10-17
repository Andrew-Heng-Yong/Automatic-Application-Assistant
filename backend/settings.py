from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from pydantic import BaseModel, Field

from backend.domain import ApprovalPolicy
from backend.secrets import load_local_environment

RESOURCE_DIR = Path(__file__).resolve().parent.parent


def application_directory() -> Path:
    """Keep editable files beside the EXE, outside PyInstaller's temporary bundle."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return RESOURCE_DIR


BASE_DIR = application_directory()


def initialize_bundled_files() -> None:
    """Seed first-run templates without replacing existing files or user edits."""
    if not getattr(sys, "frozen", False):
        return
    for relative in ("prompts/cover_letter.md", "preferences.example.json"):
        target = BASE_DIR / relative
        if target.exists():
            continue
        content = (RESOURCE_DIR / relative).read_text(encoding="utf-8")
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with target.open("x", encoding="utf-8") as stream:
                stream.write(content)
        except FileExistsError:
            pass  # Another launch created the file first.


class AppSettings(BaseModel):
    model: str = "gpt-5.6"
    approval_policy: ApprovalPolicy = ApprovalPolicy.APPROVE_THEN_SUBMIT
    database_path: str = "data/applications.db"
    agents_session_database_path: str = "data/agent_sessions.db"
    candidate_profile_path: str = "candidate_profile.json"
    preferences_path: str = "preferences.json"
    documents_metadata_path: str = "documents.json"
    documents_root: str = "data/documents"
    cover_letter_prompt_path: str = "prompts/cover_letter.md"
    generated_cover_letters_path: str = "data/cover_letters/generated"
    workflow_knowledge_path: str = "data/workflow_knowledge.json"
    waterlooworks_url: str = ""
    discovery_max_jobs: int = Field(default=25, ge=1, le=200)
    auto_apply_suitable_jobs: bool = True
    computer_width: int | None = Field(default=None, ge=640)
    computer_height: int | None = Field(default=None, ge=480)
    tracing_enabled: bool = True
    trace_include_sensitive_data: bool = False

    def resolve(self, value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else BASE_DIR / path


def load_settings(path: str | Path | None = None) -> AppSettings:
    initialize_bundled_files()
    load_local_environment(BASE_DIR / ".env")
    config_path = Path(path) if path else BASE_DIR / "app_config.json"
    raw = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
    values = {key: value for key, value in raw.items() if key in AppSettings.model_fields}
    if os.environ.get("OPENAI_MODEL"):
        values["model"] = os.environ["OPENAI_MODEL"]
    return AppSettings.model_validate(values)


def save_settings(settings: AppSettings, path: str | Path | None = None) -> None:
    config_path = Path(path) if path else BASE_DIR / "app_config.json"
    config_path.write_text(
        json.dumps(settings.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
