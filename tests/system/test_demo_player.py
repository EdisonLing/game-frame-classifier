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
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QStyle, QStyleOptionSlider
from PySide6.QtTest import QTest

from game_frame_classifier.demo.types import Analysis, Result, RunSpec, Stamp
from game_frame_classifier.demo.window import MainWindow
from game_frame_classifier.demo.playback import FrameReader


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
    for i in range(3):
        window.previews.append(np.full((24, 32, 3), i * 90, dtype=np.uint8), 64, 48)
    window.show()
    window.analysis_ready(analysis)

    def wait_for(index):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            app.processEvents()
            if hasattr(window, "image") and window.index == index and window.image.width() == 64:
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
    option = QStyleOptionSlider()
    window.slider.initStyleOption(option)
    handle = window.slider.style().subControlRect(
        QStyle.ComplexControl.CC_Slider, option,
        QStyle.SubControl.SC_SliderHandle, window.slider,
    )
    start = handle.center()
    end = QPoint(window.slider.width() - 8, start.y())
    QTest.mousePress(window.slider, Qt.MouseButton.LeftButton, pos=start)
    request = window.request_id
    move = QMouseEvent(QEvent.Type.MouseMove, QPointF(end),
                       Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
                       Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(window.slider, move)
    assert window.slider.isSliderDown()
    assert window.request_id == request
    assert window.index == 2 and window.image.width() == 32
    assert window.image.pixelColor(10, 10).red() > 140
    assert "CNN  Valorant" in window.answers.text()
    assert "Preview" in window.position.text()
    QTest.mouseRelease(window.slider, Qt.MouseButton.LeftButton, pos=end)
    wait_for(2)
    assert "Preview" not in window.position.text()
    assert window.slider.value() == 2
    assert window.image.pixelColor(10, 10).red() > 140
    assert [window.speed.itemText(i) for i in range(window.speed.count())][-2:] == ["2×", "4×"]
    window.toggle_presentation()
    assert window.presentation
    window.leave_presentation()
    window.close()
    assert window.previews.file.closed


def test_playback_clock_preserves_position_and_catches_up(app, monkeypatch):
    window = MainWindow()
    window.frame_times = (0, 40_000_000, 80_000_000, 120_000_000, 160_000_000)
    window.playing = True
    window.play_origin_ns = 0
    window.play_origin_position = 0
    window.play_rate = 1
    now = 20_000_000
    monkeypatch.setattr(time, "monotonic_ns", lambda: now)
    requested = []
    monkeypatch.setattr(window, "request_frame", requested.append)
    try:
        window.speed.setCurrentIndex(0)
        assert window.playback_position(now) == 20_000_000
        window.next_frame()
        assert not requested
        assert 0 < window.timer.remainingTime() <= 80
        now = 100_000_000
        window.next_frame()
        assert requested == [1]
        window.index = 1
        window.timer.stop()

        # Changing speed while a frame is in flight preserves media time.
        window.speed.setCurrentIndex(4)
        assert window.playback_position(now) == 40_000_000
        now = 120_000_000
        window.next_frame()
        assert requested == [1, 3]
        now = 1_000_000_000
        window.next_frame()
        assert requested[-1] == 4
    finally:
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


def test_reader_seeks_to_exact_frame_with_real_timestamps(tmp_path):
    video = tmp_path / "seek.mp4"
    with av.open(str(video), "w") as container:
        stream = container.add_stream("mpeg4", rate=25)
        stream.width, stream.height = 64, 48
        stream.pix_fmt = "yuv420p"
        stream.gop_size = 12
        for i in range(100):
            frame = av.VideoFrame.from_ndarray(np.full((48, 64, 3), i * 2, dtype=np.uint8), format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    with av.open(str(video)) as container:
        stamps = tuple(Stamp(i, frame.pts, frame.time_base, i * 40_000_000, False)
                       for i, frame in enumerate(container.decode(video=0)))
    stat = video.stat()
    rows = tuple(Result(stamp, (0.5, 0.5), None) for stamp in stamps)
    analysis = Analysis(RunSpec(video, tmp_path, None, "cpu"), ("a", "b"), "cpu",
                        stat.st_size, stat.st_mtime_ns, rows)
    reader = FrameReader(analysis)
    try:
        for index in (90, 3, 75, 76, 0):
            image = reader.get(index)
            assert abs(image.pixelColor(10, 10).red() - index * 2) <= 5
    finally:
        reader.close()
