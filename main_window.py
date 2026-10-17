from __future__ import annotations

import os
import re
import sys
import time
from collections.abc import Callable
from datetime import datetime
from typing import Any

from PySide6.QtCore import QObject, QSignalBlocker, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from agent_monitor import AgentMonitor
from backend.agents import AgentStoppedError, JobApplicationSystem, RunUpdate
from backend.cover_letters import CoverLetterService
from backend.diagnostics import get_logger, log_directory, redact_secrets
from backend.discovery import import_job, parse_waterlooworks_text
from backend.documents import DocumentManager
from backend.domain import (
    ApplicationStatus,
    ApprovalPolicy,
    CandidateProfile,
    DocumentLibrary,
    DocumentMetadata,
    JobPreferences,
    PersonalInfo,
    QuestionKind,
)
from backend.errors import present_agent_error
from backend.preferences import save_preferences
from backend.profile import save_profile
from backend.repository import ApplicationRepository
from backend.resume_import import ResumeAutofillResult, ResumeAutofillService
from backend.secrets import current_api_key, save_api_key
from backend.settings import load_settings, save_settings
from backend.workflow_knowledge import WorkflowKnowledgeStore
from workflow_knowledge_editor import WorkflowKnowledgeEditor

MODEL_CHOICES = (
    ("GPT-6 Luna", "gpt-6-luna"),
    ("GPT-6.1 Sol", "gpt-6.1-sol"),
    ("GPT-6 Astra", "gpt-6-astra"),
    ("GPT-5.6 Luna", "gpt-5.6-luna"),
    ("GPT-5.6 Terra", "gpt-5.6-terra"),
    ("GPT-5.6 Sol", "gpt-5.6-sol"),
)
MODEL_ALIASES = {"gpt-5.6": "gpt-5.6-sol"}
APPROVAL_POLICY_CHOICES = (
    ("Ask before final submission", ApprovalPolicy.APPROVE_THEN_SUBMIT),
    (
        "Automatically submit when ready (no final approval)",
        ApprovalPolicy.APPLY_AUTHORIZES_SUBMISSION,
    ),
    ("Prepare only (never submit)", ApprovalPolicy.PREPARE_ONLY),
)


class TaskWorker(QObject):
    finished = Signal(object, str)
    failed = Signal(object, str)

    def __init__(self, task: Callable[[], Any], job_id: str):
        super().__init__()
        self.task = task
        self.job_id = job_id

    @Slot()
    def run(self) -> None:
        get_logger().info("Worker started; job=%s", self.job_id or "queue")
        try:
            value = self.task()
            get_logger().info("Worker completed; dispatching result to UI")
            self.finished.emit(value, self.job_id)
        except Exception as exc:
            if isinstance(exc, AgentStoppedError):
                get_logger().info("Worker stopped by user")
            else:
                get_logger().exception("Worker failed; job=%s", self.job_id or "queue")
            self.failed.emit(exc, self.job_id)


class JobImportDialog(QDialog):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Import job")
        self.resize(720, 620)
        layout = QFormLayout(self)
        self.employer = QLineEdit()
        self.title = QLineEdit()
        self.location = QLineEdit()
        self.url = QLineEdit()
        self.posting = QPlainTextEdit()
        self.posting.setPlaceholderText("Paste the complete WaterlooWorks posting text here…")
        layout.addRow("Employer (optional)", self.employer)
        layout.addRow("Role (optional)", self.title)
        layout.addRow("Location (optional)", self.location)
        layout.addRow("Application URL", self.url)
        layout.addRow("Posting text", self.posting)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)


class MainWindow(QMainWindow):
    agent_status = Signal(str)
    agent_activity = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("WaterlooWorks Computer Use Agent")
        self.setMinimumSize(1200, 760)
        self.resize(1720, 960)
        self.settings = load_settings()
        self.repository = ApplicationRepository(self.settings.resolve(self.settings.database_path))
        self.system = JobApplicationSystem(self.settings, self.repository)
        self._thread: QThread | None = None
        self._worker: TaskWorker | None = None
        self._task_completion_callback: Callable[[Any], None] | None = None
        self._skip_after_stop = ""
        self._close_after_stop = False
        self._build_ui()
        self.monitor = AgentMonitor(self)
        self.monitor.stop_requested.connect(self.stop_agent)
        self.monitor.pause_requested.connect(self.pause_agent)
        self.monitor.skip_requested.connect(self.skip_current_agent)
        self.monitor.run_requested.connect(self.run_from_monitor)
        self.agent_status.connect(self._agent_status_changed)
        self.agent_activity.connect(self._display_log)
        self._load_settings_widgets()
        self.refresh_jobs()
        if not os.environ.get("OPENAI_API_KEY"):
            self.log(
                "OPENAI_API_KEY is not set. Local review works; agent analysis and Computer Use require it."
            )

    def _build_ui(self) -> None:
        self.tabs = QTabWidget()
        self.setCentralWidget(self.tabs)
        self._build_jobs_tab()
        self._build_progress_tab()
        self._build_profile_tab()
        self._build_documents_tab()
        self._build_preferences_tab()
        self._build_cover_tab()
        self._build_knowledge_tab()
        self._build_settings_tab()
        self._build_activity_tab()

    def _build_jobs_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        intro = QLabel(
            "Computer Use visually discovers and applies in the current authenticated browser. "
            "Program code owns factual profiles, scoring, files, cover letters, approvals, and persistence."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        actions = QHBoxLayout()
        self.discover_button = QPushButton("Start / Continue queue")
        self.import_button = QPushButton("Import copied job")
        self.analyze_button = QPushButton("Analyze")
        self.apply_button = QPushButton("APPLY")
        self.skip_button = QPushButton("SKIP")
        self.delete_job_button = QPushButton("DELETE")
        self.clear_jobs_button = QPushButton("Clear all jobs")
        self.clear_jobs_button.setToolTip("Clear every local job and its saved history.")
        self.details_button = QPushButton("DETAILS")
        self.resume_button = QPushButton("Answer / Submit / Resume")
        self.retry_button = QPushButton("Retry current")
        self.refresh_button = QPushButton("Refresh")
        for button in self._job_buttons():
            actions.addWidget(button)
        actions.addStretch(1)
        layout.addLayout(actions)
        monitor_actions = QHBoxLayout()
        self.stop_agent_button = QPushButton("Stop agent")
        self.stop_agent_button.setEnabled(False)
        self.stop_agent_button.clicked.connect(self.stop_agent)
        self.show_monitor_button = QPushButton("Show monitor")
        self.show_monitor_button.clicked.connect(self.show_monitor)
        monitor_actions.addWidget(self.stop_agent_button)
        monitor_actions.addWidget(self.show_monitor_button)
        monitor_actions.addStretch()
        layout.addLayout(monitor_actions)
        splitter = QSplitter(Qt.Horizontal)
        self.jobs_table = QTableWidget(0, 10)
        self.jobs_table.setHorizontalHeaderLabels(
            [
                "Status",
                "Company",
                "Role",
                "Location",
                "Match",
                "Matched",
                "Missing",
                "Cover letter",
                "Resume",
                "Support",
            ]
        )
        self.jobs_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.jobs_table.setSelectionMode(QTableWidget.SingleSelection)
        self.jobs_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.jobs_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.jobs_table.horizontalHeader().setStretchLastSection(True)
        self.details = QPlainTextEdit()
        self.details.setReadOnly(True)
        splitter.addWidget(self.jobs_table)
        splitter.addWidget(self.details)
        splitter.setSizes([950, 500])
        layout.addWidget(splitter, 1)
        self.tabs.addTab(tab, "Job queue")
        self.discover_button.clicked.connect(self.discover_jobs)
        self.import_button.clicked.connect(self.import_job_dialog)
        self.analyze_button.clicked.connect(self.analyze_selected)
        self.apply_button.clicked.connect(self.apply_selected)
        self.skip_button.clicked.connect(self.skip_selected)
        self.delete_job_button.clicked.connect(self.delete_selected_job)
        self.clear_jobs_button.clicked.connect(self.clear_all_jobs)
        self.details_button.clicked.connect(self.show_selected_details)
        self.resume_button.clicked.connect(self.resume_selected)
        self.retry_button.clicked.connect(self.retry_current)
        self.refresh_button.clicked.connect(self.refresh_jobs)
        self.jobs_table.itemSelectionChanged.connect(self.show_selected_details)

    def _build_progress_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.progress_view = QPlainTextEdit()
        self.progress_view.setReadOnly(True)
        layout.addWidget(self.progress_view)
        self.tabs.addTab(tab, "Application progress")

    def _build_profile_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.screening_table = QTableWidget(0, 5)
        self.screening_table.setHorizontalHeaderLabels(
            ["Screening question", "Answer", "Approved", "Learned", "Notes"]
        )
        self._configure_edit_table(self.screening_table)
        actions = QHBoxLayout()
        add_screening = QPushButton("Add screening answer")
        delete_screening = QPushButton("Delete selected")
        self.save_profile_button = QPushButton("Save pre-screening answers")
        actions.addWidget(add_screening)
        actions.addWidget(delete_screening)
        actions.addStretch(1)
        actions.addWidget(self.save_profile_button)
        layout.addWidget(self.screening_table)
        layout.addLayout(actions)
        add_screening.clicked.connect(lambda: self._append_screening_row())
        delete_screening.clicked.connect(lambda: self._delete_selected_row(self.screening_table))
        self.save_profile_button.clicked.connect(self.save_profile_from_ui)
        self.tabs.addTab(tab, "Pre-screening answers")

    def _build_documents_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(
            QLabel(
                "Link each local file to its exact name in WaterlooWorks. Resume files compete "
                "for best match; Other files are attached only when relevant or required."
            )
        )
        self.documents_table = QTableWidget(0, 6)
        self.documents_table.setHorizontalHeaderLabels(
            [
                "Local filename",
                "WaterlooWorks name",
                "Category",
                "Send policy",
                "Tags",
                "Active",
            ]
        )
        self._configure_edit_table(self.documents_table)
        actions = QHBoxLayout()
        self.add_document_button = QPushButton("Add local file")
        self.detect_documents_button = QPushButton("Auto-detect documents")
        self.delete_document_button = QPushButton("Delete selected")
        self.save_documents_button = QPushButton("Save document links")
        actions.addWidget(self.add_document_button)
        actions.addWidget(self.detect_documents_button)
        actions.addWidget(self.delete_document_button)
        actions.addStretch(1)
        actions.addWidget(self.save_documents_button)
        layout.addWidget(self.documents_table)
        layout.addLayout(actions)
        self.tabs.addTab(tab, "Documents")
        self.add_document_button.clicked.connect(self.add_document_from_dialog)
        self.detect_documents_button.clicked.connect(self.auto_detect_documents)
        self.delete_document_button.clicked.connect(
            lambda: self._delete_selected_row(self.documents_table)
        )
        self.save_documents_button.clicked.connect(self.save_documents_from_ui)

    def _build_preferences_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        explanation = QLabel(
            "Edit application preferences and personal information. Auto-fill sends the chosen "
            "resume to the selected OpenAI model and places extracted values here for review; "
            "nothing is saved until you press Save."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)

        actions = QHBoxLayout()
        self.resume_autofill_button = QPushButton("Auto-fill from resume with AI…")
        self.resume_import_status = QLabel()
        actions.addWidget(self.resume_autofill_button)
        actions.addWidget(self.resume_import_status, 1)
        layout.addLayout(actions)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        content_layout = QVBoxLayout(content)

        personal_group = QGroupBox("Personal information")
        personal_layout = QFormLayout(personal_group)
        self.full_name_edit = QLineEdit()
        self.email_edit = QLineEdit()
        self.phone_edit = QLineEdit()
        self.address_edit = QLineEdit()
        self.city_edit = QLineEdit()
        self.province_edit = QLineEdit()
        self.postal_code_edit = QLineEdit()
        self.country_edit = QLineEdit()
        self.linkedin_edit = QLineEdit()
        self.github_edit = QLineEdit()
        self.portfolio_edit = QLineEdit()
        personal_layout.addRow("Full name", self.full_name_edit)
        personal_layout.addRow("Email", self.email_edit)
        personal_layout.addRow("Phone", self.phone_edit)
        personal_layout.addRow("Street address", self.address_edit)
        personal_layout.addRow("City", self.city_edit)
        personal_layout.addRow("Province / state", self.province_edit)
        personal_layout.addRow("Postal / ZIP code", self.postal_code_edit)
        personal_layout.addRow("Country", self.country_edit)
        personal_layout.addRow("LinkedIn", self.linkedin_edit)
        personal_layout.addRow("GitHub", self.github_edit)
        personal_layout.addRow("Portfolio", self.portfolio_edit)
        content_layout.addWidget(personal_group)

        preferences_group = QGroupBox("Job preferences")
        preferences_layout = QFormLayout(preferences_group)
        self.preferred_locations_edit = QLineEdit()
        self.allowed_locations_edit = QLineEdit()
        self.excluded_locations_edit = QLineEdit()
        self.preferred_roles_edit = QLineEdit()
        self.excluded_roles_edit = QLineEdit()
        self.allowed_terms_edit = QLineEdit()
        self.auto_skip_spin = QSpinBox()
        self.auto_skip_spin.setRange(0, 100)
        self.review_spin = QSpinBox()
        self.review_spin.setRange(0, 100)
        self.remote_check = QCheckBox("Prefer remote")
        self.hybrid_check = QCheckBox("Prefer hybrid")
        self.generate_cover_check = QCheckBox("Generate cover letters when required")
        preferences_layout.addRow("Preferred locations", self.preferred_locations_edit)
        preferences_layout.addRow("Allowed locations", self.allowed_locations_edit)
        preferences_layout.addRow("Excluded locations", self.excluded_locations_edit)
        preferences_layout.addRow("Preferred title/role words to open", self.preferred_roles_edit)
        preferences_layout.addRow("Excluded title/role words to skip", self.excluded_roles_edit)
        preferences_layout.addRow("Allowed work-term months", self.allowed_terms_edit)
        preferences_layout.addRow("Auto-skip below", self.auto_skip_spin)
        preferences_layout.addRow("Show for review above", self.review_spin)
        preferences_layout.addRow(self.remote_check)
        preferences_layout.addRow(self.hybrid_check)
        preferences_layout.addRow(self.generate_cover_check)
        content_layout.addWidget(preferences_group)
        content_layout.addStretch(1)
        scroll.setWidget(content)
        layout.addWidget(scroll, 1)

        self.save_preferences_button = QPushButton("Save preferences and personal info")
        layout.addWidget(self.save_preferences_button)
        self.tabs.addTab(tab, "Preferences and personal info")
        self.resume_autofill_button.clicked.connect(self.auto_fill_from_resume)
        self.save_preferences_button.clicked.connect(self.save_preferences_from_ui)

    def _build_cover_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(
            QLabel("Editable prompt for programmatic, provenance-checked cover-letter generation.")
        )
        self.cover_prompt_editor = QPlainTextEdit()
        self.save_cover_prompt_button = QPushButton("Save cover-letter prompt")
        layout.addWidget(self.cover_prompt_editor)
        layout.addWidget(self.save_cover_prompt_button)
        self.tabs.addTab(tab, "Cover-letter settings")
        self.save_cover_prompt_button.clicked.connect(self.save_cover_prompt_from_ui)

    def _build_knowledge_tab(self) -> None:
        store = WorkflowKnowledgeStore(self.settings.resolve(self.settings.workflow_knowledge_path))
        self.knowledge_editor = WorkflowKnowledgeEditor(store)
        self.knowledge_editor.saved.connect(lambda message: self.log(f"[KNOWLEDGE] {message}"))
        self.tabs.addTab(self.knowledge_editor, "Workflow knowledge")

    def _build_settings_tab(self) -> None:
        tab = QWidget()
        layout = QFormLayout(tab)
        self.model_combo = QComboBox()
        for label, model_id in MODEL_CHOICES:
            self.model_combo.addItem(label, model_id)
        self.model_combo.setToolTip("All listed models support the Responses API and Computer Use.")
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.show_api_key_check = QCheckBox("Show API key")
        self.policy_combo = QComboBox()
        for label, policy in APPROVAL_POLICY_CHOICES:
            self.policy_combo.addItem(label, policy.value)
        self.policy_combo.setToolTip(
            "Automatic submission does not ask for final human approval. Unknown factual "
            "questions and browser blockers still pause."
        )
        self.profile_edit = QLineEdit()
        self.preferences_path_edit = QLineEdit()
        self.documents_path_edit = QLineEdit()
        self.documents_root_edit = QLineEdit()
        self.workflow_knowledge_path_edit = QLineEdit()
        self.waterlooworks_url_edit = QLineEdit()
        self.auto_apply_check = QCheckBox(
            "Automatically prepare and apply to jobs that pass suitability analysis"
        )
        self.tracing_check = QCheckBox("Enable Agents SDK tracing")
        self.sensitive_tracing_check = QCheckBox("Include sensitive inputs/outputs in traces")
        self.save_settings_button = QPushButton("Save settings")
        layout.addRow("OpenAI model", self.model_combo)
        layout.addRow("OpenAI API key (saved locally)", self.api_key_edit)
        layout.addRow(self.show_api_key_check)
        layout.addRow("Submission behavior", self.policy_combo)
        layout.addRow("Pre-screening answers file", self.profile_edit)
        layout.addRow("Preferences", self.preferences_path_edit)
        layout.addRow("Document metadata", self.documents_path_edit)
        layout.addRow("Document root", self.documents_root_edit)
        layout.addRow("Workflow knowledge", self.workflow_knowledge_path_edit)
        layout.addRow("WaterlooWorks URL", self.waterlooworks_url_edit)
        layout.addRow(self.auto_apply_check)
        layout.addRow(self.tracing_check)
        layout.addRow(self.sensitive_tracing_check)
        layout.addRow(self.save_settings_button)
        self.tabs.addTab(tab, "Settings")
        self.show_api_key_check.toggled.connect(
            lambda visible: self.api_key_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if visible else QLineEdit.EchoMode.Password
            )
        )
        self.save_settings_button.clicked.connect(self.save_settings_from_ui)

    def _build_activity_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.open_logs_button = QPushButton("Open log folder")
        self.open_logs_button.clicked.connect(self.open_log_folder)
        layout.addWidget(self.open_logs_button)
        self.logs = QPlainTextEdit()
        self.logs.setReadOnly(True)
        self.logs.setMaximumBlockCount(10000)
        self.logs.setPlaceholderText(
            "Timestamped agent activity appears here. Persistent logs are saved in data/logs."
        )
        layout.addWidget(self.logs)
        self.tabs.addTab(tab, "Activity")

    def _job_buttons(self) -> tuple[QPushButton, ...]:
        return (
            self.discover_button,
            self.import_button,
            self.analyze_button,
            self.apply_button,
            self.skip_button,
            self.delete_job_button,
            self.clear_jobs_button,
            self.details_button,
            self.resume_button,
            self.retry_button,
            self.refresh_button,
        )

    @staticmethod
    def _configure_edit_table(table: QTableWidget) -> None:
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)

    @staticmethod
    def _append_text_row(table: QTableWidget, values: list[str] | None = None) -> int:
        row = table.rowCount()
        table.insertRow(row)
        for column in range(table.columnCount()):
            table.setItem(
                row,
                column,
                QTableWidgetItem(values[column] if values and column < len(values) else ""),
            )
        return row

    @staticmethod
    def _delete_selected_row(table: QTableWidget) -> None:
        for row in sorted({index.row() for index in table.selectedIndexes()}, reverse=True):
            table.removeRow(row)

    @staticmethod
    def _cell(table: QTableWidget, row: int, column: int) -> str:
        item = table.item(row, column)
        return item.text().strip() if item else ""

    @staticmethod
    def _split_values(value: str, separator: str = ",") -> list[str]:
        pattern = r"[,\n]" if separator == "," else r"[;\n]"
        return [item.strip() for item in re.split(pattern, value) if item.strip()]

    def _selected_approval_policy(self) -> ApprovalPolicy:
        value = self.policy_combo.currentData()
        if not isinstance(value, str):
            value = self.policy_combo.currentText()
        return ApprovalPolicy(value)

    def _load_settings_widgets(self) -> None:
        configured_model = self.settings.model
        displayed_model = MODEL_ALIASES.get(configured_model, configured_model)
        model_index = self.model_combo.findData(displayed_model)
        if model_index < 0:
            self.model_combo.addItem(f"Configured model — {configured_model}", configured_model)
            model_index = self.model_combo.count() - 1
        self.model_combo.setCurrentIndex(model_index)
        self.api_key_edit.setText(current_api_key(self.settings.resolve(".env")))
        policy_index = self.policy_combo.findData(self.settings.approval_policy.value)
        self.policy_combo.setCurrentIndex(max(0, policy_index))
        self.profile_edit.setText(self.settings.candidate_profile_path)
        self.preferences_path_edit.setText(self.settings.preferences_path)
        self.documents_path_edit.setText(self.settings.documents_metadata_path)
        self.documents_root_edit.setText(self.settings.documents_root)
        self.workflow_knowledge_path_edit.setText(self.settings.workflow_knowledge_path)
        self.waterlooworks_url_edit.setText(self.settings.waterlooworks_url)
        self.auto_apply_check.setChecked(self.settings.auto_apply_suitable_jobs)
        self.tracing_check.setChecked(self.settings.tracing_enabled)
        self.sensitive_tracing_check.setChecked(self.settings.trace_include_sensitive_data)
        self._load_profile_widgets()
        self._load_preference_widgets()
        self._load_document_widgets()
        self.cover_prompt_editor.setPlainText(
            self._config_text(self.settings.cover_letter_prompt_path, "prompts/cover_letter.md")
        )

    def _config_text(self, configured: str, example: str) -> str:
        target = self.settings.resolve(configured)
        source = target if target.exists() else self.settings.resolve(example)
        return source.read_text(encoding="utf-8") if source.exists() else ""

    def _load_profile_widgets(self) -> None:
        profile_path = self.settings.resolve(self.settings.candidate_profile_path)
        if profile_path.exists():
            self._editing_profile = CandidateProfile.model_validate_json(
                profile_path.read_text(encoding="utf-8")
            )
        else:
            self._editing_profile = CandidateProfile()
        facts = self._editing_profile.facts
        self._show_personal_info(facts.personal_info)
        self.screening_table.setRowCount(0)
        for item in facts.screening_answers:
            self._append_screening_row(
                item.question,
                str(item.answer),
                item.approved,
                item.notes,
                item.learned,
            )

    def _show_personal_info(self, personal: PersonalInfo) -> None:
        self.full_name_edit.setText(personal.full_name)
        self.email_edit.setText(personal.email)
        self.phone_edit.setText(personal.phone)
        self.address_edit.setText(personal.address)
        self.city_edit.setText(personal.city)
        self.province_edit.setText(personal.province_or_state)
        self.postal_code_edit.setText(personal.postal_or_zip_code)
        self.country_edit.setText(personal.country)
        self.linkedin_edit.setText(personal.linkedin_url)
        self.github_edit.setText(personal.github_url)
        self.portfolio_edit.setText(personal.portfolio_url)

    def _personal_info_from_ui(self) -> PersonalInfo:
        return PersonalInfo(
            full_name=self.full_name_edit.text().strip(),
            email=self.email_edit.text().strip(),
            phone=self.phone_edit.text().strip(),
            address=self.address_edit.text().strip(),
            city=self.city_edit.text().strip(),
            province_or_state=self.province_edit.text().strip(),
            postal_or_zip_code=self.postal_code_edit.text().strip(),
            country=self.country_edit.text().strip(),
            linkedin_url=self.linkedin_edit.text().strip(),
            github_url=self.github_edit.text().strip(),
            portfolio_url=self.portfolio_edit.text().strip(),
        )

    def _profile_with_personal_info_from_ui(self) -> CandidateProfile:
        updated = self._editing_profile.model_copy(deep=True)
        personal = self._personal_info_from_ui()
        updated.facts.personal_info = personal
        for key, value in {
            "linkedin": personal.linkedin_url,
            "github": personal.github_url,
            "portfolio": personal.portfolio_url,
        }.items():
            if value:
                updated.facts.links[key] = value
            else:
                updated.facts.links.pop(key, None)
        return CandidateProfile.model_validate(updated.model_dump(mode="python"))

    def _append_screening_row(
        self,
        question: str = "",
        answer: str = "",
        approved: bool = False,
        notes: str = "",
        learned: bool = False,
    ) -> None:
        row = self._append_text_row(
            self.screening_table,
            [question, answer, "", "Learned" if learned else "Not learned", notes],
        )
        checkbox = QCheckBox()
        checkbox.setChecked(approved)
        self.screening_table.setCellWidget(row, 2, checkbox)
        source_item = self.screening_table.item(row, 3)
        source_item.setFlags(source_item.flags() & ~Qt.ItemIsEditable)

    def _load_preference_widgets(self) -> None:
        self._editing_preferences = JobPreferences.model_validate_json(
            self._config_text(self.settings.preferences_path, "preferences.example.json")
        )
        preferences = self._editing_preferences
        self.preferred_locations_edit.setText(", ".join(preferences.preferred_locations))
        self.allowed_locations_edit.setText(", ".join(preferences.allowed_locations))
        self.excluded_locations_edit.setText(", ".join(preferences.excluded_locations))
        self.preferred_roles_edit.setText(
            ", ".join(
                [*preferences.preferred_role_keywords, *preferences.preferred_role_categories]
            )
        )
        self.excluded_roles_edit.setText(", ".join(preferences.excluded_role_keywords))
        self.allowed_terms_edit.setText(", ".join(map(str, preferences.allowed_work_term_months)))
        self.auto_skip_spin.setValue(preferences.auto_skip_below)
        self.review_spin.setValue(preferences.show_for_review_above)
        self.remote_check.setChecked(preferences.prefer_remote)
        self.hybrid_check.setChecked(preferences.prefer_hybrid)
        self.generate_cover_check.setChecked(preferences.generate_cover_letters)

    def _load_document_widgets(self) -> None:
        manager = self._document_manager()
        library = manager.load() if manager.metadata_path.exists() else DocumentLibrary()
        self._show_document_library(manager.detect(library))

    def _show_document_library(self, library: DocumentLibrary) -> None:
        self.documents_table.setRowCount(0)
        for document in library.documents:
            self._append_document_row(document)

    def _document_manager(self) -> DocumentManager:
        return DocumentManager(
            self.settings.resolve(self.settings.documents_metadata_path),
            self.settings.resolve(self.settings.documents_root),
        )

    def _document_library_from_ui(self) -> DocumentLibrary:
        documents = []
        seen_ids: set[str] = set()
        for row in range(self.documents_table.rowCount()):
            filename = self._cell(self.documents_table, row, 0)
            if not filename:
                raise ValueError(f"Document row {row + 1} has no local filename")
            filename_item = self.documents_table.item(row, 0)
            document_id = filename_item.data(Qt.UserRole) or self._unique_document_id(filename)
            if document_id in seen_ids:
                document_id = f"{document_id}_{row + 1}"
            seen_ids.add(document_id)
            category = self.documents_table.cellWidget(row, 2)
            policy = self.documents_table.cellWidget(row, 3)
            active = self.documents_table.cellWidget(row, 5)
            documents.append(
                DocumentMetadata(
                    id=document_id,
                    filename=filename,
                    type="resume"
                    if isinstance(category, QComboBox) and category.currentText() == "Resume"
                    else "other",
                    send_policy=policy.currentData()
                    if isinstance(policy, QComboBox)
                    else "necessary",
                    tags=self._split_values(self._cell(self.documents_table, row, 4)),
                    waterlooworks_name=self._cell(self.documents_table, row, 1),
                    active=isinstance(active, QCheckBox) and active.isChecked(),
                )
            )
        return DocumentLibrary(documents=documents)

    def _append_document_row(self, document: DocumentMetadata | None = None) -> None:
        row = self.documents_table.rowCount()
        self.documents_table.insertRow(row)
        filename = document.filename if document else ""
        filename_item = QTableWidgetItem(filename)
        filename_item.setData(Qt.UserRole, document.id if document else "")
        self.documents_table.setItem(row, 0, filename_item)
        self.documents_table.setItem(
            row, 1, QTableWidgetItem(document.waterlooworks_name if document else "")
        )
        category = QComboBox()
        category.addItems(["Resume", "Other"])
        category.setCurrentText("Resume" if document and document.type == "resume" else "Other")
        self.documents_table.setCellWidget(row, 2, category)
        policy = QComboBox()
        policy.addItem("Send if necessary", "necessary")
        policy.addItem("Send if it helps the application", "helpful")
        configured_policy = document.send_policy if document else "necessary"
        policy.setCurrentIndex(max(0, policy.findData(configured_policy)))
        policy.setEnabled(category.currentText() == "Other")
        policy.setToolTip("This policy applies only to Other documents.")
        category.currentTextChanged.connect(
            lambda value, widget=policy: widget.setEnabled(value == "Other")
        )
        self.documents_table.setCellWidget(row, 3, policy)
        self.documents_table.setItem(
            row, 4, QTableWidgetItem(", ".join(document.tags) if document else "")
        )
        active = QCheckBox()
        active.setChecked(document.active if document else True)
        self.documents_table.setCellWidget(row, 5, active)

    def add_document_from_dialog(self) -> None:
        root = self.settings.resolve(self.settings.documents_root).resolve()
        filename, _filter = QFileDialog.getOpenFileName(
            self,
            "Choose application document",
            str(root),
            "Documents (*.pdf *.doc *.docx);;All files (*)",
        )
        if not filename:
            return
        try:
            relative = str(self.settings.resolve(filename).resolve().relative_to(root)).replace(
                "\\", "/"
            )
        except ValueError:
            QMessageBox.warning(
                self,
                "File outside document library",
                f"Copy the file under {root} first, then add it again.",
            )
            return
        self._append_document_row(
            DocumentMetadata(
                id=self._unique_document_id(relative),
                filename=relative,
                type="other",
            )
        )

    def auto_detect_documents(self) -> None:
        try:
            manager = self._document_manager()
            library = manager.detect(self._document_library_from_ui())
            manager.save(library)
            self._show_document_library(library)
            self.log(f"Detected and saved {len(library.documents)} document(s).")
        except Exception as exc:
            QMessageBox.warning(self, "Document detection failed", str(exc))

    def _unique_document_id(self, filename: str) -> str:
        base = (
            re.sub(
                r"[^a-z0-9]+", "_", filename.rsplit("/", 1)[-1].rsplit(".", 1)[0].casefold()
            ).strip("_")
            or "document"
        )
        existing = {
            self.documents_table.item(row, 0).data(Qt.UserRole)
            for row in range(self.documents_table.rowCount())
            if self.documents_table.item(row, 0)
        }
        candidate = base
        number = 2
        while candidate in existing:
            candidate = f"{base}_{number}"
            number += 1
        return candidate

    def auto_fill_from_resume(self) -> None:
        if not current_api_key(self.settings.resolve(".env")):
            QMessageBox.warning(
                self,
                "API key required",
                "Add and save an OpenAI API key in Settings before using resume auto-fill.",
            )
            return
        manager = self._document_manager()
        initial_path = manager.documents_root
        try:
            resumes = [
                item
                for item in self._document_library_from_ui().documents
                if item.type == "resume" and item.active
            ]
            if resumes:
                initial_path = manager.path_for(resumes[0])
        except (OSError, ValueError) as exc:
            self.log(f"Could not preselect the configured resume: {exc}")
        filename, _selected_filter = QFileDialog.getOpenFileName(
            self,
            "Choose resume to analyze",
            str(initial_path),
            "Resume files (*.pdf *.doc *.docx *.rtf *.odt *.txt);;All files (*)",
        )
        if not filename:
            return
        selected_model = self.model_combo.currentData()
        model = selected_model if isinstance(selected_model, str) else self.settings.model
        service = ResumeAutofillService(
            model,
            tracing_enabled=self.tracing_check.isChecked(),
            trace_include_sensitive_data=self.sensitive_tracing_check.isChecked(),
        )
        self.resume_import_status.setText("Analyzing resume…")
        self.run_task(
            "Analyzing the selected resume for editable personal information and preferences…",
            lambda: service.extract(filename),
            "",
            on_finished=self._apply_resume_autofill,
        )

    @staticmethod
    def _merged_values(current: str, additions: list[str]) -> str:
        values = [item.strip() for item in re.split(r"[,\n]", current) if item.strip()]
        seen = {item.casefold() for item in values}
        for item in additions:
            cleaned = str(item).strip()
            if cleaned and cleaned.casefold() not in seen:
                values.append(cleaned)
                seen.add(cleaned.casefold())
        return ", ".join(values)

    def _apply_resume_autofill(self, result: Any) -> None:
        if not isinstance(result, ResumeAutofillResult):
            raise TypeError("Resume auto-fill returned an unexpected result")
        updated = self._editing_profile.model_copy(deep=True)
        existing_personal = updated.facts.personal_info.model_dump(mode="python")
        extracted_personal = result.personal_info.model_dump(mode="python")
        updated.facts.personal_info = PersonalInfo.model_validate(
            {
                key: str(extracted_personal.get(key, "")).strip() or value
                for key, value in existing_personal.items()
            }
        )
        for field_name in ("education", "employment", "projects", "skills", "coursework"):
            extracted = getattr(result, field_name)
            if extracted:
                setattr(updated.facts, field_name, extracted)
        for key, value in {
            "linkedin": updated.facts.personal_info.linkedin_url,
            "github": updated.facts.personal_info.github_url,
            "portfolio": updated.facts.personal_info.portfolio_url,
        }.items():
            if value:
                updated.facts.links[key] = value
        self._editing_profile = updated
        self._show_personal_info(updated.facts.personal_info)

        suggestions = result.preference_suggestions
        self.preferred_locations_edit.setText(
            self._merged_values(
                self.preferred_locations_edit.text(), suggestions.preferred_locations
            )
        )
        self.preferred_roles_edit.setText(
            self._merged_values(
                self.preferred_roles_edit.text(),
                [
                    *suggestions.preferred_role_keywords,
                    *suggestions.preferred_role_categories,
                ],
            )
        )
        self.allowed_terms_edit.setText(
            self._merged_values(
                self.allowed_terms_edit.text(),
                [str(value) for value in suggestions.allowed_work_term_months],
            )
        )
        summary = (
            f"Loaded {len(result.education)} education, {len(result.employment)} experience, "
            f"{len(result.projects)} project, and {len(result.skills)} skill entries from "
            f"{result.source_filename}. Review and save."
        )
        self.resume_import_status.setText(summary)
        self.log(summary)

    def save_settings_from_ui(self) -> None:
        save_api_key(self.settings.resolve(".env"), self.api_key_edit.text())
        selected_model = self.model_combo.currentData()
        if isinstance(selected_model, str) and selected_model:
            self.settings.model = selected_model
        self.settings.approval_policy = self._selected_approval_policy()
        self.settings.candidate_profile_path = (
            self.profile_edit.text().strip() or "candidate_profile.json"
        )
        self.settings.preferences_path = (
            self.preferences_path_edit.text().strip() or "preferences.json"
        )
        self.settings.documents_metadata_path = (
            self.documents_path_edit.text().strip() or "documents.json"
        )
        self.settings.documents_root = self.documents_root_edit.text().strip() or "data/documents"
        self.settings.workflow_knowledge_path = (
            self.workflow_knowledge_path_edit.text().strip() or "data/workflow_knowledge.json"
        )
        self.settings.waterlooworks_url = self.waterlooworks_url_edit.text().strip()
        self.settings.auto_apply_suitable_jobs = self.auto_apply_check.isChecked()
        self.settings.tracing_enabled = self.tracing_check.isChecked()
        self.settings.trace_include_sensitive_data = self.sensitive_tracing_check.isChecked()
        save_settings(self.settings)
        self.system = JobApplicationSystem(self.settings, self.repository)
        self.knowledge_editor.set_store(
            WorkflowKnowledgeStore(self.settings.resolve(self.settings.workflow_knowledge_path))
        )
        self._load_profile_widgets()
        self._load_preference_widgets()
        self._load_document_widgets()
        self.log("Settings saved.")

    def save_profile_from_ui(self) -> None:
        try:
            data = self._profile_with_personal_info_from_ui().model_dump(mode="python")
            facts = data["facts"]
            screening_answers = []
            for row in range(self.screening_table.rowCount()):
                question = self._cell(self.screening_table, row, 0)
                answer = self._cell(self.screening_table, row, 1)
                if not question and not answer:
                    continue
                if not question or not answer:
                    raise ValueError(
                        f"Screening-answer row {row + 1} requires both a question and answer"
                    )
                approved_widget = self.screening_table.cellWidget(row, 2)
                screening_answers.append(
                    {
                        "question": question,
                        "answer": answer,
                        "approved": isinstance(approved_widget, QCheckBox)
                        and approved_widget.isChecked(),
                        "learned": self._cell(self.screening_table, row, 3) == "Learned",
                        "notes": self._cell(self.screening_table, row, 4),
                    }
                )
            facts["screening_answers"] = screening_answers
            profile = CandidateProfile.model_validate(data)
            save_profile(profile, self.settings.resolve(self.settings.candidate_profile_path))
            self._editing_profile = profile
            self.log("Pre-screening answers saved.")
        except Exception as exc:
            QMessageBox.warning(self, "Invalid pre-screening answers", str(exc))

    def save_preferences_from_ui(self) -> None:
        try:
            preferences = self._editing_preferences.model_copy(
                update={
                    "preferred_locations": self._split_values(self.preferred_locations_edit.text()),
                    "allowed_locations": self._split_values(self.allowed_locations_edit.text()),
                    "excluded_locations": self._split_values(self.excluded_locations_edit.text()),
                    "preferred_role_keywords": self._split_values(self.preferred_roles_edit.text()),
                    "preferred_role_categories": [],
                    "excluded_role_keywords": self._split_values(self.excluded_roles_edit.text()),
                    "allowed_work_term_months": [
                        int(value) for value in self._split_values(self.allowed_terms_edit.text())
                    ],
                    "auto_skip_below": self.auto_skip_spin.value(),
                    "show_for_review_above": self.review_spin.value(),
                    "prefer_remote": self.remote_check.isChecked(),
                    "prefer_hybrid": self.hybrid_check.isChecked(),
                    "generate_cover_letters": self.generate_cover_check.isChecked(),
                }
            )
            preferences = JobPreferences.model_validate(preferences.model_dump())
            profile = self._profile_with_personal_info_from_ui()
            save_preferences(preferences, self.settings.resolve(self.settings.preferences_path))
            save_profile(profile, self.settings.resolve(self.settings.candidate_profile_path))
            self._editing_preferences = preferences
            self._editing_profile = profile
            self.log("Preferences and personal information validated and saved.")
        except Exception as exc:
            QMessageBox.warning(self, "Invalid preferences", str(exc))

    def save_documents_from_ui(self) -> None:
        try:
            manager = self._document_manager()
            library = self._document_library_from_ui()
            for document in library.documents:
                manager.path_for(document)
            manager.save(library)
            self._load_document_widgets()
            self.log("Document links validated and saved.")
        except Exception as exc:
            QMessageBox.warning(self, "Invalid documents", str(exc))

    def save_cover_prompt_from_ui(self) -> None:
        try:
            service = CoverLetterService(
                self.settings.resolve(self.settings.cover_letter_prompt_path),
                self.settings.resolve(self.settings.generated_cover_letters_path),
                self.settings.model,
            )
            service.save_prompt(self.cover_prompt_editor.toPlainText())
            self.log("Cover-letter prompt saved.")
        except Exception as exc:
            QMessageBox.warning(self, "Could not save prompt", str(exc))

    def import_job_dialog(self) -> None:
        dialog = JobImportDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        try:
            create = parse_waterlooworks_text(
                dialog.posting.toPlainText(),
                url=dialog.url.text(),
                employer=dialog.employer.text(),
                title=dialog.title.text(),
                location=dialog.location.text(),
            )
            job, created = import_job(self.repository, create)
            self.log(f"{'Imported' if created else 'Deduplicated'}: {job.employer} — {job.title}")
            self.refresh_jobs(job.id)
        except Exception as exc:
            QMessageBox.warning(self, "Import failed", str(exc))

    def discover_jobs(self) -> None:
        policy = self._selected_approval_policy()
        self.run_task(
            "Starting sequential queue. Keep the authenticated WaterlooWorks browser visible.",
            lambda: self.system.run_workflow_sync(policy),
            "",
        )

    def retry_current(self) -> None:
        job_id = self.repository.workflow().get("current_job_id") or self.require_selected_job_id()
        if not job_id:
            return
        self.run_task(
            "Inspecting the current application before retrying…",
            lambda: self.system.retry_application_sync(job_id),
            job_id,
        )

    def selected_job_id(self) -> str | None:
        row = self.jobs_table.currentRow()
        item = self.jobs_table.item(row, 0) if row >= 0 else None
        return item.data(Qt.UserRole) if item else None

    def require_selected_job_id(self) -> str | None:
        job_id = self.selected_job_id()
        if not job_id:
            QMessageBox.information(self, "Choose a job", "Select a job first.")
        return job_id

    def refresh_jobs(self, select_job_id: str | None = None) -> None:
        select_job_id = select_job_id or self.selected_job_id()
        rows = self.repository.list_queue_jobs()
        self.jobs_table.setUpdatesEnabled(False)
        try:
            with QSignalBlocker(self.jobs_table):
                self.jobs_table.setRowCount(len(rows))
                target_row = -1
                for row, (job, selected) in enumerate(rows):
                    values = [
                        job.status.value,
                        job.employer,
                        job.title,
                        job.location,
                        str(job.analysis.overall_match) if job.analysis else "—",
                        ", ".join(job.analysis.matched_skills) if job.analysis else "",
                        ", ".join(job.analysis.missing_skills) if job.analysis else "",
                        "Required" if job.cover_letter_required else "No",
                        selected.get("resume_id", ""),
                        ", ".join(selected.get("supporting_document_ids", [])),
                    ]
                    for column, value in enumerate(values):
                        item = QTableWidgetItem(value)
                        if column == 0:
                            item.setData(Qt.UserRole, job.id)
                        self.jobs_table.setItem(row, column, item)
                    if select_job_id == job.id:
                        target_row = row
                if target_row >= 0:
                    self.jobs_table.selectRow(target_row)
                elif rows:
                    self.jobs_table.selectRow(0)
        finally:
            self.jobs_table.setUpdatesEnabled(True)
        self.show_selected_details()

    def show_selected_details(self) -> None:
        job_id = self.selected_job_id()
        if not job_id:
            self.details.clear()
            self.progress_view.clear()
            return
        job = self.repository.get_job(job_id)
        lines = [
            f"{job.employer} — {job.title}",
            f"Location: {job.location or 'Unknown'}",
            f"Status: {job.status.value}",
            f"WaterlooWorks ID: {job.waterlooworks_id or 'Not provided'}",
            f"Arrangement: {job.work_arrangement or 'Not provided'}",
            f"URL: {job.url or 'Not provided'}",
            f"Required documents: {', '.join(job.required_documents) or 'Not stated'}",
            f"Cover letter required: {'Yes' if job.cover_letter_required else 'No'}",
            "",
        ]
        if job.analysis:
            lines.extend(
                [
                    f"Overall: {job.analysis.overall_match}/100",
                    f"Skills / Experience / Location / Role: {job.analysis.skills_match} / {job.analysis.experience_match} / {job.analysis.location_match} / {job.analysis.role_match}",
                    f"Matched: {', '.join(job.analysis.matched_skills)}",
                    f"Missing: {', '.join(job.analysis.missing_skills)}",
                    f"Recommendation: {job.analysis.recommendation}",
                    "",
                    "Reasons:",
                    *[f"• {reason}" for reason in job.analysis.reasons],
                    "",
                ]
            )
        try:
            application = self.repository.application(job_id, include_agent_state=False)
            if application["pending_question"]:
                lines.extend(["Agent paused:", application["pending_question"]["question"], ""])
            if application.get("errors"):
                lines.extend(
                    [
                        "Errors:",
                        *[f"• {item['message']}" for item in application["errors"]],
                        "",
                    ]
                )
        except KeyError:
            pass
        lines.extend(["Posting", "───────", job.posting_text])
        self.details.setPlainText("\n".join(lines))
        self._show_progress(job_id)

    def _show_progress(self, job_id: str) -> None:
        try:
            application = self.repository.application(job_id, include_agent_state=False)
        except KeyError:
            self.progress_view.setPlainText("No application has been authorized for this job.")
            return
        lines = [
            f"Application: {job_id}",
            f"Policy: {application['approval_policy']}",
            "",
        ]
        for step, item in application["progress"].items():
            marker = "✓" if item["state"] == "complete" else "…"
            lines.append(f"{marker} {step.replace('_', ' ').title()}: {item.get('detail', '')}")
        if application["pending_question"]:
            lines.extend(["", "Waiting:", application["pending_question"]["question"]])
        if application.get("generated_cover_letter_path"):
            lines.extend(
                [
                    "",
                    f"Generated cover letter: {application['generated_cover_letter_path']}",
                ]
            )
        self.progress_view.setPlainText("\n".join(lines))

    def analyze_selected(self) -> None:
        job_id = self.require_selected_job_id()
        if job_id:
            self.run_task("Analyzing job…", lambda: self.system.analyze_job_sync(job_id), job_id)

    def apply_selected(self) -> None:
        job_id = self.require_selected_job_id()
        if not job_id:
            return
        job = self.repository.get_job(job_id)
        if job.status == ApplicationStatus.FILTERED_OUT:
            QMessageBox.information(
                self,
                "Filtered out",
                "Restore this job to REVIEW in the database before applying.",
            )
            return
        if job.analysis is None:
            QMessageBox.information(
                self,
                "Analyze first",
                "Analyze this job before authorizing an application.",
            )
            return
        policy = self._selected_approval_policy()
        workflow = self.repository.workflow()
        if workflow.get("active") and workflow.get("current_job_id") == job_id:
            policy = ApprovalPolicy(workflow["policy"])
        message = (
            f"Authorize Computer Use to prepare this WaterlooWorks application?\n\n"
            f"{job.employer} — {job.title}\nPolicy: {policy.value}\n\n"
            "Unknown, sensitive, legal, CAPTCHA, MFA, and authentication issues will pause."
        )
        if QMessageBox.question(self, "Authorize application", message) != QMessageBox.Yes:
            return
        self.run_task(
            "Application authorized; Computer Use is working…",
            lambda: self.system.authorize_and_start_sync(job_id, policy),
            job_id,
        )

    def skip_selected(self) -> None:
        job_id = self.require_selected_job_id()
        if not job_id:
            return
        try:
            self.system.skip(job_id)
            self.log("Job skipped; Computer Use was not started.")
            self.refresh_jobs(job_id)
            if self.repository.workflow().get("active"):
                self.discover_jobs()
        except Exception as exc:
            QMessageBox.warning(self, "Could not skip", str(exc))

    def delete_selected_job(self) -> None:
        job_id = self.require_selected_job_id()
        if not job_id:
            return
        job = self.repository.get_job(job_id)
        answer = QMessageBox.question(
            self,
            "Delete scanned job",
            "Permanently delete this job from the local application?\n\n"
            f"{job.employer} — {job.title}\n\n"
            "This removes its analysis, application history, events, material records, "
            "and agent session history. It does not change WaterlooWorks or delete files "
            "from disk.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self.system.delete_job_sync(job_id)
            self.log(f"Deleted local job: {job.employer} — {job.title}")
            self.refresh_jobs()
        except Exception as exc:
            QMessageBox.warning(self, "Could not delete job", str(exc))

    def clear_all_jobs(self) -> None:
        if self._thread is not None:
            QMessageBox.information(
                self, "Agent busy", "Stop the agent and wait for it to finish before clearing jobs."
            )
            return
        count = len(self.repository.list_jobs())
        if not count:
            QMessageBox.information(self, "Queue empty", "There are no jobs to clear.")
            return
        answer = QMessageBox.question(
            self,
            "Clear all jobs",
            f"Permanently clear all {count} jobs from this application?\n\n"
            "This removes every job, including completed jobs, together with its analysis, "
            "application history, and agent session history. Saved queue progress is reset.\n\n"
            "Your settings and document files are kept. WaterlooWorks applications are unchanged.\n\n"
            "This cannot be undone.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            removed = self.system.clear_all_jobs_sync()
            self.refresh_jobs()
            self.monitor.finish("Queue cleared. Ready to start a new queue.")
            self.log(f"Cleared all {removed} local jobs and reset queue progress.")
        except Exception as exc:
            QMessageBox.warning(self, "Could not clear all jobs", str(exc))

    def resume_selected(self) -> None:
        job_id = self.require_selected_job_id()
        if not job_id:
            return
        try:
            pending = self.repository.application(job_id)["pending_question"]
        except KeyError:
            pending = None
        if not pending:
            QMessageBox.information(
                self, "Nothing pending", "This application is not waiting for input."
            )
            return
        if pending["kind"] == "SUBMISSION_APPROVAL_REQUIRED":
            if (
                self._selected_approval_policy()
                == ApprovalPolicy.APPLY_AUTHORIZES_SUBMISSION
            ):
                approved = True
                self.log(
                    "[APPROVAL] Automatically approving the pending final submission "
                    "under the selected submission behavior."
                )
            else:
                approved = (
                    QMessageBox.question(
                        self,
                        "Final submission approval",
                        pending["question"],
                        QMessageBox.Yes | QMessageBox.No,
                        QMessageBox.No,
                    )
                    == QMessageBox.Yes
                )
            response = ""
        else:
            dialog = QDialog(self)
            dialog.setWindowTitle("Agent needs your input")
            layout = QVBoxLayout(dialog)
            label = QLabel(pending["question"])
            label.setWordWrap(True)
            answer = QPlainTextEdit()
            answer.setPlaceholderText(
                "Complete CAPTCHA/MFA in the browser and enter 'done', or provide the exact truthful answer."
            )
            buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(label)
            layout.addWidget(answer)
            layout.addWidget(buttons)
            if dialog.exec() != QDialog.Accepted:
                return
            response = answer.toPlainText().strip()
            if not response:
                QMessageBox.warning(self, "Response required", "Enter a response before resuming.")
                return
            approved = True
        self.run_task(
            "Resuming the same persisted agent run…",
            lambda: self.system.resume_application_sync(
                job_id, response=response, approve=approved
            ),
            job_id,
            refresh_profile=(
                pending["kind"] == QuestionKind.USER_INPUT.value
                and pending["tool_name"] == "request_user_input"
            ),
        )

    def run_task(
        self,
        message: str,
        task: Callable[[], Any],
        job_id: str,
        *,
        refresh_profile: bool = False,
        on_finished: Callable[[Any], None] | None = None,
    ) -> None:
        if self._thread is not None:
            QMessageBox.information(self, "Agent busy", "Wait for the current operation to finish.")
            return
        self.log(message)
        self._task_started_at = time.monotonic()
        self.system.control.set_activity_callback(self.agent_activity.emit)
        self.log(
            f"[RUN] Starting operation; model={self.settings.model}; job={job_id or 'sequential queue'}"
        )
        self.system.control.begin(message)
        self.system.set_status_callback(self.agent_status.emit)
        self.monitor.start(message)
        self.stop_agent_button.setEnabled(True)
        self._refresh_profile_after_task = refresh_profile
        self._task_completion_callback = on_finished
        self._set_action_buttons(False)
        thread = QThread(self)
        worker = TaskWorker(task, job_id)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._task_finished)
        worker.failed.connect(self._task_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        worker.failed.connect(worker.deleteLater)
        thread.finished.connect(self._task_cleanup)
        self._thread = thread
        self._worker = worker
        thread.start()

    @Slot(object, str)
    def _task_finished(self, value: Any, job_id: str) -> None:
        self.log(f"[RUN] Operation finished in {time.monotonic() - self._task_started_at:.1f}s")
        if self._task_completion_callback is not None:
            try:
                self._task_completion_callback(value)
            except Exception as exc:
                self.log(f"Could not apply operation result: {exc}")
                QMessageBox.warning(self, "Could not apply result", str(exc))
        job_id = getattr(value, "job_id", "") or job_id
        if isinstance(value, RunUpdate):
            self.log(f"{value.status.value}: {value.message}")
        else:
            self.log(str(getattr(value, "message", "Agent operation completed.")))
        if getattr(self, "_refresh_profile_after_task", False):
            self._load_profile_widgets()
        self.refresh_jobs(job_id or None)
        self.monitor.finish(getattr(value, "message", "Operation completed."))

    @Slot(object, str)
    def _task_failed(self, error: BaseException, job_id: str) -> None:
        self.log(
            f"[RUN] Operation ended with {type(error).__name__} after {time.monotonic() - self._task_started_at:.1f}s"
        )
        job_id = self.repository.workflow().get("current_job_id") or job_id
        if isinstance(error, AgentStoppedError):
            self.log(
                "Agent stopped. Saved progress is retained; inspect the browser before retrying."
            )
            self.monitor.finish("Stopped. Choose Retry current, Continue queue, or Skip.")
            self.refresh_jobs(job_id or None)
            return
        presentation = present_agent_error(error)
        self.monitor.finish("Paused on error: " + presentation.message)
        self.log(f"Error: {presentation.message}")
        if getattr(self, "_refresh_profile_after_task", False):
            self._load_profile_widgets()
        self.refresh_jobs(job_id or None)
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Warning)
        dialog.setWindowTitle(presentation.title)
        dialog.setText(presentation.message)
        dialog.addButton(QMessageBox.Ok)
        action_button = None
        if presentation.action_label and presentation.action_url:
            action_button = dialog.addButton(presentation.action_label, QMessageBox.ActionRole)
        dialog.exec()
        if action_button is not None and dialog.clickedButton() is action_button:
            QDesktopServices.openUrl(QUrl(presentation.action_url))

    @Slot()
    def _task_cleanup(self) -> None:
        get_logger().info("Worker thread finished; restoring UI controls")
        self.system.set_status_callback(None)
        self.system.control.set_activity_callback(None)
        if self._thread is not None:
            self._thread.deleteLater()
        self._worker = None
        self._thread = None
        self._task_completion_callback = None
        self._set_action_buttons(True)
        self.stop_agent_button.setEnabled(False)
        if self._close_after_stop:
            self.monitor.finish("Stopped")
            QTimer.singleShot(0, self.close)
        elif self._skip_after_stop:
            job_id, self._skip_after_stop = self._skip_after_stop, ""
            try:
                if self.repository.get_job(job_id).status != ApplicationStatus.SUBMITTED:
                    self.system.skip(job_id)
                self.refresh_jobs(job_id)
                if self.repository.workflow().get("active"):
                    QTimer.singleShot(0, self.discover_jobs)
            except Exception as exc:
                QMessageBox.warning(self, "Could not skip", str(exc))

    @Slot(str)
    def _agent_status_changed(self, message: str) -> None:
        if self._thread is not None:
            self.monitor.set_status(message)
            self.statusBar().showMessage(message.replace("\n", " — "))

    @Slot()
    def stop_agent(self) -> None:
        if self._thread is not None:
            self.stop_agent_button.setEnabled(False)
            self.monitor.stopping()
            self.system.request_stop()

    @Slot(bool)
    def pause_agent(self, paused: bool) -> None:
        if self._thread is not None:
            self.system.set_paused(paused)

    @Slot()
    def skip_current_agent(self) -> None:
        job_id = self.repository.workflow().get("current_job_id")
        if not job_id:
            self.monitor.set_status("No current workflow job to skip yet.")
            return
        if self._thread is not None:
            self._skip_after_stop = job_id
            self.stop_agent()
        else:
            self.refresh_jobs(job_id)
            self.skip_selected()

    @Slot()
    def run_from_monitor(self) -> None:
        if self._thread is not None:
            return
        workflow = self.repository.workflow()
        job_id = workflow.get("current_job_id") if workflow.get("active") else None
        if not job_id:
            self.discover_jobs()
            return
        self.refresh_jobs(job_id)
        job = self.repository.get_job(job_id)
        if job.status == ApplicationStatus.REVIEW:
            if self.settings.auto_apply_suitable_jobs:
                self.discover_jobs()
                return
            self.showNormal()
            self.activateWindow()
            self.apply_selected()
            return
        try:
            pending = self.repository.application(job_id).get("pending_question")
        except KeyError:
            pending = None
        if pending:
            self.showNormal()
            self.activateWindow()
            self.resume_selected()
        elif job.status in {
            ApplicationStatus.APPROVED,
            ApplicationStatus.PREPARING,
            ApplicationStatus.APPLYING,
            ApplicationStatus.FAILED,
            ApplicationStatus.SUBMITTING,
        }:
            self.retry_current()
        else:
            self.discover_jobs()

    @Slot()
    def show_monitor(self) -> None:
        self.monitor.show()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._thread is not None:
            self._close_after_stop = True
            self.stop_agent()
            event.ignore()
        else:
            self.monitor.close()
            event.accept()

    def _set_action_buttons(self, enabled: bool) -> None:
        for button in (
            *self._job_buttons(),
            self.add_document_button,
            self.detect_documents_button,
            self.delete_document_button,
            self.save_settings_button,
            self.save_profile_button,
            self.save_documents_button,
            self.resume_autofill_button,
            self.save_preferences_button,
            self.save_cover_prompt_button,
        ):
            button.setEnabled(enabled)
        self.knowledge_editor.setEnabled(enabled)

    @Slot(str)
    def log(self, message: str) -> None:
        message = redact_secrets(message, self.api_key_edit.text().strip())
        get_logger().info(message)
        self._display_log(message)

    @Slot(str)
    def _display_log(self, message: str) -> None:
        message = redact_secrets(message, self.api_key_edit.text().strip())
        message = " ".join(message.split())
        self.logs.appendPlainText(f"[{datetime.now().astimezone().strftime('%H:%M:%S')}] {message}")
        self.statusBar().showMessage(message, 10000)

    @Slot()
    def open_log_folder(self) -> None:
        directory = log_directory()
        directory.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(directory)))


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())
