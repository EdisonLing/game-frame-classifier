import json

import numpy as np
import pytest
torch = pytest.importorskip("torch")
pytest.importorskip("torchvision")

from game_frame_classifier.demo.predict import Predictors
from game_frame_classifier.sourcing.labels import GAMES
from game_frame_classifier.train import NORMALISATION, model_from_config


def test_cnn_batch_and_checkpoint_validation(tmp_path):
    model_config = {"channels": [4, 8], "fc_dim": 8, "dropout": 0.0, "head": "gap"}
    model = model_from_config(model_config, len(GAMES))
    meta = {"model_type": "cnn", "labels": list(GAMES),
            "config": {"model": model_config, "batch_size": 2}}
    (tmp_path / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    payload = {"model_state": model.state_dict(), "labels": list(GAMES),
               "config": meta["config"], "normalisation": NORMALISATION}
    torch.save(payload, tmp_path / "best.pt")
    predictor = Predictors(tmp_path, None, "cpu")
    images = [np.zeros((144, 256, 3), dtype=np.uint8),
              np.full((144, 256, 3), 255, dtype=np.uint8)]
    scores, baseline = predictor.predict_batch(images)
    expected_input = torch.stack([torch.full((3, 144, 256), -1.0),
                                  torch.full((3, 144, 256), 1.0)])
    model.eval()
    with torch.no_grad():
        expected = model(expected_input).softmax(dim=1).numpy()
    np.testing.assert_allclose(scores, expected, atol=1e-6)
    assert baseline is None
    payload["labels"] = list(reversed(GAMES))
    torch.save(payload, tmp_path / "best.pt")
    with pytest.raises(ValueError, match="metadata"):
        Predictors(tmp_path, None, "cpu")
