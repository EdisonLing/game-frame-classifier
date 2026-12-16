"""Desktop interface for inspecting per-frame model predictions."""

import bisect
import json
import math
import sys
import time
from pathlib import Path
from threading import Event

from PySide6.QtCore import QMetaObject, QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFileDialog, QFormLayout, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton,
    QSlider, QStackedWidget, QStyle, QStyleOptionSlider, QVBoxLayout, QWidget,
)

from game_frame_classifier.sourcing.labels import DISPLAY_NAMES
from .analyse import Cancelled, analyse
from .playback import FrameReader, PreviewCache
from .truth import compare, expand, parse_csv
from .types import RunSpec


PLAYBACK_SPEEDS = (0.25, 0.5, 1, 2, 4)


def format_score(value):
    if 0 < value < 0.0005:
        return "<0.1%"
    if 0.9995 < value < 1:
        return ">99.9%"
    return f"{value:.1%}"


class TimelineSlider(QSlider):
    """Seek directly to a clicked position on the timeline."""

    def wheelEvent(self, event):
        steps = event.angleDelta().y()
        if steps:
            self.setValue(self.value() + (1 if steps > 0 else -1))
            event.accept()
        else:
            event.ignore()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            option = QStyleOptionSlider()
            self.initStyleOption(option)
            handle = self.style().subControlRect(
                QStyle.ComplexControl.CC_Slider, option,
                QStyle.SubControl.SC_SliderHandle, self,
            )
            if not handle.contains(event.position().toPoint()):
                groove = self.style().subControlRect(
                    QStyle.ComplexControl.CC_Slider, option,
                    QStyle.SubControl.SC_SliderGroove, self,
                )
                span = groove.width() - handle.width()
                position = round(event.position().x() - groove.x() - handle.width() / 2)
                value = QStyle.sliderValueFromPosition(
                    self.minimum(), self.maximum(), max(0, min(position, span)),
                    max(1, span), option.upsideDown,
                )
                self.setSliderDown(True)
                self.setSliderPosition(value)
                # Let Qt handle continued dragging from the new handle position.
                super().mousePressEvent(event)
                event.accept()
                return
        super().mousePressEvent(event)


class AnalysisWorker(QObject):
    done = Signal(object)
    failed = Signal(str)
    progress = Signal(int, int)
    finished = Signal()

    def __init__(self, spec, cancel, previews):
        super().__init__()
        self.spec, self.cancel = spec, cancel
        self.previews = previews

    @Slot()
    def run(self):
        try:
            last = 0.0
            def report(count, total):
                nonlocal last
                now = time.monotonic()
                if now - last >= 0.2:
                    self.progress.emit(count, total)
                    last = now
            result = analyse(self.spec, self.cancel, report, previews=self.previews)
            if self.cancel.is_set():
                raise Cancelled()
            self.done.emit(result)
        except Cancelled:
            self.failed.emit("Analysis cancelled.")
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            self.finished.emit()


class FrameWorker(QObject):
    ready = Signal(int, int, object)
    failed = Signal(int, str)
    request = Signal(int, int)
    finished = Signal()

    def __init__(self, analysis):
        super().__init__()
        self.reader = FrameReader(analysis)

    @Slot(int, int)
    def read(self, request, index):
        try:
            self.ready.emit(request, index, self.reader.get(index))
        except Exception as exc:
            self.failed.emit(request, str(exc))

    @Slot()
    def stop(self):
        self.reader.close()
        self.finished.emit()


class MainWindow(QMainWindow):
    stop_reader = Signal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Game Frame Demo")
        self.resize(1440, 900)
        self.setMinimumSize(1024, 640)
        self.setStyleSheet("""
            QWidget { background: #12171d; color: #edf1f6; font-size: 16px; }
            QLineEdit, QComboBox, QPushButton { background: #243240; border: 1px solid #5b7080; padding: 7px; }
            QPushButton:disabled { color: #77838e; }
            QPushButton:focus, QComboBox:focus, QLineEdit:focus { border: 2px solid #80d7c3; }
            QProgressBar { background: #243240; border: 0; height: 6px; text-align: center; }
            QProgressBar::chunk { background: #80d7c3; }
        """)
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        self.analysis = None
        self.previews = PreviewCache()
        self.thread = self.reader_thread = None
        self.index = 0
        self.request_id = 0
        self.playing = False
        self.presentation = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self.next_frame)
        self.make_setup()
        self.make_player()
        self.make_shortcuts()

    def picker(self, is_directory=False):
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        entry = QLineEdit()
        button = QPushButton("Browse")
        layout.addWidget(entry)
        layout.addWidget(button)
        def choose():
            path = (QFileDialog.getExistingDirectory(self, "Select model run") if is_directory
                    else QFileDialog.getOpenFileName(self, "Select file")[0])
            if path:
                entry.setText(path)
        button.clicked.connect(choose)
        return row, entry

    def make_setup(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)
        title = QLabel("Game Frame Demo")
        title.setStyleSheet("font-size: 30px; font-weight: 600;")
        layout.addWidget(title)
        layout.addWidget(QLabel("Select a video and trained model to inspect each frame."))
        form = QFormLayout()
        self.video_row, self.video = self.picker()
        self.cnn_row, self.cnn = self.picker(True)
        self.base_row, self.base = self.picker(True)
        self.csv_row, self.csv = self.picker()
        self.use_base = QCheckBox("Compare baseline")
        self.trust = QCheckBox("I trust the baseline file")
        self.use_base.toggled.connect(self.base_row.setVisible)
        self.use_base.toggled.connect(self.trust.setVisible)
        self.base.textChanged.connect(lambda: self.trust.setChecked(False))
        self.truth_mode = QComboBox()
        self.truth_mode.addItems(["Choose a source", "One game", "Frame ranges (CSV)", "Unlabelled"])
        self.truth_mode.setCurrentIndex(3)
        self.game = QComboBox()
        self.device = QComboBox()
        self.device.addItems(["Auto", "CPU"])
        self.cnn.textChanged.connect(self.load_labels)
        self.truth_mode.currentIndexChanged.connect(self.update_truth_controls)
        form.addRow("Video", self.video_row)
        form.addRow("CNN run", self.cnn_row)
        form.addRow("", self.use_base)
        form.addRow("Baseline run", self.base_row)
        form.addRow("", self.trust)
        form.addRow("Ground truth", self.truth_mode)
        form.addRow("Game", self.game)
        form.addRow("Ranges", self.csv_row)
        form.addRow("Device", self.device)
        self.form = form
        layout.addLayout(form)
        layout.addWidget(QLabel("Only load baseline files from a trusted source."))
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.analysis_progress = QProgressBar()
        self.analysis_progress.setTextVisible(False)
        self.analysis_progress.hide()
        layout.addWidget(self.analysis_progress)
        actions = QHBoxLayout()
        self.start_button = QPushButton("Analyse")
        self.cancel_button = QPushButton("Cancel")
        self.start_button.clicked.connect(self.start_analysis)
        self.cancel_button.clicked.connect(self.cancel_analysis)
        actions.addWidget(self.start_button)
        actions.addWidget(self.cancel_button)
        actions.addStretch()
        layout.addLayout(actions)
        layout.addStretch()
        self.stack.addWidget(page)
        self.base_row.hide()
        self.trust.hide()
        self.form.labelForField(self.base_row).hide()
        self.use_base.toggled.connect(self.form.labelForField(self.base_row).setVisible)
        self.cancel_button.hide()
        self.update_truth_controls()
        if getattr(sys, "frozen", False):
            root = Path(sys.executable).parent / "models"
            if (root / "cnn" / "best.pt").is_file():
                self.cnn.setText(str(root / "cnn"))
            if (root / "baseline" / "model.joblib").is_file():
                self.base.setText(str(root / "baseline"))
            self.device.setCurrentText("CPU")
            self.device.setEnabled(False)

    def load_labels(self):
        self.game.clear()
        try:
            labels = json.loads((Path(self.cnn.text()) / "run.json").read_text(encoding="utf-8"))["labels"]
            for label in labels:
                self.game.addItem(DISPLAY_NAMES.get(label, label), label)
        except (OSError, ValueError, KeyError):
            pass

    def update_truth_controls(self):
        self.game.setVisible(self.truth_mode.currentIndex() == 1)
        self.csv_row.setVisible(self.truth_mode.currentIndex() == 2)
        self.form.labelForField(self.game).setVisible(self.truth_mode.currentIndex() == 1)
        self.form.labelForField(self.csv_row).setVisible(self.truth_mode.currentIndex() == 2)

    def truth_source(self, labels):
        mode = self.truth_mode.currentIndex()
        if mode == 0:
            raise ValueError("Choose a ground truth source.")
        if mode == 1:
            return labels.index(self.game.currentData())
        if mode == 2:
            return parse_csv(Path(self.csv.text()), labels)
        return None

    def start_analysis(self):
        try:
            video, cnn = Path(self.video.text()), Path(self.cnn.text())
            if not video.is_file() or not (cnn / "run.json").is_file():
                raise ValueError("Choose an existing video and CNN run.")
            labels = tuple(json.loads((cnn / "run.json").read_text(encoding="utf-8"))["labels"])
            self.source = self.truth_source(labels)
            if self.use_base.isChecked() and not self.trust.isChecked():
                raise ValueError("Confirm that you trust the baseline file.")
            baseline = Path(self.base.text()) if self.use_base.isChecked() else None
            spec = RunSpec(video, cnn, baseline, self.device.currentText().lower())
        except Exception as exc:
            self.status.setText(str(exc))
            return
        self.cancel = Event()
        self.thread = QThread(self)
        self.previews.close()
        self.previews = PreviewCache()
        self.worker = AnalysisWorker(spec, self.cancel, self.previews)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self.update_analysis_progress)
        self.worker.done.connect(self.analysis_ready)
        self.worker.failed.connect(self.status.setText)
        self.worker.finished.connect(self.thread.quit)
        self.worker.finished.connect(self.worker.deleteLater)
        self.thread.finished.connect(self.analysis_finished)
        self.start_button.setEnabled(False)
        for control in (self.video_row, self.cnn_row, self.use_base, self.base_row,
                        self.trust, self.truth_mode, self.game, self.csv_row, self.device):
            control.setEnabled(False)
        self.cancel_button.show()
        self.analysis_progress.setRange(0, 0)
        self.analysis_progress.show()
        self.status.setText("Loading models…")
        self.thread.start()

    def cancel_analysis(self):
        self.cancel.set()
        self.cancel_button.setEnabled(False)
        self.status.setText("Cancelling…")

    @Slot(int, int)
    def update_analysis_progress(self, count, total):
        if self.cancel.is_set():
            return
        if total > 0 and count <= total:
            percent = min(99, int(count * 100 / total))
            detail = f"{percent}%" if count < total else "Finalising…"
            self.status.setText(f"Analysed {count:,} of about {total:,} frames ({detail})")
            self.analysis_progress.setRange(0, 100)
            self.analysis_progress.setValue(percent)
        else:
            suffix = " (frame count estimate exceeded)" if total > 0 else ""
            self.status.setText(f"Analysed {count:,} frames{suffix}")
            self.analysis_progress.setRange(0, 0)

    def analysis_finished(self):
        if self.analysis is None:
            self.previews.close()
        self.start_button.setEnabled(True)
        self.cancel_button.hide()
        self.analysis_progress.hide()
        self.cancel_button.setEnabled(True)
        for control in (self.video_row, self.cnn_row, self.use_base, self.base_row,
                        self.trust, self.truth_mode, self.game, self.csv_row):
            control.setEnabled(True)
        self.device.setEnabled(not getattr(sys, "frozen", False))
        self.thread.deleteLater()
        self.thread = None

    def analysis_ready(self, result):
        if self.thread is not None and self.cancel.is_set():
            self.status.setText("Analysis cancelled.")
            return
        try:
            truth = expand(self.source, len(result.rows))
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid labels", str(exc) + " The analysis will open unlabelled. Use Edit labels to correct it.")
            truth = expand(None, len(result.rows))
        self.analysis = result
        self.frame_times = tuple(row.stamp.elapsed_ns for row in result.rows)
        self.comparison = compare(result, truth)
        self.reader_thread = QThread(self)
        self.reader = FrameWorker(result)
        self.reader.moveToThread(self.reader_thread)
        self.reader.request.connect(self.reader.read)
        self.reader.ready.connect(self.show_frame)
        self.reader.failed.connect(self.frame_failed)
        self.stop_reader.connect(self.reader.stop)
        self.reader.finished.connect(self.reader_thread.quit)
        self.reader.finished.connect(self.reader.deleteLater)
        self.reader_thread.finished.connect(self.reader_thread.deleteLater)
        self.reader_thread.start()
        self.slider.setRange(0, len(result.rows) - 1)
        self.stack.setCurrentIndex(1)
        self.request_frame(0)

    def make_player(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(16, 16, 16, 16)
        self.toolbar = QWidget()
        tools = QHBoxLayout(self.toolbar)
        for title, action in [("New session", self.new_session), ("Edit labels", self.edit_labels), ("Summary", self.summary),
                              ("Presentation", self.toggle_presentation)]:
            button = QPushButton(title)
            button.clicked.connect(action)
            tools.addWidget(button)
        tools.addStretch()
        outer.addWidget(self.toolbar)
        middle = QHBoxLayout()
        self.picture = QLabel("Loading frame…")
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setMinimumSize(400, 250)
        self.picture.setStyleSheet("background: #0b0f13;")
        middle.addWidget(self.picture, 3)
        self.prob_widget = QWidget()
        self.prob_grid = QGridLayout(self.prob_widget)
        middle.addWidget(self.prob_widget, 2)
        outer.addLayout(middle, 1)
        self.answers = QLabel()
        self.answers.setWordWrap(True)
        self.answers.setStyleSheet("font-size: 22px; padding: 12px; background: #19222b;")
        outer.addWidget(self.answers)
        self.position = QLabel()
        outer.addWidget(self.position)
        self.slider = TimelineSlider(Qt.Orientation.Horizontal)
        self.slider.sliderPressed.connect(self.pause)
        self.slider.sliderMoved.connect(self.preview_frame)
        self.slider.sliderReleased.connect(lambda: self.seek(self.slider.sliderPosition()))
        self.slider.valueChanged.connect(self.timeline_changed)
        outer.addWidget(self.slider)
        self.transport = QWidget()
        buttons = QHBoxLayout(self.transport)
        self.play_button = QPushButton("Play")
        for title, action in [("Previous", lambda: self.step(-1)), ("Play", self.toggle_play),
                              ("Next", lambda: self.step(1))]:
            button = self.play_button if title == "Play" else QPushButton(title)
            button.clicked.connect(action)
            buttons.addWidget(button)
        self.speed = QComboBox()
        self.speed.addItems([f"{speed:g}×" for speed in PLAYBACK_SPEEDS])
        self.speed.setCurrentIndex(2)
        self.speed.currentIndexChanged.connect(self.speed_changed)
        buttons.addWidget(self.speed)
        buttons.addStretch()
        for title, action in [("Next CNN error", lambda: self.jump(self.comparison.errors)),
                              ("Next disagreement", lambda: self.jump(self.comparison.disagreements))]:
            button = QPushButton(title)
            button.clicked.connect(action)
            buttons.addWidget(button)
        outer.addWidget(self.transport)
        self.stack.addWidget(page)

    def make_shortcuts(self):
        self.shortcuts = []
        for key, action in [("Space", self.toggle_play), ("Left", lambda: self.step(-1)),
                            ("Right", lambda: self.step(1)), ("Home", lambda: self.seek(0)),
                            ("End", lambda: self.seek(len(self.analysis.rows)-1)),
                            ("E", lambda: self.jump(self.comparison.errors)),
                            ("D", lambda: self.jump(self.comparison.disagreements)),
                            ("1", lambda: self.speed.setCurrentIndex(0)),
                            ("2", lambda: self.speed.setCurrentIndex(1)),
                            ("3", lambda: self.speed.setCurrentIndex(2)),
                            ("4", lambda: self.speed.setCurrentIndex(3)),
                            ("5", lambda: self.speed.setCurrentIndex(4)),
                            ("F11", self.toggle_presentation), ("Escape", self.leave_presentation)]:
            shortcut = QShortcut(QKeySequence(key), self)
            shortcut.activated.connect(lambda a=action: a() if self.analysis and self.stack.currentIndex() == 1 else None)
            self.shortcuts.append(shortcut)

    def request_frame(self, index):
        self.request_id += 1
        self.pending_index = index
        self.reader.request.emit(self.request_id, index)

    def timeline_changed(self, index):
        if self.analysis is not None and not self.slider.isSliderDown():
            self.seek(index)

    def preview_frame(self, index):
        if self.analysis is None or not self.slider.isSliderDown():
            return
        image = self.previews.get(index)
        if image is None:
            self.position.setText(f"Frame {index + 1} / {len(self.analysis.rows)} · Release to seek")
            return
        self.show_frame(self.request_id, index, image, preview=True)

    def frame_failed(self, request, message):
        if request == self.request_id:
            self.pause()
            QMessageBox.warning(self, "Video error", message)

    def show_frame(self, request, index, image, preview=False):
        if request != self.request_id:
            return
        self.index, self.image = index, image
        self.pending_index = index
        self.render_image()
        row = self.analysis.rows[index]
        truth = self.comparison.truth[index]
        labels = self.analysis.labels
        cnn = max(range(len(labels)), key=row.cnn.__getitem__)
        base = max(range(len(labels)), key=row.baseline.__getitem__) if row.baseline is not None else None
        name = lambda i: DISPLAY_NAMES.get(labels[i], labels[i]) if i is not None else "Unlabelled"
        verdict = lambda predicted: "" if truth is None else (" · Correct" if predicted == truth else " · Incorrect")
        self.answers.setText(f"Ground truth  {name(truth)}     |     CNN  {name(cnn)}  {format_score(row.cnn[cnn])}{verdict(cnn)}"
                             + (f"     |     Baseline  {name(base)}  {format_score(row.baseline[base])}{verdict(base)}" if base is not None else ""))
        shape = (labels, base is not None)
        if getattr(self, "prob_shape", None) != shape:
            while self.prob_grid.count():
                item = self.prob_grid.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            self.prob_shape = shape
            self.prob_names, self.prob_cells = [], []
            for col, heading in enumerate(("Class", "CNN", "Baseline") if base is not None else ("Class", "CNN")):
                self.prob_grid.addWidget(QLabel(heading), 0, col)
            for i, label in enumerate(labels):
                label_widget = QLabel()
                self.prob_names.append(label_widget)
                self.prob_grid.addWidget(label_widget, i + 1, 0)
                cells = []
                for col in range(1, 3 if base is not None else 2):
                    cell = QWidget()
                    layout = QVBoxLayout(cell)
                    layout.setContentsMargins(2, 2, 2, 2)
                    text = QLabel()
                    text.setAlignment(Qt.AlignmentFlag.AlignRight)
                    bar = QProgressBar()
                    bar.setRange(0, 1000)
                    bar.setTextVisible(False)
                    if col == 2:
                        bar.setStyleSheet("QProgressBar::chunk { background: #ffc68a; }")
                    layout.addWidget(text)
                    layout.addWidget(bar)
                    self.prob_grid.addWidget(cell, i + 1, col)
                    cells.append((text, bar))
                self.prob_cells.append(cells)
        for i, label in enumerate(labels):
            self.prob_names[i].setText(("True  " if i == truth else "") + name(i))
            for (text, bar), values in zip(self.prob_cells[i], (row.cnn, row.baseline)):
                text.setText(format_score(values[i]))
                winner = cnn if values is row.cnn else base
                emphasis = "font-weight: bold; text-decoration: underline;" if i == winner else ""
                if text.styleSheet() != emphasis:
                    text.setStyleSheet(emphasis)
                bar.setValue(round(values[i] * 1000))
        seconds = row.stamp.elapsed_ns / 1e9
        self.position.setText(f"Frame {index + 1} / {len(self.analysis.rows)}   Index {index}   {seconds:.3f} s"
                              + (" (estimated timing)" if row.stamp.estimated else ""))
        if preview:
            self.position.setText(self.position.text() + " · Preview")
            return
        self.slider.blockSignals(True)
        self.slider.setValue(index)
        self.slider.blockSignals(False)
        if self.playing:
            if index + 1 >= len(self.analysis.rows):
                self.pause()
                self.play_button.setText("Replay")
            else:
                self.schedule_next_frame()

    def render_image(self):
        if hasattr(self, "image"):
            self.picture.setPixmap(QPixmap.fromImage(self.image).scaled(
                self.picture.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.render_image()

    def pause(self):
        self.playing = False
        self.timer.stop()
        self.request_id += 1
        self.play_button.setText("Play")

    def toggle_play(self):
        if self.playing:
            self.pause()
        else:
            if not hasattr(self, "image"):
                return
            self.playing = True
            start = 0 if self.index == len(self.frame_times) - 1 else self.index
            self.play_rate = PLAYBACK_SPEEDS[self.speed.currentIndex()]
            self.play_origin_ns = time.monotonic_ns()
            self.play_origin_position = self.frame_times[start]
            self.play_button.setText("Pause")
            self.request_frame(start)

    def playback_position(self, now_ns):
        return self.play_origin_position + (now_ns - self.play_origin_ns) * self.play_rate

    def schedule_next_frame(self):
        position = self.playback_position(time.monotonic_ns())
        remaining = (self.frame_times[self.index + 1] - position) / self.play_rate
        self.timer.start(max(0, math.ceil(remaining / 1_000_000)))

    def next_frame(self):
        if not self.playing:
            return
        position = self.playback_position(time.monotonic_ns())
        target = bisect.bisect_right(self.frame_times, position) - 1
        if target <= self.index:
            self.schedule_next_frame()
            return
        self.request_frame(target)

    def speed_changed(self):
        if self.playing:
            now = time.monotonic_ns()
            self.play_origin_position = self.playback_position(now)
            self.play_origin_ns = now
            self.play_rate = PLAYBACK_SPEEDS[self.speed.currentIndex()]
            if self.timer.isActive():
                self.schedule_next_frame()

    def seek(self, index):
        self.pause()
        target = max(0, min(index, len(self.analysis.rows)-1))
        self.position.setText(f"Seeking frame {target + 1} / {len(self.analysis.rows)}…")
        self.request_frame(target)

    def step(self, amount):
        self.seek(getattr(self, "pending_index", self.index) + amount)

    def jump(self, indexes):
        self.pause()
        pos = bisect.bisect_right(indexes, self.index)
        if pos < len(indexes):
            self.request_frame(indexes[pos])

    def toggle_presentation(self):
        if self.presentation:
            self.leave_presentation()
            return
        self.presentation = True
        self.toolbar.hide()
        self.transport.hide()
        self.slider.hide()
        self.showFullScreen()

    def leave_presentation(self):
        if self.presentation:
            self.presentation = False
            self.showNormal()
            self.toolbar.show()
            self.transport.show()
            self.slider.show()

    def summary(self):
        self.pause()
        c = self.comparison
        text = f"Labelled frames: {c.labelled} / {len(c.truth)}\nCNN correct: {c.cnn_correct} / {c.labelled}"
        if c.baseline_correct is not None:
            text += f"\nBaseline correct: {c.baseline_correct} / {c.labelled}"
        QMessageBox.information(self, "Summary", text + "\n\nScores describe this video only.")

    def edit_labels(self):
        from PySide6.QtWidgets import QInputDialog
        self.pause()
        options = ["Unlabelled", "Frame ranges (CSV)"] + [
            DISPLAY_NAMES.get(label, label) for label in self.analysis.labels
        ]
        choice, accepted = QInputDialog.getItem(self, "Edit labels", "Ground truth", options, 0, False)
        if not accepted:
            return
        try:
            if choice == options[0]:
                source = None
            elif choice == options[1]:
                path, _ = QFileDialog.getOpenFileName(self, "Select frame ranges")
                if not path:
                    return
                source = parse_csv(Path(path), self.analysis.labels)
            else:
                source = options.index(choice) - 2
            truth = expand(source, len(self.analysis.rows))
            self.comparison = compare(self.analysis, truth)
            self.request_frame(self.index)
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid labels", str(exc))

    def new_session(self):
        self.pause()
        if QMessageBox.question(self, "New session", "Discard the current analysis?") != QMessageBox.StandardButton.Yes:
            return
        QMetaObject.invokeMethod(self.reader, "stop", Qt.ConnectionType.BlockingQueuedConnection)
        self.reader_thread.quit()
        self.reader_thread.wait()
        self.reader_thread = None
        self.previews.close()
        self.analysis = None
        self.stack.setCurrentIndex(0)

    def closeEvent(self, event):
        self.timer.stop()
        if self.thread is not None:
            self.cancel.set()
            self.thread.quit()
            self.thread.wait()
        if self.reader_thread is not None:
            QMetaObject.invokeMethod(self.reader, "stop", Qt.ConnectionType.BlockingQueuedConnection)
            self.reader_thread.quit()
            self.reader_thread.wait()
        self.previews.close()
        event.accept()
