"""Immutable data shared by the demo analysis and presentation layers."""

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path


@dataclass(frozen=True)
class RunSpec:
    video: Path
    cnn: Path
    baseline: Path | None
    device: str


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    label: int
    line: int


@dataclass(frozen=True)
class Stamp:
    index: int
    pts: int | None
    time_base: Fraction | None
    elapsed_ns: int
    estimated: bool


@dataclass(frozen=True)
class Result:
    stamp: Stamp
    cnn: tuple[float, ...]
    baseline: tuple[float, ...] | None


@dataclass(frozen=True)
class Analysis:
    spec: RunSpec
    labels: tuple[str, ...]
    device_used: str
    video_size: int
    video_mtime_ns: int
    rows: tuple[Result, ...]


@dataclass(frozen=True)
class Comparison:
    truth: tuple[int | None, ...]
    errors: tuple[int, ...]
    disagreements: tuple[int, ...]
    labelled: int
    cnn_correct: int
    baseline_correct: int | None
