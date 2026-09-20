from __future__ import annotations

import re


def field(text: str, *labels: str) -> str:
    for label in labels:
        match = re.search(rf"(?im)^\s*{re.escape(label)}\s*:\s*(.+?)\s*$", text)
        if match:
            return match.group(1).strip()
    return ""


def _join_location(*parts: str) -> str:
    result: list[str] = []
    folded = ""
    for part in parts:
        value = " ".join(part.split()).strip(" ,")
        if not value or value.casefold() in folded:
            continue
        result.append(value)
        folded = ", ".join(result).casefold()
    return ", ".join(result)


def normalize_location_fields(
    posting_text: str,
    *,
    location: str = "",
    work_arrangement: str = "",
) -> tuple[str, str]:
    """Combine WaterlooWorks address fields without scanning unrelated posting prose."""
    normalized_location = _join_location(
        location
        or field(posting_text, "Location", "Job Location")
        or field(posting_text, "Job - Address Line One"),
        field(posting_text, "Job - City"),
        field(posting_text, "Job - Province/State"),
    )
    normalized_arrangement = work_arrangement or field(
        posting_text,
        "Employment Location Arrangement",
        "Workplace Arrangement",
        "Work Arrangement",
    )
    return normalized_location, normalized_arrangement
