import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from agents.tool_context import ToolContext

from backend.agents.control import AgentControl, AgentStoppedError, ControlHooks, ControlledComputer
from backend.agents.orchestrator import (
    JobApplicationSystem,
    RunUpdate,
    _repair_saved_computer_calls,
)
from backend.computer import RecordingComputer
from backend.domain import (
    ApplicationDecision,
    ApplicationOutcome,
    ApplicationStatus,
    ApprovalPolicy,
    DiscoveryOutcome,
    DocumentSelection,
    JobAnalysis,
    JobCreate,
    JobPreferences,
    PendingQuestion,
    QuestionKind,
)
from backend.matching import ANALYSIS_VERSION
from backend.preferences import save_preferences
from backend.repository import ApplicationRepository
from backend.settings import AppSettings


@pytest.fixture
def system(tmp_path):
    settings = AppSettings(
        database_path=str(tmp_path / "applications.db"),
        agents_session_database_path=str(tmp_path / "sessions.db"),
        preferences_path=str(tmp_path / "preferences.json"),
        auto_apply_suitable_jobs=False,
    )
    save_preferences(JobPreferences(), settings.preferences_path)
    return JobApplicationSystem(settings, computer_factory=RecordingComputer)


def add_job(system, number="1"):
    return system.repository.add_job(
        JobCreate(
            waterlooworks_id=number,
            employer="Example",
            title=f"Software Developer {number}",
            posting_text="Python software",
        )
    )[0]


def mark_review(system, job):
    system.repository.save_analysis(job.id, JobAnalysis(recommendation="REVIEW", overall_match=90))


def mark_submitting(system, job):
    mark_review(system, job)
    system.repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT)
    for status in (
        ApplicationStatus.PREPARING,
        ApplicationStatus.APPLYING,
        ApplicationStatus.SUBMITTING,
    ):
        system.repository.transition(job.id, status)


def test_review_job_blocks_discovery_and_survives_restart(system, monkeypatch):
    job = add_job(system)
    mark_review(system, job)

    async def forbidden_discovery():
        pytest.fail("Discovery must not run while a current job is unfinished")

    monkeypatch.setattr(system, "discover_jobs", forbidden_discovery)
    update = asyncio.run(system.run_workflow())
    assert update.job_id == job.id
    assert update.status == ApplicationStatus.REVIEW

    restored = JobApplicationSystem(system.settings, computer_factory=RecordingComputer)
    monkeypatch.setattr(restored, "discover_jobs", forbidden_discovery)
    assert asyncio.run(restored.run_workflow()).job_id == job.id
    other = add_job(system, "2")
    with pytest.raises(ValueError, match="current workflow"):
        asyncio.run(restored.analyze_job(other.id))


def test_filtered_job_advances_but_review_job_stops_queue(system, monkeypatch):
    first = add_job(system)
    second = add_job(system, "2")
    analyzed = []

    async def analyze(job_id):
        analyzed.append(job_id)
        analysis = JobAnalysis(
            analysis_version=ANALYSIS_VERSION,
            overall_match=50,
            recommendation="FILTERED_OUT" if job_id == first.id else "REVIEW",
        )
        system.repository.save_analysis(job_id, analysis)
        return analysis

    monkeypatch.setattr(system, "analyze_job", analyze)
    update = asyncio.run(system.run_workflow())
    assert analyzed == [first.id, second.id]
    assert update.job_id == second.id
    assert system.repository.workflow()["current_job_id"] == second.id


def test_passing_analysis_starts_application_before_scanning_another_job(system, monkeypatch):
    system.settings.auto_apply_suitable_jobs = True
    job = add_job(system)
    calls = []

    async def analyze(job_id):
        calls.append("analyze")
        system.repository.save_analysis(
            job_id,
            JobAnalysis(
                analysis_version=ANALYSIS_VERSION,
                overall_match=75,
                recommendation="REVIEW",
            ),
        )
        return system.repository.get_job(job_id).analysis

    async def authorize(job_id, policy, *, automatic):
        assert automatic is True
        calls.append(("prepare", job_id, policy))
        return RunUpdate(job_id, ApplicationStatus.APPLYING, "Application started")

    async def forbidden_discovery():
        pytest.fail("A passing job must be applied to before discovering another listing")

    monkeypatch.setattr(system, "analyze_job", analyze)
    monkeypatch.setattr(system, "authorize_and_start", authorize)
    monkeypatch.setattr(system, "discover_jobs", forbidden_discovery)

    update = asyncio.run(system.run_workflow(ApprovalPolicy.APPROVE_THEN_SUBMIT))

    assert update.job_id == job.id
    assert calls == [
        "analyze",
        ("prepare", job.id, ApprovalPolicy.APPROVE_THEN_SUBMIT),
    ]


def test_active_queue_adopts_auto_submission_and_approves_pending_final_step(
    system, monkeypatch
):
    job = add_job(system)
    mark_review(system, job)
    system.repository.decide(
        job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT
    )
    for status in (
        ApplicationStatus.PREPARING,
        ApplicationStatus.APPLYING,
        ApplicationStatus.READY_TO_SUBMIT,
    ):
        system.repository.transition(job.id, status)
    question = PendingQuestion(
        kind=QuestionKind.SUBMISSION_APPROVAL_REQUIRED,
        tool_name="request_final_submission",
        question="Approve final submission?",
    )
    system.repository.save_run_state(job.id, "saved SDK state", question)
    system.repository.save_workflow(
        {
            "active": True,
            "current_job_id": job.id,
            "policy": ApprovalPolicy.APPROVE_THEN_SUBMIT.value,
            "remaining": 1,
        }
    )
    resumed = []

    async def resume(job_id, *, response="", approve=True):
        resumed.append((job_id, response, approve))
        for status in (
            ApplicationStatus.APPLYING,
            ApplicationStatus.SUBMITTING,
            ApplicationStatus.SUBMITTED,
        ):
            system.repository.transition(job_id, status)
        return RunUpdate(job_id, ApplicationStatus.SUBMITTED, "Submitted")

    monkeypatch.setattr(system, "resume_application", resume)

    asyncio.run(system.run_workflow(ApprovalPolicy.APPLY_AUTHORIZES_SUBMISSION))

    assert resumed == [(job.id, "", True)]
    assert (
        system.repository.workflow()["policy"]
        == ApprovalPolicy.APPLY_AUTHORIZES_SUBMISSION.value
    )


def test_saved_computer_calls_are_repaired_for_sdk_resume():
    state = {
        "model_responses": [
            {
                "output": [
                    {"type": "computer_call", "id": "one"},
                    {
                        "type": "computer_call",
                        "id": "two",
                        "pending_safety_checks": [{"id": "check"}],
                    },
                ]
            }
        ]
    }

    assert _repair_saved_computer_calls(state) == 1
    assert state["model_responses"][0]["output"][0]["pending_safety_checks"] == []
    assert _repair_saved_computer_calls(state) == 0


def test_jobs_rejected_by_old_analysis_rules_are_reanalyzed_once(system, monkeypatch):
    job = add_job(system)
    system.repository.save_analysis(
        job.id,
        JobAnalysis(
            analysis_version=1,
            overall_match=32,
            recommendation="FILTERED_OUT",
            reasons=["Skills score 0/100 from documented candidate facts."],
        ),
    )
    analyzed = []

    async def analyze(job_id):
        analyzed.append(job_id)
        system.repository.save_analysis(
            job_id,
            JobAnalysis(
                analysis_version=ANALYSIS_VERSION,
                overall_match=75,
                recommendation="REVIEW",
            ),
        )
        return system.repository.get_job(job_id).analysis

    async def forbidden_discovery():
        pytest.fail("The stale local job should be reanalyzed before discovery")

    monkeypatch.setattr(system, "analyze_job", analyze)
    monkeypatch.setattr(system, "discover_jobs", forbidden_discovery)

    update = asyncio.run(system.run_workflow())

    assert analyzed == [job.id]
    assert update.job_id == job.id
    assert update.status == ApplicationStatus.REVIEW


def test_only_confirmed_submission_allows_next_job(system, monkeypatch):
    first = add_job(system)
    mark_submitting(system, first)
    second = add_job(system, "2")
    mark_review(system, second)
    asyncio.run(system.run_workflow())
    update = RunUpdate(first.id, ApplicationStatus.SUBMITTED, "Model claimed success")

    # Even an incorrect return value cannot advance the durable queue.
    assert asyncio.run(system._continue_workflow(update)).job_id == first.id
    assert system.repository.workflow()["current_job_id"] == first.id

    system.repository.transition(
        first.id, ApplicationStatus.SUBMITTED, {"evidence": "Confirmation visible"}
    )
    assert asyncio.run(system._continue_workflow(update)).job_id == second.id


def test_final_output_cannot_invent_submission_confirmation(system):
    job = add_job(system)
    mark_submitting(system, job)
    result = SimpleNamespace(
        interruptions=[],
        final_output_as=lambda _: ApplicationOutcome(status="SUBMITTED", message="Done"),
    )
    with pytest.raises(ValueError, match="unconfirmed"):
        system._handle_result(job.id, result)
    assert system.repository.get_job(job.id).status == ApplicationStatus.SUBMITTING


def test_skipping_failed_application_releases_queue(system):
    first = add_job(system)
    mark_submitting(system, first)
    system.repository.transition(first.id, ApplicationStatus.FAILED)
    second = add_job(system, "2")
    mark_review(system, second)
    assert asyncio.run(system.run_workflow()).job_id == first.id
    system.skip(first.id)
    assert asyncio.run(system.run_workflow()).job_id == second.id
    assert system.repository.application(first.id)["agent_state"] is None


def test_discovery_captures_one_job_and_stops_before_analysis(system, monkeypatch):
    computer = RecordingComputer(
        clipboard_data=(
            "Job Title: Software Developer\nOrganization: Example\nJob ID: 123\n"
            "Job Description: Develop Python software and work with the engineering team."
        )
    )
    system.computer_factory = lambda: computer

    async def fake_run(agent, *_args, **kwargs):
        assert agent.tool_use_behavior(None, []).is_final_output is False
        assert agent.model_settings.parallel_tool_calls is False
        assert kwargs["hooks"] is not None
        capture = next(
            tool for tool in agent.tools if getattr(tool, "name", "") == "record_copied_job"
        )
        params = json.dumps(
            {"employer": "Example", "title": "Software Developer", "location": "", "url": ""}
        )
        context = ToolContext(
            context=None,
            tool_name="record_copied_job",
            tool_call_id="call-1",
            tool_arguments=params,
        )
        await capture.on_invoke_tool(context, params)
        await capture.on_invoke_tool(context, params)
        assert agent.tool_use_behavior(None, []).is_final_output is True
        return object()

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    result = asyncio.run(system.discover_jobs())
    assert result.discovered == 1
    assert result.analyzed == 0
    assert len(system.repository.list_jobs()) == 1
    assert system.repository.get_job(result.job_id).analysis is None
    assert len(computer.actions) == 1  # Only one clipboard read, even if invoked twice.


def test_discovery_blocker_keeps_workflow_active(system, monkeypatch):
    async def blocked():
        return DiscoveryOutcome(message="MFA needs your attention")

    monkeypatch.setattr(system, "discover_jobs", blocked)
    result = asyncio.run(system.run_workflow())
    assert "MFA" in result.message
    assert system.repository.workflow()["active"] is True


def test_failed_capture_logs_reason_and_allows_recopy_in_same_run(system, monkeypatch):
    computer = RecordingComputer(clipboard_data="short")
    system.computer_factory = lambda: computer
    entries = []
    system.control.set_activity_callback(entries.append)

    async def fake_run(agent, *_args, **_kwargs):
        capture = next(
            item for item in agent.tools if getattr(item, "name", "") == "record_copied_job"
        )
        params = json.dumps(
            {"employer": "Example", "title": "Software Developer", "location": "", "url": ""}
        )
        context = ToolContext(
            context=None, tool_name=capture.name, tool_call_id="test", tool_arguments=params
        )
        error = await capture.on_invoke_tool(context, params)
        assert "5 characters" in error
        assert "Ctrl+C again" in error
        assert agent.tool_use_behavior(None, []).is_final_output is False
        computer.clipboard_data = (
            "Job Title: Software Developer\nJob Description: " + "Build reliable software. " * 8
        )
        await capture.on_invoke_tool(context, params)
        assert agent.tool_use_behavior(None, []).is_final_output is True
        return object()

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    outcome = asyncio.run(system.discover_jobs())
    assert outcome.discovered == 1
    assert any("[CAPTURE ERROR] Attempt 1/3" in entry for entry in entries)
    assert not any("Build reliable software" in entry for entry in entries)


def test_repeated_capture_errors_stop_with_actual_failure_reason(system, monkeypatch):
    system.computer_factory = lambda: RecordingComputer(clipboard_data="")

    async def fake_run(agent, *_args, **_kwargs):
        capture = next(
            item for item in agent.tools if getattr(item, "name", "") == "record_copied_job"
        )
        params = json.dumps(
            {"employer": "Example", "title": "Developer", "location": "", "url": ""}
        )
        context = ToolContext(
            context=None, tool_name=capture.name, tool_call_id="test", tool_arguments=params
        )
        for _ in range(3):
            await capture.on_invoke_tool(context, params)
        assert agent.tool_use_behavior(None, []).is_final_output is True
        return object()

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    outcome = asyncio.run(system.discover_jobs())
    assert not outcome.job_id
    assert "0 characters" in outcome.message
    assert "failed three times" in outcome.message


def test_discovery_continues_after_title_skip_summary(system, monkeypatch):
    inputs = []

    async def invoke(agent, name, arguments):
        tool = next(item for item in agent.tools if getattr(item, "name", "") == name)
        params = json.dumps(arguments)
        context = ToolContext(
            context=None, tool_name=name, tool_call_id="test", tool_arguments=params
        )
        return await tool.on_invoke_tool(context, params)

    async def fake_run(agent, input_text, **_kwargs):
        inputs.append(input_text)
        if len(inputs) == 1:
            await invoke(
                agent,
                "screen_visible_job_titles",
                {
                    "listings": [
                        {
                            "title": "Sales assistant",
                            "employer": "Example",
                            "waterlooworks_id": "1",
                        }
                    ]
                },
            )
            return SimpleNamespace(
                to_input_list=lambda: [{"role": "assistant", "content": "Skipped one listing."}]
            )
        assert input_text[0]["content"] == "Skipped one listing."
        assert "Continue from the current browser position" in input_text[-1]["content"]
        await invoke(agent, "finish_discovery", {})
        return object()

    save_preferences(
        JobPreferences(excluded_role_keywords=["sales"]), system.settings.preferences_path
    )
    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    outcome = asyncio.run(system.discover_jobs())
    assert len(inputs) == 2
    assert outcome.exhausted is True
    assert outcome.title_filtered_out == 1
    assert "Reached the end" in outcome.message


def test_visible_applied_checkmark_is_filtered_before_opening(system, monkeypatch):
    async def invoke(agent, name, arguments):
        tool = next(item for item in agent.tools if getattr(item, "name", "") == name)
        params = json.dumps(arguments)
        context = ToolContext(
            context=None, tool_name=name, tool_call_id="test", tool_arguments=params
        )
        return await tool.on_invoke_tool(context, params)

    async def fake_run(agent, *_args, **_kwargs):
        raw_result = await invoke(
            agent,
            "screen_visible_job_titles",
            {
                "listings": [
                    {
                        "title": "Robotics Sensing - Software Developer",
                        "employer": "Example",
                        "waterlooworks_id": "123",
                        "already_applied": True,
                    }
                ]
            },
        )
        result = json.loads(raw_result)
        assert result["results"][0]["decision"] == "SKIP"
        assert "green checkmark" in result["results"][0]["reason"]
        await invoke(agent, "finish_discovery", {})
        return object()

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)

    outcome = asyncio.run(system.discover_jobs())

    assert outcome.exhausted is True
    assert outcome.title_filtered_out == 1


def test_discovery_unproductive_returns_are_bounded_and_actionable(system, monkeypatch):
    calls = []

    async def fake_run(*_args, **_kwargs):
        calls.append(1)
        return SimpleNamespace(to_input_list=lambda: [])

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    outcome = asyncio.run(system.discover_jobs())
    assert len(calls) == 3
    assert outcome.exhausted is False
    assert not outcome.job_id
    assert "Run / Continue" in outcome.message
    assert "completed" not in outcome.message


def test_explicit_discovery_blocker_does_not_auto_retry(system, monkeypatch):
    calls = []

    async def fake_run(agent, *_args, **_kwargs):
        calls.append(1)
        tool = next(
            item for item in agent.tools if getattr(item, "name", "") == "report_discovery_blocker"
        )
        params = json.dumps({"reason": "Login required"})
        context = ToolContext(
            context=None, tool_name=tool.name, tool_call_id="test", tool_arguments=params
        )
        await tool.on_invoke_tool(context, params)
        return object()

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", fake_run)
    outcome = asyncio.run(system.discover_jobs())
    assert len(calls) == 1
    assert "Login required" in outcome.message


def test_exhausted_list_finishes_workflow(system, monkeypatch):
    async def exhausted():
        return DiscoveryOutcome(exhausted=True, message="No more jobs")

    monkeypatch.setattr(system, "discover_jobs", exhausted)
    asyncio.run(system.run_workflow())
    assert system.repository.workflow()["active"] is False


def test_pause_blocks_browser_actions_until_resume():
    control = AgentControl()
    computer = RecordingComputer()
    wrapper = ControlledComputer(computer, control)
    reached = threading.Event()
    control.set_status_callback(lambda _: reached.set())
    control.set_paused(True)
    reached.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(wrapper.click, 1, 2, "left")
        assert reached.wait(2)
        assert computer.actions == []
        assert not work.done()
        control.set_paused(False)
        work.result(timeout=2)
    assert computer.actions[0]["action"] == "click"


def test_stop_unblocks_pause_without_clicking():
    control = AgentControl()
    computer = RecordingComputer()
    wrapper = ControlledComputer(computer, control)
    reached = threading.Event()
    control.set_status_callback(lambda _: reached.set())
    control.set_paused(True)
    reached.clear()
    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(wrapper.click, 1, 2, "left")
        assert reached.wait(2)
        control.request_stop()
        with pytest.raises(AgentStoppedError):
            work.result(timeout=2)
    assert computer.actions == []


def test_stop_cancels_inflight_request_and_retains_current_job(system):
    job = add_job(system)
    mark_submitting(system, job)
    asyncio.run(system.run_workflow())
    entered = threading.Event()

    async def waiting_request():
        entered.set()
        await asyncio.Event().wait()

    with ThreadPoolExecutor(max_workers=1) as pool:
        work = pool.submit(system._run_sync, "Waiting for model", waiting_request())
        assert entered.wait(2)
        system.request_stop()
        with pytest.raises(AgentStoppedError):
            work.result(timeout=2)
    restored = ApplicationRepository(system.repository.path)
    assert restored.workflow()["current_job_id"] == job.id
    assert restored.get_job(job.id).status == ApplicationStatus.FAILED


def test_monitor_status_never_contains_typed_answers():
    control = AgentControl()
    statuses = []
    control.set_status_callback(statuses.append)
    computer = ControlledComputer(RecordingComputer(), control)
    computer.type("private answer")
    assert statuses
    assert all("private answer" not in status for status in statuses)


def test_detailed_activity_omits_model_and_tool_content():
    control = AgentControl()
    entries = []
    control.set_activity_callback(entries.append)
    hooks = ControlHooks(control)
    agent = SimpleNamespace(name="Job analysis")
    tool = SimpleNamespace(name="lookup_screening_answer")

    async def run():
        await hooks.on_llm_start(None, agent, "private prompt", ["private profile"])
        await hooks.on_llm_end(
            None,
            agent,
            SimpleNamespace(
                usage=SimpleNamespace(input_tokens=100, output_tokens=20),
                output="private reasoning",
            ),
        )
        await hooks.on_tool_start(None, agent, tool)
        await hooks.on_tool_end(None, agent, tool, "private answer")
        ControlledComputer(RecordingComputer(), control).type("private typed answer")

    asyncio.run(run())
    output = "\n".join(entries)
    assert "input tokens=100, output tokens=20" in output
    assert "lookup_screening_answer returned" in output
    assert "private" not in output


def test_queue_waits_for_answer_then_submits_before_discovering_next(system, monkeypatch):
    calls = []

    async def discover():
        calls.append("discover")
        job = add_job(system, str(len(system.repository.list_jobs()) + 1))
        return DiscoveryOutcome(job_id=job.id, discovered=1)

    async def analyze(job_id):
        calls.append("analyze")
        job = system.repository.get_job(job_id)
        mark_review(system, job)
        return system.repository.get_job(job_id).analysis

    async def start(job_id):
        assert system.repository.get_job(job_id).status == ApplicationStatus.APPROVED
        calls.append("apply")
        for status in (
            ApplicationStatus.PREPARING,
            ApplicationStatus.APPLYING,
            ApplicationStatus.WAITING_FOR_USER,
        ):
            system.repository.transition(job_id, status)
        question = PendingQuestion(
            kind=QuestionKind.USER_INPUT,
            tool_name="request_user_input",
            question="Can you relocate?",
        )
        system.repository.save_run_state(job_id, "saved SDK state", question)
        return RunUpdate(job_id, ApplicationStatus.WAITING_FOR_USER, question.question, question)

    async def resume(job_id, *, response, approve):
        assert response == "Yes"
        assert approve is True
        calls.append("answer")
        for status in (
            ApplicationStatus.APPLYING,
            ApplicationStatus.SUBMITTING,
            ApplicationStatus.SUBMITTED,
        ):
            system.repository.transition(job_id, status)
        calls.append("confirmed")
        return RunUpdate(job_id, ApplicationStatus.SUBMITTED, "Visible confirmation")

    monkeypatch.setattr(system, "discover_jobs", discover)
    monkeypatch.setattr(system, "analyze_job", analyze)
    monkeypatch.setattr(system, "start_application", start)
    monkeypatch.setattr(system, "resume_application", resume)
    review = system.run_workflow_sync()
    paused = system.authorize_and_start_sync(review.job_id)
    assert paused.status == ApplicationStatus.WAITING_FOR_USER
    assert calls == ["discover", "analyze", "apply"]
    assert system.run_workflow_sync().job_id == review.job_id
    assert calls == ["discover", "analyze", "apply"]
    next_review = system.resume_application_sync(review.job_id, response="Yes")
    assert next_review.job_id != review.job_id
    assert calls == ["discover", "analyze", "apply", "answer", "confirmed", "discover", "analyze"]


def test_retry_failed_preparation_reauthorizes_without_recursion(system, monkeypatch):
    job = add_job(system)
    mark_review(system, job)
    system.repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT)
    system.repository.transition(job.id, ApplicationStatus.FAILED)

    async def start(job_id):
        assert system.repository.get_job(job_id).status == ApplicationStatus.APPROVED
        return RunUpdate(job_id, ApplicationStatus.APPROVED, "Restarted preparation")

    monkeypatch.setattr(system, "start_application", start)
    result = asyncio.run(system.retry_application(job.id))
    assert result.message == "Restarted preparation"


def test_submitted_outcome_accepts_matching_saved_visible_confirmation(system):
    job = add_job(system, "489345")
    mark_review(system, job)
    system.repository.decide(
        job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPLY_AUTHORIZES_SUBMISSION
    )
    for status in (ApplicationStatus.PREPARING, ApplicationStatus.APPLYING):
        system.repository.transition(job.id, status)
    system.repository.update_progress(
        job.id,
        "application_status_checked",
        "complete",
        "Authorized WaterlooWorks row 489345 visibly shows Application Submitted.",
    )

    class SubmittedResult:
        interruptions = ()

        @staticmethod
        def final_output_as(_output_type):
            return ApplicationOutcome(status="SUBMITTED", message="Application submitted")

    update = system._handle_result(job.id, SubmittedResult())

    assert update.status == ApplicationStatus.SUBMITTED
    assert system.repository.get_job(job.id).status == ApplicationStatus.SUBMITTED
    assert json.loads(system.repository.application(job.id)["application_result"])[
        "reference"
    ] == "saved_visible_progress"


def test_retry_recovers_failed_job_from_matching_saved_submission_confirmation(
    system, monkeypatch
):
    job = add_job(system, "489345")
    mark_review(system, job)
    system.repository.decide(
        job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPLY_AUTHORIZES_SUBMISSION
    )
    for status in (
        ApplicationStatus.PREPARING,
        ApplicationStatus.APPLYING,
        ApplicationStatus.FAILED,
    ):
        system.repository.transition(job.id, status)
    system.repository.update_progress(
        job.id,
        "application_status_checked",
        "complete",
        "WaterlooWorks row 489345 shows check_circle and Application Submitted.",
    )

    async def forbidden_run(*_args, **_kwargs):
        pytest.fail("Saved visible confirmation should avoid another browser run")

    monkeypatch.setattr("backend.agents.orchestrator.Runner.run", forbidden_run)

    update = asyncio.run(system.retry_application(job.id))

    assert update.status == ApplicationStatus.SUBMITTED
    assert system.repository.get_job(job.id).status == ApplicationStatus.SUBMITTED


def test_existing_unfinished_application_takes_priority_over_unanalyzed_jobs(system):
    add_job(system)
    unfinished = add_job(system, "2")
    mark_submitting(system, unfinished)
    update = asyncio.run(system.run_workflow())
    assert update.job_id == unfinished.id
    assert update.status == ApplicationStatus.SUBMITTING


def test_retry_finishes_required_cover_letter_before_browser_work(system, monkeypatch):
    job, _ = system.repository.add_job(
        JobCreate(
            employer="Example",
            title="Developer",
            posting_text="Python",
            cover_letter_required=True,
        )
    )
    mark_review(system, job)
    system.repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT)
    system.repository.transition(job.id, ApplicationStatus.PREPARING)
    system.repository.save_document_selection(
        job.id, DocumentSelection(resume_id="resume", resume_path="resume.pdf")
    )
    system.repository.transition(job.id, ApplicationStatus.FAILED)

    async def prepare_again(job_id):
        assert system.repository.get_job(job_id).status == ApplicationStatus.APPROVED
        return RunUpdate(job_id, ApplicationStatus.APPROVED, "Complete materials first")

    monkeypatch.setattr(system, "start_application", prepare_again)
    assert asyncio.run(system.retry_application(job.id)).message == "Complete materials first"
