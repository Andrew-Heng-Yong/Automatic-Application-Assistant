from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


class ApplicationStatus(StrEnum):
    DISCOVERED = "DISCOVERED"
    FILTERED_OUT = "FILTERED_OUT"
    REVIEW = "REVIEW"
    SKIPPED = "SKIPPED"
    APPROVED = "APPROVED"
    PREPARING = "PREPARING"
    APPLYING = "APPLYING"
    WAITING_FOR_USER = "WAITING_FOR_USER"
    READY_TO_SUBMIT = "READY_TO_SUBMIT"
    SUBMITTING = "SUBMITTING"
    SUBMITTED = "SUBMITTED"
    FAILED = "FAILED"


class ApplicationDecision(StrEnum):
    APPLY = "APPLY"
    SKIP = "SKIP"


class ApprovalPolicy(StrEnum):
    PREPARE_ONLY = "PREPARE_ONLY"
    APPROVE_THEN_SUBMIT = "APPROVE_THEN_SUBMIT"
    APPLY_AUTHORIZES_SUBMISSION = "APPLY_AUTHORIZES_SUBMISSION"


class QuestionKind(StrEnum):
    USER_INPUT = "USER_INPUT"
    USER_INTERVENTION = "USER_INTERVENTION"
    SUBMISSION_APPROVAL_REQUIRED = "SUBMISSION_APPROVAL_REQUIRED"


class Education(BaseModel):
    institution: str
    program: str
    degree: str = ""
    start_date: str = ""
    expected_graduation: str = ""
    details: list[str] = Field(default_factory=list)


class Experience(BaseModel):
    organization: str
    title: str
    start_date: str = ""
    end_date: str = ""
    highlights: list[str] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)


class Project(BaseModel):
    name: str
    description: str
    highlights: list[str] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)
    url: str = ""


class WorkAuthorization(BaseModel):
    country: str = "Canada"
    authorized: bool | None = None
    sponsorship_required: bool | None = None
    details: str = ""


class Availability(BaseModel):
    start_date: str = ""
    end_date: str = ""
    work_term_months: list[int] = Field(default_factory=list)
    willing_to_relocate: bool | None = None


class ScreeningAnswer(BaseModel):
    question: str
    answer: str | bool | int | float
    approved: bool = True
    learned: bool = False
    notes: str = ""


class PersonalInfo(BaseModel):
    full_name: str = ""
    email: str = ""
    phone: str = ""
    address: str = ""
    city: str = ""
    province_or_state: str = ""
    postal_or_zip_code: str = ""
    country: str = ""
    linkedin_url: str = ""
    github_url: str = ""
    portfolio_url: str = ""


class CandidateFacts(BaseModel):
    personal_info: PersonalInfo = Field(default_factory=PersonalInfo)
    education: list[Education] = Field(default_factory=list)
    employment: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    coursework: list[str] = Field(default_factory=list)
    links: dict[str, str] = Field(default_factory=dict)
    work_authorization: list[WorkAuthorization] = Field(default_factory=list)
    availability: Availability = Field(default_factory=Availability)
    work_term_details: dict[str, str] = Field(default_factory=dict)
    screening_answers: list[ScreeningAnswer] = Field(default_factory=list)

    @field_validator("screening_answers", mode="before")
    @classmethod
    def migrate_screening_answer_mapping(cls, value):
        if isinstance(value, dict):
            return [
                {"question": question, "answer": answer, "approved": True}
                for question, answer in value.items()
            ]
        return value


class CandidateProfile(BaseModel):
    schema_version: int = 3
    facts: CandidateFacts = Field(default_factory=CandidateFacts)

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_top_level_answers(cls, value):
        if isinstance(value, dict) and isinstance(value.get("facts"), dict):
            migrated = dict(value)
            facts = dict(migrated["facts"])
            if "screening_answers" not in facts and migrated.get("screening_answers") is not None:
                facts["screening_answers"] = migrated["screening_answers"]
            migrated["facts"] = facts
            return migrated
        return value

    @model_validator(mode="after")
    def use_current_schema_version(self) -> CandidateProfile:
        self.schema_version = 3
        return self


class JobPreferences(BaseModel):
    schema_version: int = 1
    preferred_locations: list[str] = Field(default_factory=list)
    allowed_locations: list[str] = Field(default_factory=lambda: ["Ontario"])
    excluded_locations: list[str] = Field(default_factory=list)
    maximum_distance_km: float | None = Field(default=None, ge=0)
    prefer_remote: bool = True
    prefer_hybrid: bool = True
    preferred_role_keywords: list[str] = Field(default_factory=list)
    preferred_role_categories: list[str] = Field(default_factory=list)
    excluded_role_keywords: list[str] = Field(default_factory=list)
    allowed_work_term_months: list[int] = Field(default_factory=list)
    auto_skip_below: int = Field(default=50, ge=0, le=100)
    show_for_review_above: int = Field(default=70, ge=0, le=100)
    generate_cover_letters: bool = True

    @model_validator(mode="after")
    def thresholds_are_ordered(self) -> JobPreferences:
        if self.auto_skip_below > self.show_for_review_above:
            raise ValueError("auto_skip_below cannot exceed show_for_review_above")
        return self


class JobCreate(BaseModel):
    waterlooworks_id: str = ""
    employer: str
    title: str
    location: str = ""
    work_arrangement: str = ""
    url: str = ""
    posting_text: str
    required_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    education_requirements: list[str] = Field(default_factory=list)
    work_term: str = ""
    deadline: str = ""
    required_documents: list[str] = Field(default_factory=list)
    cover_letter_required: bool = False
    other_requirements: list[str] = Field(default_factory=list)
    source: str = "waterlooworks"


class Job(JobCreate):
    id: str
    fingerprint: str
    discovered_at: str
    updated_at: str
    status: ApplicationStatus = ApplicationStatus.DISCOVERED
    analysis: JobAnalysis | None = None


class MatchEvidence(BaseModel):
    requirement: str
    assessment: Literal["MATCH", "PARTIAL", "GAP", "UNKNOWN"]
    evidence: list[str] = Field(default_factory=list)
    profile_paths: list[str] = Field(default_factory=list)


class JobAnalysis(BaseModel):
    analysis_version: int = 1
    job_id: str = ""
    overall_match: int = Field(ge=0, le=100)
    skills_match: int = Field(default=0, ge=0, le=100)
    experience_match: int = Field(default=0, ge=0, le=100)
    location_match: int = Field(default=0, ge=0, le=100)
    role_match: int = Field(default=0, ge=0, le=100)
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
    recommendation: Literal["FILTERED_OUT", "REVIEW"] = "REVIEW"
    hard_filter_reasons: list[str] = Field(default_factory=list)
    required_skills: list[str] = Field(default_factory=list)
    preferred_skills: list[str] = Field(default_factory=list)
    education_requirements: list[str] = Field(default_factory=list)
    experience_requirements: list[str] = Field(default_factory=list)
    work_authorization_requirements: list[str] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)
    evidence: list[MatchEvidence] = Field(default_factory=list)

    @property
    def suitability_score(self) -> int:
        return self.overall_match

    @property
    def match_summary(self) -> str:
        return "; ".join(self.reasons) or ", ".join(self.matched_skills)

    @property
    def gaps_summary(self) -> str:
        return ", ".join(self.missing_skills)


DocumentType = Literal[
    "resume", "portfolio", "project_details", "transcript", "other", "cover_letter"
]


class DocumentMetadata(BaseModel):
    id: str
    filename: str
    type: DocumentType
    send_policy: Literal["necessary", "helpful"] = "helpful"
    tags: list[str] = Field(default_factory=list)
    waterlooworks_name: str = ""
    active: bool = True
    description: str = ""


class DocumentLibrary(BaseModel):
    schema_version: int = 1
    documents: list[DocumentMetadata] = Field(default_factory=list)


class DocumentSelection(BaseModel):
    resume_id: str = ""
    resume_path: str = ""
    resume_waterlooworks_name: str = ""
    supporting_document_ids: list[str] = Field(default_factory=list)
    supporting_paths: list[str] = Field(default_factory=list)
    waterlooworks_mappings: dict[str, str] = Field(default_factory=dict)
    scores: dict[str, int] = Field(default_factory=dict)
    reasons: list[str] = Field(default_factory=list)


class ProvenanceItem(BaseModel):
    profile_path: str
    value: str


class CoverLetterDraft(BaseModel):
    text: str
    provenance: list[ProvenanceItem] = Field(default_factory=list)


class MaterialPlan(BaseModel):
    selected_resume_id: str = ""
    selected_resume_path: str = ""
    supporting_document_paths: list[str] = Field(default_factory=list)
    cover_letter_path: str = ""
    cover_letter_generated: bool = False


class PendingQuestion(BaseModel):
    kind: QuestionKind
    tool_name: str
    question: str
    field_type: str = "text"
    choices: list[str] = Field(default_factory=list)
    context: str = ""


class ApplicationOutcome(BaseModel):
    status: Literal["READY_TO_SUBMIT", "SUBMITTED", "WAITING_FOR_USER", "FAILED"]
    message: str
    application_url: str = ""
    submission_reference: str = ""


class DiscoveryOutcome(BaseModel):
    job_id: str = ""
    exhausted: bool = False
    discovered: int = 0
    deduplicated: int = 0
    analyzed: int = 0
    title_filtered_out: int = 0
    filtered_out: int = 0
    ready_for_review: int = 0
    message: str = ""


class RunUpdate(BaseModel):
    status: ApplicationStatus
    message: str
    pending_question: PendingQuestion | None = None
    output: Any = None
    updated_at: datetime = Field(default_factory=datetime.utcnow)
