from __future__ import annotations

import json

import pytest

from backend.domain import (
    ApplicationDecision,
    ApplicationStatus,
    ApprovalPolicy,
    DocumentSelection,
    JobAnalysis,
    JobCreate,
    PendingQuestion,
    QuestionKind,
)
from backend.repository import ApplicationRepository


def sample_job() -> JobCreate:
    return JobCreate(
        waterlooworks_id="123",
        employer="Example Corp",
        title="Software Developer",
        location="Waterloo, ON",
        url="https://example.com/jobs/123",
        posting_text="Build reliable Python services.",
        required_documents=["resume", "portfolio"],
        cover_letter_required=True,
    )


def sample_analysis(recommendation: str = "REVIEW") -> JobAnalysis:
    return JobAnalysis(
        overall_match=80,
        skills_match=85,
        experience_match=75,
        location_match=100,
        role_match=80,
        matched_skills=["Python"],
        missing_skills=[],
        reasons=["Documented Python match"],
        recommendation=recommendation,
        required_skills=["Python"],
    )


def test_deduplicates_waterlooworks_jobs_and_persists_across_restart(tmp_path):
    path = tmp_path / "applications.db"
    repository = ApplicationRepository(path)
    first, created = repository.add_job(sample_job())
    duplicate, duplicate_created = repository.add_job(sample_job())
    assert created is True
    assert duplicate_created is False
    assert duplicate.id == first.id
    restored = ApplicationRepository(path).get_job(first.id)
    assert restored.waterlooworks_id == "123"
    assert restored.cover_letter_required is True


def test_delete_job_cascades_only_its_local_records(tmp_path):
    repository = ApplicationRepository(tmp_path / "applications.db")
    deleted, _ = repository.add_job(sample_job())
    retained, _ = repository.add_job(
        sample_job().model_copy(update={"waterlooworks_id": "456", "title": "Second Developer"})
    )
    repository.save_analysis(deleted.id, sample_analysis())
    repository.decide(
        deleted.id,
        ApplicationDecision.SKIP,
        ApprovalPolicy.APPROVE_THEN_SUBMIT,
    )
    repository.save_material(deleted.id, "cover_letter", "draft")

    removed = repository.delete_job(deleted.id)

    assert removed.id == deleted.id
    with pytest.raises(KeyError):
        repository.get_job(deleted.id)
    with pytest.raises(KeyError):
        repository.application(deleted.id)
    assert repository.get_job(retained.id).title == "Second Developer"
    with repository.connect() as db:
        assert (
            db.execute("SELECT COUNT(*) FROM materials WHERE job_id = ?", (deleted.id,)).fetchone()[
                0
            ]
            == 0
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM application_events WHERE job_id = ?", (deleted.id,)
            ).fetchone()[0]
            == 0
        )


def test_clear_all_jobs_removes_history_resets_queue_and_allows_rediscovery(tmp_path):
    path = tmp_path / "applications.db"
    repository = ApplicationRepository(path)
    letter = tmp_path / "cover_letter.pdf"
    letter.write_bytes(b"saved document")
    for number in ("123", "456"):
        job, _ = repository.add_job(sample_job().model_copy(update={"waterlooworks_id": number}))
        repository.save_analysis(job.id, sample_analysis())
        repository.decide(job.id, ApplicationDecision.SKIP, ApprovalPolicy.APPROVE_THEN_SUBMIT)
        repository.save_material(job.id, "cover_letter", "draft", file_path=str(letter))
    repository.save_workflow({"active": True, "current_job_id": job.id})

    assert repository.clear_all_jobs() == 2

    restored = ApplicationRepository(path)
    assert restored.list_jobs() == []
    assert restored.workflow() == {}
    with restored.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM materials").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM application_events").fetchone()[0] == 0
    assert letter.read_bytes() == b"saved document"
    assert restored.clear_all_jobs() == 0
    assert restored.add_job(sample_job())[1] is True


def test_explicit_workflow_and_persistent_application_fields(tmp_path):
    path = tmp_path / "applications.db"
    repository = ApplicationRepository(path)
    job, _ = repository.add_job(sample_job())
    repository.save_analysis(job.id, sample_analysis())
    repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT)
    repository.transition(job.id, ApplicationStatus.PREPARING)
    selection = DocumentSelection(
        resume_id="software_resume",
        resume_path="C:/private/software_resume.pdf",
        waterlooworks_mappings={"C:/private/software_resume.pdf": "Software Resume"},
    )
    repository.save_document_selection(job.id, selection)
    repository.update_progress(job.id, "resume_selected", "complete", "software_resume")
    repository.transition(job.id, ApplicationStatus.APPLYING)
    pending = PendingQuestion(
        kind=QuestionKind.USER_INPUT,
        tool_name="request_user_input",
        question="Are you willing to relocate?",
        field_type="boolean",
    )
    repository.transition(job.id, ApplicationStatus.WAITING_FOR_USER)
    repository.save_run_state(job.id, json.dumps({"serialized": "state"}), pending, version="test")
    restored = ApplicationRepository(path).application(job.id)
    assert json.loads(restored["agent_state"])["serialized"] == "state"
    assert restored["selected_documents"]["resume_id"] == "software_resume"
    assert restored["cover_letter_status"] == "REQUIRED"
    assert (
        restored["uploaded_document_mappings"]["C:/private/software_resume.pdf"]
        == "Software Resume"
    )
    assert restored["progress"]["resume_selected"]["state"] == "complete"
    assert ApplicationRepository(path).get_job(job.id).status == ApplicationStatus.WAITING_FOR_USER


def test_filtered_analysis_and_skip_do_not_create_application(tmp_path):
    repository = ApplicationRepository(tmp_path / "applications.db")
    job, _ = repository.add_job(sample_job())
    repository.save_analysis(job.id, sample_analysis("FILTERED_OUT"))
    assert repository.get_job(job.id).status == ApplicationStatus.FILTERED_OUT
    with pytest.raises(KeyError):
        repository.application(job.id)


def test_rejects_invalid_transition(tmp_path):
    repository = ApplicationRepository(tmp_path / "applications.db")
    job, _ = repository.add_job(sample_job())
    with pytest.raises(ValueError, match="Invalid application transition"):
        repository.transition(job.id, ApplicationStatus.SUBMITTED)
