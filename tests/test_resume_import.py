from types import SimpleNamespace

import pytest
from agents import AgentOutputSchema

from backend.domain import PersonalInfo
from backend.resume_import import (
    ResumeAutofillResult,
    ResumeAutofillService,
    ResumeImportError,
    ResumePreferenceSuggestions,
)


def test_resume_agent_sends_file_input_and_returns_structured_result(tmp_path, monkeypatch):
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4\nexample")
    expected = ResumeAutofillResult(
        personal_info=PersonalInfo(
            full_name="Alex Example",
            email="alex@example.com",
        ),
        skills=["Python", "Robotics"],
        preference_suggestions=ResumePreferenceSuggestions(
            preferred_role_keywords=["robotics", "software"]
        ),
    )
    captured = {}

    def fake_run_sync(agent, input_value, **kwargs):
        captured["agent"] = agent
        captured["input"] = input_value
        captured["kwargs"] = kwargs
        return SimpleNamespace(final_output=expected)

    monkeypatch.setattr("backend.resume_import.Runner.run_sync", fake_run_sync)

    result = ResumeAutofillService("gpt-5.6-luna").extract(resume)

    file_item = captured["input"][0]["content"][0]
    assert file_item["type"] == "input_file"
    assert file_item["filename"] == "resume.pdf"
    assert file_item["file_data"].startswith("data:application/pdf;base64,")
    assert captured["kwargs"]["max_turns"] == 1
    assert captured["agent"].model_settings.store is False
    assert captured["agent"].model_settings.reasoning.effort == "none"
    assert captured["agent"].model_settings.verbosity == "low"
    assert result.source_filename == "resume.pdf"
    assert result.personal_info.full_name == "Alex Example"
    assert result.skills == ["Python", "Robotics"]


def test_resume_agent_rejects_unsupported_files(tmp_path):
    resume = tmp_path / "resume.exe"
    resume.write_bytes(b"not a document")

    with pytest.raises(ResumeImportError, match="Unsupported resume type"):
        ResumeAutofillService("gpt-5.6-luna").extract(resume)


def test_resume_agent_output_supports_strict_json_schema():
    schema = AgentOutputSchema(ResumeAutofillResult)

    assert schema.is_strict_json_schema() is True
    assert schema.json_schema()["additionalProperties"] is False
