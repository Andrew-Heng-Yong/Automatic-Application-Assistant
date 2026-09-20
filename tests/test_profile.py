from __future__ import annotations

import json

import pytest

from backend.domain import CandidateProfile
from backend.profile import (
    ProfileError,
    canonical_profile_path,
    find_screening_answer,
    learn_screening_answer,
    load_profile,
    resolve_profile_value,
    save_profile,
)


def profile_data() -> dict:
    return {
        "facts": {
            "skills": ["Python"],
            "screening_answers": [
                {
                    "question": "Are you authorized to work in Canada?",
                    "answer": "Yes",
                    "approved": True,
                }
            ],
        }
    }


def test_profile_path_resolution_requires_an_exact_fact():
    profile = CandidateProfile.model_validate(profile_data())
    assert resolve_profile_value(profile, "facts.skills[0]") == "Python"
    assert resolve_profile_value(profile, "facts.screening_answers[0].answer") == "Yes"
    with pytest.raises(ProfileError):
        resolve_profile_value(profile, "facts.skills[2]")


def test_model_payload_prefix_is_normalized_for_profile_provenance():
    profile = CandidateProfile.model_validate(profile_data())
    path = "candidate_profile.facts.screening_answers[0].answer"

    assert canonical_profile_path(path) == "facts.screening_answers[0].answer"
    assert resolve_profile_value(profile, path) == "Yes"
    assert resolve_profile_value(profile, f"$.{path}") == "Yes"


def test_only_approved_exact_screening_answers_are_reused():
    data = profile_data()
    data["facts"]["screening_answers"].append(
        {"question": "Are you willing to relocate?", "answer": "No", "approved": False}
    )
    profile = CandidateProfile.model_validate(data)
    answer = find_screening_answer(profile, "ARE YOU AUTHORIZED TO WORK IN CANADA?")
    assert answer is not None and answer.answer == "Yes"
    assert find_screening_answer(profile, "Are you willing to relocate?") is None


def test_agent_can_learn_and_reuse_a_user_screening_answer():
    profile = CandidateProfile.model_validate(profile_data())

    updated = learn_screening_answer(
        profile,
        "Are you willing to relocate?",
        "Yes, within Ontario",
    )

    learned = find_screening_answer(updated, "ARE YOU WILLING TO RELOCATE?")
    assert learned is not None
    assert learned.answer == "Yes, within Ontario"
    assert learned.approved is True
    assert learned.learned is True


def test_learning_updates_an_existing_unapproved_answer_without_duplication():
    data = profile_data()
    data["facts"]["screening_answers"].append(
        {
            "question": "Are you willing to relocate?",
            "answer": "Not set",
            "approved": False,
            "notes": "Confirm with user",
        }
    )
    profile = CandidateProfile.model_validate(data)

    updated = learn_screening_answer(profile, "Are you willing to relocate?", "No")

    assert len(updated.facts.screening_answers) == 2
    learned = updated.facts.screening_answers[1]
    assert learned.answer == "No"
    assert learned.approved is True
    assert learned.learned is True
    assert learned.notes == "Confirm with user"


def test_invalid_profile_is_reported(tmp_path):
    path = tmp_path / "candidate_profile.json"
    path.write_text(json.dumps({"facts": {"screening_answers": "invalid"}}), encoding="utf-8")
    with pytest.raises(ProfileError, match="invalid"):
        load_profile(path)


def test_legacy_identity_is_ignored_and_does_not_block_profile(tmp_path):
    path = tmp_path / "candidate_profile.json"
    data = profile_data()
    data["facts"]["identity"] = {
        "full_name": "Example Candidate",
        "email": "alex@example.com",
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    profile = load_profile(path)
    assert "identity" not in profile.facts.model_dump()


def test_missing_profile_is_an_empty_optional_profile(tmp_path):
    profile = load_profile(tmp_path / "candidate_profile.json")
    assert profile == CandidateProfile()


def test_profile_editor_data_round_trips_with_screening_answers(tmp_path):
    path = tmp_path / "candidate_profile.json"
    profile = CandidateProfile.model_validate(profile_data())
    save_profile(profile, path)
    restored = load_profile(path)
    assert restored.facts.screening_answers[0].approved is True
    assert find_screening_answer(restored, "Are you authorized to work in Canada?") is not None


def test_legacy_top_level_screening_answers_are_migrated():
    data = profile_data()
    answers = data["facts"].pop("screening_answers")
    data["screening_answers"] = answers
    profile = CandidateProfile.model_validate(data)
    assert profile.facts.screening_answers[0].answer == "Yes"
