from __future__ import annotations

import sys

from backend.diagnostics import Diagnostics


def main() -> int:
    diagnostics = Diagnostics()
    # Install exception/file logging before importing Qt and the rest of the application.
    from PySide6.QtWidgets import QApplication

    from main_window import MainWindow

    diagnostics.install_qt_logging()
    app = QApplication(sys.argv)
    diagnostics.start_watchdog(app)
    window = MainWindow()
    window.showMaximized()
    result = app.exec()
    diagnostics.logger.info("Application event loop exited with code %s", result)
    return result


if __name__ == "__main__":
    sys.exit(main())
