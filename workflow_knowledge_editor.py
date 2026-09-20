from __future__ import annotations

from uuid import uuid4

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from backend.workflow_knowledge import (
    NodeExample,
    NodeKind,
    NodeRoute,
    WorkflowKnowledge,
    WorkflowKnowledgeStore,
    WorkflowNode,
)
from workflow_graph import WorkflowGraphView

KIND_LABELS: tuple[tuple[str, NodeKind], ...] = (
    ("Navigate / open page", NodeKind.NAVIGATE),
    ("Read item", NodeKind.READ_ITEM),
    ("Click item", NodeKind.CLICK_ITEM),
    ("Copy item", NodeKind.COPY_ITEM),
    ("Answer question / choose option", NodeKind.ANSWER_QUESTION),
    ("Enter text", NodeKind.ENTER_TEXT),
    ("Select option", NodeKind.SELECT_OPTION),
    ("Upload / attach document", NodeKind.UPLOAD_DOCUMENT),
    ("Write and save as PDF", NodeKind.WRITE_SAVE_PDF),
    ("Record result / reason", NodeKind.RECORD_RESULT),
    ("Wait for page update", NodeKind.WAIT_FOR_PAGE),
    ("Decision point", NodeKind.DECISION),
    ("Request user input / handoff", NodeKind.REQUEST_USER),
    ("Review application", NodeKind.REVIEW_APPLICATION),
    ("Submit (approval required)", NodeKind.SUBMIT_WITH_APPROVAL),
    ("Verify result", NodeKind.VERIFY_RESULT),
)


class NodeEditorDialog(QDialog):
    def __init__(
        self,
        store: WorkflowKnowledgeStore,
        existing_nodes: list[WorkflowNode],
        node: WorkflowNode | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.store = store
        self.existing_nodes = existing_nodes
        self.original = node
        self.setWindowTitle("Edit workflow node" if node else "Add workflow node")
        self.resize(900, 800)
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(node.name if node else "")
        self.kind_combo = QComboBox()
        for label, value in KIND_LABELS:
            self.kind_combo.addItem(label, value.value)
        if node:
            self.kind_combo.setCurrentIndex(self.kind_combo.findData(node.kind.value))
        self.instruction_edit = QPlainTextEdit(node.instruction if node else "")
        self.instruction_edit.setMaximumHeight(90)
        self.instruction_edit.setPlaceholderText(
            "Describe the overall goal, restrictions, and important context for this node."
        )
        self.target_edit = QLineEdit(node.target if node else "")
        self.action_edit = QLineEdit(node.action_details if node else "")
        self.success_edit = QLineEdit(node.success_criteria if node else "")
        self.target_label = QLabel()
        self.action_label = QLabel()
        self.success_label = QLabel()
        self.decision_edit = QPlainTextEdit(node.decision_rule if node else "")
        self.decision_edit.setMaximumHeight(90)
        self.decision_edit.setPlaceholderText(
            "For a decision node, describe how visible evidence maps to route outcomes."
        )
        form.addRow("Node name", self.name_edit)
        form.addRow("Major function", self.kind_combo)
        form.addRow("Natural-language instruction", self.instruction_edit)
        form.addRow(self.target_label, self.target_edit)
        form.addRow(self.action_label, self.action_edit)
        form.addRow(self.success_label, self.success_edit)
        form.addRow("Decision rule", self.decision_edit)
        layout.addLayout(form)

        self.action_help = QLabel()
        self.action_help.setWordWrap(True)
        layout.addWidget(self.action_help)

        layout.addWidget(
            QLabel("Routes: enter an outcome and choose its next node. Blank target = end.")
        )
        self.routes_table = QTableWidget(0, 2)
        self.routes_table.setHorizontalHeaderLabels(["Outcome", "Next node"])
        self.routes_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.routes_table)
        route_actions = QHBoxLayout()
        add_route = QPushButton("Add route")
        delete_route = QPushButton("Delete selected route")
        route_actions.addWidget(add_route)
        route_actions.addWidget(delete_route)
        route_actions.addStretch(1)
        layout.addLayout(route_actions)

        layout.addWidget(
            QLabel(
                "Examples: add any number of natural-language examples and optional images. "
                "For decisions, Expected outcome should match a route outcome."
            )
        )
        self.examples_table = QTableWidget(0, 3)
        self.examples_table.setHorizontalHeaderLabels(
            ["Example description", "Expected outcome", "Image"]
        )
        self.examples_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        layout.addWidget(self.examples_table)
        example_actions = QHBoxLayout()
        add_example = QPushButton("Add example")
        choose_image = QPushButton("Attach image to selected example")
        delete_example = QPushButton("Delete selected example")
        example_actions.addWidget(add_example)
        example_actions.addWidget(choose_image)
        example_actions.addWidget(delete_example)
        example_actions.addStretch(1)
        layout.addLayout(example_actions)

        privacy = QLabel(
            "Example images are stored locally under data/ and may be sent to the selected "
            "model when used. Do not attach passwords, MFA codes, API keys, or private messages."
        )
        privacy.setWordWrap(True)
        layout.addWidget(privacy)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self._validate_and_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        add_route.clicked.connect(lambda: self._append_route())
        delete_route.clicked.connect(lambda: self._delete_selected(self.routes_table))
        add_example.clicked.connect(lambda: self._append_example())
        choose_image.clicked.connect(self._choose_image)
        delete_example.clicked.connect(lambda: self._delete_selected(self.examples_table))
        self.kind_combo.currentIndexChanged.connect(self._kind_changed)
        for route in node.routes if node else []:
            self._append_route(route)
        for example in node.examples if node else []:
            self._append_example(example)
        self._kind_changed()

    def value(self) -> WorkflowNode:
        routes = []
        for row in range(self.routes_table.rowCount()):
            outcome = self._cell(self.routes_table, row, 0)
            target = self.routes_table.cellWidget(row, 1)
            if outcome or (isinstance(target, QComboBox) and target.currentData()):
                routes.append(
                    NodeRoute(
                        outcome=outcome,
                        target_node_id=target.currentData()
                        if isinstance(target, QComboBox)
                        else "",
                    )
                )
        examples = []
        for row in range(self.examples_table.rowCount()):
            description = self._cell(self.examples_table, row, 0)
            expected = self._cell(self.examples_table, row, 1)
            image_item = self.examples_table.item(row, 2)
            image_path = image_item.data(Qt.UserRole) if image_item else ""
            example_id = image_item.data(Qt.UserRole + 1) if image_item else ""
            if description or expected or image_path:
                examples.append(
                    NodeExample(
                        id=example_id or uuid4().hex,
                        description=description,
                        expected_outcome=expected,
                        image_path=image_path or "",
                    )
                )
        return WorkflowNode(
            id=self.original.id if self.original else uuid4().hex,
            name=self.name_edit.text().strip(),
            kind=NodeKind(self.kind_combo.currentData()),
            instruction=self.instruction_edit.toPlainText().strip(),
            target=self.target_edit.text().strip(),
            action_details=self.action_edit.text().strip(),
            success_criteria=self.success_edit.text().strip(),
            decision_rule=self.decision_edit.toPlainText().strip(),
            routes=routes,
            examples=examples,
            canvas_x=self.original.canvas_x if self.original else None,
            canvas_y=self.original.canvas_y if self.original else None,
        )

    def _append_route(self, route: NodeRoute | None = None) -> None:
        row = self.routes_table.rowCount()
        self.routes_table.insertRow(row)
        self.routes_table.setItem(row, 0, QTableWidgetItem(route.outcome if route else ""))
        target = QComboBox()
        target.addItem("End workflow", "")
        for node in self.existing_nodes:
            target.addItem(node.name, node.id)
        if route:
            target.setCurrentIndex(max(0, target.findData(route.target_node_id)))
        self.routes_table.setCellWidget(row, 1, target)

    def _append_example(self, example: NodeExample | None = None) -> None:
        row = self.examples_table.rowCount()
        self.examples_table.insertRow(row)
        self.examples_table.setItem(
            row, 0, QTableWidgetItem(example.description if example else "")
        )
        self.examples_table.setItem(
            row, 1, QTableWidgetItem(example.expected_outcome if example else "")
        )
        image_item = QTableWidgetItem(
            example.image_path.rsplit("/", 1)[-1] if example and example.image_path else ""
        )
        image_item.setFlags(image_item.flags() & ~Qt.ItemIsEditable)
        image_item.setData(Qt.UserRole, example.image_path if example else "")
        image_item.setData(Qt.UserRole + 1, example.id if example else "")
        self.examples_table.setItem(row, 2, image_item)

    def _choose_image(self) -> None:
        row = self.examples_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "Choose an example", "Select an example row first.")
            return
        filename, _ = QFileDialog.getOpenFileName(
            self,
            "Choose workflow example image",
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.gif)",
        )
        if not filename:
            return
        try:
            relative = self.store.import_image(filename)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Could not attach image", str(exc))
            return
        item = self.examples_table.item(row, 2)
        item.setText(relative.rsplit("/", 1)[-1])
        item.setData(Qt.UserRole, relative)

    def _kind_changed(self) -> None:
        kind = NodeKind(self.kind_combo.currentData())
        is_decision = kind == NodeKind.DECISION
        self.decision_edit.setEnabled(is_decision)
        self.examples_table.setColumnHidden(1, not is_decision)
        required = kind in {NodeKind.NAVIGATE, NodeKind.CLICK_ITEM}
        suffix = " *" if required else " (optional)"
        if kind == NodeKind.NAVIGATE:
            self.target_label.setText("Destination / page *")
            self.action_label.setText("Navigation action *")
            self.target_edit.setPlaceholderText(
                "The authorized job's application form, identified by its visible heading"
            )
            self.action_edit.setPlaceholderText(
                "Open it through the visible Apply link/button for the authorized job"
            )
        elif kind == NodeKind.CLICK_ITEM:
            self.target_label.setText("Visible control to click *")
            self.action_label.setText("Click action *")
            self.target_edit.setPlaceholderText(
                'Button labelled "Continue" in the application-form footer beside "Save"'
            )
            self.action_edit.setPlaceholderText(
                "Single left-click after confirming the surrounding page and job heading"
            )
        else:
            self.target_label.setText(f"Target / subject{suffix}")
            self.action_label.setText(f"Action details{suffix}")
            self.target_edit.setPlaceholderText(
                "Describe the visible item, field, document, or page this node concerns"
            )
            self.action_edit.setPlaceholderText("Describe exactly what to do with that target")
        self.success_label.setText(f"Visible success evidence{suffix}")
        self.success_edit.setPlaceholderText(
            "What must visibly change or appear before following the next route"
        )
        self.action_help.setText(
            "For Navigate and Click nodes, all three starred fields are required. Identify "
            "targets using visible text, page section, icon meaning, and nearby labels—not "
            "screen coordinates, CSS selectors, or assumed positions."
            if required
            else "Target, action details, and success evidence are optional for this function, "
            "but adding them makes execution and verification more reliable."
        )

    def _validate_and_accept(self) -> None:
        try:
            self.value()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Invalid workflow node", str(exc))
            return
        self.accept()

    @staticmethod
    def _cell(table: QTableWidget, row: int, column: int) -> str:
        item = table.item(row, column)
        return item.text().strip() if item else ""

    @staticmethod
    def _delete_selected(table: QTableWidget) -> None:
        rows = sorted({index.row() for index in table.selectedIndexes()}, reverse=True)
        for row in rows:
            table.removeRow(row)


class WorkflowKnowledgeEditor(QWidget):
    saved = Signal(str)

    def __init__(self, store: WorkflowKnowledgeStore, parent: QWidget | None = None):
        super().__init__(parent)
        self.store = store
        self.knowledge = WorkflowKnowledge()
        layout = QVBoxLayout(self)
        intro = QLabel(
            "Build application guidance without desktop observation. Nodes describe major "
            "functions; routes connect outcomes; every node can contain any number of text/image "
            "examples. Drag cards to arrange them and double-click a card to edit it. "
            "Drag a blue output port to another card's blue In port to connect them. "
            "Use the mouse wheel, touchpad, or zoom buttons to change scale. Connections come "
            "from each node's routes. This graph cannot decide whether to apply or authorize "
            "final submission."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        actions = QHBoxLayout()
        add = QPushButton("Add node")
        edit = QPushButton("Edit selected")
        delete = QPushButton("Delete selected")
        entry = QPushButton("Set as entry node")
        application_entry = QPushButton("Set as application entry")
        zoom_out = QPushButton("Zoom out")
        reset_zoom = QPushButton("100%")
        zoom_in = QPushButton("Zoom in")
        fit = QPushButton("Fit graph")
        reload_button = QPushButton("Reload")
        save = QPushButton("Validate and save workflow knowledge")
        for button in (add, edit, delete, entry, application_entry):
            actions.addWidget(button)
        actions.addStretch(1)
        actions.addWidget(zoom_out)
        actions.addWidget(reset_zoom)
        actions.addWidget(zoom_in)
        actions.addWidget(fit)
        actions.addWidget(reload_button)
        actions.addWidget(save)
        layout.addLayout(actions)
        self.graph = WorkflowGraphView(self)
        layout.addWidget(self.graph, 1)
        self.status_label = QLabel()
        layout.addWidget(self.status_label)
        add.clicked.connect(self.add_node)
        edit.clicked.connect(lambda: self.edit_selected())
        delete.clicked.connect(self.delete_selected)
        entry.clicked.connect(self.set_entry)
        application_entry.clicked.connect(self.set_application_entry)
        zoom_out.clicked.connect(self.graph.zoom_out)
        reset_zoom.clicked.connect(self.graph.reset_zoom)
        zoom_in.clicked.connect(self.graph.zoom_in)
        fit.clicked.connect(self.graph.fit_nodes)
        reload_button.clicked.connect(self.reload)
        save.clicked.connect(self.save)
        self.graph.graph_scene.edit_requested.connect(self.edit_selected)
        self.graph.graph_scene.node_moved.connect(self._node_moved)
        self.graph.graph_scene.connection_requested.connect(self._connect_nodes)
        self.reload()

    def set_store(self, store: WorkflowKnowledgeStore) -> None:
        self.store = store
        self.reload()

    def reload(self) -> None:
        try:
            self.knowledge = self.store.load()
            self.status_label.setText(
                f"Loaded {len(self.knowledge.nodes)} node(s) from {self.store.path}"
            )
        except (OSError, ValueError) as exc:
            self.knowledge = WorkflowKnowledge()
            self.status_label.setText(f"Could not load workflow knowledge: {exc}")
        self._refresh()

    def add_node(self) -> None:
        dialog = NodeEditorDialog(self.store, self.knowledge.nodes, parent=self)
        if dialog.exec() != QDialog.Accepted:
            return
        node = dialog.value()
        center = self.graph.mapToScene(self.graph.viewport().rect().center())
        node = node.model_copy(
            update={"canvas_x": center.x() - 155.0, "canvas_y": center.y() - 90.0}
        )
        self.knowledge.nodes.append(node)
        if not self.knowledge.entry_node_id:
            self.knowledge.entry_node_id = node.id
        self._refresh(node.id)

    def edit_selected(self, node_id: str = "") -> None:
        node = self._node_by_id(node_id) if node_id else self._selected_node()
        if node is None:
            return
        dialog = NodeEditorDialog(self.store, self.knowledge.nodes, node, self)
        if dialog.exec() != QDialog.Accepted:
            return
        updated = dialog.value()
        self.knowledge.nodes[self.knowledge.nodes.index(node)] = updated
        self._refresh(updated.id)

    def delete_selected(self) -> None:
        node = self._selected_node()
        if node is None:
            return
        self.knowledge.nodes.remove(node)
        for item in self.knowledge.nodes:
            item.routes = [route for route in item.routes if route.target_node_id != node.id]
        if self.knowledge.entry_node_id == node.id:
            self.knowledge.entry_node_id = (
                self.knowledge.nodes[0].id if self.knowledge.nodes else ""
            )
        if self.knowledge.application_entry_node_id == node.id:
            self.knowledge.application_entry_node_id = ""
        self._refresh()

    def set_entry(self) -> None:
        node = self._selected_node()
        if node is None:
            return
        self.knowledge.entry_node_id = node.id
        self._refresh(node.id)

    def set_application_entry(self) -> None:
        node = self._selected_node()
        if node is None:
            return
        self.knowledge.application_entry_node_id = node.id
        self._refresh(node.id)

    def save(self) -> None:
        try:
            self.store.save(self.knowledge)
            self.knowledge = self.store.load()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "Invalid workflow knowledge", str(exc))
            return
        message = f"Saved {len(self.knowledge.nodes)} workflow node(s)."
        self.status_label.setText(message)
        self.saved.emit(message)
        self._refresh()

    def _refresh(self, selected_id: str = "") -> None:
        self.graph.graph_scene.set_knowledge(self.knowledge, selected_id)

    def _selected_node(self) -> WorkflowNode | None:
        node = self._node_by_id(self.graph.graph_scene.selected_node_id())
        if node is None:
            QMessageBox.information(self, "Choose a node", "Select a workflow node first.")
        return node

    def _node_by_id(self, node_id: str) -> WorkflowNode | None:
        return next((entry for entry in self.knowledge.nodes if entry.id == node_id), None)

    def _node_moved(self, node_id: str, x: float, y: float) -> None:
        node = self._node_by_id(node_id)
        if node is None:
            return
        node.canvas_x = x
        node.canvas_y = y
        self.status_label.setText("Layout changed. Save workflow knowledge to keep it.")

    def _connect_nodes(self, source_id: str, route_index: int, target_id: str) -> None:
        source = self._node_by_id(source_id)
        target = self._node_by_id(target_id)
        if source is None or target is None:
            return
        if route_index < len(source.routes):
            source.routes[route_index].target_node_id = target_id
            outcome = source.routes[route_index].outcome
        else:
            outcome = "Next"
            source.routes.append(NodeRoute(outcome=outcome, target_node_id=target_id))
        self.status_label.setText(
            f"Connected {source.name} [{outcome}] to {target.name}. Save to keep it."
        )
        self._refresh(source_id)
