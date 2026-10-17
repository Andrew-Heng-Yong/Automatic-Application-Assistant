import asyncio
import json
import time

import pytest

from backend.settings import AppSettings


@pytest.fixture
def window(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    import main_window

    app = QApplication.instance() or QApplication([])
    settings = AppSettings(
        database_path=str(tmp_path / "jobs.db"),
        agents_session_database_path=str(tmp_path / "sessions.db"),
        candidate_profile_path=str(tmp_path / "candidate.json"),
        preferences_path=str(tmp_path / "preferences.json"),
        documents_metadata_path=str(tmp_path / "documents.json"),
        documents_root=str(tmp_path / "documents"),
        workflow_knowledge_path=str(tmp_path / "workflow_knowledge.json"),
    )
    monkeypatch.setattr(main_window, "load_settings", lambda: settings)
    widget = main_window.MainWindow()
    yield widget, app
    if widget._thread is not None:
        widget.stop_agent()
        process_until(app, lambda: widget._thread is None)
    widget.close()
    widget.deleteLater()
    app.processEvents()


def process_until(app, predicate):
    deadline = time.monotonic() + 4
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.005)
    assert predicate()


def test_monitor_stop_cancels_worker_and_restores_controls(window):
    widget, app = window

    async def waiting():
        await asyncio.Event().wait()

    widget.run_task("Test run", lambda: widget.system._run_sync("Waiting", waiting()), "")
    assert widget.monitor.isVisible()
    assert widget.stop_agent_button.isEnabled()
    assert not widget.discover_button.isEnabled()
    widget.monitor.stop_button.click()  # Includes stop-before-worker-start race.
    process_until(app, lambda: widget._thread is None)
    assert widget.discover_button.isEnabled()
    assert not widget.stop_agent_button.isEnabled()
    assert "Stopped" in widget.monitor.status_label.text()


def test_refresh_keeps_selection_and_loads_details_only_for_selected_job(window, monkeypatch):
    from backend.domain import (
        ApplicationDecision,
        ApprovalPolicy,
        DocumentSelection,
        JobAnalysis,
        JobCreate,
    )

    widget, _app = window
    for index in range(12):
        job, _ = widget.repository.add_job(
            JobCreate(employer="Example", title=f"Developer {index}", posting_text="Python")
        )
    widget.repository.save_analysis(job.id, JobAnalysis(overall_match=80, recommendation="REVIEW"))
    widget.repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT)
    widget.repository.save_document_selection(
        job.id, DocumentSelection(resume_id="resume", supporting_document_ids=["transcript"])
    )
    widget.refresh_jobs(job.id)
    widget.repository.add_job(JobCreate(employer="New", title="New job", posting_text="Python"))
    reads = []
    original = widget.repository.application

    def application(job_id, *, include_agent_state=True):
        reads.append((job_id, include_agent_state))
        return original(job_id, include_agent_state=include_agent_state)

    monkeypatch.setattr(widget.repository, "application", application)
    widget.refresh_jobs()

    assert widget.selected_job_id() == job.id
    assert widget.jobs_table.rowCount() == 13
    assert reads == [(job.id, False), (job.id, False)]
    row = widget.jobs_table.currentRow()
    assert widget.jobs_table.item(row, 8).text() == "resume"
    assert widget.jobs_table.item(row, 9).text() == "transcript"
    assert widget.jobs_table.updatesEnabled()
    assert not widget.jobs_table.signalsBlocked()


@pytest.mark.parametrize("confirm", [False, True])
def test_clear_all_jobs_requires_confirmation_and_refreshes_queue(window, monkeypatch, confirm):
    from PySide6.QtWidgets import QMessageBox

    from backend.domain import JobCreate

    widget, _app = window
    for number in range(2):
        job, _ = widget.repository.add_job(
            JobCreate(employer="Example", title=f"Developer {number}", posting_text="Python")
        )
    widget.repository.save_workflow({"active": True, "current_job_id": job.id})
    widget.refresh_jobs(job.id)

    def question(_parent, title, message, buttons, default):
        assert title == "Clear all jobs"
        assert "all 2 jobs" in message
        assert default == QMessageBox.No
        return QMessageBox.Yes if confirm else QMessageBox.No

    monkeypatch.setattr(QMessageBox, "question", question)
    widget.clear_jobs_button.click()

    assert len(widget.repository.list_jobs()) == (0 if confirm else 2)
    assert widget.jobs_table.rowCount() == (0 if confirm else 2)
    if confirm:
        assert widget.repository.workflow() == {}
        assert widget.details.toPlainText() == ""
        assert widget.progress_view.toPlainText() == ""
        assert "Queue cleared" in widget.monitor.status_label.text()
    else:
        assert widget.repository.workflow()["current_job_id"] == job.id


def test_clear_all_jobs_is_blocked_while_worker_runs(window, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from backend.domain import JobCreate

    widget, app = window
    job, _ = widget.repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Python")
    )
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: messages.append(args[1]))

    async def waiting():
        await asyncio.Event().wait()

    widget.run_task("Test run", lambda: widget.system._run_sync("Waiting", waiting()), "")
    assert not widget.clear_jobs_button.isEnabled()
    widget.clear_all_jobs()
    assert messages == ["Agent busy"]
    assert widget.repository.get_job(job.id).id == job.id
    widget.stop_agent()
    process_until(app, lambda: widget._thread is None)
    assert widget.clear_jobs_button.isEnabled()


def test_empty_pre_screening_answers_save_without_candidate_identity(window):
    widget, _app = window

    widget.save_profile_from_ui()

    saved = json.loads(widget.settings.resolve(widget.settings.candidate_profile_path).read_text())
    assert saved["facts"]["screening_answers"] == []
    assert "identity" not in saved["facts"]
    assert "Pre-screening answers saved." in widget.logs.toPlainText()


def test_preferences_tab_saves_personal_information(window):
    widget, _app = window
    assert "Preferences and personal info" in [
        widget.tabs.tabText(index) for index in range(widget.tabs.count())
    ]
    widget.full_name_edit.setText("Alex Example")
    widget.email_edit.setText("alex@example.com")
    widget.city_edit.setText("Waterloo")
    widget.linkedin_edit.setText("https://linkedin.com/in/alex-example")

    widget.save_preferences_from_ui()

    saved = json.loads(widget.settings.resolve(widget.settings.candidate_profile_path).read_text())
    personal = saved["facts"]["personal_info"]
    assert personal["full_name"] == "Alex Example"
    assert personal["email"] == "alex@example.com"
    assert personal["city"] == "Waterloo"
    assert saved["facts"]["links"]["linkedin"].endswith("alex-example")


def test_settings_exposes_automatic_final_submission_behavior(window):
    from backend.domain import ApprovalPolicy

    widget, _app = window
    index = widget.policy_combo.findData(ApprovalPolicy.APPLY_AUTHORIZES_SUBMISSION.value)

    assert index >= 0
    assert widget.policy_combo.itemText(index) == (
        "Automatically submit when ready (no final approval)"
    )
    widget.policy_combo.setCurrentIndex(index)
    assert widget._selected_approval_policy() == ApprovalPolicy.APPLY_AUTHORIZES_SUBMISSION


def test_resume_autofill_populates_editable_personal_info_and_preferences(window):
    from backend.domain import PersonalInfo
    from backend.resume_import import (
        ResumeAutofillResult,
        ResumePreferenceSuggestions,
    )

    widget, _app = window
    result = ResumeAutofillResult(
        personal_info=PersonalInfo(
            full_name="Alex Example",
            email="alex@example.com",
            github_url="https://github.com/alex-example",
        ),
        skills=["Python", "Computer Vision"],
        preference_suggestions=ResumePreferenceSuggestions(
            preferred_role_keywords=["robotics", "computer vision"],
            allowed_work_term_months=[4, 8],
        ),
        source_filename="resume.pdf",
    )

    widget._apply_resume_autofill(result)

    assert widget.full_name_edit.text() == "Alex Example"
    assert widget.email_edit.text() == "alex@example.com"
    assert "robotics" in widget.preferred_roles_edit.text()
    assert widget.allowed_terms_edit.text() == "4, 8"
    assert widget._editing_profile.facts.skills == ["Python", "Computer Vision"]
    assert "Review and save" in widget.resume_import_status.text()


def test_workflow_knowledge_editor_replaces_teach_mode(window):
    widget, _app = window

    assert widget.tabs.indexOf(widget.knowledge_editor) >= 0
    assert widget.workflow_knowledge_path_edit.text().endswith("workflow_knowledge.json")
    assert not hasattr(widget, "teach_monitor")
    assert not hasattr(widget, "teach_button")


def test_workflow_canvas_renders_routes_and_persists_dragged_positions(window):
    from backend.workflow_knowledge import NodeKind, NodeRoute, WorkflowKnowledge, WorkflowNode

    widget, app = window
    editor = widget.knowledge_editor
    target = WorkflowNode(
        id="review",
        name="Review application",
        kind=NodeKind.REVIEW_APPLICATION,
        instruction="Review the visible application fields.",
        canvas_x=440.0,
        canvas_y=80.0,
    )
    source = WorkflowNode(
        id="read",
        name="Read application page",
        kind=NodeKind.READ_ITEM,
        instruction="Read the visible heading and required fields.",
        routes=[NodeRoute(outcome="continue", target_node_id=target.id)],
        canvas_x=20.0,
        canvas_y=80.0,
    )
    editor.knowledge = WorkflowKnowledge(
        entry_node_id=source.id,
        nodes=[source, target],
    )
    editor._refresh(source.id)

    assert len(editor.graph.graph_scene.node_items) == 2
    assert len(editor.graph.graph_scene.edges) == 1
    editor.graph.resetTransform()
    editor.graph.scale(0.05, 0.05)
    editor.graph.zoom_in()
    assert editor.graph.transform().m11() == pytest.approx(editor.graph.MIN_ZOOM)
    editor.graph.reset_zoom()
    assert editor.graph.transform().m11() == pytest.approx(1.0)
    editor.graph.graph_scene.node_items[source.id].setPos(125.0, 210.0)
    app.processEvents()
    assert source.canvas_x == 125.0
    assert source.canvas_y == 210.0

    editor.save()
    loaded = editor.store.load()
    saved_source = next(node for node in loaded.nodes if node.id == source.id)
    assert saved_source.canvas_x == 125.0
    assert saved_source.canvas_y == 210.0


def test_workflow_canvas_routes_feedback_edges_around_nodes(window):
    from backend.workflow_knowledge import NodeKind, NodeRoute, WorkflowKnowledge, WorkflowNode

    widget, _app = window
    editor = widget.knowledge_editor
    upper = WorkflowNode(
        id="upper",
        name="Answer questions",
        kind=NodeKind.ENTER_TEXT,
        instruction="Answer approved questions.",
        routes=[NodeRoute(outcome="missing", target_node_id="lower")],
        canvas_x=100.0,
        canvas_y=20.0,
    )
    lower = WorkflowNode(
        id="lower",
        name="Request answer",
        kind=NodeKind.REQUEST_USER,
        instruction="Request a truthful answer.",
        routes=[NodeRoute(outcome="received", target_node_id="upper")],
        canvas_x=100.0,
        canvas_y=350.0,
    )
    editor.knowledge = WorkflowKnowledge(
        entry_node_id=upper.id,
        application_entry_node_id=upper.id,
        nodes=[upper, lower],
    )
    editor._refresh()

    assert len(editor.graph.graph_scene.edges) == 2
    for edge in editor.graph.graph_scene.edges:
        bounds = edge.path().boundingRect()
        assert bounds.left() < 100.0
        assert bounds.right() > 410.0


def test_workflow_canvas_drag_connection_updates_route(window):
    from PySide6.QtCore import QPointF

    from backend.workflow_knowledge import NodeKind, WorkflowKnowledge, WorkflowNode

    widget, _app = window
    editor = widget.knowledge_editor
    source = WorkflowNode(
        id="source",
        name="Source",
        kind=NodeKind.CLICK_ITEM,
        instruction="Click the visible control.",
        target='The button labelled "Continue" beside "Save".',
        action_details="Single left-click after confirming the surrounding form section.",
        success_criteria="The next form section becomes visible.",
        canvas_x=0.0,
        canvas_y=0.0,
    )
    target = WorkflowNode(
        id="target",
        name="Target",
        kind=NodeKind.READ_ITEM,
        instruction="Read the visible result.",
        canvas_x=450.0,
        canvas_y=0.0,
    )
    editor.knowledge = WorkflowKnowledge(entry_node_id=source.id, nodes=[source, target])
    editor._refresh()
    scene = editor.graph.graph_scene
    source_item = scene.node_items[source.id]
    target_item = scene.node_items[target.id]

    scene.begin_connection(source_item, 0)
    target_port = target_item.mapToScene(target_item.input_port())
    scene.update_connection(target_port)
    assert target_item.input_highlighted is True
    scene.finish_connection(QPointF(target_port))

    assert source.routes[0].outcome == "Next"
    assert source.routes[0].target_node_id == target.id
    assert len(editor.graph.graph_scene.edges) == 1


def test_closing_during_run_waits_for_safe_worker_cleanup(window):
    widget, app = window

    async def waiting():
        await asyncio.Event().wait()

    widget.run_task("Test run", lambda: widget.system._run_sync("Waiting", waiting()), "")
    widget.close()
    process_until(app, lambda: widget._thread is None)
    assert widget._close_after_stop is True
    app.processEvents()


def test_run_button_starts_queue_and_is_reenabled_after_stop(window, monkeypatch):
    widget, app = window

    async def waiting():
        await asyncio.Event().wait()

    monkeypatch.setattr(
        widget.system,
        "run_workflow_sync",
        lambda _policy: widget.system._run_sync("Waiting", waiting()),
    )
    widget.monitor.run_button.click()
    assert widget._thread is not None
    assert not widget.monitor.run_button.isEnabled()
    widget.monitor.stop_button.click()
    process_until(app, lambda: widget._thread is None)
    assert widget.monitor.run_button.isEnabled()


def test_monitor_continue_routes_review_to_existing_apply_approval(window, monkeypatch):
    from backend.domain import JobAnalysis, JobCreate

    widget, _app = window
    widget.settings.auto_apply_suitable_jobs = False
    job, _ = widget.repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Python")
    )
    widget.repository.save_analysis(job.id, JobAnalysis(overall_match=90, recommendation="REVIEW"))
    widget.repository.save_workflow({"active": True, "current_job_id": job.id})
    approvals = []
    monkeypatch.setattr(
        widget, "apply_selected", lambda: approvals.append(widget.selected_job_id())
    )
    widget.monitor.run_button.click()
    assert approvals == [job.id]


def test_monitor_continue_routes_review_back_into_automatic_workflow(window, monkeypatch):
    from backend.domain import JobAnalysis, JobCreate

    widget, _app = window
    widget.settings.auto_apply_suitable_jobs = True
    job, _ = widget.repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Python")
    )
    widget.repository.save_analysis(job.id, JobAnalysis(overall_match=90, recommendation="REVIEW"))
    widget.repository.save_workflow({"active": True, "current_job_id": job.id})
    continuations = []
    monkeypatch.setattr(widget, "discover_jobs", lambda: continuations.append("continue"))

    widget.monitor.run_button.click()

    assert continuations == ["continue"]


def test_background_activity_is_timestamped_and_redacts_api_keys(window, monkeypatch):
    from backend.domain import DiscoveryOutcome

    widget, app = window
    key = "sk-local-test-secret-123456789"
    monkeypatch.setenv("OPENAI_API_KEY", key)

    async def task():
        widget.system.control.set_job("Example — Developer")
        widget.system.control.activity("SCREEN", "SKIP: excluded role word sales")
        widget.system.control.activity("ERROR", f"Test credential {key}")
        return DiscoveryOutcome(message="Test completed")

    widget.run_task("Logging test", lambda: widget.system._run_sync("Test", task()), "")
    process_until(app, lambda: widget._thread is None)
    output = widget.logs.toPlainText()
    assert "[SCREEN] Example — Developer | SKIP: excluded role word sales" in output
    assert key not in output
    assert "[REDACTED]" in output
    assert "[RUN] Operation finished in" in output
    assert all(line.startswith("[") and line[3] == ":" for line in output.splitlines())


def test_queue_pause_with_saved_conversation_restores_responsive_controls(window):
    from types import SimpleNamespace

    from backend.domain import (
        ApplicationDecision,
        ApplicationStatus,
        ApprovalPolicy,
        JobAnalysis,
        JobCreate,
    )

    widget, app = window
    job, _ = widget.repository.add_job(
        JobCreate(employer="Example", title="Developer", posting_text="Python")
    )
    widget.repository.save_analysis(job.id, JobAnalysis(overall_match=80, recommendation="REVIEW"))
    widget.repository.decide(job.id, ApplicationDecision.APPLY, ApprovalPolicy.APPROVE_THEN_SUBMIT)
    widget.repository.transition(job.id, ApplicationStatus.PREPARING)
    widget.repository.transition(job.id, ApplicationStatus.APPLYING)
    question = "What is your experience level with systems languages?"
    result = SimpleNamespace(
        interruptions=[
            SimpleNamespace(
                name="request_user_input",
                arguments=json.dumps(
                    {
                        "question": question,
                        "field_type": "single_choice",
                        "choices": ["None", "Beginner", "Intermediate", "Expert"],
                    }
                ),
            )
        ],
        to_state=lambda: SimpleNamespace(to_string=lambda: "synthetic-state" * 300_000),
    )
    widget.run_task("Queue pause", lambda: widget.system._handle_result(job.id, result), job.id)
    process_until(app, lambda: widget._thread is None)
    assert widget.repository.get_job(job.id).status == ApplicationStatus.WAITING_FOR_USER
    assert widget.resume_button.isEnabled()
    assert widget.monitor.run_button.isEnabled()
    assert widget.open_logs_button.isEnabled()
    assert question in widget.details.toPlainText()
    widget.refresh_jobs(job.id)
    app.processEvents()
    assert widget.selected_job_id() == job.id
