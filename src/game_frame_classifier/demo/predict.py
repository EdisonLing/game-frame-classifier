"""Load project runs and classify batches of decoded RGB images."""

import json
from pathlib import Path

import numpy as np
import torch

from game_frame_classifier.baseline import histogram_features, load_baseline_predictor
from game_frame_classifier.dataset import eval_transform
from game_frame_classifier.sourcing.labels import CLASSES, GAMES
from game_frame_classifier.train import NORMALISATION, load_cnn_predictor


class Predictors:
    def __init__(self, cnn: Path, baseline: Path | None, device: str):
        meta = json.loads((cnn / "run.json").read_text(encoding="utf-8"))
        self.labels = tuple(meta["labels"])
        if meta.get("model_type") != "cnn" or self.labels not in (GAMES, CLASSES):
            raise ValueError("Unsupported CNN run or class labels")
        payload = torch.load(cnn / "best.pt", map_location="cpu", weights_only=True)
        if (tuple(payload["labels"]) != self.labels
                or payload["config"]["model"] != meta["config"]["model"]
                or payload["normalisation"] != NORMALISATION):
            raise ValueError("CNN checkpoint metadata does not match the run")
        self.cnn = load_cnn_predictor(cnn, device_override=device)
        self.baseline = None
        if baseline is not None:
            base_meta = json.loads((baseline / "run.json").read_text(encoding="utf-8"))
            if base_meta.get("model_type") != "baseline" or tuple(base_meta["labels"]) != self.labels:
                raise ValueError("CNN and baseline class labels do not match")
            import joblib
            import sklearn
            versions = {"numpy": np.__version__, "scikit-learn": sklearn.__version__,
                        "joblib": joblib.__version__}
            recorded = base_meta.get("versions", {})
            if any(recorded.get(name) != version for name, version in versions.items()):
                raise ValueError("Baseline library versions do not match this environment. Use a matching run or disable the baseline.")
            self.baseline = load_baseline_predictor(baseline)
            pipeline = self.baseline.pipeline
            if (pipeline.n_features_in_ != 3 * self.baseline.bins
                    or set(pipeline.classes_) != set(range(len(self.labels)))):
                raise ValueError("Baseline features or classes do not match the run")
        self.device = str(self.cnn.device)

    def predict_batch(self, images):
        transform = eval_transform()
        tensors = torch.stack([
            transform(torch.from_numpy(np.ascontiguousarray(image)).permute(2, 0, 1).contiguous())
            for image in images
        ])
        with torch.inference_mode():
            cnn = self.cnn.predict_images(tensors)
        baseline = None
        if self.baseline is not None:
            features = np.stack([histogram_features(image, self.baseline.bins) for image in images])
            baseline = self.baseline.predict_features(features)
        for scores in (cnn, baseline):
            if scores is not None and (
                scores.shape != (len(images), len(self.labels))
                or not np.isfinite(scores).all()
                or (scores < 0).any() or (scores > 1).any()
                or not np.allclose(scores.sum(axis=1), 1, atol=1e-5, rtol=0)
            ):
                raise ValueError("Model returned invalid probabilities")
        return cnn, baseline
