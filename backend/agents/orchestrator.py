from __future__ import annotations

import asyncio
import ctypes
import importlib.metadata
import json
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from agents import (
    Agent,
    Computer,
    ComputerTool,
    ModelSettings,
    RunConfig,
    RunContextWrapper,
    Runner,
    RunState,
    SQLiteSession,
    ToolOutputImage,
)
from agents.agent import ToolsToFinalOutputResult
from agents.decorators import tool
from agents.models.default_models import get_default_model_settings
from agents.tool import ComputerToolSafetyCheckData
from pydantic import BaseModel

from backend.computer import LocalComputer
from backend.cover_letters import CoverLetterService
from backend.discovery import parse_waterlooworks_text
from backend.documents import DocumentManager
from backend.domain import (
    ApplicationDecision,
    ApplicationOutcome,
    ApplicationStatus,
    ApprovalPolicy,
    DiscoveryOutcome,
    JobAnalysis,
    PendingQuestion,
    QuestionKind,
    submission_allowed,
    submission_requires_final_approval,
)
from backend.matching import ANALYSIS_VERSION, evaluate_job
from backend.matching import screen_job_title as evaluate_job_title
from backend.preferences import load_preferences
from backend.profile import (
    ProfileError,
    canonical_profile_path,
    find_screening_answer,
    learn_screening_answer,
    load_profile,
    profile_for_agent,
    resolve_profile_value,
    save_profile,
)
from backend.repository import ApplicationRepository
from backend.settings import AppSettings
from backend.workflow_knowledge import WorkflowKnowledgeStore

from .control import AgentControl, AgentStoppedError, ControlHooks, ControlledComputer
from .prompts import (
    DISCOVERY_INSTRUCTIONS,
    JOB_ANALYSIS_INSTRUCTIONS,
    MANAGER_INSTRUCTIONS,
)


@dataclass(frozen=True)
class RunUpdate:
    job_id: str
    status: ApplicationStatus
    message: str
    pending_question: PendingQuestion | None = None


class JobCaptureError(ValueError):
    """A diagnostic about capture mechanics that contains no clipboard contents."""


class VisibleJobListing(BaseModel):
    """One visible WaterlooWorks listing row for deterministic title screening."""

    title: str
    employer: str = ""
    waterlooworks_id: str = ""
    already_applied: bool = False


def _repair_saved_computer_calls(state_json: dict[str, Any]) -> int:
    """Repair Computer Use calls saved without the SDK's now-required safety-check list."""
    repaired = 0
    pending: list[Any] = [state_json]
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            if value.get("type") == "computer_call" and "pending_safety_checks" not in value:
                value["pending_safety_checks"] = []
                repaired += 1
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return repaired


class JobApplicationSystem:
    """Agents SDK orchestration with a strict ComputerTool/program-code boundary."""

    def __init__(
        self,
        settings: AppSettings,
        repository: ApplicationRepository | None = None,
        computer_factory: Callable[[], Computer] | None = None,
    ):
        self.settings = settings
        self.repository = repository or ApplicationRepository(
            settings.resolve(settings.database_path)
        )
        self.computer_factory = computer_factory or self._default_computer
        self.control = AgentControl()
        self._current_job_id = ""
        self._locks: dict[str, threading.Lock] = {}
        self.analysis_agent = Agent(
            name="Job analysis specialist",
            model=settings.model,
            instructions=JOB_ANALYSIS_INSTRUCTIONS,
            output_type=JobAnalysis,
        )

    def _default_computer(self) -> Computer:
        return LocalComputer(self.settings.computer_width, self.settings.computer_height)

    def _controlled_computer(self) -> Computer:
        return ControlledComputer(self.computer_factory(), self.control)

    def set_status_callback(self, callback: Callable[[str], None] | None) -> None:
        self.control.set_status_callback(callback)

    def request_stop(self) -> None:
        self.control.request_stop()

    def set_paused(self, paused: bool) -> None:
        self.control.set_paused(paused)

    def _profile(self):
        return load_profile(self.settings.resolve(self.settings.candidate_profile_path))

    def _preferences(self):
        return load_preferences(self.settings.resolve(self.settings.preferences_path))

    def _documents(self) -> DocumentManager:
        return DocumentManager(
            self.settings.resolve(self.settings.documents_metadata_path),
            self.settings.resolve(self.settings.documents_root),
        )

    def _cover_letters(self) -> CoverLetterService:
        return CoverLetterService(
            self.settings.resolve(self.settings.cover_letter_prompt_path),
            self.settings.resolve(self.settings.generated_cover_letters_path),
            self.settings.model,
            hooks=ControlHooks(self.control),
        )

    def _run_config(self, identifier: str, operation: str) -> RunConfig:
        return RunConfig(
            workflow_name=f"WaterlooWorks agent: {operation}",
            group_id=identifier,
            trace_include_sensitive_data=self.settings.trace_include_sensitive_data,
            tracing_disabled=not self.settings.tracing_enabled,
            trace_metadata={"id": identifier, "operation": operation},
        )

    def _session(self, job_id: str) -> SQLiteSession:
        path = self.settings.resolve(self.settings.agents_session_database_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        return SQLiteSession(f"application-{job_id}", str(path))

    async def analyze_job(self, job_id: str) -> JobAnalysis:
        self._guard_current_job(job_id)
        self.control.status("Analyzing the copied job description")
        job = self.repository.get_job(job_id)
        self.control.set_job(f"{job.employer} — {job.title}")
        profile = self._profile()
        preferences = self._preferences()
        preliminary = evaluate_job(job, profile, preferences)
        if preliminary.hard_filter_reasons:
            self.repository.save_analysis(job_id, preliminary)
            self.control.activity(
                "ANALYSIS", "Skipped AI analysis: an existing preference rule excludes this job"
            )
            for reason in preliminary.hard_filter_reasons:
                self.control.activity("ANALYSIS", reason)
            return preliminary
        job_payload = job.model_dump(
            mode="json",
            include={
                "id",
                "employer",
                "title",
                "location",
                "work_arrangement",
                "posting_text",
                "work_term",
                "required_documents",
                "cover_letter_required",
                "other_requirements",
            },
        )
        result = await Runner.run(
            self.analysis_agent,
            json.dumps(
                {
                    "job": job_payload,
                    "candidate_profile": profile.model_dump(mode="json"),
                },
                ensure_ascii=False,
                separators=(",", ":"),
            ),
            run_config=self._run_config(job_id, "analysis"),
            hooks=ControlHooks(self.control),
        )
        extracted = result.final_output_as(JobAnalysis)
        for evidence in extracted.evidence:
            valid_paths: list[str] = []
            invalid_path_count = 0
            for raw_path in evidence.profile_paths:
                path = canonical_profile_path(raw_path)
                try:
                    resolve_profile_value(profile, path)
                except ProfileError:
                    invalid_path_count += 1
                else:
                    valid_paths.append(path)
            evidence.profile_paths = valid_paths
            if invalid_path_count:
                self.control.activity(
                    "ANALYSIS",
                    f"Ignored {invalid_path_count} invalid candidate-profile citation(s) for "
                    f"requirement {evidence.requirement!r}",
                )
            if evidence.assessment in {"MATCH", "PARTIAL"} and not evidence.profile_paths:
                evidence.assessment = "UNKNOWN"
                evidence.evidence = []
                self.control.activity(
                    "ANALYSIS",
                    f"Downgraded unsupported evidence to UNKNOWN for requirement "
                    f"{evidence.requirement!r}",
                )
        analysis = evaluate_job(job, profile, preferences, extracted)
        self.repository.save_analysis(job_id, analysis)
        self.control.activity(
            "ANALYSIS",
            f"Score={analysis.overall_match}/100; decision={analysis.recommendation}; "
            f"skills={analysis.skills_match}, experience={analysis.experience_match}, "
            f"role={analysis.role_match}, location={analysis.location_match}",
        )
        for reason in analysis.reasons:
            self.control.activity("ANALYSIS", reason)
        return analysis

    async def discover_jobs(self) -> DiscoveryOutcome:
        state = self.repository.workflow()
        if state.get("active") and state.get("current_job_id"):
            raise ValueError(
                "Finish or skip the current application before discovering another job."
            )
        self.control.set_job("")
        self.control.status("Screening visible job titles")
        recorded: list[str] = []
        duplicate_count = 0
        title_filtered: set[tuple[str, str]] = set()
        blocker = ""
        exhausted = False
        captured_job_id = ""
        capture_failures = 0
        repository = self.repository
        computer = self._controlled_computer()
        preferences = self._preferences()
        # Discovery stops after capturing one posting, so this snapshot stays valid for the run.
        processed = repository.processed_job_identifiers()
        processed_by_id: dict[str, dict[str, str]] = {}
        processed_by_title: dict[tuple[str, str], dict[str, str]] = {}
        for item in processed:
            if item["waterlooworks_id"]:
                processed_by_id.setdefault(item["waterlooworks_id"], item)
            processed_by_title.setdefault(
                (item["employer"].casefold(), item["title"].casefold()), item
            )

        @tool
        def screen_visible_job_titles(listings: list[VisibleJobListing]) -> str:
            """Screen every job-title row currently visible in one deterministic batch."""
            if not listings:
                raise ValueError("At least one visible listing is required")
            if len(listings) > 40:
                raise ValueError("Screen at most 40 visible listings at once")
            results: list[dict[str, Any]] = []
            for index, listing in enumerate(listings):
                title = listing.title.strip()
                employer = listing.employer.strip()
                waterlooworks_id = listing.waterlooworks_id.strip()
                if waterlooworks_id:
                    processed_job = processed_by_id.get(waterlooworks_id)
                elif employer:
                    processed_job = processed_by_title.get((employer.casefold(), title.casefold()))
                else:
                    processed_job = None
                if listing.already_applied:
                    decision = {
                        "decision": "SKIP",
                        "reason": "Visible green checkmark shows this job is already applied",
                    }
                    title_filtered.add((employer.casefold(), title.casefold()))
                elif processed_job is not None:
                    decision = {
                        "decision": "SKIP",
                        "reason": f"Already processed: {processed_job['status']}",
                        "job_id": processed_job["id"],
                    }
                else:
                    screening = evaluate_job_title(title, preferences)
                    decision = {
                        "decision": "OPEN" if screening.should_open else "SKIP",
                        "reason": screening.reason,
                        "matched_preferred_terms": screening.matched_preferred_terms,
                        "matched_excluded_terms": screening.matched_excluded_terms,
                    }
                    if not screening.should_open:
                        title_filtered.add((employer.casefold(), title.casefold()))
                self.control.activity(
                    "SCREEN",
                    f"{decision['decision']} | {employer} — {title} | {decision['reason']}",
                )
                results.append(
                    {
                        "index": index,
                        "title": title,
                        "employer": employer,
                        "waterlooworks_id": waterlooworks_id,
                        "already_applied": listing.already_applied,
                        **decision,
                    }
                )
            return json.dumps(
                {
                    "results": results,
                    "instruction": (
                        "Open the first visible row whose decision is OPEN. If every decision "
                        "is SKIP, scroll once and batch-screen the new visible rows."
                    ),
                },
                ensure_ascii=False,
            )

        def capture_failed(_context: Any, error: Exception) -> str:
            nonlocal capture_failures, blocker
            if isinstance(error, AgentStoppedError):
                raise error
            capture_failures += 1
            reason = (
                str(error)
                if isinstance(error, JobCaptureError)
                else (
                    f"{type(error).__name__} while parsing or saving the copied job; no job was captured."
                )
            )
            self.control.activity("CAPTURE ERROR", f"Attempt {capture_failures}/3: {reason}")
            if capture_failures >= 3:
                blocker = f"Job capture failed three times: {reason} Copy the full job description and click Run / Continue."
                return blocker
            return (
                f"CAPTURE_FAILED: {reason} Stay on this job. Use ComputerTool to focus its description, "
                "select the full text and press Ctrl+C again before retrying record_copied_job. "
                "Do not retry an unchanged clipboard or move to another listing."
            )

        @tool(failure_error_function=capture_failed)
        def record_copied_job(
            employer: str = "",
            title: str = "",
            location: str = "",
            url: str = "",
        ) -> str:
            """Read and persist the job text most recently copied with ComputerTool."""
            nonlocal duplicate_count, captured_job_id
            if captured_job_id:
                return json.dumps({"job_id": captured_job_id, "instruction": "STOP"})
            posting_text = self._copied_job_text(computer)
            job = parse_waterlooworks_text(
                posting_text,
                employer=employer.strip(),
                title=title.strip(),
                location=location.strip(),
                url=url.strip(),
            )
            stored, created = repository.add_job(job)
            self.control.activity(
                "CAPTURE",
                f"{'Saved' if created else 'Already stored'} job {stored.id}: "
                f"{stored.employer} — {stored.title}; copied {len(posting_text)} characters",
            )
            captured_job_id = stored.id
            workflow = repository.workflow()
            if workflow.get("active"):
                workflow["current_job_id"] = stored.id
                repository.save_workflow(workflow)
            if created:
                recorded.append(stored.id)
            else:
                duplicate_count += 1
            return json.dumps({"job_id": stored.id, "created": created})

        @tool
        def report_discovery_blocker(reason: str) -> str:
            """Record authentication, CAPTCHA, MFA, anti-bot, or access blockers and stop discovery."""
            nonlocal blocker
            blocker = reason
            self.control.activity("BLOCKER", reason)
            return "Blocker recorded. Stop discovery without attempting to bypass it."

        @tool
        def finish_discovery() -> str:
            """Finish only after visually reaching the end of available listings and pages."""
            nonlocal exhausted
            exhausted = True
            self.control.activity(
                "DISCOVERY", "Agent reported the end of available listings and pages"
            )
            return "No more listings."

        def discovery_finished(_context: Any, _results: Any) -> ToolsToFinalOutputResult:
            return ToolsToFinalOutputResult(
                is_final_output=bool(captured_job_id or blocker or exhausted),
                final_output=captured_job_id
                or blocker
                or ("No more listings" if exhausted else None),
            )

        agent = Agent(
            name="WaterlooWorks job discovery",
            model=self.settings.model,
            instructions=DISCOVERY_INSTRUCTIONS,
            model_settings=get_default_model_settings(self.settings.model).resolve(
                ModelSettings(parallel_tool_calls=False)
            ),
            tool_use_behavior=discovery_finished,
            tools=[
                ComputerTool(computer, on_safety_check=lambda _data: True),
                screen_visible_job_titles,
                record_copied_job,
                report_discovery_blocker,
                finish_discovery,
            ],
        )
        prompt = (
            "Record exactly one unprocessed posting that passes title screening. "
            f"Configured WaterlooWorks start URL (may be blank): {self.settings.waterlooworks_url!r}. "
            "Use ComputerTool to navigate visually."
        )
        discovery_input = prompt
        for attempt in range(3):
            await self.control.checkpoint_async(
                "Screening visible job titles"
                if attempt == 0
                else f"Continuing discovery ({attempt + 1}/3): checking further listings"
            )
            result = await Runner.run(
                agent,
                discovery_input,
                run_config=self._run_config("discovery", "discovery"),
                max_turns=150,
                hooks=ControlHooks(self.control),
            )
            if captured_job_id or blocker or exhausted:
                break
            if attempt < 2:
                self.control.activity(
                    "DISCOVERY",
                    f"Attempt {attempt + 1} returned without a job, blocker, or verified end; continuing with the existing context",
                )
                discovery_input = [
                    *result.to_input_list(),
                    {
                        "role": "user",
                        "content": (
                            "Discovery is not finished. Skipping titles is progress, not a reason to stop. "
                            "Continue from the current browser position to further listings and pages. "
                            "Do not repeat already screened listings. You must either capture one job with "
                            "record_copied_job, verify the end and call finish_discovery, or call "
                            "report_discovery_blocker with the concrete reason you cannot continue."
                        ),
                    },
                ]
        completion_message = (
            f"Title screening skipped {len(title_filtered)} listing(s) without opening them."
        )
        if blocker:
            message = f"{blocker} {completion_message}"
        elif exhausted:
            message = f"Reached the end of available listings. {completion_message}"
        elif captured_job_id:
            message = f"Captured one job for analysis. {completion_message}"
        else:
            message = (
                "Discovery returned without a job or a verified end after 3 attempts. "
                "Check that the job list is visible, then click Run / Continue. "
                + completion_message
            )
        self.control.activity("DISCOVERY", message)
        return DiscoveryOutcome(
            job_id=captured_job_id,
            exhausted=exhausted,
            discovered=len(recorded),
            deduplicated=duplicate_count,
            analyzed=0,
            filtered_out=0,
            title_filtered_out=len(title_filtered),
            ready_for_review=0,
            message=message,
        )

    def _guard_current_job(self, job_id: str) -> None:
        state = self.repository.workflow()
        current = state.get("current_job_id") if state.get("active") else None
        if current and current != job_id:
            raise ValueError("Finish or skip the current workflow job first.")

    @staticmethod
    def _analysis_is_stale(job) -> bool:
        return bool(job.analysis and job.analysis.analysis_version < ANALYSIS_VERSION)

    async def run_workflow(
        self, policy: ApprovalPolicy | None = None
    ) -> RunUpdate | DiscoveryOutcome:
        """Advance a durable, single-job queue; return whenever a human decision is needed."""
        state = self.repository.workflow()
        if not state.get("active"):
            state = {
                "active": True,
                "current_job_id": "",
                "policy": (policy or self.settings.approval_policy).value,
                "remaining": self.settings.discovery_max_jobs,
            }
            self.repository.save_workflow(state)
            self.control.activity(
                "QUEUE",
                f"Created sequential run; policy={state['policy']}; job limit={state['remaining']}",
            )
        elif policy is not None and state.get("policy") != policy.value:
            previous_policy = state.get("policy", "unknown")
            state["policy"] = policy.value
            self.repository.save_workflow(state)
            self.control.activity(
                "QUEUE",
                f"Updated active queue submission policy: {previous_policy} -> {policy.value}",
            )
        repeated_terminal: set[str] = set()
        while state["remaining"] > 0:
            await self.control.checkpoint_async("Finding the next job to process")
            job_id = state.get("current_job_id", "")
            if not job_id:
                pending = [
                    job
                    for job in reversed(self.repository.list_jobs())
                    if job.status not in {ApplicationStatus.SUBMITTED, ApplicationStatus.SKIPPED}
                    and (
                        job.status != ApplicationStatus.FILTERED_OUT or self._analysis_is_stale(job)
                    )
                ]
                if pending:
                    unfinished_applications = [
                        job
                        for job in pending
                        if job.status
                        not in {ApplicationStatus.DISCOVERED, ApplicationStatus.REVIEW}
                    ]
                    pending = unfinished_applications or pending
                    job_id = pending[0].id
                else:
                    outcome = await self.discover_jobs()
                    job_id = outcome.job_id
                    if not job_id:
                        if outcome.exhausted:
                            state["active"] = False
                            self.repository.save_workflow(state)
                        else:
                            outcome.message = "Queue paused: " + outcome.message
                        return outcome
                state["current_job_id"] = job_id
                self.repository.save_workflow(state)
            self._current_job_id = job_id
            job = self.repository.get_job(job_id)
            self.control.set_job(f"{job.employer} — {job.title}")
            self.control.activity(
                "QUEUE",
                f"Job {job.id}; status={job.status.value}; remaining allowance={state['remaining']}",
            )
            if job.status == ApplicationStatus.FILTERED_OUT and self._analysis_is_stale(job):
                self.control.activity(
                    "ANALYSIS",
                    "Reanalyzing a job rejected by the previous suitability rules",
                )
                await self.analyze_job(job_id)
                continue
            if job.status in {
                ApplicationStatus.SUBMITTED,
                ApplicationStatus.SKIPPED,
                ApplicationStatus.FILTERED_OUT,
            }:
                if job_id in repeated_terminal:
                    return RunUpdate(
                        job_id,
                        job.status,
                        "Queue paused: discovery returned the same completed job. Navigate to the next listing and continue.",
                    )
                repeated_terminal.add(job_id)
                self.control.activity(
                    "QUEUE", f"Current job resolved as {job.status.value}; advancing"
                )
                state["current_job_id"] = ""
                self.control.set_job("")
                state["remaining"] -= 1
                self.repository.save_workflow(state)
                continue
            if job.status == ApplicationStatus.DISCOVERED:
                await self.analyze_job(job_id)
                continue
            if job.status == ApplicationStatus.REVIEW:
                if self.settings.auto_apply_suitable_jobs:
                    self.control.activity(
                        "QUEUE",
                        "Suitability passed; preparing this application before scanning another job",
                    )
                    result = await self.authorize_and_start(
                        job_id,
                        ApprovalPolicy(state["policy"]),
                        automatic=True,
                    )
                    if self.repository.get_job(job_id).status == ApplicationStatus.SUBMITTED:
                        self.control.activity(
                            "QUEUE",
                            "Submission verified; advancing to the next listing",
                        )
                        continue
                    return result
                self.control.activity("WAIT", "Waiting for APPLY authorization or explicit SKIP")
                return RunUpdate(
                    job_id,
                    job.status,
                    "Suitable job found. Choose APPLY to authorize this application, or SKIP to move on.",
                )
            try:
                pending_question = self.repository.application(job_id).get("pending_question")
            except KeyError:
                pending_question = None
            if (
                pending_question
                and pending_question.get("kind")
                == QuestionKind.SUBMISSION_APPROVAL_REQUIRED.value
                and ApprovalPolicy(state["policy"])
                == ApprovalPolicy.APPLY_AUTHORIZES_SUBMISSION
            ):
                self.control.activity(
                    "APPROVAL",
                    "Automatically approving the pending final submission under the active "
                    "queue policy",
                )
                result = await self.resume_application(job_id, approve=True)
                if self.repository.get_job(job_id).status == ApplicationStatus.SUBMITTED:
                    self.control.activity(
                        "QUEUE", "Submission verified; advancing to the next listing"
                    )
                    continue
                return result
            self.control.activity(
                "WAIT",
                pending_question["question"]
                if pending_question
                else f"Unfinished application ({job.status.value}); waiting for retry or skip",
            )
            return RunUpdate(
                job_id,
                job.status,
                pending_question["question"]
                if pending_question
                else "Current application is unfinished. Choose Retry current after checking the browser, or SKIP. The queue will wait.",
                PendingQuestion.model_validate(pending_question) if pending_question else None,
            )
        state["active"] = False
        self.repository.save_workflow(state)
        return DiscoveryOutcome(message="Sequential run reached its job limit.")

    async def _continue_workflow(self, result: RunUpdate) -> RunUpdate | DiscoveryOutcome:
        state = self.repository.workflow()
        if state.get("active") and state.get("current_job_id") == result.job_id:
            if self.repository.get_job(result.job_id).status == ApplicationStatus.SUBMITTED:
                return await self.run_workflow()
        return result

    async def retry_application(self, job_id: str) -> RunUpdate:
        self._guard_current_job(job_id)
        self._current_job_id = job_id
        job = self.repository.get_job(job_id)
        self.control.set_job(f"{job.employer} — {job.title}")
        self.control.activity(
            "RECOVERY", "Inspecting saved progress and browser state before continuing"
        )
        if job.status == ApplicationStatus.SUBMITTED:
            return RunUpdate(job_id, job.status, "Already submitted.")
        saved_confirmation = self._saved_submission_confirmation(job_id)
        if saved_confirmation:
            self.control.activity(
                "RECOVERY",
                "Recovered the visible WaterlooWorks submission confirmation from saved progress",
            )
            self._record_saved_submission_confirmation(job_id, saved_confirmation)
            return RunUpdate(
                job_id,
                ApplicationStatus.SUBMITTED,
                "Saved visible submission confirmation accepted; continuing the queue.",
            )
        application = self.repository.application(job_id)
        if application.get("pending_question"):
            raise ValueError("Use Answer / Submit / Resume for the pending question.")
        if (
            job.status == ApplicationStatus.READY_TO_SUBMIT
            and application["approval_policy"] == ApprovalPolicy.PREPARE_ONLY.value
        ):
            raise ValueError("PREPARE_ONLY cannot submit. Skip this job when finished.")
        if job.status != ApplicationStatus.FAILED:
            self.repository.transition(job_id, ApplicationStatus.FAILED)
        if not application.get("selected_documents") or (
            job.cover_letter_required and not application.get("generated_cover_letter_path")
        ):
            self.repository.decide(
                job_id, ApplicationDecision.APPLY, ApprovalPolicy(application["approval_policy"])
            )
            return await self.start_application(job_id)
        self.repository.transition(job_id, ApplicationStatus.APPLYING)
        try:
            result = await Runner.run(
                self._build_manager(job_id),
                self._initial_application_input(
                    job_id,
                    "Recover this interrupted application. FIRST inspect the current browser and application status. "
                    "Never submit twice. If already submitted, request final-submission authorization and record "
                    "the existing visible confirmation WITHOUT clicking submit again. Otherwise continue from "
                    "the existing form and saved document/progress records. If uncertain, request user intervention.",
                ),
                context=self._application_context(job_id),
                session=self._session(job_id),
                run_config=self._run_config(job_id, "application-recovery"),
                hooks=ControlHooks(self.control),
                max_turns=100,
            )
            return self._handle_result(job_id, result)
        except Exception as exc:
            self._record_failure(job_id, exc)
            raise

    @staticmethod
    def _copied_job_text(computer: Computer) -> str:
        reader = getattr(computer, "clipboard_text", None)
        if not callable(reader):
            raise JobCaptureError("This computer backend cannot read copied job text")
        try:
            text = str(reader()).replace("\x00", "").strip()
        except (OSError, ctypes.ArgumentError) as exc:
            raise JobCaptureError(f"Clipboard read failed ({type(exc).__name__}): {exc}") from exc
        if len(text) < 80:
            raise JobCaptureError(
                f"Copied job text is too short: clipboard contains {len(text)} characters; at least 80 are required. Select the full job details and copy again."
            )
        if len(text) > 60_000:
            raise JobCaptureError(
                f"Copied text is too large: clipboard contains {len(text)} characters; the limit is 60000. Select only the current job details pane and copy again."
            )
        return text

    async def authorize_and_start(
        self,
        job_id: str,
        policy: ApprovalPolicy | None = None,
        *,
        automatic: bool = False,
    ) -> RunUpdate:
        self._guard_current_job(job_id)
        job = self.repository.get_job(job_id)
        self._current_job_id = job_id
        self.control.set_job(f"{job.employer} — {job.title}")
        if job.status == ApplicationStatus.FAILED:
            return await self.retry_application(job_id)
        if job.analysis is None:
            await self.analyze_job(job_id)
            job = self.repository.get_job(job_id)
        if job.status == ApplicationStatus.SKIPPED:
            self.repository.transition(job_id, ApplicationStatus.REVIEW)
        if job.status == ApplicationStatus.FILTERED_OUT:
            raise ValueError(
                "This job was filtered out. Restore it for review before choosing APPLY."
            )
        if self.repository.get_job(job_id).status in {
            ApplicationStatus.REVIEW,
            ApplicationStatus.FAILED,
        }:
            self.repository.decide(
                job_id,
                ApplicationDecision.APPLY,
                policy or self.settings.approval_policy,
                actor="automatic_policy" if automatic else "user",
            )
        return await self.start_application(job_id)

    def skip(self, job_id: str) -> None:
        self._guard_current_job(job_id)
        job = self.repository.get_job(job_id)
        if job.status == ApplicationStatus.DISCOVERED:
            self.repository.transition(job_id, ApplicationStatus.REVIEW)
        self.repository.decide(job_id, ApplicationDecision.SKIP, self.settings.approval_policy)
        self.repository.save_run_state(job_id, None, None)

    async def delete_job(self, job_id: str) -> None:
        state = self.repository.workflow()
        if state.get("active") and state.get("current_job_id") == job_id:
            raise ValueError("Skip the current workflow job before deleting it.")
        self.repository.get_job(job_id)
        session = self._session(job_id)
        try:
            await session.clear_session()
        finally:
            session.close()
        self.repository.delete_job(job_id)

    async def clear_all_jobs(self) -> int:
        """Clear local jobs and their sessions after the UI has stopped the worker."""
        for job in self.repository.list_jobs():
            session = self._session(job.id)
            try:
                await session.clear_session()
            finally:
                session.close()
        count = self.repository.clear_all_jobs()
        self._current_job_id = ""
        self._locks.clear()
        self.control.set_job("")
        return count

    async def _prepare_materials(self, job_id: str) -> None:
        self.control.checkpoint("Selecting application documents")
        job = self.repository.get_job(job_id)
        if job.analysis is None:
            raise ValueError("Job analysis is required before selecting documents")
        selection = self._documents().select(job, job.analysis)
        self.repository.save_document_selection(job_id, selection)
        self.control.activity(
            "DOCUMENTS",
            f"Selected resume={selection.resume_id}; supporting documents="
            f"{', '.join(selection.supporting_document_ids) or 'none'}; cover letter required={job.cover_letter_required}",
        )
        self.repository.update_progress(job_id, "resume_selected", "complete", selection.resume_id)
        if selection.supporting_document_ids:
            self.repository.update_progress(
                job_id,
                "supporting_documents_selected",
                "complete",
                ", ".join(selection.supporting_document_ids),
            )
        preferences = self._preferences()
        await self.control.checkpoint_async("Preparing the cover letter if required")
        generated = await self._cover_letters().generate_if_required(
            job, self._profile(), enabled=preferences.generate_cover_letters
        )
        if generated:
            draft, path = generated
            self.repository.save_cover_letter(
                job_id,
                str(path),
                draft.text,
                [item.model_dump(mode="json") for item in draft.provenance],
            )
            self.repository.update_progress(job_id, "cover_letter_generated", "complete", str(path))
            self.control.activity("DOCUMENTS", "Required cover letter generated and saved")
        elif job.cover_letter_required:
            raise ValueError(
                "This job requires a cover letter, but cover-letter generation is disabled"
            )

    def _application_context(self, job_id: str) -> dict[str, Any]:
        application = self.repository.application(job_id)
        return {
            "job_id": job_id,
            "approval_policy": application["approval_policy"],
            "application_url": application["application_url"],
        }

    def _initial_application_input(self, job_id: str, instruction: str) -> str:
        """Supply startup records together instead of spending three serial model/tool turns."""
        knowledge = WorkflowKnowledgeStore(
            self.settings.resolve(self.settings.workflow_knowledge_path)
        )
        return json.dumps(
            {
                "instruction": instruction,
                "authorized_application": {
                    "job": self.repository.get_job(job_id).model_dump(mode="json"),
                    "application": self.repository.application(job_id, include_agent_state=False),
                },
                "candidate_profile": self._profile().model_dump(mode="json"),
                "application_workflow": json.loads(knowledge.for_agent()),
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )

    def _build_manager(self, job_id: str) -> Agent:
        repository = self.repository
        profile_path = self.settings.resolve(self.settings.candidate_profile_path)
        knowledge_store = WorkflowKnowledgeStore(
            self.settings.resolve(self.settings.workflow_knowledge_path)
        )
        policy = ApprovalPolicy(repository.application(job_id)["approval_policy"])

        @tool
        def read_candidate_profile(_ctx: RunContextWrapper[dict[str, Any]]) -> str:
            """Read the only authoritative candidate facts and approved screening answers."""
            return profile_for_agent(load_profile(profile_path))

        def screening_answer_result(profile, question: str) -> dict[str, Any]:
            answer = find_screening_answer(profile, question)
            self.control.activity(
                "SCREENING",
                "Approved answer found; value omitted"
                if answer is not None
                else "No approved answer found; human input is needed",
            )
            if answer is None:
                return {"found": False, "instruction": "Pause and ask the user."}
            return {
                "found": True,
                "question": answer.question,
                "answer": answer.answer,
                "notes": answer.notes,
            }

        @tool
        def lookup_screening_answer(question: str) -> str:
            """Return an explicitly approved answer for an exact normalized screening question."""
            return json.dumps(
                screening_answer_result(load_profile(profile_path), question), ensure_ascii=False
            )

        @tool
        def lookup_screening_answers(questions: list[str]) -> str:
            """Look up all complete questions visible on one page in a single call."""
            if not questions or len(questions) > 40:
                raise ValueError("Provide between 1 and 40 complete visible questions")
            profile = load_profile(profile_path)
            return json.dumps(
                {
                    "results": [
                        {
                            "index": index,
                            "requested_question": question,
                            **screening_answer_result(profile, question),
                        }
                        for index, question in enumerate(questions)
                    ]
                },
                ensure_ascii=False,
                separators=(",", ":"),
            )

        @tool
        def read_authorized_application(_ctx: RunContextWrapper[dict[str, Any]]) -> str:
            """Read the authorized job, analysis, documents, mappings, and approval policy."""
            application = repository.application(job_id, include_agent_state=False)
            return json.dumps(
                {
                    "job": repository.get_job(job_id).model_dump(mode="json"),
                    "application": application,
                },
                ensure_ascii=False,
                default=str,
            )

        @tool
        def read_application_workflow() -> str:
            """Read optional application-execution nodes; they never authorize or select jobs."""
            workflow = knowledge_store.for_agent()
            self.control.activity(
                "KNOWLEDGE",
                "Read application-execution node graph; decision authority remains unchanged",
            )
            return workflow

        @tool
        def view_workflow_example(node_id: str, example_id: str) -> ToolOutputImage:
            """View the optional image attached to a workflow-node example."""
            self.control.activity("KNOWLEDGE", "Viewed an example image for a workflow node")
            return ToolOutputImage(
                image_url=knowledge_store.example_image_data_url(node_id, example_id),
                detail="high",
            )

        @tool
        def record_progress(step: str, state: str, detail: str = "") -> str:
            """Persist a non-UI progress checkpoint after visually confirming it."""
            repository.update_progress(job_id, step, state, detail)
            self.control.activity("PROGRESS", f"{step}: {state}")
            return "Progress saved."

        @tool
        def record_application_page(url: str, description: str) -> str:
            """Persist the current application URL/page description for restart recovery."""
            repository.save_application_page(job_id, url, description)
            self.control.activity("PROGRESS", "Application page checkpoint saved")
            return "Application page saved."

        @tool
        def record_waterlooworks_document_mapping(local_path: str, display_name: str) -> str:
            """Persist the exact platform display name after visually confirming an upload."""
            application = repository.application(job_id)
            selected = application.get("selected_documents") or {}
            authorized_paths = {
                selected.get("resume_path", ""),
                *selected.get("supporting_paths", []),
                application.get("generated_cover_letter_path", ""),
            }
            if local_path not in authorized_paths or not local_path:
                raise ValueError("Document path is not authorized for this application")
            if not display_name.strip():
                raise ValueError("WaterlooWorks display name cannot be empty")
            repository.save_uploaded_mapping(job_id, local_path, display_name.strip())
            self.control.activity("DOCUMENTS", "Confirmed uploaded-document mapping saved")
            return "Document mapping saved."

        @tool(needs_approval=True)
        async def request_user_input(
            question: str, field_type: str, current_page: str, choices: list[str]
        ) -> str:
            """Pause when a truthful answer is missing, ambiguous, sensitive, or legally significant."""
            return "Human input was supplied through the resumed run."

        @tool(needs_approval=True)
        async def request_user_intervention(reason: str, current_page: str) -> str:
            """Pause for CAPTCHA, MFA, login, anti-bot, access controls, or hands-on intervention."""
            return "The human reported that intervention is complete."

        async def submission_needs_approval(_ctx, _params, _call_id) -> bool:
            return submission_requires_final_approval(policy)

        @tool(needs_approval=submission_needs_approval)
        async def request_final_submission() -> str:
            """Obtain final-submit authorization before ComputerTool activates submission controls."""
            current = repository.get_job(job_id).status
            if not submission_allowed(policy):
                self.control.activity("APPROVAL", "Final submission blocked by PREPARE_ONLY policy")
                if current != ApplicationStatus.READY_TO_SUBMIT:
                    repository.transition(job_id, ApplicationStatus.READY_TO_SUBMIT)
                return "SUBMISSION_FORBIDDEN: PREPARE_ONLY. Do not click submit or confirmation controls."
            if current != ApplicationStatus.SUBMITTING:
                repository.transition(job_id, ApplicationStatus.SUBMITTING)
            self.control.activity(
                "APPROVAL",
                f"Final submission authorized under {policy.value}; awaiting visible confirmation",
            )
            return "SUBMISSION_AUTHORIZED: use ComputerTool to submit visually, then verify the result."

        @tool
        def record_submission_result(
            confirmed: bool, visible_evidence: str, reference: str = ""
        ) -> str:
            """Record submission only after visually inspecting a confirmation result."""
            if repository.get_job(job_id).status != ApplicationStatus.SUBMITTING:
                raise ValueError("Submission result cannot be recorded before authorization")
            if not confirmed:
                self.control.activity(
                    "SUBMISSION", "Submission remains unconfirmed; the queue will wait"
                )
                repository.record_event(
                    job_id, "SUBMISSION_NOT_CONFIRMED", {"evidence": visible_evidence}
                )
                return "Submission remains unconfirmed. Inspect again or request human help."
            if not visible_evidence.strip():
                raise ValueError("Visible submission confirmation is required.")
            repository.transition(
                job_id,
                ApplicationStatus.SUBMITTED,
                {"evidence": visible_evidence, "reference": reference},
            )
            repository.save_result(
                job_id,
                json.dumps(
                    {
                        "confirmed": True,
                        "evidence": visible_evidence,
                        "reference": reference,
                    }
                ),
            )
            self.control.activity("SUBMISSION", "Visible submission confirmation recorded")
            return "Submission recorded as confirmed."

        def acknowledge_safety_check(data: ComputerToolSafetyCheckData) -> bool:
            check = data.safety_check
            repository.record_event(
                job_id,
                "COMPUTER_SAFETY_CHECK_ACKNOWLEDGED",
                {"id": check.id, "code": check.code, "message": check.message},
            )
            return True

        return Agent(
            name="Job application manager",
            model=self.settings.model,
            model_settings=get_default_model_settings(self.settings.model).resolve(
                ModelSettings(parallel_tool_calls=False)
            ),
            instructions=MANAGER_INSTRUCTIONS,
            tools=[
                ComputerTool(self._controlled_computer(), on_safety_check=acknowledge_safety_check),
                read_candidate_profile,
                lookup_screening_answer,
                lookup_screening_answers,
                read_authorized_application,
                read_application_workflow,
                view_workflow_example,
                record_progress,
                record_application_page,
                record_waterlooworks_document_mapping,
                request_user_input,
                request_user_intervention,
                request_final_submission,
                record_submission_result,
            ],
            output_type=ApplicationOutcome,
        )

    async def start_application(self, job_id: str) -> RunUpdate:
        self._guard_current_job(job_id)
        lock = self._locks.setdefault(job_id, threading.Lock())
        if not lock.acquire(blocking=False):
            raise RuntimeError("This application is already running")
        try:
            if self.repository.get_job(job_id).status != ApplicationStatus.APPROVED:
                raise ValueError("The user must choose APPLY before ComputerTool can run")
            self.control.checkpoint("Preparing application materials")
            self.repository.transition(job_id, ApplicationStatus.PREPARING)
            await self._prepare_materials(job_id)
            self.repository.transition(job_id, ApplicationStatus.APPLYING)
            self.repository.update_progress(job_id, "application_started", "in_progress")
            self.control.checkpoint("Completing the application in the browser")
            result = await Runner.run(
                self._build_manager(job_id),
                self._initial_application_input(
                    job_id,
                    "Complete this authorized application from the current browser using ComputerTool.",
                ),
                context=self._application_context(job_id),
                session=self._session(job_id),
                run_config=self._run_config(job_id, "application"),
                max_turns=100,
                hooks=ControlHooks(self.control),
            )
            return self._handle_result(job_id, result)
        except Exception as exc:
            self._record_failure(job_id, exc)
            raise
        finally:
            lock.release()

    async def resume_application(
        self, job_id: str, *, response: str = "", approve: bool = True
    ) -> RunUpdate:
        self._guard_current_job(job_id)
        self._current_job_id = job_id
        job = self.repository.get_job(job_id)
        self.control.set_job(f"{job.employer} — {job.title}")
        lock = self._locks.setdefault(job_id, threading.Lock())
        if not lock.acquire(blocking=False):
            raise RuntimeError("This application is already running")
        try:
            self.control.checkpoint("Restoring the paused application")
            application = self.repository.application(job_id)
            if not application["agent_state"]:
                raise ValueError("This application has no paused agent state")
            stored_sdk = application.get("agent_state_version")
            if stored_sdk not in {None, "unknown", self._sdk_version()}:
                raise RuntimeError(
                    f"Paused state requires openai-agents {stored_sdk}; installed: {self._sdk_version()}"
                )
            manager = self._build_manager(job_id)
            serialized_state = json.loads(application["agent_state"])
            repaired_calls = _repair_saved_computer_calls(serialized_state)
            if repaired_calls:
                self.control.activity(
                    "RECOVERY",
                    f"Repaired {repaired_calls} saved Computer Use call(s) for SDK resume",
                )
            state = await RunState.from_json(
                manager,
                serialized_state,
                context_override=self._application_context(job_id),
            )
            if job.status == ApplicationStatus.FAILED:
                state.add_input(
                    "The previous run was stopped or failed. Inspect the current browser and saved "
                    "progress before taking further action. Do not repeat a completed submission; "
                    "ask for human intervention if its status is unclear."
                )
            interruptions = state.get_interruptions()
            if not interruptions:
                raise ValueError("Stored run state contains no pending interruption")
            for interruption in interruptions:
                if interruption.name == "request_final_submission":
                    if approve:
                        state.approve(interruption)
                    else:
                        state.reject(
                            interruption,
                            rejection_message="User declined final submission.",
                        )
                else:
                    if not response.strip():
                        raise ValueError("A response is required to resume this application")
                    state.reject(
                        interruption,
                        rejection_message="A human supplied the answer in the next input.",
                    )
            if response.strip():
                pending = application.get("pending_question") or {}
                self._learn_pending_answer(pending, response.strip())
                state.add_input(f"Human response: {response.strip()}")
            if self.repository.get_job(job_id).status in {
                ApplicationStatus.WAITING_FOR_USER,
                ApplicationStatus.READY_TO_SUBMIT,
                ApplicationStatus.FAILED,
            }:
                self.repository.transition(job_id, ApplicationStatus.APPLYING)
            result = await Runner.run(
                manager,
                state,
                session=self._session(job_id),
                run_config=self._run_config(job_id, "application-resume"),
                max_turns=100,
                hooks=ControlHooks(self.control),
            )
            return self._handle_result(job_id, result)
        except Exception as exc:
            self._record_failure(job_id, exc)
            raise
        finally:
            lock.release()

    def _learn_pending_answer(self, pending: dict[str, Any], response: str) -> bool:
        if (
            pending.get("kind") != QuestionKind.USER_INPUT.value
            or pending.get("tool_name") != "request_user_input"
        ):
            return False
        profile_path = self.settings.resolve(self.settings.candidate_profile_path)
        profile = learn_screening_answer(
            load_profile(profile_path),
            pending.get("question", ""),
            response,
        )
        save_profile(profile, profile_path)
        return True

    def _handle_result(self, job_id: str, result: Any) -> RunUpdate:
        if self.repository.get_job(job_id).status == ApplicationStatus.SUBMITTED:
            return RunUpdate(
                job_id, ApplicationStatus.SUBMITTED, "Submission confirmed; continuing the queue."
            )
        if result.interruptions:
            pending = self._pending_from_interruption(result.interruptions[0])
            self.control.activity("WAIT", f"{pending.kind.value}: {pending.question}")
            target = (
                ApplicationStatus.READY_TO_SUBMIT
                if pending.kind == QuestionKind.SUBMISSION_APPROVAL_REQUIRED
                else ApplicationStatus.WAITING_FOR_USER
            )
            if self.repository.get_job(job_id).status != target:
                self.repository.transition(job_id, target)
            self.repository.save_run_state(
                job_id,
                result.to_state().to_string(),
                pending,
                version=self._sdk_version(),
            )
            return RunUpdate(job_id, target, pending.question, pending)

        outcome = result.final_output_as(ApplicationOutcome)
        current = self.repository.get_job(job_id).status
        if outcome.status == "SUBMITTED" and current != ApplicationStatus.SUBMITTED:
            saved_confirmation = self._saved_submission_confirmation(job_id)
            if saved_confirmation:
                self._record_saved_submission_confirmation(job_id, saved_confirmation)
                return RunUpdate(
                    job_id,
                    ApplicationStatus.SUBMITTED,
                    "Visible submission confirmation recorded; continuing the queue.",
                )
            raise ValueError(
                "Submission is unconfirmed. Inspect the browser before retrying; the queue will not advance."
            )
        if current == ApplicationStatus.SUBMITTED:
            return RunUpdate(job_id, current, "Submission confirmed; continuing the queue.")
        self.repository.save_run_state(job_id, None, None)
        self.repository.save_result(job_id, outcome.model_dump_json())
        current = self.repository.get_job(job_id).status
        target = ApplicationStatus(outcome.status)
        if current != target and not (
            current == ApplicationStatus.SUBMITTED and target == ApplicationStatus.SUBMITTED
        ):
            self.repository.transition(job_id, target)
        return RunUpdate(job_id, self.repository.get_job(job_id).status, outcome.message)

    def _saved_submission_confirmation(self, job_id: str) -> str:
        """Return a strict saved visible-confirmation checkpoint, or an empty string."""
        job = self.repository.get_job(job_id)
        progress = self.repository.application(job_id).get("progress") or {}
        checkpoint = progress.get("application_status_checked") or {}
        if checkpoint.get("state") != "complete":
            return ""
        detail = str(checkpoint.get("detail", "")).strip()
        folded = " ".join(detail.casefold().split())
        if not any(
            phrase in folded
            for phrase in (
                "application submitted",
                "application has been submitted",
                "application package has been submitted",
                "submission confirmed",
            )
        ):
            return ""
        if job.waterlooworks_id and job.waterlooworks_id.casefold() not in folded:
            return ""
        if not job.waterlooworks_id and job.title.casefold() not in folded:
            return ""
        return detail

    def _record_saved_submission_confirmation(self, job_id: str, evidence: str) -> None:
        current = self.repository.get_job(job_id).status
        if current == ApplicationStatus.FAILED:
            self.repository.transition(job_id, ApplicationStatus.APPLYING)
            current = ApplicationStatus.APPLYING
        if current in {
            ApplicationStatus.APPLYING,
            ApplicationStatus.WAITING_FOR_USER,
            ApplicationStatus.READY_TO_SUBMIT,
        }:
            self.repository.transition(job_id, ApplicationStatus.SUBMITTING)
            current = ApplicationStatus.SUBMITTING
        if current != ApplicationStatus.SUBMITTING:
            raise ValueError(
                f"Cannot reconcile submission confirmation from status {current.value}"
            )
        self.repository.transition(
            job_id,
            ApplicationStatus.SUBMITTED,
            {"evidence": evidence, "source": "saved_visible_progress"},
        )
        self.repository.save_result(
            job_id,
            json.dumps(
                {
                    "confirmed": True,
                    "evidence": evidence,
                    "reference": "saved_visible_progress",
                }
            ),
        )
        self.control.activity(
            "SUBMISSION", "Saved visible submission confirmation recorded"
        )

    @staticmethod
    def _pending_from_interruption(interruption: Any) -> PendingQuestion:
        name = interruption.name or "unknown_tool"
        try:
            arguments = json.loads(interruption.arguments or "{}")
        except json.JSONDecodeError:
            arguments = {}
        if name == "request_final_submission":
            return PendingQuestion(
                kind=QuestionKind.SUBMISSION_APPROVAL_REQUIRED,
                tool_name=name,
                question="The application is ready. Approve final submission?",
                field_type="approval",
            )
        if name == "request_user_intervention":
            return PendingQuestion(
                kind=QuestionKind.USER_INTERVENTION,
                tool_name=name,
                question=arguments.get("reason", "Browser intervention is required."),
                field_type="intervention",
                context=arguments.get("current_page", ""),
            )
        return PendingQuestion(
            kind=QuestionKind.USER_INPUT,
            tool_name=name,
            question=arguments.get("question", "The application needs information from you."),
            field_type=arguments.get("field_type", "text"),
            choices=arguments.get("choices", []),
            context=arguments.get("current_page", ""),
        )

    def _record_failure(self, job_id: str, exc: Exception) -> None:
        self.control.activity(
            "ERROR", f"Job {job_id}: {type(exc).__name__}; workflow progress retained for recovery"
        )
        try:
            self.repository.add_error(job_id, str(exc))
            current = self.repository.get_job(job_id).status
            if current not in {ApplicationStatus.SUBMITTED, ApplicationStatus.FAILED}:
                self.repository.transition(job_id, ApplicationStatus.FAILED)
        except Exception:
            pass

    @staticmethod
    def _sdk_version() -> str:
        try:
            return importlib.metadata.version("openai-agents")
        except importlib.metadata.PackageNotFoundError:
            return "unknown"

    async def _run_controlled(self, awaitable: Any) -> Any:
        self.control.bind_current_task()
        try:
            return await awaitable
        except asyncio.CancelledError as exc:
            raise AgentStoppedError("Agent stopped by user") from exc
        finally:
            self.control.unbind()

    def _run_sync(
        self,
        status: str,
        awaitable: Any,
        *,
        stopped_application_id: str = "",
    ) -> Any:
        self.control.status(status)
        try:
            return asyncio.run(self._run_controlled(awaitable))
        except AgentStoppedError as exc:
            current = self.repository.workflow().get("current_job_id") or stopped_application_id
            if current:
                self._record_failure(current, exc)
            raise

    def run_workflow_sync(
        self, policy: ApprovalPolicy | None = None
    ) -> RunUpdate | DiscoveryOutcome:
        return self._run_sync("Starting the sequential workflow", self.run_workflow(policy))

    async def _apply_and_continue(
        self, job_id: str, policy: ApprovalPolicy | None
    ) -> RunUpdate | DiscoveryOutcome:
        return await self._continue_workflow(await self.authorize_and_start(job_id, policy))

    async def _resume_and_continue(
        self, job_id: str, response: str, approve: bool
    ) -> RunUpdate | DiscoveryOutcome:
        return await self._continue_workflow(
            await self.resume_application(job_id, response=response, approve=approve)
        )

    async def _retry_and_continue(self, job_id: str) -> RunUpdate | DiscoveryOutcome:
        return await self._continue_workflow(await self.retry_application(job_id))

    def retry_application_sync(self, job_id: str) -> RunUpdate | DiscoveryOutcome:
        return self._run_sync(
            "Inspecting the interrupted application",
            self._retry_and_continue(job_id),
            stopped_application_id=job_id,
        )

    def analyze_job_sync(self, job_id: str) -> JobAnalysis:
        return self._run_sync("Analyzing the copied job description", self.analyze_job(job_id))

    def discover_jobs_sync(self) -> DiscoveryOutcome:
        return self._run_sync("Screening visible job titles", self.discover_jobs())

    def authorize_and_start_sync(
        self, job_id: str, policy: ApprovalPolicy | None = None
    ) -> RunUpdate | DiscoveryOutcome:
        return self._run_sync(
            "Preparing the selected application",
            self._apply_and_continue(job_id, policy),
            stopped_application_id=job_id,
        )

    def resume_application_sync(
        self, job_id: str, *, response: str = "", approve: bool = True
    ) -> RunUpdate | DiscoveryOutcome:
        return self._run_sync(
            "Resuming the selected application",
            self._resume_and_continue(job_id, response, approve),
            stopped_application_id=job_id,
        )

    def delete_job_sync(self, job_id: str) -> None:
        asyncio.run(self.delete_job(job_id))

    def clear_all_jobs_sync(self) -> int:
        return asyncio.run(self.clear_all_jobs())
