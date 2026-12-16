"""Entry point for a frozen desktop demo."""

import multiprocessing
import sys


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if len(sys.argv) == 4 and sys.argv[1] == "--check-models":
        import json
        from pathlib import Path
        import numpy as np
        from game_frame_classifier.demo.predict import Predictors

        root = Path(sys.argv[2])
        baseline = root / "models" / "baseline"
        predictor = Predictors(root / "models" / "cnn", baseline if baseline.exists() else None, "cpu")
        cnn, base = predictor.predict_batch([np.zeros((144, 256, 3), dtype=np.uint8)])
        Path(sys.argv[3]).write_text(json.dumps({
            "cnn": cnn.tolist(), "baseline": base.tolist() if base is not None else None
        }), encoding="utf-8")
        raise SystemExit(0)
    from game_frame_classifier.demo.__main__ import main

    raise SystemExit(main())
