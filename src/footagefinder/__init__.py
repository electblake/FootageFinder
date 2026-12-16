def main() -> None:
    import sys
    from argparse import ArgumentParser
    from importlib.metadata import version

    parser = ArgumentParser(prog="footagefinder")
    parser.add_argument("--version", action="version", version=version("footagefinder"))
    parser.add_argument("folders", nargs="*")
    args = parser.parse_args()

    from PySide6.QtWidgets import QApplication

    from .window import Window

    app = QApplication(sys.argv)
    window = Window(args.folders)
    window.show()
    sys.exit(app.exec())
