from __future__ import annotations

import json
import re
from pathlib import Path
from typing import ClassVar

from backend.domain import (
    DocumentLibrary,
    DocumentMetadata,
    DocumentSelection,
    Job,
    JobAnalysis,
)


class DocumentLibraryError(ValueError):
    pass


class DocumentManager:
    SUPPORTED_EXTENSIONS: ClassVar = {".pdf", ".doc", ".docx"}

    def __init__(self, metadata_path: str | Path, documents_root: str | Path):
        self.metadata_path = Path(metadata_path)
        self.documents_root = Path(documents_root).resolve()

    def load(self) -> DocumentLibrary:
        if not self.metadata_path.exists():
            raise DocumentLibraryError(
                f"Document metadata not found: {self.metadata_path}. Copy documents.example.json "
                "to documents.json and add only factual local files."
            )
        try:
            return DocumentLibrary.model_validate_json(
                self.metadata_path.read_text(encoding="utf-8")
            )
        except Exception as exc:
            raise DocumentLibraryError(f"Document metadata is invalid: {exc}") from exc

    def save(self, library: DocumentLibrary) -> None:
        self.metadata_path.parent.mkdir(parents=True, exist_ok=True)
        self.metadata_path.write_text(
            json.dumps(library.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def detect(self, existing: DocumentLibrary | None = None) -> DocumentLibrary:
        """Discover supported files and preserve metadata for files already configured."""
        if not self.documents_root.is_dir():
            return DocumentLibrary()
        configured = {
            item.filename.replace("\\", "/"): item
            for item in (existing or DocumentLibrary()).documents
        }
        detected: list[DocumentMetadata] = []
        used_ids: set[str] = set()
        paths = sorted(
            (
                path
                for path in self.documents_root.rglob("*")
                if path.is_file()
                and path.suffix.casefold() in self.SUPPORTED_EXTENSIONS
                and not any(
                    part.startswith(".") for part in path.relative_to(self.documents_root).parts
                )
            ),
            key=lambda path: path.as_posix().casefold(),
        )
        for path in paths:
            relative = path.relative_to(self.documents_root).as_posix()
            if relative in configured:
                document = configured[relative]
                used_ids.add(document.id)
                detected.append(document)
                continue
            token_source = Path(relative).with_suffix("").as_posix()
            tokens = re.findall(r"[a-z0-9]+", token_source.casefold())
            category = "resume" if {"resume", "resumes", "cv"} & set(tokens) else "other"
            base_id = "_".join(tokens) or "document"
            document_id = base_id
            number = 2
            while document_id in used_ids:
                document_id = f"{base_id}_{number}"
                number += 1
            used_ids.add(document_id)
            detected.append(
                DocumentMetadata(
                    id=document_id,
                    filename=relative,
                    type=category,
                    send_policy="necessary",
                    tags=list(dict.fromkeys(tokens)),
                    description="Auto-detected local document.",
                )
            )
        return DocumentLibrary(documents=detected)

    def _safe_path(self, filename: str) -> Path:
        path = (self.documents_root / filename).resolve()
        try:
            path.relative_to(self.documents_root)
        except ValueError as exc:
            raise DocumentLibraryError(f"Document escapes the document root: {filename}") from exc
        return path

    def path_for(self, document: DocumentMetadata, *, require_exists: bool = True) -> Path:
        path = self._safe_path(document.filename)
        if require_exists and not path.is_file():
            raise DocumentLibraryError(f"Configured document does not exist: {path}")
        return path

    @staticmethod
    def score(document: DocumentMetadata, job: Job, analysis: JobAnalysis) -> int:
        terms = " ".join(
            [
                job.title,
                job.posting_text,
                *analysis.matched_skills,
                *analysis.technologies,
            ]
        ).casefold()
        matches = sum(1 for tag in document.tags if tag.casefold() in terms)
        title_tags = " ".join(document.tags).casefold()
        title_bonus = sum(1 for word in job.title.casefold().split() if word in title_tags)
        return min(100, matches * 18 + title_bonus * 8 + 5)

    def select(self, job: Job, analysis: JobAnalysis) -> DocumentSelection:
        active = [item for item in self.load().documents if item.active]
        resumes = [item for item in active if item.type == "resume"]
        if not resumes:
            raise DocumentLibraryError("At least one active resume is required")
        scored = {item.id: self.score(item, job, analysis) for item in active}
        resume = max(resumes, key=lambda item: (scored[item.id], item.id))
        requested = {value.casefold().replace(" ", "_") for value in job.required_documents}
        supporting = []
        for document in active:
            if document.type in {"resume", "cover_letter"}:
                continue
            descriptor = (
                "_".join(
                    [
                        document.id,
                        document.filename,
                        document.type,
                        document.waterlooworks_name,
                        *document.tags,
                    ]
                )
                .casefold()
                .replace(" ", "_")
            )
            required = any(value in descriptor for value in requested)
            helpful = document.send_policy == "helpful" and scored[document.id] >= 25
            if required or helpful:
                supporting.append(document)
        supporting.sort(key=lambda item: scored[item.id], reverse=True)
        supporting = supporting[:3]
        selected = [resume, *supporting]
        return DocumentSelection(
            resume_id=resume.id,
            resume_path=str(self.path_for(resume)),
            resume_waterlooworks_name=resume.waterlooworks_name,
            supporting_document_ids=[item.id for item in supporting],
            supporting_paths=[str(self.path_for(item)) for item in supporting],
            waterlooworks_mappings={
                str(self.path_for(item)): item.waterlooworks_name
                for item in selected
                if item.waterlooworks_name
            },
            scores=scored,
            reasons=[f"Selected {resume.id} as the highest-scoring active resume."],
        )
