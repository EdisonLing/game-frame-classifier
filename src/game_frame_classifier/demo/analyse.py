"""Decode every video frame and classify batches in presentation order."""

from fractions import Fraction
from pathlib import Path
from threading import Event

import av
import numpy as np

from .predict import Predictors
from .types import Analysis, Result, Stamp


class Cancelled(Exception):
    pass


def analyse(spec, cancel: Event, progress=lambda count, total: None, *, previews=None):
    video = Path(spec.video)
    initial = video.stat()
    predictors = Predictors(spec.cnn, spec.baseline, spec.device)
    rows, images, stamps = [], [], []

    def flush():
        if cancel.is_set():
            raise Cancelled()
        if not images:
            return
        cnn, baseline = predictors.predict_batch(images)
        if cancel.is_set():
            raise Cancelled()
        for i, stamp in enumerate(stamps):
            rows.append(Result(stamp, tuple(map(float, cnn[i])),
                               tuple(map(float, baseline[i])) if baseline is not None else None))
        images.clear()
        stamps.clear()
        progress(len(rows), estimated_total)

    with av.open(str(video)) as container:
        stream = next((s for s in container.streams.video
                       if not (s.disposition & av.stream.Disposition.attached_pic)), None)
        if stream is None:
            raise ValueError("Video contains no video stream")
        estimated_total = stream.frames if stream.frames and stream.frames > 0 else 0
        progress(0, estimated_total)
        rate = stream.average_rate
        fallback = 1 / Fraction(rate) if rate and rate > 0 else Fraction(1, 30)
        previous, elapsed, estimated = None, Fraction(0), False
        for index, frame in enumerate(container.decode(stream)):
            if cancel.is_set():
                raise Cancelled()
            if frame.is_corrupt:
                raise ValueError(f"Corrupt frame at index {index}")
            current = Fraction(frame.pts) * frame.time_base if frame.pts is not None and frame.time_base else None
            if index:
                delta = current - previous if current is not None and previous is not None else None
                if delta is None or delta <= 0:
                    delta, estimated = fallback, True
                elapsed += delta
            previous = current
            stamps.append(Stamp(index, frame.pts, frame.time_base, round(elapsed * 1_000_000_000), estimated))
            images.append(np.ascontiguousarray(frame.reformat(width=256, height=144,
                                                              format="rgb24", interpolation="BICUBIC").to_ndarray()))
            if previews is not None:
                previews.append(images[-1], frame.width, frame.height)
            if len(images) == 16:
                flush()
        flush()
    final = video.stat()
    if (initial.st_size, initial.st_mtime_ns) != (final.st_size, final.st_mtime_ns):
        raise ValueError("Video changed during analysis")
    if not rows:
        raise ValueError("Video contains no decoded frames")
    return Analysis(spec, predictors.labels, predictors.device, initial.st_size,
                    initial.st_mtime_ns, tuple(rows))
