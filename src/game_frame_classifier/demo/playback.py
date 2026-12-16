"""Read display frames in presentation order with bounded memory."""

from collections import OrderedDict

import av
from PySide6.QtGui import QImage


class FrameReader:
    def __init__(self, analysis):
        self.analysis = analysis
        self.container = None
        self.cursor = -1
        self.cache = OrderedDict()
        self.cache_bytes = 0

    def close(self):
        if self.container:
            self.container.close()
            self.container = None

    def open(self):
        self.close()
        stat = self.analysis.spec.video.stat()
        if (stat.st_size, stat.st_mtime_ns) != (self.analysis.video_size, self.analysis.video_mtime_ns):
            raise ValueError("The video changed since analysis. Analyse it again.")
        self.container = av.open(str(self.analysis.spec.video))
        stream = next(s for s in self.container.streams.video
                      if not s.disposition & av.stream.Disposition.attached_pic)
        self.frames = iter(self.container.decode(stream))
        self.cursor = -1

    def get(self, index):
        if index in self.cache:
            self.cache.move_to_end(index)
            return self.cache[index]
        if self.container is None or index <= self.cursor:
            self.open()
        while self.cursor < index:
            frame = next(self.frames)
            self.cursor += 1
        rgb = frame.to_ndarray(format="rgb24")
        height, width, _ = rgb.shape
        image = QImage(rgb.data, width, height, rgb.strides[0], QImage.Format.Format_RGB888).copy()
        size = image.sizeInBytes()
        if size <= 96 * 1024 * 1024:
            while self.cache and (len(self.cache) >= 12 or self.cache_bytes + size > 96 * 1024 * 1024):
                _, old = self.cache.popitem(last=False)
                self.cache_bytes -= old.sizeInBytes()
            self.cache[index] = image
            self.cache_bytes += size
        return image
