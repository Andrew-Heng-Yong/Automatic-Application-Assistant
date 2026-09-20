from __future__ import annotations

import json
import re
from pathlib import Path

from backend.domain import CandidateProfile, ScreeningAnswer
from backend.domain.models import CandidateFacts


class ProfileError(ValueError):
    pass


def load_profile(path: str | Path) -> CandidateProfile:
    profile_path = Path(path)
    if not profile_path.exists():
        return CandidateProfile()
    try:
        profile = CandidateProfile.model_validate_json(profile_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ProfileError(f"Pre-screening answers file is invalid: {exc}") from exc
    return profile


def save_profile(profile: CandidateProfile, path: str | Path) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(profile.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def find_screening_answer(profile: CandidateProfile, question: str) -> ScreeningAnswer | None:
    normalized = _normalize_question(question)
    for item in profile.facts.screening_answers:
        if item.approved and _normalize_question(item.question) == normalized:
            return item
    return None


def learn_screening_answer(
    profile: CandidateProfile,
    question: str,
    answer: str | bool | int | float,
) -> CandidateProfile:
    """Add or update an approved answer supplied during an agent pause."""
    normalized = _normalize_question(question)
    if not normalized:
        raise ProfileError("A learned screening answer requires a question")
    if isinstance(answer, str) and not answer.strip():
        raise ProfileError("A learned screening answer cannot be blank")

    updated = profile.model_copy(deep=True)
    for index, item in enumerate(updated.facts.screening_answers):
        if _normalize_question(item.question) == normalized:
            updated.facts.screening_answers[index] = ScreeningAnswer(
                question=question.strip(),
                answer=answer,
                approved=True,
                learned=True,
                notes=item.notes,
            )
            return updated

    updated.facts.screening_answers.append(
        ScreeningAnswer(
            question=question.strip(),
            answer=answer,
            approved=True,
            learned=True,
        )
    )
    return updated


def _normalize_question(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def profile_for_agent(profile: CandidateProfile) -> str:
    """Serialize facts and explicitly approved preferences without local file metadata."""
    return json.dumps(profile.model_dump(mode="json"), ensure_ascii=False, indent=2)


def canonical_profile_path(json_path: str) -> str:
    """Normalize dotted, JSONPath, or JSON Pointer paths to the ``facts.*`` root."""
    normalized = json_path.strip()
    if normalized.startswith("#/"):
        normalized = normalized[1:]
    if normalized.startswith("/"):
        pointer_tokens = [
            token.replace("~1", "/").replace("~0", "~")
            for token in normalized.split("/")[1:]
            if token
        ]
        if pointer_tokens and pointer_tokens[0] == "candidate_profile":
            pointer_tokens.pop(0)
        if not pointer_tokens:
            return ""
        normalized = pointer_tokens[0]
        for token in pointer_tokens[1:]:
            normalized += f"[{token}]" if token.isdigit() else f".{token}"
    if normalized.startswith("$."):
        normalized = normalized[2:]
    if normalized.startswith("candidate_profile."):
        normalized = normalized.removeprefix("candidate_profile.")
    root_match = re.match(r"[^.\[\]]+", normalized)
    if root_match and root_match.group(0) in CandidateFacts.model_fields:
        normalized = f"facts.{normalized}"
    return normalized


def resolve_profile_value(profile: CandidateProfile, json_path: str):
    """Resolve a simple dotted/list-index path such as facts.skills[0]."""
    value = profile.model_dump(mode="python")
    normalized_path = canonical_profile_path(json_path)
    if not re.findall(r"[^.\[\]]+", normalized_path):
        raise ProfileError(f"Invalid profile path: {json_path}")
    # ``findall`` with a capture only returns the capture, so tokenize directly.
    raw_tokens = re.findall(r"[^.\[\]]+", normalized_path)
    try:
        for token in raw_tokens:
            if isinstance(value, list):
                value = value[int(token)]
            elif isinstance(value, dict):
                value = value[token]
            else:
                raise KeyError(token)
    except (KeyError, IndexError, ValueError) as exc:
        raise ProfileError(f"Unknown candidate-profile path: {json_path}") from exc
    return value
