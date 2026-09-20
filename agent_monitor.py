from __future__ import annotations

from PySide6.QtCore import QElapsedTimer, QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QMouseEvent
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget


class AgentMonitor(QWidget):
    stop_requested = Signal()
    pause_requested = Signal(bool)
    skip_requested = Signal()
    run_requested = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(
            parent,
            Qt.Tool
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.setWindowTitle("Agent monitor")
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFixedWidth(360)
        self._active = False
        self._drag_offset: QPoint | None = None
        self._positioned = False
        self._elapsed = QElapsedTimer()
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._update_elapsed)
        self.setStyleSheet("""
            AgentMonitor { background: #25282c; border: 1px solid #45494e; }
            QLabel { color: #f2f4f6; border: none; background: transparent; }
            QPushButton { color: #f2f4f6; background: #393e44; border: none;
                          border-radius: 7px; padding: 8px 12px; }
            QPushButton:hover { background: #4b535b; }
            QPushButton:disabled { color: #969ba1; background: #30343a; }
            QPushButton#stop { background: #d60928; font-weight: bold; }
            QPushButton#stop:hover { background: #ef2040; }
            QPushButton#stop:disabled { background: #65303a; }
            QPushButton:checked { background: #8a6325; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 12)
        row = QHBoxLayout()
        self.stop_button = QPushButton("■ Stop")
        self.stop_button.setObjectName("stop")
        self.stop_button.clicked.connect(self.stop_requested.emit)
        self.elapsed_label = QLabel("0:00:00")
        self.elapsed_label.setStyleSheet("font-size: 16px; font-weight: bold;")
        self.elapsed_label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.pause_button = QPushButton("Pause")
        self.pause_button.setCheckable(True)
        self.pause_button.clicked.connect(self._toggle_pause)
        self.close_button = QPushButton("Close")
        self.close_button.setToolTip("Hide monitor")
        self.close_button.clicked.connect(self.hide)
        row.addWidget(self.stop_button)
        row.addWidget(self.elapsed_label)
        row.addStretch()
        row.addWidget(self.pause_button)
        row.addWidget(self.close_button)
        layout.addLayout(row)
        self.status_label = QLabel("Idle")
        self.status_label.setWordWrap(True)
        self.status_label.setMinimumHeight(36)
        self.status_label.setAttribute(Qt.WA_TransparentForMouseEvents)
        layout.addWidget(self.status_label)
        self.run_button = QPushButton("Run / Continue")
        self.run_button.clicked.connect(self.run_requested.emit)
        layout.addWidget(self.run_button)
        self.skip_button = QPushButton("Skip current job")
        self.skip_button.clicked.connect(self.skip_requested.emit)
        layout.addWidget(self.skip_button)
        for button in (
            self.stop_button,
            self.pause_button,
            self.close_button,
            self.skip_button,
            self.run_button,
        ):
            button.setFocusPolicy(Qt.NoFocus)
        self.stop_button.setEnabled(False)
        self.pause_button.setEnabled(False)

    def start(self, description: str) -> None:
        self._active = True
        self.run_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.pause_button.setEnabled(True)
        self.pause_button.setChecked(False)
        self.pause_button.setText("Pause")
        self.close_button.setVisible(False)
        self.status_label.setText(description)
        self._elapsed.start()
        self._update_elapsed()
        self._timer.start()
        self.adjustSize()
        if not self._positioned:
            area = self.screen().availableGeometry()
            self.move(
                area.right() - self.width() - 24,
                max(area.top(), area.bottom() - self.height() - 24),
            )
            self._positioned = True
        self.show()

    def set_status(self, description: str) -> None:
        self.status_label.setText(description)
        self.adjustSize()
        if self.isVisible():
            area = self.screen().availableGeometry()
            self.move(
                max(area.left(), min(self.x(), area.right() - self.width())),
                max(area.top(), min(self.y(), area.bottom() - self.height())),
            )

    def stopping(self) -> None:
        self.stop_button.setEnabled(False)
        self.pause_button.setEnabled(False)
        self.set_status("Stopping after the current action…")

    def finish(self, description: str) -> None:
        self._active = False
        self.run_button.setEnabled(True)
        self._timer.stop()
        self.stop_button.setEnabled(False)
        self.pause_button.setEnabled(False)
        self.pause_button.setChecked(False)
        self.pause_button.setText("Pause")
        self.close_button.setVisible(True)
        self.set_status(description)

    def _toggle_pause(self, paused: bool) -> None:
        self.pause_button.setText("Resume" if paused else "Pause")
        self.pause_requested.emit(paused)

    def _update_elapsed(self) -> None:
        seconds = self._elapsed.elapsed() // 1000
        self.elapsed_label.setText(f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}")

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        event.accept()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._active:
            event.ignore()
        else:
            event.accept()
