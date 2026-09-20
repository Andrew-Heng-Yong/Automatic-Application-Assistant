from __future__ import annotations

import re

from backend.domain import JobCreate
from backend.repository import ApplicationRepository

from .fields import field as _field
from .fields import normalize_location_fields


def parse_waterlooworks_text(
    posting_text: str,
    *,
    url: str = "",
    employer: str = "",
    title: str = "",
    location: str = "",
) -> JobCreate:
    """Normalize text copied from a WaterlooWorks quick-view into the common schema."""
    clean = posting_text.strip()
    if not clean:
        raise ValueError("Posting text is required")
    normalized_employer = employer or _field(clean, "Organization", "Employer", "Company")
    normalized_title = title or _field(clean, "Job Title", "Position Title", "Role")
    normalized_location, normalized_arrangement = normalize_location_fields(
        clean,
        location=location,
    )
    if not normalized_employer:
        normalized_employer = "Unknown employer"
    if not normalized_title:
        normalized_title = clean.splitlines()[0].strip()[:160] or "Untitled role"
    return JobCreate(
        waterlooworks_id=_field(clean, "Job ID", "Posting ID"),
        employer=normalized_employer,
        title=normalized_title,
        location=normalized_location,
        work_arrangement=normalized_arrangement,
        url=url or _field(clean, "Job URL", "Application URL"),
        posting_text=clean,
        deadline=_field(clean, "Application Deadline", "Deadline"),
        work_term=_field(clean, "Work Term", "Work Term Duration", "Duration"),
        required_documents=[
            value.strip()
            for value in re.split(
                r"[,;]",
                _field(clean, "Application Documents Required", "Required Documents"),
            )
            if value.strip()
        ],
        cover_letter_required="cover letter"
        in _field(clean, "Application Documents Required", "Required Documents").casefold(),
        source="waterlooworks",
    )


def import_job(repository: ApplicationRepository, create: JobCreate):
    """Store one normalized job; repository fingerprinting performs deduplication."""
    return repository.add_job(create)
