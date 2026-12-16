from pathlib import Path

import pytest

from game_frame_classifier.demo.truth import compare, expand, parse_csv
from game_frame_classifier.demo.types import Analysis, Result, RunSpec, Stamp


def test_comparison_and_gaps():
    cnn = [0, 1, 1, 1, 0]
    baseline = [1, 1, 0, 1, 1]
    scores = lambda x: (0.8, 0.2) if x == 0 else (0.2, 0.8)
    rows = tuple(Result(Stamp(i, None, None, 0, False), scores(c), scores(b))
                 for i, (c, b) in enumerate(zip(cnn, baseline)))
    analysis = Analysis(RunSpec(Path("video"), Path("cnn"), None, "cpu"),
                        ("a", "b"), "cpu", 0, 0, rows)
    result = compare(analysis, (0, 0, None, 1, 1))
    assert (result.labelled, result.cnn_correct, result.baseline_correct) == (4, 2, 2)
    assert result.errors == (1, 4)
    assert result.disagreements == (0, 2, 4)
    assert expand(0, 2) == (0, 0)


def test_csv_boundaries_and_validation(tmp_path):
    path = tmp_path / "labels.csv"
    path.write_text("start_frame,end_frame,label\n0,2,a\n3,5,b\n")
    spans = parse_csv(path, ("a", "b"))
    assert expand(spans, 5) == (0, 0, None, 1, 1)
    with pytest.raises(ValueError, match="exceeds"):
        expand(spans, 4)
    path.write_text("start_frame,end_frame,label\n0,3,a\n2,4,b\n")
    with pytest.raises(ValueError, match="overlap"):
        parse_csv(path, ("a", "b"))
