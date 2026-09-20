from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsObject,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsView,
    QStyleOptionGraphicsItem,
    QWidget,
)

from backend.workflow_knowledge import NodeKind, WorkflowKnowledge, WorkflowNode

NODE_COLORS = {
    NodeKind.NAVIGATE: "#b9ddeb",
    NodeKind.READ_ITEM: "#bee3ec",
    NodeKind.CLICK_ITEM: "#c3d9ef",
    NodeKind.COPY_ITEM: "#c2d7ee",
    NodeKind.ANSWER_QUESTION: "#cae0f2",
    NodeKind.ENTER_TEXT: "#d3def0",
    NodeKind.SELECT_OPTION: "#dedaf3",
    NodeKind.UPLOAD_DOCUMENT: "#f2d5ae",
    NodeKind.WRITE_SAVE_PDF: "#f0cab4",
    NodeKind.RECORD_RESULT: "#f1d5a8",
    NodeKind.WAIT_FOR_PAGE: "#dfe2e7",
    NodeKind.DECISION: "#e5df9c",
    NodeKind.REQUEST_USER: "#bde4dc",
    NodeKind.REVIEW_APPLICATION: "#e4c3df",
    NodeKind.SUBMIT_WITH_APPROVAL: "#edc1ca",
    NodeKind.VERIFY_RESULT: "#c3e3cf",
}

FUNCTION_LABELS = {
    NodeKind.NAVIGATE: "NAVIGATE",
    NodeKind.READ_ITEM: "READ",
    NodeKind.CLICK_ITEM: "CLICK",
    NodeKind.COPY_ITEM: "COPY",
    NodeKind.ANSWER_QUESTION: "ANSWER",
    NodeKind.ENTER_TEXT: "ENTER TEXT",
    NodeKind.SELECT_OPTION: "SELECT",
    NodeKind.UPLOAD_DOCUMENT: "UPLOAD",
    NodeKind.WRITE_SAVE_PDF: "WRITE PDF",
    NodeKind.RECORD_RESULT: "RECORD",
    NodeKind.WAIT_FOR_PAGE: "WAIT",
    NodeKind.DECISION: "DECISION",
    NodeKind.REQUEST_USER: "USER INPUT",
    NodeKind.REVIEW_APPLICATION: "REVIEW",
    NodeKind.SUBMIT_WITH_APPROVAL: "SUBMIT",
    NodeKind.VERIFY_RESULT: "VERIFY",
}


class WorkflowEdgeItem(QGraphicsPathItem):
    def __init__(
        self,
        source: WorkflowNodeItem,
        route_index: int,
        target: WorkflowNodeItem,
        lane: int = 0,
    ):
        super().__init__()
        self.source = source
        self.route_index = route_index
        self.target = target
        self.lane = lane
        self.setZValue(-10)
        self.setPen(QPen(QColor("#7d8793"), 3.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        self.update_path()

    def update_path(self) -> None:
        start = self.source.mapToScene(self.source.output_port(self.route_index))
        end = self.target.mapToScene(self.target.input_port())
        if end.x() >= start.x() + 55.0:
            distance = max(65.0, (end.x() - start.x()) * 0.48)
            path = QPainterPath(start)
            path.cubicTo(
                QPointF(start.x() + distance, start.y()),
                QPointF(end.x() - distance, end.y()),
                end,
            )
            self.setPath(path)
            return

        lane_offset = self.lane * 24.0
        source_left = self.source.scenePos().x()
        source_right = source_left + self.source.WIDTH
        source_top = self.source.scenePos().y()
        source_bottom = source_top + self.source.height
        target_left = self.target.scenePos().x()
        target_right = target_left + self.target.WIDTH
        target_top = self.target.scenePos().y()
        right_lane = max(source_right, target_right) + 48.0 + lane_offset
        left_lane = min(source_left, target_left) - 48.0 - lane_offset

        if target_top >= source_bottom:
            gap = target_top - source_bottom
            bridge_y = source_bottom + max(24.0, gap * 0.45) + lane_offset * 0.35
            bridge_y = min(bridge_y, target_top - 22.0)
        else:
            bridge_y = min(source_top, target_top) - 48.0 - lane_offset

        self.setPath(
            self._rounded_path(
                [
                    start,
                    QPointF(right_lane, start.y()),
                    QPointF(right_lane, bridge_y),
                    QPointF(left_lane, bridge_y),
                    QPointF(left_lane, end.y()),
                    end,
                ]
            )
        )

    @staticmethod
    def _rounded_path(points: list[QPointF], radius: float = 12.0) -> QPainterPath:
        path = QPainterPath(points[0])
        for index in range(1, len(points) - 1):
            previous = points[index - 1]
            corner = points[index]
            following = points[index + 1]
            before = WorkflowEdgeItem._toward(corner, previous, radius)
            after = WorkflowEdgeItem._toward(corner, following, radius)
            path.lineTo(before)
            path.quadTo(corner, after)
        path.lineTo(points[-1])
        return path

    @staticmethod
    def _toward(origin: QPointF, target: QPointF, distance: float) -> QPointF:
        dx = target.x() - origin.x()
        dy = target.y() - origin.y()
        length = math.hypot(dx, dy)
        if length == 0:
            return origin
        amount = min(distance, length / 2.0) / length
        return QPointF(origin.x() + dx * amount, origin.y() + dy * amount)


class WorkflowNodeItem(QGraphicsObject):
    edit_requested = Signal(str)
    position_changed = Signal(str, float, float)

    WIDTH = 310.0
    HEADER_HEIGHT = 54.0
    BODY_HEIGHT = 102.0
    ROUTE_HEIGHT = 31.0
    PORT_RADIUS = 7.0

    def __init__(self, node: WorkflowNode, entry_label: str):
        super().__init__()
        self.node = node
        self.entry_label = entry_label
        self.input_highlighted = False
        self.dragging_route_index: int | None = None
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)
        self.setCursor(Qt.OpenHandCursor)
        self.setToolTip(
            "Drag the card to move it. Drag an output port to another node's In port to "
            "connect it. Double-click to edit details."
        )

    @property
    def route_count(self) -> int:
        return max(1, len(self.node.routes))

    @property
    def height(self) -> float:
        return self.HEADER_HEIGHT + self.BODY_HEIGHT + self.route_count * self.ROUTE_HEIGHT

    def boundingRect(self) -> QRectF:
        margin = self.PORT_RADIUS + 10.0
        return QRectF(-margin, -margin, self.WIDTH + margin * 2, self.height + margin * 2)

    def input_port(self) -> QPointF:
        return QPointF(0.0, self.HEADER_HEIGHT + self.BODY_HEIGHT + self.ROUTE_HEIGHT / 2)

    def output_port(self, route_index: int) -> QPointF:
        index = min(max(0, route_index), self.route_count - 1)
        return QPointF(
            self.WIDTH,
            self.HEADER_HEIGHT + self.BODY_HEIGHT + (index + 0.5) * self.ROUTE_HEIGHT,
        )

    def paint(
        self,
        painter: QPainter,
        _option: QStyleOptionGraphicsItem,
        _widget: QWidget | None = None,
    ) -> None:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        card = QRectF(0.0, 0.0, self.WIDTH, self.height)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#ffffff"))
        painter.drawRoundedRect(card, 5.0, 5.0)

        painter.save()
        clip = QPainterPath()
        clip.addRoundedRect(card, 5.0, 5.0)
        painter.setClipPath(clip)
        painter.setBrush(QColor(NODE_COLORS[self.node.kind]))
        painter.drawRect(QRectF(0.0, 0.0, self.WIDTH, self.HEADER_HEIGHT))
        painter.restore()

        border = QColor("#2188e8") if self.isSelected() else QColor("#b7bcc4")
        painter.setPen(QPen(border, 2.2 if self.isSelected() else 1.2))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(card, 5.0, 5.0)

        painter.setPen(QColor("#20242a"))
        title_font = QFont(painter.font())
        title_font.setPointSize(12)
        title_font.setBold(True)
        painter.setFont(title_font)
        title = QFontMetrics(title_font).elidedText(
            self.node.name, Qt.ElideRight, int(self.WIDTH - 96)
        )
        painter.drawText(QRectF(16.0, 8.0, self.WIDTH - 95.0, 28.0), Qt.AlignVCenter, title)

        label_font = QFont(painter.font())
        label_font.setPointSize(7)
        label_font.setBold(True)
        painter.setFont(label_font)
        function_text = FUNCTION_LABELS[self.node.kind]
        label_width = QFontMetrics(label_font).horizontalAdvance(function_text) + 16
        label_rect = QRectF(self.WIDTH - label_width - 12, 15.0, label_width, 22.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(255, 255, 255, 145))
        painter.drawRoundedRect(label_rect, 10.0, 10.0)
        painter.setPen(QColor("#343941"))
        painter.drawText(label_rect, Qt.AlignCenter, function_text)

        if self.entry_label:
            painter.setBrush(QColor("#d7a922"))
            painter.setPen(Qt.NoPen)
            badge_width = max(
                62.0, QFontMetrics(label_font).horizontalAdvance(self.entry_label) + 18
            )
            painter.drawRoundedRect(QRectF(12.0, -9.0, badge_width, 18.0), 9.0, 9.0)
            painter.setPen(QColor("#ffffff"))
            entry_font = QFont(label_font)
            entry_font.setPointSize(7)
            painter.setFont(entry_font)
            painter.drawText(
                QRectF(12.0, -9.0, badge_width, 18.0), Qt.AlignCenter, self.entry_label
            )

        body_font = QFont(painter.font())
        body_font.setPointSize(9)
        painter.setFont(body_font)
        painter.setPen(QColor("#30343a"))
        instruction_lines = self._wrapped_lines(
            self.node.instruction, QFontMetrics(body_font), int(self.WIDTH - 30), 2
        )
        painter.drawText(15.0, 76.0, instruction_lines[0])
        if len(instruction_lines) > 1:
            painter.drawText(15.0, 96.0, instruction_lines[1])

        meta_font = QFont(body_font)
        meta_font.setPointSize(8)
        painter.setFont(meta_font)
        painter.setPen(QColor("#6b717a"))
        if self.node.target:
            detail = f"Target: {self.node.target}"
        elif self.node.kind == NodeKind.DECISION:
            detail = f"Rule: {self.node.decision_rule}"
        else:
            detail = f"Examples: {len(self.node.examples)}"
        detail = QFontMetrics(meta_font).elidedText(detail, Qt.ElideRight, int(self.WIDTH - 30))
        painter.drawText(15.0, 126.0, detail)
        if self.node.kind == NodeKind.DECISION:
            painter.drawText(15.0, 146.0, f"Examples: {len(self.node.examples)}")

        separator_y = self.HEADER_HEIGHT + self.BODY_HEIGHT
        painter.setPen(QPen(QColor("#d9dde2"), 1.0))
        painter.drawLine(QPointF(0.0, separator_y), QPointF(self.WIDTH, separator_y))
        route_font = QFont(body_font)
        route_font.setPointSize(9)
        painter.setFont(route_font)
        routes = self.node.routes or [None]
        for index, route in enumerate(routes):
            row_y = separator_y + index * self.ROUTE_HEIGHT
            if index:
                painter.setPen(QPen(QColor("#e3e6ea"), 1.0))
                painter.drawLine(QPointF(0.0, row_y), QPointF(self.WIDTH, row_y))
            center_y = row_y + self.ROUTE_HEIGHT / 2
            if index == 0:
                self._draw_port(painter, 0.0, center_y, True, self.input_highlighted)
                painter.setPen(QColor("#555b64"))
                painter.drawText(
                    QRectF(14.0, row_y, 66.0, self.ROUTE_HEIGHT), Qt.AlignVCenter, "In"
                )
            outcome = route.outcome if route else "End"
            connected = bool(route and route.target_node_id)
            painter.setPen(QColor("#30343a"))
            outcome = QFontMetrics(route_font).elidedText(outcome, Qt.ElideLeft, 175)
            painter.drawText(
                QRectF(80.0, row_y, self.WIDTH - 94.0, self.ROUTE_HEIGHT),
                Qt.AlignRight | Qt.AlignVCenter,
                outcome,
            )
            self._draw_port(painter, self.WIDTH, center_y, connected)

    def _draw_port(
        self, painter: QPainter, x: float, y: float, filled: bool, highlighted: bool = False
    ) -> None:
        color = QColor("#16a36a") if highlighted else QColor("#2699f5")
        painter.setPen(QPen(color, 3.5 if highlighted else 2.5))
        painter.setBrush(color if filled else QColor("#ffffff"))
        radius = self.PORT_RADIUS + 2.0 if highlighted else self.PORT_RADIUS
        painter.drawEllipse(QPointF(x, y), radius, radius)

    @staticmethod
    def _wrapped_lines(text: str, metrics: QFontMetrics, width: int, limit: int) -> list[str]:
        words = text.replace("\n", " ").split()
        if not words:
            return [""]
        lines: list[str] = []
        current = ""
        while words and len(lines) < limit:
            word = words.pop(0)
            candidate = f"{current} {word}".strip()
            if current and metrics.horizontalAdvance(candidate) > width:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current and len(lines) < limit:
            lines.append(current)
        if words:
            lines[-1] = metrics.elidedText(f"{lines[-1]} {' '.join(words)}", Qt.ElideRight, width)
        return lines

    def mousePressEvent(self, event) -> None:
        route_index = self._output_port_at(event.pos())
        if event.button() == Qt.LeftButton and route_index is not None:
            scene = self.scene()
            if isinstance(scene, WorkflowGraphScene):
                self.dragging_route_index = route_index
                scene.begin_connection(self, route_index)
                self.setCursor(Qt.CrossCursor)
                event.accept()
                return
        self.setCursor(Qt.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self.dragging_route_index is not None:
            scene = self.scene()
            if isinstance(scene, WorkflowGraphScene):
                scene.update_connection(event.scenePos())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self.dragging_route_index is not None:
            self.dragging_route_index = None
            scene = self.scene()
            if isinstance(scene, WorkflowGraphScene):
                scene.finish_connection(event.scenePos())
            self.setCursor(Qt.OpenHandCursor)
            event.accept()
            return
        self.setCursor(Qt.OpenHandCursor)
        super().mouseReleaseEvent(event)

    def hoverMoveEvent(self, event) -> None:
        self.setCursor(
            Qt.CrossCursor if self._output_port_at(event.pos()) is not None else Qt.OpenHandCursor
        )
        super().hoverMoveEvent(event)

    def hoverLeaveEvent(self, event) -> None:
        if self.dragging_route_index is None:
            self.setCursor(Qt.OpenHandCursor)
        super().hoverLeaveEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        self.edit_requested.emit(self.node.id)
        event.accept()

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            position = value
            self.position_changed.emit(self.node.id, position.x(), position.y())
            scene = self.scene()
            if isinstance(scene, WorkflowGraphScene):
                scene.update_edges_for(self)
        return super().itemChange(change, value)

    def set_input_highlighted(self, highlighted: bool) -> None:
        if self.input_highlighted == highlighted:
            return
        self.input_highlighted = highlighted
        self.update()

    def _output_port_at(self, position: QPointF) -> int | None:
        hit_radius = self.PORT_RADIUS + 9.0
        for index in range(self.route_count):
            port = self.output_port(index)
            if math.hypot(position.x() - port.x(), position.y() - port.y()) <= hit_radius:
                return index
        return None


class WorkflowGraphScene(QGraphicsScene):
    edit_requested = Signal(str)
    node_moved = Signal(str, float, float)
    connection_requested = Signal(str, int, str)

    HORIZONTAL_MARGIN = 2400.0
    VERTICAL_MARGIN = 1600.0

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setSceneRect(-2400.0, -1600.0, 4800.0, 3200.0)
        self.node_items: dict[str, WorkflowNodeItem] = {}
        self.edges: list[WorkflowEdgeItem] = []
        self.connection_source: tuple[WorkflowNodeItem, int] | None = None
        self.connection_preview: QGraphicsPathItem | None = None
        self.connection_target: WorkflowNodeItem | None = None

    def set_knowledge(self, knowledge: WorkflowKnowledge, selected_id: str = "") -> None:
        self.cancel_connection()
        self.clear()
        self.node_items.clear()
        self.edges.clear()
        for index, node in enumerate(knowledge.nodes):
            is_queue_entry = node.id == knowledge.entry_node_id
            is_application_entry = node.id == knowledge.application_entry_node_id
            if is_queue_entry and is_application_entry:
                entry_label = "ENTRY"
            elif is_queue_entry:
                entry_label = "QUEUE ENTRY"
            elif is_application_entry:
                entry_label = "APPLICATION ENTRY"
            else:
                entry_label = ""
            item = WorkflowNodeItem(node, entry_label)
            x = node.canvas_x if node.canvas_x is not None else (index % 3) * 390.0
            y = node.canvas_y if node.canvas_y is not None else (index // 3) * 260.0
            item.setPos(x, y)
            item.edit_requested.connect(self.edit_requested)
            item.position_changed.connect(self.node_moved)
            self.addItem(item)
            self.node_items[node.id] = item
        for node in knowledge.nodes:
            source = self.node_items[node.id]
            for index, route in enumerate(node.routes):
                target = self.node_items.get(route.target_node_id)
                if target is not None:
                    edge = WorkflowEdgeItem(source, index, target, lane=index)
                    self.addItem(edge)
                    self.edges.append(edge)
        self.reset_navigation_bounds()
        if selected_id in self.node_items:
            self.node_items[selected_id].setSelected(True)

    def selected_node_id(self) -> str:
        for item in self.selectedItems():
            if isinstance(item, WorkflowNodeItem):
                return item.node.id
        return ""

    def update_edges_for(self, node: WorkflowNodeItem) -> None:
        for edge in self.edges:
            if edge.source is node or edge.target is node:
                edge.update_path()
        self.ensure_navigation_space(node.sceneBoundingRect())

    def reset_navigation_bounds(self) -> None:
        if not self.node_items:
            self.setSceneRect(-2400.0, -1600.0, 4800.0, 3200.0)
            return
        items = iter(self.node_items.values())
        bounds = next(items).sceneBoundingRect()
        for item in items:
            bounds = bounds.united(item.sceneBoundingRect())
        self.setSceneRect(
            bounds.adjusted(
                -self.HORIZONTAL_MARGIN,
                -self.VERTICAL_MARGIN,
                self.HORIZONTAL_MARGIN,
                self.VERTICAL_MARGIN,
            )
        )

    def ensure_navigation_space(self, bounds: QRectF) -> None:
        padded = bounds.adjusted(
            -self.HORIZONTAL_MARGIN,
            -self.VERTICAL_MARGIN,
            self.HORIZONTAL_MARGIN,
            self.VERTICAL_MARGIN,
        )
        if not self.sceneRect().contains(padded):
            self.setSceneRect(self.sceneRect().united(padded))

    def begin_connection(self, source: WorkflowNodeItem, route_index: int) -> None:
        self.cancel_connection()
        self.connection_source = (source, route_index)
        preview = QGraphicsPathItem()
        preview.setZValue(20)
        preview.setPen(QPen(QColor("#2188e8"), 2.5, Qt.DashLine, Qt.RoundCap, Qt.RoundJoin))
        self.addItem(preview)
        self.connection_preview = preview
        start = source.mapToScene(source.output_port(route_index))
        self.update_connection(start)

    def update_connection(self, cursor: QPointF) -> None:
        if self.connection_source is None or self.connection_preview is None:
            return
        source, route_index = self.connection_source
        start = source.mapToScene(source.output_port(route_index))
        distance = max(70.0, abs(cursor.x() - start.x()) * 0.45)
        direction = 1.0 if cursor.x() >= start.x() else -1.0
        path = QPainterPath(start)
        path.cubicTo(
            QPointF(start.x() + distance * direction, start.y()),
            QPointF(cursor.x() - distance * direction, cursor.y()),
            cursor,
        )
        self.connection_preview.setPath(path)
        target = self._input_target_at(cursor)
        if target is self.connection_target:
            return
        if self.connection_target is not None:
            self.connection_target.set_input_highlighted(False)
        self.connection_target = target
        if target is not None:
            target.set_input_highlighted(True)

    def finish_connection(self, cursor: QPointF) -> None:
        if self.connection_source is None:
            return
        source, route_index = self.connection_source
        target = self._input_target_at(cursor)
        source_id = source.node.id
        target_id = target.node.id if target is not None else ""
        self.cancel_connection()
        if target_id:
            self.connection_requested.emit(source_id, route_index, target_id)

    def cancel_connection(self) -> None:
        if self.connection_target is not None:
            self.connection_target.set_input_highlighted(False)
        if self.connection_preview is not None and self.connection_preview.scene() is self:
            self.removeItem(self.connection_preview)
        self.connection_source = None
        self.connection_preview = None
        self.connection_target = None

    def _input_target_at(self, position: QPointF) -> WorkflowNodeItem | None:
        closest: WorkflowNodeItem | None = None
        closest_distance = 22.0
        for item in self.node_items.values():
            port = item.mapToScene(item.input_port())
            distance = math.hypot(position.x() - port.x(), position.y() - port.y())
            if distance <= closest_distance:
                closest = item
                closest_distance = distance
        return closest

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        painter.fillRect(rect, QColor("#f7f8fa"))
        minor = 24
        major = minor * 5
        left = math.floor(rect.left() / minor) * minor
        top = math.floor(rect.top() / minor) * minor
        minor_pen = QPen(QColor("#eceef1"), 1.0)
        major_pen = QPen(QColor("#dde1e6"), 1.0)
        x = left
        while x <= rect.right():
            painter.setPen(major_pen if x % major == 0 else minor_pen)
            painter.drawLine(QPointF(x, rect.top()), QPointF(x, rect.bottom()))
            x += minor
        y = top
        while y <= rect.bottom():
            painter.setPen(major_pen if y % major == 0 else minor_pen)
            painter.drawLine(QPointF(rect.left(), y), QPointF(rect.right(), y))
            y += minor


class WorkflowGraphView(QGraphicsView):
    MIN_ZOOM = 0.2
    MAX_ZOOM = 3.0

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._expanding_navigation_area = False
        self.graph_scene = WorkflowGraphScene(self)
        self.setScene(self.graph_scene)
        self.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        self.setViewportUpdateMode(QGraphicsView.ViewportUpdateMode.BoundingRectViewportUpdate)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setMinimumHeight(420)
        self.setStyleSheet("QGraphicsView { border: 1px solid #cfd4da; background: #f7f8fa; }")

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        self._expand_navigation_area()

    def _expand_navigation_area(self) -> None:
        if self._expanding_navigation_area:
            return
        visible = self.mapToScene(self.viewport().rect()).boundingRect()
        current = self.graph_scene.sceneRect()
        horizontal_growth = max(2400.0, visible.width() * 2.0)
        vertical_growth = max(1600.0, visible.height() * 2.0)
        horizontal_trigger = max(400.0, visible.width() * 0.5)
        vertical_trigger = max(300.0, visible.height() * 0.5)
        expanded = QRectF(current)
        if visible.right() >= current.right() - horizontal_trigger:
            expanded.setRight(current.right() + horizontal_growth)
        if visible.left() <= current.left() + horizontal_trigger:
            expanded.setLeft(current.left() - horizontal_growth)
        if visible.bottom() >= current.bottom() - vertical_trigger:
            expanded.setBottom(current.bottom() + vertical_growth)
        if visible.top() <= current.top() + vertical_trigger:
            expanded.setTop(current.top() - vertical_growth)
        if expanded == current:
            return
        self._expanding_navigation_area = True
        try:
            self.graph_scene.setSceneRect(expanded)
        finally:
            self._expanding_navigation_area = False

    def wheelEvent(self, event) -> None:
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta == 0:
            super().wheelEvent(event)
            return
        self.zoom_by(1.15 if delta > 0 else 1 / 1.15)
        event.accept()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key_Escape and self.graph_scene.connection_source is not None:
            self.graph_scene.cancel_connection()
            event.accept()
            return
        super().keyPressEvent(event)

    def zoom_by(self, factor: float) -> None:
        current = self.transform().m11()
        if not math.isfinite(current) or current <= 0:
            self.resetTransform()
            current = 1.0
        target = max(self.MIN_ZOOM, min(self.MAX_ZOOM, current * factor))
        self.scale(target / current, target / current)

    def zoom_in(self) -> None:
        self.zoom_by(1.25)

    def zoom_out(self) -> None:
        self.zoom_by(1 / 1.25)

    def reset_zoom(self) -> None:
        center = self.graph_scene.itemsBoundingRect().center()
        self.resetTransform()
        if not self.graph_scene.itemsBoundingRect().isEmpty():
            self.centerOn(center)

    def fit_nodes(self) -> None:
        bounds = self.graph_scene.itemsBoundingRect()
        if bounds.isEmpty():
            self.reset_zoom()
            return
        self.fitInView(bounds.adjusted(-50.0, -50.0, 50.0, 50.0), Qt.KeepAspectRatio)
        current = self.transform().m11()
        target = max(self.MIN_ZOOM, min(1.25, current))
        self.scale(target / current, target / current)
