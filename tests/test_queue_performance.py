import asyncio
import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest
from agents.models.default_models import get_default_model_settings
from agents.tool_context import ToolContext

from backend.agents.orchestrator import JobApplicationSystem, RunUpdate
from backend.computer import RecordingComputer
from backend.domain import (
    ApplicationDecision,
    ApplicationStatus,
    ApprovalPolicy,
    CandidateProfile,
    DocumentSelection,
    JobAnalysis,
    JobCreate,
    JobPreferences,
)
from backend.matching import evaluate_job
from backend.preferences import save_preferences
from backend.profile import save_profile
from backend.repository import ApplicationRepository
from backend.settings import AppSettings


@pytest.fixture
def system(tmp_path):
    settings = AppSettings(
        model="gpt-5.6-luna",
        database_path=str(tmp_path / "jobs.db"),
        agents_session_database_path=str(tmp_path / "sessions.db"),
        candidate_profile_path=str(tmp_path / "profile.json"),
        preferences_path=str(tmp_path / "preferences.json"),
        workflow_knowledge_path=str(tmp_path / "workflow.json"),
        tracing_enabled=False,
    )
    save_preferences(JobPreferences(), settings.preferences_path)
    return JobApplicationSystem(settings, computer_factory=RecordingComputer)


def add_job(system, **overrides):
    return system.repository.add_job(
        JobCreate.model_validate(
            {"employer": "Example", "title": "Developer", "posting_text": "Python", **overrides}
        )
    )[0]


def authorize(system, job):
    system.repository.save_analysis(job.id, JobAnalysis(overall_match=80, recommendation="REVIEW"))
    system.repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT)


async def invoke(agent, name, arguments):
    tool = next(item for item in agent.tools if getattr(item, "name", "") == name)
    params = json.dumps(arguments)
    context = ToolContext(context=None, tool_name=name, tool_call_id="test", tool_arguments=params)
    return await tool.on_invoke_tool(context, params)


@pytest.mark.parametrize(
    ("job_fields", "preferences"),
    [
        ({"title": "Sales Associate"}, {"excluded_role_keywords": ["sales"]}),
        ({"location": "Vancouver"}, {"excluded_locations": ["Vancouver"]}),
        ({"work_term": "8 months"}, {"allowed_work_term_months": [4]}),
        ({"location": "Calgary"}, {"allowed_locations": ["Ontario"]}),
    ],
)
def test_existing_hard_filters_skip_ai_analysis(system, monkeypatch, job_fields, preferences):
    save_preferences(JobPreferences(**preferences), system.settings.preferences_path)
    job = add_job(system, **job_fields)

    async def unexpected_run(*args, **kwargs):
        pytest.fail("A deterministic exclusion should not spend an AI request")

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", unexpected_run)
    result = asyncio.run(system.analyze_job(job.id))
    assert result.hard_filter_reasons
    assert result.recommendation == "FILTERED_OUT"
    assert system.repository.get_job(job.id).analysis == result


def test_low_preliminary_score_still_receives_ai_analysis(system, monkeypatch):
    profile = CandidateProfile.model_validate({"facts": {"skills": ["Python"]}})
    preferences = JobPreferences(
        preferred_role_keywords=["developer"],
        preferred_locations=["Ontario"],
        auto_skip_below=70,
    )
    save_profile(profile, system.settings.candidate_profile_path)
    save_preferences(preferences, system.settings.preferences_path)
    job = add_job(system, location="Ontario")
    preliminary = evaluate_job(job, profile, preferences)
    assert preliminary.recommendation == "FILTERED_OUT"
    assert not preliminary.hard_filter_reasons
    calls = []

    async def fake_run(*args, **kwargs):
        calls.append(args)
        return SimpleNamespace(
            final_output_as=lambda _: JobAnalysis(overall_match=80, required_skills=["Python"])
        )

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    result = asyncio.run(system.analyze_job(job.id))
    assert len(calls) == 1
    assert result.recommendation == "REVIEW"
    assert result.matched_skills == ["Python"]


@pytest.mark.parametrize("recovery", [False, True])
def test_application_receives_current_startup_records_in_first_request(
    system, monkeypatch, recovery
):
    job = add_job(system)
    authorize(system, job)
    save_profile(
        CandidateProfile.model_validate({"facts": {"skills": ["Python"]}}),
        system.settings.candidate_profile_path,
    )
    system.repository.save_run_state(job.id, "saved-conversation-must-not-be-inlined", None)

    async def prepare(job_id):
        system.repository.save_document_selection(
            job_id, DocumentSelection(resume_id="chosen-resume", resume_path="resume.pdf")
        )
        system.repository.save_uploaded_mapping(job_id, "resume.pdf", "Visible Resume Name")

    async def fake_run(agent, input_text, **kwargs):
        payload = json.loads(input_text)
        assert payload["candidate_profile"]["facts"]["skills"] == ["Python"]
        assert "application_workflow" in payload
        authorized = payload["authorized_application"]
        assert authorized["job"]["id"] == job.id
        assert authorized["job"]["status"] == "APPLYING"
        application = authorized["application"]
        assert application["selected_documents"]["resume_id"] == "chosen-resume"
        assert application["uploaded_document_mappings"]["resume.pdf"] == "Visible Resume Name"
        assert application["approval_policy"] == "APPROVE_THEN_SUBMIT"
        assert "agent_state" not in application
        assert "saved-conversation-must-not-be-inlined" not in input_text
        if recovery:
            assert "Never submit twice" in payload["instruction"]
        else:
            assert application["progress"]["application_started"]["state"] == "in_progress"
        return object()

    monkeypatch.setattr(system, "_prepare_materials", prepare)
    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    monkeypatch.setattr(
        system, "_handle_result", lambda *_: RunUpdate(job.id, ApplicationStatus.APPLYING, "test")
    )
    if recovery:
        asyncio.run(prepare(job.id))
        system.repository.transition(job.id, ApplicationStatus.PREPARING)
        system.repository.transition(job.id, ApplicationStatus.APPLYING)
        system.repository.transition(job.id, ApplicationStatus.FAILED)
        asyncio.run(system.retry_application(job.id))
    else:
        asyncio.run(system.start_application(job.id))


def test_batch_screening_preserves_question_mapping_and_approved_only_lookup(system):
    job = add_job(system)
    authorize(system, job)
    profile = CandidateProfile.model_validate(
        {
            "facts": {
                "screening_answers": [
                    {"question": "Are you available for four months?", "answer": True},
                    {"question": "Do you own a car?", "answer": "No", "approved": False},
                ]
            }
        }
    )
    save_profile(profile, system.settings.candidate_profile_path)
    agent = system._build_manager(job.id)
    questions = [
        " Are you available for FOUR months? ",
        "Do you own a car?",
        "Are you available for eight months?",
    ]
    result = json.loads(
        asyncio.run(invoke(agent, "lookup_screening_answers", {"questions": questions}))
    )
    assert [item["index"] for item in result["results"]] == [0, 1, 2]
    assert [item["requested_question"] for item in result["results"]] == questions
    assert [item["found"] for item in result["results"]] == [True, False, False]
    assert result["results"][0]["answer"] is True
    assert all("answer" not in item for item in result["results"][1:])
    # A user-approved update is picked up on the next batch, without rebuilding the agent.
    profile.facts.screening_answers[1].approved = True
    save_profile(profile, system.settings.candidate_profile_path)
    refreshed = json.loads(
        asyncio.run(invoke(agent, "lookup_screening_answers", {"questions": [questions[1]]}))
    )
    assert refreshed["results"][0]["answer"] == "No"


@pytest.mark.parametrize("model", ["gpt-5.6-luna", "gpt-5.4-pro", "gpt-4.1"])
def test_computer_agents_preserve_model_defaults_and_serial_actions(system, monkeypatch, model):
    system.settings.model = model
    expected = get_default_model_settings(model)
    job = add_job(system)
    authorize(system, job)

    def check(agent):
        assert agent.model_settings.parallel_tool_calls is False
        assert agent.model_settings.reasoning == expected.reasoning
        assert agent.model_settings.verbosity == expected.verbosity

    check(system._build_manager(job.id))

    async def fake_run(agent, *_args, **_kwargs):
        check(agent)
        await invoke(agent, "finish_discovery", {})
        return object()

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    asyncio.run(system.discover_jobs())


def test_discovery_indexes_processed_jobs_once_and_keeps_identity_rules(system, monkeypatch):
    job = add_job(system, waterlooworks_id="100")
    system.repository.save_analysis(job.id, JobAnalysis(overall_match=80, recommendation="REVIEW"))
    system.repository.decide(job.id, ApplicationDecision.SKIP, ApprovalPolicy.APPROVE_THEN_SUBMIT)
    original = system.repository.processed_job_identifiers
    loads = []

    def identifiers():
        loads.append(True)
        return original()

    monkeypatch.setattr(system.repository, "processed_job_identifiers", identifiers)
    monkeypatch.setattr(
        system.repository, "list_jobs", lambda: pytest.fail("Discovery must not load full postings")
    )

    async def fake_run(agent, input_text, **kwargs):
        assert "Already processed listings" not in input_text
        for _ in range(2):
            output = json.loads(
                await invoke(
                    agent,
                    "screen_visible_job_titles",
                    {
                        "listings": [
                            {"title": "Changed title", "waterlooworks_id": "100"},
                            {"title": "developer", "employer": "EXAMPLE"},
                            {
                                "title": "Developer",
                                "employer": "Example",
                                "waterlooworks_id": "200",
                            },
                        ]
                    },
                )
            )
            assert [item["decision"] for item in output["results"]] == ["SKIP", "SKIP", "OPEN"]
        await invoke(agent, "finish_discovery", {})
        return object()

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    asyncio.run(system.discover_jobs())
    assert len(loads) == 1


def test_queue_load_uses_one_query_and_preserves_unstarted_jobs_and_document_labels(
    system, monkeypatch
):
    started = add_job(system, title="Started")
    authorize(system, started)
    selection = DocumentSelection(resume_id="resume", supporting_document_ids=["transcript"])
    system.repository.save_document_selection(started.id, selection)
    system.repository.save_run_state(started.id, "large-state" * 100_000, None)
    unstarted = add_job(system, title="Unstarted")
    statements = []
    original = system.repository.connect

    @contextmanager
    def connect():
        with original() as db:
            db.set_trace_callback(statements.append)
            yield db

    monkeypatch.setattr(system.repository, "connect", connect)
    rows = system.repository.list_queue_jobs()
    assert [job.id for job, _ in rows] == [unstarted.id, started.id]
    assert rows[0][1] == {}
    assert rows[1][1] == selection.model_dump(mode="json")
    selects = [sql for sql in statements if sql.startswith("SELECT")]
    assert len(selects) == 1
    assert "agent_state" not in selects[0]
    restored = ApplicationRepository(system.repository.path)
    assert restored.application(started.id)["agent_state"] == "large-state" * 100_000
    summary = restored.application(started.id, include_agent_state=False)
    full = restored.application(started.id)
    full.pop("agent_state")
    assert summary == full
