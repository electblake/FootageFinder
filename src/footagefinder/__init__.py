def main() -> None:
    import sys

    from PySide6.QtWidgets import QApplication

    from .window import Window

    app = QApplication(sys.argv)
    window = Window(sys.argv[1:])
    window.show()
    sys.exit(app.exec())
