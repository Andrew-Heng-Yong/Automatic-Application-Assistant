from __future__ import annotations

import pytest

from backend.secrets import SecretSettingsError, current_api_key, save_api_key


def test_api_key_is_saved_locally_loaded_and_other_settings_are_preserved(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    path = tmp_path / ".env"
    path.write_text("OTHER_SETTING=keep\n", encoding="utf-8")
    save_api_key(path, "test-secret-key")
    assert "OTHER_SETTING=keep" in path.read_text(encoding="utf-8")
    assert "OPENAI_API_KEY=test-secret-key" in path.read_text(encoding="utf-8")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    assert current_api_key(path) == "test-secret-key"


def test_api_key_rejects_line_injection(tmp_path):
    with pytest.raises(SecretSettingsError):
        save_api_key(tmp_path / ".env", "key\nSECOND_SECRET=bad")
