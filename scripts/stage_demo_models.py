"""Copy selected model artifacts into a portable player folder."""

import argparse
import json
import shutil
from pathlib import Path


def stage(source: Path, destination: Path, kind: str):
    meta = json.loads((source / "run.json").read_text(encoding="utf-8"))
    if meta["model_type"] != kind:
        raise ValueError(f"Expected a {kind} run")
    filename = "best.pt" if kind == "cnn" else "model.joblib"
    if not (source / filename).is_file():
        raise FileNotFoundError(source / filename)
    keys = ("model_type", "labels", "label_set", "normalisation", "versions")
    clean = {key: meta[key] for key in keys if key in meta}
    config_keys = ("model", "batch_size") if kind == "cnn" else ("bins",)
    clean["config"] = {key: meta["config"][key] for key in config_keys if key in meta["config"]}
    destination.mkdir(parents=True, exist_ok=False)
    (destination / "run.json").write_text(json.dumps(clean, indent=2) + "\n", encoding="utf-8")
    shutil.copy2(source / filename, destination / filename)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--destination", required=True, type=Path)
    parser.add_argument("--cnn", required=True, type=Path)
    parser.add_argument("--baseline", type=Path)
    args = parser.parse_args()
    stage(args.cnn, args.destination / "models" / "cnn", "cnn")
    if args.baseline:
        stage(args.baseline, args.destination / "models" / "baseline", "baseline")
    (args.destination / "README.txt").write_text(
        "Keep this folder together. Launch GameFrameDemo.exe, select a video and choose Analyse.\n"
        "Replace models by selecting a compatible run folder inside the application.\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
