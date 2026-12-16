import os
from pathlib import Path
from threading import Event
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
av = pytest.importorskip("av")
pytest.importorskip("PySide6")
pytest.importorskip("torch")
pytest.importorskip("torchvision")
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest

from game_frame_classifier.demo.types import Analysis, Result, RunSpec, Stamp
from game_frame_classifier.demo.window import MainWindow


@pytest.fixture
def app():
    return QApplication.instance() or QApplication([])


def test_player_navigation_and_frame_identity(app, tmp_path):
    video = tmp_path / "sample.mp4"
    with av.open(str(video), "w") as container:
        stream = container.add_stream("mpeg4", rate=25)
        stream.width, stream.height = 64, 48
        stream.pix_fmt = "yuv420p"
        for i in range(3):
            frame = av.VideoFrame.from_ndarray(np.full((48, 64, 3), i * 90, dtype=np.uint8), format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    stat = video.stat()
    rows = tuple(Result(Stamp(i, i, None, i * 40_000_000, False),
                        (0.9, 0.1) if i != 1 else (0.1, 0.9), None) for i in range(3))
    analysis = Analysis(RunSpec(video, tmp_path, None, "cpu"), ("Valorant", "CS2"),
                        "cpu", stat.st_size, stat.st_mtime_ns, rows)
    window = MainWindow()
    window.source = 0
    window.show()
    window.analysis_ready(analysis)

    def wait_for(index):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            app.processEvents()
            if hasattr(window, "image") and window.index == index:
                return
            time.sleep(0.01)
        pytest.fail(f"frame {index} did not arrive")

    wait_for(0)
    window.seek(1)
    wait_for(1)
    assert "CS2" in window.answers.text()
    assert window.image.pixelColor(10, 10).red() > 50
    window.seek(0)
    wait_for(0)
    assert window.image.pixelColor(10, 10).red() < 30
    # Clicking the track and scrolling both update the picture and prediction.
    QTest.mouseClick(window.slider, Qt.MouseButton.LeftButton,
                     pos=QPoint(window.slider.width() - 5, window.slider.height() // 2))
    wait_for(2)
    assert window.image.pixelColor(10, 10).red() > 140
    event = QWheelEvent(QPointF(10, 10), QPointF(10, 10), QPoint(), QPoint(0, -120),
                        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                        Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(window.slider, event)
    wait_for(1)
    assert "CS2" in window.answers.text()
    window.toggle_presentation()
    assert window.presentation
    window.leave_presentation()
    window.close()


def test_new_session_stops_reader(app, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"placeholder")
    stat = video.stat()
    rows = (Result(Stamp(0, None, None, 0, False), (0.5, 0.5), None),)
    analysis = Analysis(RunSpec(video, tmp_path, None, "cpu"), ("Valorant", "CS2"),
                        "cpu", stat.st_size, stat.st_mtime_ns, rows)
    window = MainWindow()
    window.source = None
    window.analysis_ready(analysis)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    window.new_session()
    assert window.analysis is None
    assert window.reader_thread is None
    window.close()


def test_analysis_progress_with_unknown_and_inaccurate_totals(app):
    window = MainWindow()
    window.cancel = Event()
    window.update_analysis_progress(40, 100)
    assert window.status.text() == "Analysed 40 of about 100 frames (40%)"
    assert window.analysis_progress.value() == 40
    window.update_analysis_progress(100, 100)
    assert "(Finalising…)" in window.status.text()
    window.update_analysis_progress(110, 100)
    assert "estimate exceeded" in window.status.text()
    assert window.analysis_progress.maximum() == 0
    window.update_analysis_progress(110, 0)
    assert window.status.text() == "Analysed 110 frames"
    window.cancel.set()
    window.update_analysis_progress(120, 0)
    assert window.status.text() == "Analysed 110 frames"
    window.close()
