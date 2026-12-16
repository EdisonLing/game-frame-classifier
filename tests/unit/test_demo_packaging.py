import importlib.util
import json
from pathlib import Path

import pytest


spec = importlib.util.spec_from_file_location("stage_demo_models", Path("scripts/stage_demo_models.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_stage_strips_training_paths(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "best.pt").write_bytes(b"weights")
    metadata = {"model_type": "cnn", "label_set": "six", "labels": ["a"],
                "config": {"model": {}, "batch_size": 16, "training_only": 1},
                "normalisation": {}, "split_dir": "private-path"}
    (source / "run.json").write_text(json.dumps(metadata), encoding="utf-8")
    destination = tmp_path / "bundle" / "cnn"
    module.stage(source, destination, "cnn")
    clean = json.loads((destination / "run.json").read_text(encoding="utf-8"))
    assert "split_dir" not in clean
    assert "training_only" not in clean["config"]
    assert (destination / "best.pt").read_bytes() == b"weights"
    with pytest.raises(FileExistsError):
        module.stage(source, destination, "cnn")
