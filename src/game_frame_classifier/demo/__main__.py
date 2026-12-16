"""Launch the frame classifier demo."""

import sys


def main():
    from PySide6.QtWidgets import QApplication
    from .window import MainWindow

    app = QApplication.instance() or QApplication(sys.argv)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
