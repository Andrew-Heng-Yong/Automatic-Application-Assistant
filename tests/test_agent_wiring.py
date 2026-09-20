import asyncio
import json
from types import SimpleNamespace

from agents import ComputerTool

from backend.agents.orchestrator import JobApplicationSystem
from backend.computer import RecordingComputer
from backend.domain import (
    ApplicationDecision,
    ApprovalPolicy,
    CandidateProfile,
    JobAnalysis,
    JobCreate,
    JobPreferences,
    MatchEvidence,
)
from backend.preferences import save_preferences
from backend.profile import save_profile
from backend.repository import ApplicationRepository
from backend.settings import AppSettings


def test_manager_uses_computer_tool_as_sole_ui_tool_and_keeps_approval_gate(tmp_path):
    repository = ApplicationRepository(tmp_path / "applications.db")
    job, _ = repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Python")
    )
    repository.save_analysis(job.id, JobAnalysis(overall_match=80, recommendation="REVIEW"))
    repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT)
    settings = AppSettings(
        database_path=str(tmp_path / "applications.db"),
        agents_session_database_path=str(tmp_path / "sessions.db"),
        candidate_profile_path=str(tmp_path / "candidate_profile.json"),
    )
    manager = JobApplicationSystem(
        settings, repository, computer_factory=RecordingComputer
    )._build_manager(job.id)
    assert sum(isinstance(item, ComputerTool) for item in manager.tools) == 1
    tools = {item.name: item for item in manager.tools if not isinstance(item, ComputerTool)}
    assert {
        "open_application",
        "click_reference_image",
        "fill_focused_field",
    }.isdisjoint(tools)
    assert {
        "read_candidate_profile",
        "read_authorized_application",
        "read_application_workflow",
        "view_workflow_example",
        "lookup_screening_answer",
        "request_user_input",
        "request_user_intervention",
        "request_final_submission",
        "record_submission_result",
        "record_waterlooworks_document_mapping",
    } <= tools.keys()
    assert callable(tools["request_final_submission"].needs_approval)
    assert asyncio.run(tools["request_final_submission"].needs_approval(None, {}, "call-1")) is True
    assert tools["request_user_input"].needs_approval is True
    assert "click the visible text of its mapped" in manager.instructions
    assert "Do not click the empty radio circle or Quick View" in manager.instructions
    assert "click the exact visible option row" in manager.instructions
    assert "Do not type the option, use keyboard selection" in manager.instructions


def test_apply_authorizes_submission_policy_skips_second_approval(tmp_path):
    repository = ApplicationRepository(tmp_path / "applications.db")
    job, _ = repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Python")
    )
    repository.save_analysis(job.id, JobAnalysis(overall_match=80, recommendation="REVIEW"))
    repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPLY_AUTHORIZES_SUBMISSION)
    system = JobApplicationSystem(AppSettings(), repository, computer_factory=RecordingComputer)
    manager = system._build_manager(job.id)
    tool = next(
        item for item in manager.tools if getattr(item, "name", "") == "request_final_submission"
    )
    assert asyncio.run(tool.needs_approval(None, {}, "call-1")) is False


def test_discovery_uses_clipboard_capture_instead_of_visual_transcription(tmp_path, monkeypatch):
    captured = {}

    async def fake_run(agent, *_args, **_kwargs):
        captured["agent"] = agent
        return SimpleNamespace(to_input_list=lambda: [])

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    system = JobApplicationSystem(
        AppSettings(),
        ApplicationRepository(tmp_path / "applications.db"),
        computer_factory=RecordingComputer,
    )

    outcome = asyncio.run(system.discover_jobs())

    tools = {getattr(item, "name", "") for item in captured["agent"].tools}
    assert "screen_visible_job_titles" in tools
    assert "record_copied_job" in tools
    assert "record_discovered_job" not in tools
    assert outcome.discovered == 0
    assert outcome.title_filtered_out == 0


def test_analysis_receives_one_compact_job_text_payload(tmp_path, monkeypatch):
    repository = ApplicationRepository(tmp_path / "applications.db")
    job, _ = repository.add_job(
        JobCreate(
            employer="Example",
            title="Developer",
            posting_text="Build reliable Python services.",
            source="waterlooworks",
        )
    )
    profile_path = tmp_path / "candidate_profile.json"
    preferences_path = tmp_path / "preferences.json"
    save_profile(
        CandidateProfile.model_validate(
            {
                "facts": {
                    "skills": ["Python"],
                }
            }
        ),
        profile_path,
    )
    save_preferences(JobPreferences(), preferences_path)
    captured = {}

    class FakeResult:
        @staticmethod
        def final_output_as(_output_type):
            return JobAnalysis(overall_match=80, recommendation="REVIEW")

    async def fake_run(_agent, input_text, **_kwargs):
        captured["input"] = input_text
        return FakeResult()

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    system = JobApplicationSystem(
        AppSettings(
            candidate_profile_path=str(profile_path),
            preferences_path=str(preferences_path),
        ),
        repository,
        computer_factory=RecordingComputer,
    )

    asyncio.run(system.analyze_job(job.id))

    payload = json.loads(captured["input"])
    assert payload["job"]["posting_text"] == "Build reliable Python services."
    assert "fingerprint" not in payload["job"]
    assert "discovered_at" not in payload["job"]
    assert "\n" not in captured["input"]


def test_analysis_ignores_out_of_range_model_evidence_paths(tmp_path, monkeypatch):
    repository = ApplicationRepository(tmp_path / "applications.db")
    job, _ = repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Build Python services.")
    )
    profile_path = tmp_path / "candidate_profile.json"
    preferences_path = tmp_path / "preferences.json"
    save_profile(
        CandidateProfile.model_validate({"facts": {"skills": ["Python"]}}), profile_path
    )
    save_preferences(JobPreferences(), preferences_path)

    class FakeResult:
        @staticmethod
        def final_output_as(_output_type):
            return JobAnalysis(
                overall_match=80,
                recommendation="REVIEW",
                required_skills=["Python"],
                evidence=[
                    MatchEvidence(
                        requirement="Python",
                        assessment="MATCH",
                        evidence=["Claimed project technology"],
                        profile_paths=["facts.projects[0].technologies[8]"],
                    )
                ],
            )

    async def fake_run(*_args, **_kwargs):
        return FakeResult()

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    system = JobApplicationSystem(
        AppSettings(
            candidate_profile_path=str(profile_path),
            preferences_path=str(preferences_path),
        ),
        repository,
        computer_factory=RecordingComputer,
    )

    analysis = asyncio.run(system.analyze_job(job.id))

    assert analysis.recommendation == "REVIEW"
    assert analysis.matched_skills == ["Python"]
    assert analysis.evidence[0].profile_paths == ["facts.skills[0]"]
