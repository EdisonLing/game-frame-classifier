from fractions import Fraction
from threading import Event

import numpy as np
import pytest
av = pytest.importorskip("av")
pytest.importorskip("torch")
pytest.importorskip("torchvision")

from game_frame_classifier.demo.analyse import Cancelled, analyse
from game_frame_classifier.demo.types import RunSpec


def test_all_frames_and_final_batch(tmp_path, monkeypatch):
    path = tmp_path / "fixture.mp4"
    with av.open(str(path), "w") as output:
        stream = output.add_stream("mpeg4", rate=25)
        stream.width, stream.height = 64, 48
        stream.pix_fmt = "yuv420p"
        for i in range(35):
            frame = av.VideoFrame.from_ndarray(np.full((48, 64, 3), i, dtype=np.uint8), format="rgb24")
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)
    batches = []

    class FakePredictors:
        labels = ("a", "b")
        device = "cpu"

        def __init__(self, *args):
            pass

        def predict_batch(self, images):
            batches.append(len(images))
            return np.tile([0.75, 0.25], (len(images), 1)), None

    monkeypatch.setattr("game_frame_classifier.demo.analyse.Predictors", FakePredictors)
    spec = RunSpec(path, tmp_path, None, "cpu")
    progress = []
    result = analyse(spec, Event(), lambda count, total: progress.append((count, total)))
    assert batches == [16, 16, 3]
    assert progress == [(0, 35), (16, 35), (32, 35), (35, 35)]
    assert [row.stamp.index for row in result.rows] == list(range(35))
    assert result.rows[1].stamp.elapsed_ns == 40_000_000
    cancel = Event()
    cancel.set()
    with pytest.raises(Cancelled):
        analyse(spec, cancel)
