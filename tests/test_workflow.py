from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from agents import SQLiteSession

from backend.agents.orchestrator import JobApplicationSystem
from backend.computer import RecordingComputer
from backend.domain import (
    ApplicationDecision,
    ApplicationStatus,
    ApprovalPolicy,
    CandidateProfile,
    DocumentSelection,
    JobAnalysis,
    JobCreate,
    PendingQuestion,
    QuestionKind,
)
from backend.profile import load_profile, save_profile
from backend.repository import ApplicationRepository
from backend.settings import AppSettings


def test_mocked_computer_workflow_reaches_confirmed_submission(tmp_path):
    repository = ApplicationRepository(tmp_path / "applications.db")
    job, _ = repository.add_job(
        JobCreate(
            employer="Example",
            title="Developer",
            posting_text="Python",
            cover_letter_required=True,
        )
    )
    repository.save_analysis(job.id, JobAnalysis(overall_match=85, recommendation="REVIEW"))
    repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT)
    repository.transition(job.id, ApplicationStatus.PREPARING)
    repository.save_document_selection(
        job.id,
        DocumentSelection(resume_id="software", resume_path="C:/private/software.pdf"),
    )
    repository.save_cover_letter(
        job.id,
        "C:/private/generated/example.pdf",
        "Factual letter",
        [{"profile_path": "facts.skills[0]", "value": "Python"}],
    )
    repository.transition(job.id, ApplicationStatus.APPLYING)

    computer = RecordingComputer()
    computer.screenshot()
    computer.click(100, 200, "left")
    repository.update_progress(job.id, "application_fields_completed", "complete")
    repository.transition(job.id, ApplicationStatus.READY_TO_SUBMIT)
    repository.transition(job.id, ApplicationStatus.SUBMITTING)
    computer.click(300, 400, "left")
    repository.transition(job.id, ApplicationStatus.SUBMITTED, {"confirmation": "visible"})

    restored = ApplicationRepository(repository.path)
    assert restored.get_job(job.id).status == ApplicationStatus.SUBMITTED
    assert restored.application(job.id)["generated_cover_letter_path"].endswith("example.pdf")
    assert [action["action"] for action in computer.actions] == ["screenshot", "click", "click"]


def test_skip_never_constructs_or_runs_computer(tmp_path):
    repository = ApplicationRepository(tmp_path / "applications.db")
    job, _ = repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Python")
    )
    created = 0

    def computer_factory():
        nonlocal created
        created += 1
        return RecordingComputer()

    system = JobApplicationSystem(AppSettings(), repository, computer_factory=computer_factory)
    system.skip(job.id)
    assert repository.get_job(job.id).status == ApplicationStatus.SKIPPED
    assert created == 0


def test_delete_job_clears_its_agent_session(tmp_path):
    repository = ApplicationRepository(tmp_path / "applications.db")
    job, _ = repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Python")
    )
    session_path = tmp_path / "agent_sessions.db"
    session = SQLiteSession(f"application-{job.id}", str(session_path))
    asyncio.run(session.add_items([{"role": "user", "content": "temporary answer"}]))
    session.close()
    system = JobApplicationSystem(
        AppSettings(agents_session_database_path=str(session_path)), repository
    )

    system.delete_job_sync(job.id)

    with pytest.raises(KeyError):
        repository.get_job(job.id)
    restored_session = SQLiteSession(f"application-{job.id}", str(session_path))
    assert asyncio.run(restored_session.get_items()) == []
    restored_session.close()


def test_clear_all_jobs_clears_job_sessions_and_stopped_workflow(tmp_path):
    settings = AppSettings(
        database_path=str(tmp_path / "applications.db"),
        agents_session_database_path=str(tmp_path / "sessions.db"),
    )

    def no_computer():
        pytest.fail("Clearing local jobs must not operate the computer")

    system = JobApplicationSystem(settings, computer_factory=no_computer)
    jobs = [
        system.repository.add_job(
            JobCreate(employer="Example", title=f"Developer {number}", posting_text="Python")
        )[0]
        for number in range(2)
    ]
    for job in jobs:
        session = system._session(job.id)
        asyncio.run(session.add_items([{"role": "user", "content": "saved job history"}]))
        session.close()
    unrelated = SQLiteSession("unrelated-session", settings.agents_session_database_path)
    asyncio.run(unrelated.add_items([{"role": "user", "content": "keep this history"}]))
    system.repository.save_workflow({"active": True, "current_job_id": jobs[0].id})
    system._current_job_id = jobs[0].id

    assert system.clear_all_jobs_sync() == 2

    assert system.repository.workflow() == {}
    assert system.repository.list_jobs() == []
    assert system._current_job_id == ""
    for job in jobs:
        session = system._session(job.id)
        assert asyncio.run(session.get_items()) == []
        session.close()
    assert asyncio.run(unrelated.get_items()) == [{"role": "user", "content": "keep this history"}]
    unrelated.close()


def test_clear_jobs_keeps_records_if_session_cleanup_fails(tmp_path, monkeypatch):
    system = JobApplicationSystem(AppSettings(database_path=str(tmp_path / "applications.db")))
    job, _ = system.repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Python")
    )
    system.repository.save_workflow({"active": True, "current_job_id": job.id})

    def fail_session(_job_id):
        raise OSError("Session database unavailable")

    monkeypatch.setattr(system, "_session", fail_session)
    with pytest.raises(OSError, match="unavailable"):
        system.clear_all_jobs_sync()
    assert system.repository.get_job(job.id).id == job.id
    assert system.repository.workflow()["current_job_id"] == job.id


def test_captcha_or_mfa_pause_is_persisted(tmp_path):
    repository = ApplicationRepository(tmp_path / "applications.db")
    job, _ = repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Python")
    )
    repository.save_analysis(job.id, JobAnalysis(overall_match=80, recommendation="REVIEW"))
    repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT)
    repository.transition(job.id, ApplicationStatus.PREPARING)
    repository.transition(job.id, ApplicationStatus.APPLYING)
    repository.transition(job.id, ApplicationStatus.WAITING_FOR_USER)
    pending = PendingQuestion(
        kind=QuestionKind.USER_INTERVENTION,
        tool_name="request_user_intervention",
        question="MFA must be completed by the user.",
        field_type="intervention",
    )
    repository.save_run_state(job.id, "{}", pending, version="test")
    restored = ApplicationRepository(repository.path).application(job.id)
    assert restored["pending_question"]["kind"] == "USER_INTERVENTION"
    assert "MFA" in restored["pending_question"]["question"]


def test_only_user_input_pauses_are_learned_as_screening_answers(tmp_path):
    profile_path = tmp_path / "candidate_profile.json"
    save_profile(
        CandidateProfile.model_validate({"facts": {"screening_answers": []}}),
        profile_path,
    )
    system = JobApplicationSystem(
        AppSettings(candidate_profile_path=str(profile_path)),
        ApplicationRepository(tmp_path / "applications.db"),
        computer_factory=RecordingComputer,
    )

    learned = system._learn_pending_answer(
        {
            "kind": QuestionKind.USER_INPUT.value,
            "tool_name": "request_user_input",
            "question": "Are you willing to relocate?",
        },
        "Yes",
    )
    intervention_learned = system._learn_pending_answer(
        {
            "kind": QuestionKind.USER_INTERVENTION.value,
            "tool_name": "request_user_intervention",
            "question": "Complete MFA",
        },
        "Done",
    )

    answers = load_profile(profile_path).facts.screening_answers
    assert learned is True
    assert intervention_learned is False
    assert answers[-1].question == "Are you willing to relocate?"
    assert answers[-1].answer == "Yes"
    assert answers[-1].learned is True
    assert all(item.question != "Complete MFA" for item in answers)


def test_resume_awaits_state_restoration_and_learns_the_supplied_answer(tmp_path, monkeypatch):
    repository = ApplicationRepository(tmp_path / "applications.db")
    job, _ = repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Python")
    )
    repository.save_analysis(job.id, JobAnalysis(overall_match=80, recommendation="REVIEW"))
    repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT)
    repository.transition(job.id, ApplicationStatus.PREPARING)
    repository.transition(job.id, ApplicationStatus.APPLYING)
    repository.transition(job.id, ApplicationStatus.WAITING_FOR_USER)
    pending = PendingQuestion(
        kind=QuestionKind.USER_INPUT,
        tool_name="request_user_input",
        question="Are you willing to relocate?",
        field_type="text",
    )
    profile_path = tmp_path / "candidate_profile.json"
    repository.save_run_state(job.id, '{"saved": true}', pending, version="test-sdk")
    repository.transition(job.id, ApplicationStatus.FAILED)
    system = JobApplicationSystem(
        AppSettings(
            candidate_profile_path=str(profile_path),
            agents_session_database_path=str(tmp_path / "sessions.db"),
        ),
        repository,
        computer_factory=RecordingComputer,
    )
    monkeypatch.setattr(system, "_sdk_version", lambda: "test-sdk")

    interruption = SimpleNamespace(name="request_user_input")

    class RestoredState:
        def __init__(self):
            self.inputs = []
            self.rejections = []

        def add_input(self, value):
            self.inputs.append(value)

        def get_interruptions(self):
            return [interruption]

        def reject(self, item, *, rejection_message):
            self.rejections.append((item, rejection_message))

    restored = RestoredState()
    restoration_was_awaited = False

    async def restore_state(*_args, **_kwargs):
        nonlocal restoration_was_awaited
        await asyncio.sleep(0)
        restoration_was_awaited = True
        return restored

    async def run_resumed(*_args, **_kwargs):
        return object()

    monkeypatch.setattr("backend.agents.orchestrator.RunState.from_json", restore_state)
    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", run_resumed)
    monkeypatch.setattr(
        system,
        "_handle_result",
        lambda job_id, _result: SimpleNamespace(job_id=job_id, message="resumed"),
    )

    result = asyncio.run(system.resume_application(job.id, response="Yes"))

    assert restoration_was_awaited is True
    assert result.job_id == job.id
    assert restored.rejections
    assert restored.inputs[-1] == "Human response: Yes"
    learned = load_profile(profile_path).facts.screening_answers[-1]
    assert learned.question == "Are you willing to relocate?"
    assert learned.answer == "Yes"
    assert learned.learned is True
