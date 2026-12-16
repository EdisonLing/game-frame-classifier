"""Read ground truth ranges and compare frame predictions."""

import csv
from pathlib import Path

from .types import Analysis, Comparison, Span


def parse_csv(path: Path, labels: tuple[str, ...]) -> tuple[Span, ...]:
    spans = []
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream)
        if next(reader, None) != ["start_frame", "end_frame", "label"]:
            raise ValueError("line 1: expected start_frame,end_frame,label")
        for row in reader:
            line = reader.line_num
            if not row:
                continue
            if len(row) != 3:
                raise ValueError(f"line {line}: expected three fields")
            try:
                start, end = int(row[0]), int(row[1])
            except ValueError as exc:
                raise ValueError(f"line {line}: frame numbers must be integers") from exc
            label = row[2].strip()
            if start < 0 or end <= start:
                raise ValueError(f"line {line}: invalid frame range")
            if spans and start < spans[-1].end:
                raise ValueError(f"line {line}: ranges overlap or are unsorted")
            if label not in labels:
                raise ValueError(f"line {line}: unknown label {label!r}")
            spans.append(Span(start, end, labels.index(label), line))
    if not spans:
        raise ValueError("no label ranges")
    return tuple(spans)


def expand(source: int | tuple[Span, ...] | None, count: int) -> tuple[int | None, ...]:
    if source is None or isinstance(source, int):
        return (source,) * count
    truth: list[int | None] = [None] * count
    for span in source:
        if span.end > count:
            raise ValueError(f"line {span.line}: range exceeds decoded frame count {count}")
        truth[span.start:span.end] = [span.label] * (span.end - span.start)
    return tuple(truth)


def compare(analysis: Analysis, truth: tuple[int | None, ...]) -> Comparison:
    if len(analysis.rows) != len(truth):
        raise ValueError("truth and prediction counts differ")
    errors, disagreements = [], []
    labelled = cnn_correct = baseline_correct = 0
    has_baseline = bool(analysis.rows and analysis.rows[0].baseline is not None)
    for i, (row, actual) in enumerate(zip(analysis.rows, truth)):
        cnn = max(range(len(row.cnn)), key=row.cnn.__getitem__)
        baseline = max(range(len(row.baseline)), key=row.baseline.__getitem__) if row.baseline is not None else None
        if (baseline is not None) != has_baseline:
            raise ValueError("inconsistent baseline predictions")
        if baseline is not None and baseline != cnn:
            disagreements.append(i)
        if actual is not None:
            labelled += 1
            cnn_correct += cnn == actual
            baseline_correct += baseline == actual
            if cnn != actual:
                errors.append(i)
    return Comparison(truth, tuple(errors), tuple(disagreements), labelled,
                      cnn_correct, baseline_correct if has_baseline else None)
