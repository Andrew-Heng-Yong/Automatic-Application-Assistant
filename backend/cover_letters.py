from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from html import escape
from pathlib import Path

from agents import Agent, RunHooks, Runner
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer

from backend.domain import CandidateProfile, CoverLetterDraft, Job
from backend.profile import canonical_profile_path, profile_for_agent, resolve_profile_value


class CoverLetterError(ValueError):
    pass


DraftGenerator = Callable[[str], Awaitable[CoverLetterDraft]]


class CoverLetterService:
    def __init__(
        self,
        prompt_path: str | Path,
        output_directory: str | Path,
        model: str,
        generator: DraftGenerator | None = None,
        *,
        hooks: RunHooks | None = None,
    ):
        self.prompt_path = Path(prompt_path)
        self.output_directory = Path(output_directory)
        self.model = model
        self.generator = generator
        self.hooks = hooks

    def load_prompt(self) -> str:
        if not self.prompt_path.exists():
            raise CoverLetterError(f"Cover-letter prompt not found: {self.prompt_path}")
        return self.prompt_path.read_text(encoding="utf-8")

    def save_prompt(self, text: str) -> None:
        if not text.strip():
            raise CoverLetterError("Cover-letter prompt cannot be empty")
        self.prompt_path.parent.mkdir(parents=True, exist_ok=True)
        self.prompt_path.write_text(text.rstrip() + "\n", encoding="utf-8")

    async def generate_if_required(
        self,
        job: Job,
        profile: CandidateProfile,
        *,
        enabled: bool,
    ) -> tuple[CoverLetterDraft, Path] | None:
        if not job.cover_letter_required or not enabled:
            return None
        payload = json.dumps(
            {
                "job": job.model_dump(mode="json", exclude={"analysis"}),
                "candidate_profile": json.loads(profile_for_agent(profile)),
            },
            ensure_ascii=False,
            indent=2,
        )
        request = f"{self.load_prompt()}\n\nSOURCE DATA\n{payload}"
        draft = await (
            self.generator(request) if self.generator else self._generate_with_agent(request)
        )
        self._validate_provenance(draft, profile)
        return draft, self._write_pdf(job, draft)

    async def _generate_with_agent(self, request: str) -> CoverLetterDraft:
        agent = Agent(
            name="Cover letter writer",
            model=self.model,
            instructions=(
                "Write a concise, role-specific cover letter using only supplied candidate facts. "
                "Every candidate claim must be represented in provenance with the exact profile path "
                "and exact serialized value. Never infer or fabricate facts."
            ),
            output_type=CoverLetterDraft,
        )
        result = await Runner.run(agent, request, hooks=self.hooks)
        return result.final_output

    @staticmethod
    def _validate_provenance(draft: CoverLetterDraft, profile: CandidateProfile) -> None:
        if not draft.text.strip():
            raise CoverLetterError("Generated cover letter is empty")
        if not draft.provenance:
            raise CoverLetterError("Generated cover letter has no candidate-fact provenance")
        for item in draft.provenance:
            item.profile_path = canonical_profile_path(item.profile_path)
            actual = resolve_profile_value(profile, item.profile_path)
            expected = (
                json.dumps(actual, ensure_ascii=False)
                if isinstance(actual, (dict, list))
                else str(actual)
            )
            if item.value.strip() != expected.strip():
                raise CoverLetterError(
                    f"Cover-letter provenance mismatch for {item.profile_path}; generation was rejected"
                )

    def _write_pdf(self, job: Job, draft: CoverLetterDraft) -> Path:
        self.output_directory.mkdir(parents=True, exist_ok=True)
        term = datetime.now(UTC).strftime("%YW")
        stem = "_".join(
            filter(
                None,
                [
                    term,
                    self._slug(job.employer),
                    self._slug(job.title),
                    self._slug(job.waterlooworks_id),
                ],
            )
        )
        target = self.output_directory / f"{stem}.pdf"
        suffix = 2
        while target.exists():
            target = self.output_directory / f"{stem}_{suffix}.pdf"
            suffix += 1
        styles = getSampleStyleSheet()
        story = []
        for paragraph in re.split(r"\n\s*\n", draft.text.strip()):
            story.append(Paragraph(escape(paragraph).replace("\n", "<br/>"), styles["BodyText"]))
            story.append(Spacer(1, 0.14 * inch))
        SimpleDocTemplate(
            str(target),
            pagesize=LETTER,
            rightMargin=0.8 * inch,
            leftMargin=0.8 * inch,
            topMargin=0.7 * inch,
            bottomMargin=0.7 * inch,
            title=f"Cover letter - {job.employer} - {job.title}",
        ).build(story)
        return target

    @staticmethod
    def _slug(value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "_", value.casefold()).strip("_")[:48]
