from __future__ import annotations

import asyncio

import pytest

from backend.cover_letters import CoverLetterError, CoverLetterService
from backend.domain import CandidateProfile, CoverLetterDraft, JobCreate, ProvenanceItem
from backend.repository import ApplicationRepository


def candidate() -> CandidateProfile:
    return CandidateProfile.model_validate(
        {
            "facts": {
                "skills": ["Python"],
            }
        }
    )


def make_job(tmp_path, required=True):
    repository = ApplicationRepository(tmp_path / "db.sqlite")
    return repository.add_job(
        JobCreate(
            waterlooworks_id=f"cover-{required}",
            employer="ACME",
            title="Python Developer",
            posting_text="Build Python",
            cover_letter_required=required,
        )
    )[0]


def test_cover_letter_generated_only_when_required_and_saved_uniquely(tmp_path):
    async def generator(_request: str) -> CoverLetterDraft:
        return CoverLetterDraft(
            text="Dear Hiring Team,\n\nI use Python.\n\nSincerely,\nTaylor Test",
            provenance=[
                ProvenanceItem(profile_path="candidate_profile.facts.skills[0]", value="Python")
            ],
        )

    prompt = tmp_path / "prompt.md"
    prompt.write_text("Use only facts.", encoding="utf-8")
    service = CoverLetterService(prompt, tmp_path / "generated", "test", generator=generator)
    assert (
        asyncio.run(
            service.generate_if_required(
                make_job(tmp_path, required=False), candidate(), enabled=True
            )
        )
        is None
    )
    first = asyncio.run(
        service.generate_if_required(make_job(tmp_path, required=True), candidate(), enabled=True)
    )
    second = asyncio.run(
        service.generate_if_required(make_job(tmp_path, required=True), candidate(), enabled=True)
    )
    assert first is not None and first[1].is_file()
    assert second is not None and second[1].is_file()
    assert first[1] != second[1]
    assert first[0].provenance[0].profile_path == "facts.skills[0]"


def test_cover_letter_rejects_fabricated_provenance(tmp_path):
    async def generator(_request: str) -> CoverLetterDraft:
        return CoverLetterDraft(
            text="I have CUDA experience.",
            provenance=[ProvenanceItem(profile_path="facts.skills[0]", value="CUDA")],
        )

    prompt = tmp_path / "prompt.md"
    prompt.write_text("Use only facts.", encoding="utf-8")
    service = CoverLetterService(prompt, tmp_path / "generated", "test", generator=generator)
    with pytest.raises(CoverLetterError, match="provenance mismatch"):
        asyncio.run(service.generate_if_required(make_job(tmp_path), candidate(), enabled=True))
