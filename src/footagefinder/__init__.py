from pathlib import Path

APP_ICON = Path(__file__).with_name("FootageFinder-icon-light.ico")


def main() -> None:
    import sys
    from argparse import ArgumentParser
    from importlib.metadata import version

    parser = ArgumentParser(prog="footagefinder")
    parser.add_argument("--version", action="version", version=version("footagefinder"))
    parser.add_argument(
        "--no-profile",
        action="store_true",
        help="Start with default settings and an in-memory catalog, without reading or saving a user profile.",
    )
    parser.add_argument("folders", nargs="*")
    args = parser.parse_args()

    if sys.platform == "win32":
        from ctypes import OleDLL

        OleDLL("shell32").SetCurrentProcessExplicitAppUserModelID(
            "electblake.FootageFinder"
        )

    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication

    from .window import Window

    app = QApplication(sys.argv)
    app.setApplicationName("FootageFinder")
    app.setWindowIcon(QIcon(str(APP_ICON)))
    window = Window([str(Path(folder)) for folder in args.folders], no_profile=args.no_profile)
    window.show()
    sys.exit(app.exec())
