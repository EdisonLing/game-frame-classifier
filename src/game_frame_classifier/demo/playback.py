"""Read display frames in presentation order with bounded memory."""

from collections import OrderedDict
from fractions import Fraction
from io import BytesIO
from tempfile import SpooledTemporaryFile

import av
from PIL import Image
from PySide6.QtGui import QImage


class PreviewCache:
    """Store independently readable thumbnails, spilling long sessions to disk."""

    def __init__(self):
        self.file = SpooledTemporaryFile(max_size=48 * 1024 * 1024)
        self.offsets = [0]

    def append(self, rgb, width, height):
        if self.file.closed:
            return
        try:
            picture = Image.fromarray(rgb)
            scale = min(picture.width / width, picture.height / height)
            size = max(1, round(width * scale)), max(1, round(height * scale))
            if size != picture.size:
                picture = picture.resize(size)
            encoded = BytesIO()
            picture.save(encoded, format="JPEG", quality=85)
            self.file.write(encoded.getbuffer())
            self.offsets.append(self.file.tell())
        except OSError:
            # The original video remains usable if temporary storage runs out.
            self.close()

    def get(self, index):
        if self.file.closed or not 0 <= index < len(self.offsets) - 1:
            return None
        try:
            start, end = self.offsets[index:index + 2]
            self.file.seek(start)
            image = QImage.fromData(self.file.read(end - start))
            return None if image.isNull() else image
        except OSError:
            return None

    def close(self):
        self.file.close()
        self.offsets.clear()


class FrameReader:
    def __init__(self, analysis):
        self.analysis = analysis
        self.container = None
        self.cursor = -1
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.timestamps = {}
        for row in analysis.rows:
            stamp = row.stamp
            if stamp.pts is None or stamp.time_base is None:
                self.timestamps = {}
                break
            timestamp = Fraction(stamp.pts) * stamp.time_base
            if timestamp in self.timestamps:
                self.timestamps = {}
                break
            self.timestamps[timestamp] = stamp.index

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
        self.stream = stream
        self.frames = iter(self.container.decode(stream))
        self.cursor = -1

    def seek_near(self, index):
        """Seek to a keyframe and anchor the decoder using a unique timestamp."""
        if not self.timestamps or self.stream.time_base is None:
            return False
        stamp = self.analysis.rows[index].stamp
        offset = int(Fraction(stamp.pts) * stamp.time_base / self.stream.time_base)
        try:
            self.container.seek(offset, stream=self.stream, backward=True)
            self.frames = iter(self.container.decode(self.stream))
            frame = next(self.frames)
            if frame.pts is None or frame.time_base is None:
                return False
            anchor = self.timestamps.get(Fraction(frame.pts) * frame.time_base)
            if anchor is None or anchor > index:
                return False
            self.cursor = anchor
            self.current_frame = frame
            return True
        except (ValueError, av.error.FFmpegError, StopIteration):
            return False

    def get(self, index):
        if index in self.cache:
            self.cache.move_to_end(index)
            return self.cache[index]
        if self.container is None:
            self.open()
        if index <= self.cursor or index - self.cursor > 64:
            if not self.seek_near(index):
                self.open()
        while self.cursor < index:
            frame = next(self.frames)
            self.cursor += 1
            stamp = self.analysis.rows[self.cursor].stamp
            if self.timestamps and (frame.pts is None or frame.time_base is None or
                                    Fraction(frame.pts) * frame.time_base != Fraction(stamp.pts) * stamp.time_base):
                self.open()
                for _ in range(index + 1):
                    frame = next(self.frames)
                    self.cursor += 1
                break
            self.current_frame = frame
        else:
            frame = self.current_frame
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
