"""Open the window with invented data: ``python tests/ui/preview.py``."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from fake_controller import FakeController, fake_services
from PySide6.QtWidgets import QApplication

from sourcefinder.config import AppConfig
from sourcefinder.ui import theme
from sourcefinder.ui.main_window import MainWindow


def main() -> int:
    app = QApplication(sys.argv[:1])
    theme.apply_theme(app)
    controller = FakeController()
    controller.add("werkzeug-kontor", 5000, 1200, state="interrupted")
    controller.add("technik-depot-berlin", 1240)
    window = MainWindow(
        controller,
        AppConfig(),
        fake_services(),
        store_config=lambda _config: None,
    )
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
