from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from backend.domain import (
    ApplicationDecision,
    ApplicationStatus,
    ApprovalPolicy,
    DocumentSelection,
    Job,
    JobAnalysis,
    JobCreate,
    PendingQuestion,
)
from backend.domain.transitions import assert_transition


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def job_fingerprint(job: JobCreate) -> str:
    stable = job.waterlooworks_id.strip().casefold() or job.url.strip().casefold()
    parts = [job.source, stable or job.employer, job.title, job.location]
    if not stable:
        parts.append(job.posting_text[:1000])
    normalized = "|".join(" ".join(part.casefold().split()) for part in parts)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


class ApplicationRepository:
    def __init__(self, database_path: str | Path):
        self.path = Path(database_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA journal_mode = WAL")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _migrate(self) -> None:
        with self.connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL UNIQUE,
                    waterlooworks_id TEXT NOT NULL DEFAULT '', employer TEXT NOT NULL,
                    title TEXT NOT NULL, location TEXT NOT NULL DEFAULT '',
                    work_arrangement TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',
                    posting_text TEXT NOT NULL, required_skills_json TEXT NOT NULL DEFAULT '[]',
                    preferred_skills_json TEXT NOT NULL DEFAULT '[]',
                    education_requirements_json TEXT NOT NULL DEFAULT '[]',
                    deadline TEXT NOT NULL DEFAULT '', work_term TEXT NOT NULL DEFAULT '',
                    required_documents_json TEXT NOT NULL DEFAULT '[]',
                    cover_letter_required INTEGER NOT NULL DEFAULT 0,
                    other_requirements_json TEXT NOT NULL DEFAULT '[]', source TEXT NOT NULL,
                    discovered_at TEXT NOT NULL, status TEXT NOT NULL,
                    analysis_json TEXT, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS applications (
                    job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
                    decision TEXT, decision_at TEXT, application_started_at TEXT,
                    application_completed_at TEXT, application_url TEXT NOT NULL DEFAULT '',
                    approval_policy TEXT NOT NULL, session_id TEXT NOT NULL,
                    agent_state TEXT, agent_state_version TEXT,
                    pending_question_json TEXT, application_result TEXT,
                    selected_documents_json TEXT, generated_cover_letter_path TEXT NOT NULL DEFAULT '',
                    cover_letter_status TEXT NOT NULL DEFAULT 'NOT_REQUIRED',
                    uploaded_document_mappings_json TEXT NOT NULL DEFAULT '{}',
                    progress_json TEXT NOT NULL DEFAULT '{}', errors_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS materials (
                    id TEXT PRIMARY KEY, job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL, version TEXT NOT NULL, file_path TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL DEFAULT '', provenance_json TEXT NOT NULL DEFAULT '[]',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS application_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    event_type TEXT NOT NULL, payload_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS workflow_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    payload_json TEXT NOT NULL
                );
                """
            )
            self._ensure_columns(
                db,
                "jobs",
                {
                    "waterlooworks_id": "TEXT NOT NULL DEFAULT ''",
                    "work_arrangement": "TEXT NOT NULL DEFAULT ''",
                    "required_skills_json": "TEXT NOT NULL DEFAULT '[]'",
                    "preferred_skills_json": "TEXT NOT NULL DEFAULT '[]'",
                    "education_requirements_json": "TEXT NOT NULL DEFAULT '[]'",
                    "required_documents_json": "TEXT NOT NULL DEFAULT '[]'",
                    "cover_letter_required": "INTEGER NOT NULL DEFAULT 0",
                    "other_requirements_json": "TEXT NOT NULL DEFAULT '[]'",
                },
            )
            self._ensure_columns(
                db,
                "applications",
                {
                    "selected_documents_json": "TEXT",
                    "generated_cover_letter_path": "TEXT NOT NULL DEFAULT ''",
                    "cover_letter_status": "TEXT NOT NULL DEFAULT 'NOT_REQUIRED'",
                    "uploaded_document_mappings_json": "TEXT NOT NULL DEFAULT '{}'",
                    "progress_json": "TEXT NOT NULL DEFAULT '{}'",
                },
            )

    @staticmethod
    def _ensure_columns(db: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
        existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
        for name, declaration in columns.items():
            if name not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")

    def add_job(self, create: JobCreate) -> tuple[Job, bool]:
        fingerprint = job_fingerprint(create)
        now = utc_now()
        job_id = str(uuid.uuid4())
        with self.connect() as db:
            existing = db.execute(
                "SELECT * FROM jobs WHERE fingerprint = ?", (fingerprint,)
            ).fetchone()
            if existing:
                return self._row_to_job(existing), False
            db.execute(
                """INSERT INTO jobs
                (id, fingerprint, waterlooworks_id, employer, title, location, work_arrangement,
                 url, posting_text, required_skills_json, preferred_skills_json,
                 education_requirements_json, deadline, work_term, required_documents_json,
                 cover_letter_required, other_requirements_json, source, discovered_at, status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    job_id,
                    fingerprint,
                    create.waterlooworks_id.strip(),
                    create.employer.strip(),
                    create.title.strip(),
                    create.location.strip(),
                    create.work_arrangement.strip(),
                    create.url.strip(),
                    create.posting_text.strip(),
                    json.dumps(create.required_skills),
                    json.dumps(create.preferred_skills),
                    json.dumps(create.education_requirements),
                    create.deadline.strip(),
                    create.work_term.strip(),
                    json.dumps(create.required_documents),
                    int(create.cover_letter_required),
                    json.dumps(create.other_requirements),
                    create.source.strip() or "waterlooworks",
                    now,
                    ApplicationStatus.DISCOVERED.value,
                    now,
                ),
            )
            self._event(db, job_id, "JOB_DISCOVERED", create.model_dump(mode="json"))
        return self.get_job(job_id), True

    def get_job(self, job_id: str) -> Job:
        with self.connect() as db:
            row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise KeyError(f"Unknown job: {job_id}")
        return self._row_to_job(row)

    def list_jobs(self) -> list[Job]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM jobs ORDER BY discovered_at DESC").fetchall()
        return [self._row_to_job(row) for row in rows]

    def list_queue_jobs(self) -> list[tuple[Job, dict[str, Any]]]:
        """Load queue rows and document labels without loading saved agent conversations."""
        with self.connect() as db:
            rows = db.execute(
                "SELECT j.*, a.selected_documents_json FROM jobs AS j "
                "LEFT JOIN applications AS a ON a.job_id = j.id "
                "ORDER BY j.discovered_at DESC"
            ).fetchall()
        return [
            (self._row_to_job(row), json.loads(row["selected_documents_json"] or "{}") or {})
            for row in rows
        ]

    def processed_job_identifiers(self) -> list[dict[str, str]]:
        """Return only the fields needed to recognize previously processed listings."""
        with self.connect() as db:
            rows = db.execute(
                "SELECT id, waterlooworks_id, employer, title, status FROM jobs "
                "WHERE status IN (?, ?, ?) ORDER BY discovered_at DESC",
                (
                    ApplicationStatus.SUBMITTED.value,
                    ApplicationStatus.SKIPPED.value,
                    ApplicationStatus.FILTERED_OUT.value,
                ),
            ).fetchall()
        return [dict(row) for row in rows]

    def workflow(self) -> dict[str, Any]:
        with self.connect() as db:
            row = db.execute("SELECT payload_json FROM workflow_state WHERE id = 1").fetchone()
        return json.loads(row[0]) if row else {}

    def save_workflow(self, state: dict[str, Any]) -> None:
        with self.connect() as db:
            db.execute(
                "INSERT INTO workflow_state (id, payload_json) VALUES (1, ?) "
                "ON CONFLICT(id) DO UPDATE SET payload_json = excluded.payload_json",
                (json.dumps(state),),
            )

    def delete_job(self, job_id: str) -> Job:
        job = self.get_job(job_id)
        with self.connect() as db:
            db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        return job

    def clear_all_jobs(self) -> int:
        """Remove all job records and reset queue progress in one transaction."""
        with self.connect() as db:
            count = db.execute("DELETE FROM jobs").rowcount
            db.execute("DELETE FROM workflow_state")
        return count

    def save_analysis(self, job_id: str, analysis: JobAnalysis) -> None:
        target = ApplicationStatus(analysis.recommendation)
        with self.connect() as db:
            row = db.execute("SELECT status FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row is None:
                raise KeyError(job_id)
            current = ApplicationStatus(row["status"])
            status = current
            if current in {
                ApplicationStatus.DISCOVERED,
                ApplicationStatus.FILTERED_OUT,
                ApplicationStatus.REVIEW,
            }:
                assert_transition(current, target)
                status = target
            db.execute(
                "UPDATE jobs SET analysis_json = ?, status = ?, updated_at = ? WHERE id = ?",
                (analysis.model_dump_json(), status.value, utc_now(), job_id),
            )
            self._event(
                db,
                job_id,
                "JOB_ANALYZED",
                {
                    "score": analysis.overall_match,
                    "recommendation": analysis.recommendation,
                },
            )

    def restore_for_review(self, job_id: str) -> None:
        self.transition(job_id, ApplicationStatus.REVIEW)

    def decide(
        self,
        job_id: str,
        decision: ApplicationDecision,
        policy: ApprovalPolicy,
        *,
        actor: str = "user",
    ) -> None:
        if actor not in {"user", "automatic_policy"}:
            raise ValueError(f"Unknown decision actor: {actor}")
        job = self.get_job(job_id)
        target = (
            ApplicationStatus.APPROVED
            if decision == ApplicationDecision.APPLY
            else ApplicationStatus.SKIPPED
        )
        assert_transition(job.status, target)
        now = utc_now()
        cover_status = "REQUIRED" if job.cover_letter_required else "NOT_REQUIRED"
        with self.connect() as db:
            db.execute(
                "UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?",
                (target.value, now, job_id),
            )
            db.execute(
                """INSERT INTO applications
                (job_id, decision, decision_at, application_url, approval_policy, session_id,
                 cover_letter_status, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET decision=excluded.decision,
                decision_at=excluded.decision_at, approval_policy=excluded.approval_policy,
                application_url=excluded.application_url,
                cover_letter_status=excluded.cover_letter_status, updated_at=excluded.updated_at""",
                (
                    job_id,
                    decision.value,
                    now,
                    job.url,
                    policy.value,
                    f"application-{job_id}",
                    cover_status,
                    now,
                ),
            )
            self._event(
                db,
                job_id,
                "USER_DECISION" if actor == "user" else "AUTOMATIC_POLICY_DECISION",
                {"decision": decision.value, "policy": policy.value, "actor": actor},
            )

    def transition(
        self,
        job_id: str,
        target: ApplicationStatus,
        payload: dict[str, Any] | None = None,
    ) -> None:
        job = self.get_job(job_id)
        assert_transition(job.status, target)
        now = utc_now()
        with self.connect() as db:
            db.execute(
                "UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?",
                (target.value, now, job_id),
            )
            updates = ["updated_at = ?"]
            values: list[Any] = [now]
            if target == ApplicationStatus.APPLYING:
                updates.append("application_started_at = COALESCE(application_started_at, ?)")
                values.append(now)
            if target in {ApplicationStatus.SUBMITTED, ApplicationStatus.FAILED}:
                updates.append("application_completed_at = ?")
                values.append(now)
            values.append(job_id)
            db.execute(f"UPDATE applications SET {', '.join(updates)} WHERE job_id = ?", values)
            self._event(db, job_id, f"STATUS_{target.value}", payload or {})

    def save_document_selection(self, job_id: str, selection: DocumentSelection) -> None:
        self._update_application(
            job_id,
            selected_documents_json=selection.model_dump_json(),
            uploaded_document_mappings_json=json.dumps(selection.waterlooworks_mappings),
        )
        self.record_event(job_id, "DOCUMENTS_SELECTED", selection.model_dump(mode="json"))

    def save_cover_letter(
        self, job_id: str, path: str, content: str, provenance: list[dict[str, Any]]
    ) -> str:
        material_id = self.save_material(
            job_id,
            "cover_letter",
            Path(path).stem,
            file_path=path,
            content=content,
            provenance=provenance,
        )
        self._update_application(
            job_id, generated_cover_letter_path=path, cover_letter_status="GENERATED"
        )
        return material_id

    def save_material(
        self,
        job_id: str,
        kind: str,
        version: str,
        *,
        file_path: str = "",
        content: str = "",
        provenance: list[dict[str, Any]] | None = None,
    ) -> str:
        material_id = str(uuid.uuid4())
        with self.connect() as db:
            db.execute(
                "INSERT INTO materials (id, job_id, kind, version, file_path, content, provenance_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    material_id,
                    job_id,
                    kind,
                    version,
                    file_path,
                    content,
                    json.dumps(provenance or []),
                    utc_now(),
                ),
            )
        return material_id

    def update_progress(self, job_id: str, step: str, state: str, detail: str = "") -> None:
        application = self.application(job_id)
        progress = application["progress"]
        progress[step] = {"state": state, "detail": detail, "updated_at": utc_now()}
        self._update_application(job_id, progress_json=json.dumps(progress))
        self.record_event(
            job_id, "PROGRESS_UPDATED", {"step": step, "state": state, "detail": detail}
        )

    def save_uploaded_mapping(self, job_id: str, local_path: str, waterlooworks_name: str) -> None:
        application = self.application(job_id)
        mappings = application["uploaded_document_mappings"]
        mappings[local_path] = waterlooworks_name
        self._update_application(job_id, uploaded_document_mappings_json=json.dumps(mappings))

    def save_application_page(self, job_id: str, url: str, description: str) -> None:
        self._update_application(job_id, application_url=url)
        self.record_event(job_id, "APPLICATION_PAGE", {"url": url, "description": description})

    def application(self, job_id: str, *, include_agent_state: bool = True) -> dict[str, Any]:
        columns = (
            "*"
            if include_agent_state
            else (
                "job_id, decision, decision_at, application_started_at, application_completed_at, "
                "application_url, approval_policy, session_id, agent_state_version, "
                "pending_question_json, application_result, selected_documents_json, "
                "generated_cover_letter_path, cover_letter_status, uploaded_document_mappings_json, "
                "progress_json, errors_json, updated_at"
            )
        )
        with self.connect() as db:
            row = db.execute(
                f"SELECT {columns} FROM applications WHERE job_id = ?", (job_id,)
            ).fetchone()
        if row is None:
            raise KeyError(f"No application for job: {job_id}")
        result = dict(row)
        result["errors"] = json.loads(result.pop("errors_json") or "[]")
        pending = result.pop("pending_question_json")
        result["pending_question"] = json.loads(pending) if pending else None
        selected = result.pop("selected_documents_json")
        result["selected_documents"] = json.loads(selected) if selected else None
        result["uploaded_document_mappings"] = json.loads(
            result.pop("uploaded_document_mappings_json") or "{}"
        )
        result["progress"] = json.loads(result.pop("progress_json") or "{}")
        return result

    def save_run_state(
        self,
        job_id: str,
        state: str | None,
        pending: PendingQuestion | None,
        *,
        version: str = "1",
    ) -> None:
        self._update_application(
            job_id,
            agent_state=state,
            agent_state_version=version,
            pending_question_json=pending.model_dump_json() if pending else None,
        )
        self.record_event(
            job_id,
            "AGENT_PAUSED" if pending else "AGENT_STATE_CLEARED",
            pending.model_dump(mode="json") if pending else {},
        )

    def save_result(self, job_id: str, result: str) -> None:
        self._update_application(
            job_id,
            application_result=result,
            agent_state=None,
            pending_question_json=None,
        )
        self.record_event(job_id, "APPLICATION_RESULT", {"result": result})

    def add_error(self, job_id: str, message: str) -> None:
        application = self.application(job_id)
        errors = application["errors"] + [{"at": utc_now(), "message": message}]
        self._update_application(job_id, errors_json=json.dumps(errors))
        self.record_event(job_id, "ERROR", {"message": message})

    def record_event(self, job_id: str, event_type: str, payload: dict[str, Any]) -> None:
        with self.connect() as db:
            self._event(db, job_id, event_type, payload)

    def events(self, job_id: str) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT event_type, payload_json, created_at FROM application_events WHERE job_id = ? ORDER BY id",
                (job_id,),
            ).fetchall()
        return [
            {
                "type": row["event_type"],
                "payload": json.loads(row["payload_json"]),
                "created_at": row["created_at"],
            }
            for row in rows
        ]

    def _update_application(self, job_id: str, **values: Any) -> None:
        values["updated_at"] = utc_now()
        with self.connect() as db:
            db.execute(
                f"UPDATE applications SET {', '.join(f'{key} = ?' for key in values)} WHERE job_id = ?",
                [*values.values(), job_id],
            )

    @staticmethod
    def _event(
        db: sqlite3.Connection, job_id: str, event_type: str, payload: dict[str, Any]
    ) -> None:
        db.execute(
            "INSERT INTO application_events (job_id, event_type, payload_json, created_at) VALUES (?, ?, ?, ?)",
            (job_id, event_type, json.dumps(payload, ensure_ascii=False), utc_now()),
        )

    @staticmethod
    def _json(row: sqlite3.Row, key: str) -> list[str]:
        return json.loads(row[key] or "[]")

    @classmethod
    def _row_to_job(cls, row: sqlite3.Row) -> Job:
        return Job(
            id=row["id"],
            fingerprint=row["fingerprint"],
            waterlooworks_id=row["waterlooworks_id"],
            employer=row["employer"],
            title=row["title"],
            location=row["location"],
            work_arrangement=row["work_arrangement"],
            url=row["url"],
            posting_text=row["posting_text"],
            required_skills=cls._json(row, "required_skills_json"),
            preferred_skills=cls._json(row, "preferred_skills_json"),
            education_requirements=cls._json(row, "education_requirements_json"),
            deadline=row["deadline"],
            work_term=row["work_term"],
            required_documents=cls._json(row, "required_documents_json"),
            cover_letter_required=bool(row["cover_letter_required"]),
            other_requirements=cls._json(row, "other_requirements_json"),
            source=row["source"],
            discovered_at=row["discovered_at"],
            updated_at=row["updated_at"],
            status=ApplicationStatus(row["status"]),
            analysis=JobAnalysis.model_validate_json(row["analysis_json"])
            if row["analysis_json"]
            else None,
        )
