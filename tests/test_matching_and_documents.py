from __future__ import annotations

import json

from backend.documents import DocumentManager
from backend.domain import (
    CandidateProfile,
    DocumentLibrary,
    DocumentMetadata,
    JobAnalysis,
    JobCreate,
    JobPreferences,
)
from backend.matching import evaluate_job, screen_job_title
from backend.repository import ApplicationRepository


def profile() -> CandidateProfile:
    return CandidateProfile.model_validate(
        {
            "facts": {
                "skills": ["Python", "C++", "ROS2", "Linux"],
                "coursework": ["Algorithms"],
                "projects": [
                    {
                        "name": "Robot",
                        "description": "Autonomous robot",
                        "technologies": ["ROS2", "computer vision"],
                    }
                ],
            }
        }
    )


def job(
    repository: ApplicationRepository,
    *,
    title="Robotics Software Co-op",
    location="Waterloo, Ontario",
    text="Python C++ ROS2",
):
    return repository.add_job(
        JobCreate(
            employer="Robots Inc",
            title=title,
            location=location,
            posting_text=text,
            required_skills=["Python", "C++", "CUDA"],
        )
    )[0]


def preferences() -> JobPreferences:
    return JobPreferences(
        preferred_locations=["Waterloo", "Toronto", "Remote"],
        allowed_locations=["Ontario"],
        preferred_role_keywords=["robotics", "software", "machine learning"],
        excluded_role_keywords=["sales"],
        excluded_locations=["Quebec"],
        auto_skip_below=50,
        show_for_review_above=70,
    )


def test_matching_respects_location_role_and_candidate_facts(tmp_path):
    repository = ApplicationRepository(tmp_path / "db.sqlite")
    analysis = evaluate_job(job(repository), profile(), preferences())
    assert analysis.location_match == 100
    assert analysis.role_match >= 80
    assert set(analysis.matched_skills) == {"Python", "C++"}
    assert analysis.missing_skills == ["CUDA"]
    assert analysis.recommendation == "REVIEW"


def test_hard_exclusions_filter_role_and_location(tmp_path):
    repository = ApplicationRepository(tmp_path / "db.sqlite")
    excluded = job(repository, title="Technical Sales", location="Montreal, Quebec")
    analysis = evaluate_job(excluded, profile(), preferences())
    assert analysis.recommendation == "FILTERED_OUT"
    assert any("Excluded role" in reason for reason in analysis.hard_filter_reasons)
    assert any("Excluded location" in reason for reason in analysis.hard_filter_reasons)


def test_empty_qualification_profile_is_neutral_and_description_words_are_not_title_filters(
    tmp_path,
):
    repository = ApplicationRepository(tmp_path / "db.sqlite")
    stored = job(
        repository,
        title="AI Software Developer",
        location="Oakville, Ontario",
        text="Build healthcare software that supports sales teams.",
    )

    analysis = evaluate_job(stored, CandidateProfile(), preferences())

    assert analysis.skills_match == 60
    assert analysis.experience_match == 60
    assert analysis.missing_skills == []
    assert {item.assessment for item in analysis.evidence} == {"UNKNOWN"}
    assert analysis.recommendation == "REVIEW"
    assert not any("Excluded role" in reason for reason in analysis.hard_filter_reasons)


def test_unknown_location_is_not_treated_as_a_known_out_of_area_location(tmp_path):
    repository = ApplicationRepository(tmp_path / "db.sqlite")
    stored = job(repository, location="")

    analysis = evaluate_job(stored, CandidateProfile(), preferences())

    assert analysis.location_match == 50
    assert not any("Location is outside" in reason for reason in analysis.hard_filter_reasons)


def test_title_screening_runs_before_description_review():
    configured = preferences()

    preferred = screen_job_title("Robotics Software Developer", configured)
    excluded = screen_job_title("Software Sales Associate", configured)
    unrelated = screen_job_title("Accounting Assistant", configured)
    unclear = screen_job_title("", configured)

    assert preferred.should_open is True
    assert preferred.matched_preferred_terms == ("robotics", "software")
    assert excluded.should_open is False
    assert excluded.matched_excluded_terms == ("sales",)
    assert unrelated.should_open is False
    assert unclear.should_open is True


def test_work_term_constraint_is_a_hard_filter(tmp_path):
    repository = ApplicationRepository(tmp_path / "db.sqlite")
    stored = repository.add_job(
        JobCreate(
            employer="Robots Inc",
            title="Robotics Software Co-op",
            location="Waterloo, Ontario",
            posting_text="Python C++ ROS2",
            work_term="12 months",
        )
    )[0]
    configured = preferences().model_copy(update={"allowed_work_term_months": [4, 8]})
    analysis = evaluate_job(stored, profile(), configured)
    assert analysis.recommendation == "FILTERED_OUT"
    assert any("Work term" in reason for reason in analysis.hard_filter_reasons)


def test_document_metadata_selection_and_waterlooworks_mapping(tmp_path):
    root = tmp_path / "documents"
    (root / "resumes").mkdir(parents=True)
    (root / "portfolios").mkdir()
    for relative in [
        "resumes/software.pdf",
        "resumes/robotics.pdf",
        "portfolios/projects.pdf",
    ]:
        (root / relative).write_bytes(b"pdf")
    metadata = tmp_path / "documents.json"
    metadata.write_text(
        json.dumps(
            {
                "documents": [
                    {
                        "id": "software",
                        "filename": "resumes/software.pdf",
                        "type": "resume",
                        "tags": ["web"],
                        "waterlooworks_name": "Software Resume",
                    },
                    {
                        "id": "robotics",
                        "filename": "resumes/robotics.pdf",
                        "type": "resume",
                        "tags": ["robotics", "ROS2", "C++"],
                        "waterlooworks_name": "Robotics Resume",
                    },
                    {
                        "id": "projects",
                        "filename": "portfolios/projects.pdf",
                        "type": "other",
                        "tags": ["robotics", "projects"],
                        "waterlooworks_name": "Project Portfolio",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    repository = ApplicationRepository(tmp_path / "db.sqlite")
    stored = job(repository)
    analysis = JobAnalysis(overall_match=90, matched_skills=["C++", "ROS2"], technologies=["ROS2"])
    selection = DocumentManager(metadata, root).select(stored, analysis)
    assert selection.resume_id == "robotics"
    assert selection.resume_waterlooworks_name == "Robotics Resume"
    assert selection.waterlooworks_mappings[selection.resume_path] == "Robotics Resume"
    assert "projects" in selection.supporting_document_ids


def test_document_auto_detection_classifies_files_and_preserves_metadata(tmp_path):
    root = tmp_path / "documents"
    (root / "resumes").mkdir(parents=True)
    (root / "portfolios").mkdir()
    (root / "resumes" / "robotics_resume.pdf").write_bytes(b"pdf")
    (root / "portfolios" / "project_portfolio.docx").write_bytes(b"docx")
    (root / "notes.txt").write_text("ignore", encoding="utf-8")
    manager = DocumentManager(tmp_path / "documents.json", root)
    existing = DocumentLibrary(
        documents=[
            DocumentMetadata(
                id="robotics",
                filename="resumes/robotics_resume.pdf",
                type="resume",
                waterlooworks_name="My Robotics Resume",
            )
        ]
    )

    detected = manager.detect(existing)

    assert [item.filename for item in detected.documents] == [
        "portfolios/project_portfolio.docx",
        "resumes/robotics_resume.pdf",
    ]
    resume = next(item for item in detected.documents if item.id == "robotics")
    portfolio = next(item for item in detected.documents if item.id != "robotics")
    assert resume.waterlooworks_name == "My Robotics Resume"
    assert portfolio.type == "other"
    assert portfolio.send_policy == "necessary"


def test_other_document_send_policy_controls_optional_supporting_files(tmp_path):
    root = tmp_path / "documents"
    root.mkdir()
    for filename in ("resume.pdf", "portfolio.pdf"):
        (root / filename).write_bytes(b"pdf")
    metadata = tmp_path / "documents.json"
    repository = ApplicationRepository(tmp_path / "db.sqlite")
    stored = job(repository)
    analysis = JobAnalysis(
        overall_match=90,
        matched_skills=["C++", "ROS2"],
        technologies=["ROS2"],
    )

    def selected_supporting(policy: str) -> list[str]:
        metadata.write_text(
            json.dumps(
                {
                    "documents": [
                        {"id": "resume", "filename": "resume.pdf", "type": "resume"},
                        {
                            "id": "portfolio",
                            "filename": "portfolio.pdf",
                            "type": "other",
                            "send_policy": policy,
                            "tags": ["robotics", "ROS2", "C++"],
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        return DocumentManager(metadata, root).select(stored, analysis).supporting_document_ids

    assert selected_supporting("necessary") == []
    assert selected_supporting("helpful") == ["portfolio"]
