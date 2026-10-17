from pathlib import Path

from backend import settings


def test_frozen_app_uses_executable_folder_instead_of_bundle_or_working_directory(
    tmp_path, monkeypatch
):
    install = tmp_path / "Application Assistant"
    install.mkdir()
    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    monkeypatch.setattr(settings.sys, "frozen", True, raising=False)
    monkeypatch.setattr(settings.sys, "executable", str(install / "Application Assistant.exe"))
    assert settings.application_directory() == install


def test_packaged_settings_preserve_local_data_and_seed_prompt_once(tmp_path, monkeypatch):
    install = tmp_path / "install"
    bundle = tmp_path / "temporary-bundle"
    install.mkdir()
    (bundle / "prompts").mkdir(parents=True)
    (bundle / "prompts" / "cover_letter.md").write_text("Default prompt", encoding="utf-8")
    (bundle / "preferences.example.json").write_text("{}", encoding="utf-8")
    config = install / "app_config.json"
    config.write_text('{"model": "existing-model", "database_path": "data/existing.db"}')
    (install / ".env").write_text("OPENAI_API_KEY=packaging-test-key\n")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.setattr(settings.sys, "frozen", True, raising=False)
    monkeypatch.setattr(settings, "BASE_DIR", install)
    monkeypatch.setattr(settings, "RESOURCE_DIR", bundle)
    monkeypatch.chdir(tmp_path)

    loaded = settings.load_settings()
    assert loaded.model == "existing-model"
    assert loaded.resolve(loaded.database_path) == install / "data" / "existing.db"
    assert settings.os.environ["OPENAI_API_KEY"] == "packaging-test-key"
    prompt = loaded.resolve(loaded.cover_letter_prompt_path)
    assert prompt.read_text(encoding="utf-8") == "Default prompt"
    assert (install / "preferences.example.json").read_text(encoding="utf-8") == "{}"
    prompt.write_text("My edited prompt", encoding="utf-8")

    settings.load_settings()
    assert prompt.read_text(encoding="utf-8") == "My edited prompt"
    settings.save_settings(loaded)
    assert settings.load_settings().model == "existing-model"
    assert not (tmp_path / "app_config.json").exists()
    assert not (bundle / "app_config.json").exists()


def test_source_launch_keeps_project_directory(monkeypatch):
    monkeypatch.delattr(settings.sys, "frozen", raising=False)
    assert settings.application_directory() == Path(settings.__file__).resolve().parent.parent
