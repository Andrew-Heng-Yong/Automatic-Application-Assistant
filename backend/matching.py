from __future__ import annotations

import re
from dataclasses import dataclass

from backend.discovery.fields import normalize_location_fields
from backend.domain import (
    CandidateProfile,
    Job,
    JobAnalysis,
    JobPreferences,
    MatchEvidence,
)

ANALYSIS_VERSION = 2


def _contains_any(text: str, terms: list[str]) -> list[str]:
    folded = text.casefold()
    return [term for term in terms if term.casefold() in folded]


@dataclass(frozen=True)
class TitleScreening:
    should_open: bool
    reason: str
    matched_preferred_terms: tuple[str, ...] = ()
    matched_excluded_terms: tuple[str, ...] = ()


def screen_job_title(title: str, preferences: JobPreferences) -> TitleScreening:
    """Decide whether discovery should open a listing, using its visible title only."""
    normalized_title = " ".join(title.split())
    if not normalized_title:
        return TitleScreening(True, "Title is blank or unclear; open it for a safe review.")

    excluded = tuple(_contains_any(normalized_title, preferences.excluded_role_keywords))
    if excluded:
        return TitleScreening(
            False,
            "Title contains an excluded role term.",
            matched_excluded_terms=excluded,
        )

    preferred_terms = list(
        dict.fromkeys(
            term.strip()
            for term in [
                *preferences.preferred_role_keywords,
                *preferences.preferred_role_categories,
            ]
            if term.strip()
        )
    )
    if not preferred_terms:
        return TitleScreening(True, "No preferred title terms are configured.")

    preferred = tuple(_contains_any(normalized_title, preferred_terms))
    if preferred:
        return TitleScreening(
            True,
            "Title matches a preferred role term.",
            matched_preferred_terms=preferred,
        )
    return TitleScreening(False, "Title does not match any preferred role term.")


def _profile_values(profile: CandidateProfile) -> list[tuple[str, str]]:
    facts = profile.facts
    values = [(value, f"facts.skills[{index}]") for index, value in enumerate(facts.skills)]
    values.extend(
        (value, f"facts.coursework[{index}]") for index, value in enumerate(facts.coursework)
    )
    for item_index, item in enumerate(facts.employment):
        values.extend(
            (value, f"facts.employment[{item_index}].technologies[{value_index}]")
            for value_index, value in enumerate(item.technologies)
        )
        values.extend(
            (value, f"facts.employment[{item_index}].highlights[{value_index}]")
            for value_index, value in enumerate(item.highlights)
        )
    for item_index, item in enumerate(facts.projects):
        values.append((item.description, f"facts.projects[{item_index}].description"))
        values.extend(
            (value, f"facts.projects[{item_index}].technologies[{value_index}]")
            for value_index, value in enumerate(item.technologies)
        )
        values.extend(
            (value, f"facts.projects[{item_index}].highlights[{value_index}]")
            for value_index, value in enumerate(item.highlights)
        )
    return values


def _profile_paths(profile: CandidateProfile, term: str) -> list[str]:
    folded = term.casefold()
    return [path for value, path in _profile_values(profile) if folded in value.casefold()]


def evaluate_job(
    job: Job,
    profile: CandidateProfile,
    preferences: JobPreferences,
    extracted: JobAnalysis | None = None,
) -> JobAnalysis:
    role_text = job.title
    normalized_location, normalized_arrangement = normalize_location_fields(
        job.posting_text,
        location=job.location,
        work_arrangement=job.work_arrangement,
    )
    location_text = f"{normalized_location} {normalized_arrangement}"
    hard_reasons: list[str] = []
    excluded_roles = _contains_any(role_text, preferences.excluded_role_keywords)
    excluded_locations = _contains_any(location_text, preferences.excluded_locations)
    if excluded_roles:
        hard_reasons.append("Excluded role keyword: " + ", ".join(excluded_roles))
    if excluded_locations:
        hard_reasons.append("Excluded location: " + ", ".join(excluded_locations))
    work_term_numbers = [int(value) for value in re.findall(r"\b(\d{1,2})\b", job.work_term)]
    if (
        preferences.allowed_work_term_months
        and work_term_numbers
        and not any(value in preferences.allowed_work_term_months for value in work_term_numbers)
    ):
        hard_reasons.append(
            f"Work term {job.work_term!r} is outside allowed durations "
            f"{preferences.allowed_work_term_months}"
        )

    role_terms = [
        *preferences.preferred_role_keywords,
        *preferences.preferred_role_categories,
    ]
    preferred_roles = _contains_any(role_text, role_terms)
    preferred_locations = _contains_any(location_text, preferences.preferred_locations)
    allowed_locations = _contains_any(location_text, preferences.allowed_locations)
    is_remote = "remote" in location_text.casefold()
    is_hybrid = "hybrid" in location_text.casefold()
    location_known = bool(normalized_location) or is_remote or is_hybrid
    if (
        preferences.allowed_locations
        and location_known
        and not (preferred_locations or allowed_locations or is_remote or is_hybrid)
    ):
        hard_reasons.append("Location is outside configured preferred/allowed locations")

    required = list(
        dict.fromkeys(job.required_skills + (extracted.required_skills if extracted else []))
    )
    preferred = list(
        dict.fromkeys(job.preferred_skills + (extracted.preferred_skills if extracted else []))
    )
    has_qualification_facts = bool(_profile_values(profile))
    matched = (
        [skill for skill in required + preferred if _profile_paths(profile, skill)]
        if has_qualification_facts
        else []
    )
    missing = (
        [skill for skill in required if not _profile_paths(profile, skill)]
        if has_qualification_facts
        else []
    )
    if not has_qualification_facts:
        skills_match = 60
    elif required or preferred:
        skills_match = round(100 * len(matched) / max(1, len(required) + len(preferred)))
    else:
        skills_match = 60
    role_match = min(100, 45 + 18 * len(preferred_roles)) if preferred_roles else 35
    if preferred_locations:
        location_match = 100
    elif is_remote and preferences.prefer_remote:
        location_match = 95
    elif is_hybrid and preferences.prefer_hybrid:
        location_match = 90
    elif allowed_locations:
        location_match = 70
    elif not location_known:
        location_match = 50
    else:
        location_match = 20
    experience_match = (
        min(
            95,
            35
            + len(profile.facts.employment) * 10
            + len(profile.facts.projects) * 5
            + len(matched) * 5,
        )
        if has_qualification_facts
        else 60
    )
    overall = round(
        skills_match * 0.4 + experience_match * 0.25 + role_match * 0.2 + location_match * 0.15
    )
    recommendation = (
        "FILTERED_OUT" if hard_reasons or overall < preferences.auto_skip_below else "REVIEW"
    )
    qualification_reason = (
        f"Skills score {skills_match}/100 from documented candidate facts."
        if has_qualification_facts
        else "Qualification facts are not configured; skills and experience are neutral, not rejection reasons."
    )
    reasons = [
        qualification_reason,
        f"Role score {role_match}/100 based on configured role preferences.",
        f"Location score {location_match}/100 based on configured location preferences.",
    ]
    if overall < preferences.show_for_review_above and recommendation == "REVIEW":
        reasons.append(
            "Below the preferred review threshold; retained because it is not an auto-skip."
        )
    evidence = [
        MatchEvidence(
            requirement=skill,
            assessment=(
                "UNKNOWN" if not has_qualification_facts else "MATCH" if skill in matched else "GAP"
            ),
            evidence=[skill] if skill in matched else [],
            profile_paths=_profile_paths(profile, skill),
        )
        for skill in required
    ]
    return JobAnalysis(
        analysis_version=ANALYSIS_VERSION,
        job_id=job.id,
        overall_match=max(0, min(100, overall)),
        skills_match=skills_match,
        experience_match=experience_match,
        location_match=location_match,
        role_match=role_match,
        matched_skills=matched,
        missing_skills=missing,
        reasons=[*reasons, *hard_reasons],
        recommendation=recommendation,
        hard_filter_reasons=hard_reasons,
        required_skills=required,
        preferred_skills=preferred,
        education_requirements=list(
            dict.fromkeys(
                job.education_requirements + (extracted.education_requirements if extracted else [])
            )
        ),
        experience_requirements=extracted.experience_requirements if extracted else [],
        work_authorization_requirements=extracted.work_authorization_requirements
        if extracted
        else [],
        technologies=list(
            dict.fromkeys((extracted.technologies if extracted else []) + required + preferred)
        ),
        responsibilities=extracted.responsibilities if extracted else [],
        evidence=evidence,
    )
