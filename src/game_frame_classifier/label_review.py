"""Prepare, review and apply model-assisted label audits for development data."""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from game_frame_classifier.sourcing.hashing import sha256_file
from game_frame_classifier.sourcing.labels import CLASSES, GAMES, OTHER, normalize_other_name

DEVELOPMENT = ("train", "val")
PROTECTED = {"test_session", "test_source"}
SCHEMA = "gfc.label_review/1"
SLOT_COLUMNS = (
    "slot_id", "clip_key", "bucket", "target_time_s", "game", "label", "source", "other_name",
    "source_kind", "session", "split", "tier", "path", "path_full", "path_low", "public_examples_ok",
)


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def write_csv(path, rows, columns):
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def rows_by_slot(rows, split):
    indexed = {}
    for row in rows:
        if row["split"] != split or split not in DEVELOPMENT:
            raise ValueError(f"Expected only {split} development slots.")
        slot = row["slot_id"]
        if not slot or slot in indexed or not all(row[key] for key in ("clip_key", "source", "session", "path")):
            raise ValueError("Missing slot identity or duplicate slot ID.")
        if row["game"] not in CLASSES or int(row["label"]) != CLASSES.index(row["game"]):
            raise ValueError(f"Label disagrees with the game for {slot}.")
        if not math.isfinite(float(row["target_time_s"])):
            raise ValueError(f"Invalid time for {slot}.")
        indexed[slot] = row
    return indexed


def verified_base(folder, hashes):
    rows = {}
    for split in DEVELOPMENT:
        path = folder / f"{split}.csv"
        if sha256_file(path) != hashes.get(split):
            raise ValueError(f"The {split} manifest differs from the selected run's snapshot.")
        rows[split] = rows_by_slot(read_csv(path), split)
    ledger = folder / "ledger.csv"
    protected = set()
    if PROTECTED.intersection(hashes) and not ledger.is_file():
        raise ValueError("The run has protected splits but its split ledger is missing.")
    if ledger.is_file():
        protected = {row["clip_key"] for row in read_csv(ledger) if row["split"] in PROTECTED}
    for row in (*rows["train"].values(), *rows["val"].values()):
        if row["clip_key"] in protected:
            raise ValueError("A development slot belongs to a protected test clip.")
    for key in ("slot_id", "clip_key", "session"):
        left = {row[key] for row in rows["train"].values()}
        right = {row[key] for row in rows["val"].values()}
        if left & right:
            raise ValueError(f"Training and validation overlap by {key}.")
    return rows, protected


def source_groups(folder):
    from game_frame_classifier.dataset_splitter import resolve_source_groups

    summary = read_json(folder / "summary.json")
    config = summary.get("config") or {}
    sources = {row["source"] for split in DEVELOPMENT for row in read_csv(folder / f"{split}.csv")}
    return resolve_source_groups(config.get("source_groups", {}), sources)


def frame_path(row, root):
    relative = Path(row["path"])
    resolved = (root / relative).resolve(strict=True)
    if relative.anchor or not resolved.is_relative_to(root.resolve()) or resolved.suffix.lower() not in (".jpg", ".jpeg"):
        raise ValueError("A review image must be a JPEG inside the data root.")
    return resolved


def probabilities(rows, predictor, root):
    from game_frame_classifier.split_manifest import _row_from_csv

    for row in rows:
        frame_path(row, root)
    result = predictor.predict_proba([_row_from_csv(row) for row in rows], root)
    return {row["slot_id"]: dict(zip(predictor.labels, scores.tolist(), strict=True))
            for row, scores in zip(rows, result, strict=True)}


def validate_scores(rows, scores, labels):
    if set(rows) != set(scores) or not scores:
        raise ValueError("Predictions must cover each eligible slot exactly once.")
    for slot, values in scores.items():
        if (tuple(values) != labels or rows[slot]["game"] not in values
                or any(not 0 <= value <= 1 for value in values.values())
                or not math.isclose(sum(values.values()), 1.0, abs_tol=1e-4)):
            raise ValueError(f"Invalid class probabilities for {slot}.")


def val_scores(run, rows, labels):
    scores = {}
    for prediction in read_csv(run / "eval" / "val" / "predictions.csv"):
        slot = prediction["slot_id"]
        if slot in scores or slot not in rows:
            raise ValueError("Validation predictions contain unexpected or repeated slots.")
        if any(rows[slot][key] != prediction[key] for key in ("game", "clip_key", "session", "source")):
            raise ValueError("Validation prediction identity differs from the run's manifest.")
        scores[slot] = {game: float(prediction[f"p_{game}"]) for game in labels}
    return scores


def check_new(rows, base, protected, group):
    existing = [*base["train"].values(), *base["val"].values()]
    for key in ("slot_id", "clip_key", "session", "path"):
        if {row[key] for row in rows} & {row[key] for row in existing}:
            raise ValueError(f"New training data overlaps the original development data by {key}.")
    known_groups = {group.get(row["source"], row["source"]) for row in existing}
    if any(group.get(row["source"], row["source"]) in known_groups for row in rows):
        raise ValueError("New training data overlaps an original development source group.")
    if any(row["clip_key"] in protected for row in rows):
        raise ValueError("New training data contains a protected test clip.")


def write_attribution(folder, base_dir, splits):
    from game_frame_classifier.public_sources import load_sources, resolve_sources_path, write_split_licenses

    rows = [row for split in splits.values() for row in split.values()]
    if not any(row["source_kind"] == "public" or row["source"].startswith("public_") for row in rows):
        return
    saved = base_dir / "licenses.json"
    sources = {row["source_id"]: row for row in read_json(saved)["sources"]} if saved.is_file() else {}
    needed = {row["source"] for row in rows if row["source_kind"] == "public" or row["source"].startswith("public_")}
    if needed.difference(sources):
        sources = {**load_sources(resolve_sources_path()), **sources}
    write_split_licenses(folder, rows, sources)


def prepare(args):
    if args.session.exists():
        raise ValueError("Choose a new session directory, or use review to resume it.")
    run = read_json(args.run / "run.json")
    folder = (args.split_dir or Path(run["split_dir"])).resolve()
    base, protected = verified_base(folder, run["split_hashes"])
    labels = tuple(run["labels"])
    if labels not in (GAMES, CLASSES):
        raise ValueError("Unrecognized run label set.")
    split = "val" if args.command == "val" else "train"
    rows = {slot: row for slot, row in base[split].items() if row["game"] in labels}
    provenance = {}
    if not rows and args.command != "score-new":
        raise ValueError(f"No eligible {split} slots for this model.")
    if args.command == "val":
        scores = val_scores(args.run, rows, labels)
        provenance = {"predictions_sha256": sha256_file(args.run / "eval" / "val" / "predictions.csv")}
    elif args.command == "score-new":
        from game_frame_classifier.evaluation import load_predictor

        rows = rows_by_slot(read_csv(args.slots), "train")
        check_new(list(rows.values()), base, protected, source_groups(folder))
        if any(row["game"] not in labels for row in rows.values()):
            raise ValueError("The model must support every label in the new batch.")
        predictor = load_predictor(args.run)
        scores = probabilities(list(rows.values()), predictor, args.data_root)
        if run["model_type"] == "cnn":
            provenance = {"checkpoint_sha256": sha256_file(args.run / "best.pt")}
    else:
        from game_frame_classifier.label_review_oof import score_folds

        args.session.mkdir(parents=True, exist_ok=False)
        scores, provenance = score_folds(args, run, rows, base["val"], source_groups(folder))
    validate_scores(rows, scores, labels)
    if args.command != "oof":
        args.session.mkdir(parents=True, exist_ok=False)
    write_json(args.session / "session.json", dict(
        schema=SCHEMA, mode=args.command, rows=list(rows.values()), scores=scores,
        labels=labels, base=str(folder), base_hashes=run["split_hashes"], split=split,
        run_id=run["run_id"], run_hash=sha256_file(args.run / "run.json"), provenance=provenance,
    ))
    print(f"Scored {len(rows)} slots. Review with gfc-review-labels review --session \"{args.session}\".")


def ranked_queue(rows, scores, maximum, spot_count):
    groups = defaultdict(list)
    agreements = []
    for slot, row in rows.items():
        values = scores[slot]
        score = values[row["game"]]
        if max(values, key=values.get) != row["game"] or score < maximum:
            groups[row["clip_key"]].append(slot)
        else:
            agreements.append(slot)

    def rank(slot):
        return scores[slot][rows[slot]["game"]], slot

    ordered = sorted((sorted(group, key=rank) for group in groups.values()), key=lambda group: rank(group[0]))
    spots = random.Random(17).sample(sorted(agreements), min(spot_count, len(agreements)))
    return [slot for group in ordered for slot in group] + spots, set(spots)


def load_session(folder):
    data = read_json(folder / "session.json")
    if data["schema"] != SCHEMA:
        raise ValueError("Unsupported label review session.")
    rows = rows_by_slot(data["rows"], data["split"])
    validate_scores(rows, data["scores"], tuple(data["labels"]))
    return data, rows


def decision(action, current_game, game="", detail=""):
    if not isinstance(detail, str) or len(detail) > 160:
        raise ValueError("Use a reason or name of up to 160 characters.")
    if action == "keep":
        return {"action": action}
    if action == "exclude" and detail.strip() in {"ambiguous", "unusable", "duplicate"}:
        return {"action": action, "reason": detail.strip()}
    if action == "relabel" and game in CLASSES and game != current_game:
        name = normalize_other_name(detail) if game == OTHER else ""
        if game == OTHER and not name:
            raise ValueError("Enter a name for Other, such as cutaway.")
        return {"action": action, "game": game, "other_name": name}
    raise ValueError("Choose a valid decision and reason or label.")


def saved_decisions(folder, rows, digest):
    path = folder / "decisions.json"
    if not path.exists():
        return {}
    data = read_json(path)
    if data["session_sha256"] != digest:
        raise ValueError("Saved decisions belong to a different scoring snapshot.")
    history = data["history"]
    if not isinstance(history, list):
        raise ValueError("Invalid review history.")
    result = {}
    for entry in history:
        slot = entry["slot_id"]
        row = rows[slot]
        validated = decision(entry["action"], row["game"], entry.get("game", ""),
                             entry.get("reason", entry.get("other_name", "")))
        if slot in result or type(entry["spot_check"]) is not bool:
            raise ValueError("Invalid or duplicate saved decision.")
        result[slot] = dict(validated, spot_check=entry["spot_check"])
    return result


def apply(args):
    data, rows = load_session(args.session)
    digest = sha256_file(args.session / "session.json")
    decisions = saved_decisions(args.session, rows, digest)
    if not decisions:
        raise ValueError("Review at least one frame before applying.")
    base_dir = args.base_split or Path(data["base"])
    base, protected = verified_base(base_dir, data["base_hashes"])
    if data["mode"] == "score-new":
        check_new(list(rows.values()), base, protected, source_groups(base_dir))
        base["train"].update(rows)
    counts, pairs, reasons = Counter(), Counter(), Counter()
    quarantine, overrides = [], []
    split = base[data["split"]]
    for slot, edit in decisions.items():
        row = split.get(slot)
        if row != rows[slot] or row["clip_key"] in protected:
            raise ValueError("A reviewed slot differs from the verified input split.")
        action = edit["action"]
        counts[(row["game"], action, edit["spot_check"])] += 1
        if action == "exclude":
            reasons[edit["reason"]] += 1
            quarantine.append(dict(slot_id=slot, reason=edit["reason"], note="label review"))
            del split[slot]
        elif action == "relabel":
            game = edit["game"]
            overrides.append(dict(slot_id=slot, game_original=row["game"], game=game, other_name=edit["other_name"]))
            split[slot] = dict(row, game=game, label=CLASSES.index(game), other_name=edit["other_name"])
        else:
            predicted = max(data["scores"][slot], key=data["scores"][slot].get)
            if predicted != row["game"]:
                pairs[(row["game"], predicted)] += 1
    output = args.out.resolve()
    if output.exists():
        raise ValueError("Choose a new output directory.")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".label-review-", dir=output.parent) as temp:
        staged = Path(temp) / "split"
        staged.mkdir()
        for name, values in base.items():
            write_csv(staged / f"{name}.csv", values.values(), SLOT_COLUMNS)
        write_json(staged / "summary.json", dict(
            split_id=output.name, review_sha256=digest, base_split_hashes=data["base_hashes"],
            split_hashes={name: sha256_file(staged / f"{name}.csv") for name in DEVELOPMENT},
        ))
        write_csv(staged / "quarantine.csv", quarantine, ("slot_id", "reason", "note"))
        write_csv(staged / "label_overrides.csv", overrides, ("slot_id", "game_original", "game", "other_name"))
        write_attribution(staged, base_dir, base)
        write_json(staged / "review_report.json", dict(
            run_id=data["run_id"], mode=data["mode"], scored=len(rows), reviewed=len(decisions),
            exclusion_reasons=dict(reasons),
            counts=[dict(game=game, decision=action, spot_check=spot, count=count)
                    for (game, action, spot), count in sorted(counts.items())],
            confirmed_disagreements=[dict(game=game, predicted=pred, count=count)
                                     for (game, pred), count in sorted(pairs.items())],
        ))
        staged.rename(output)
    print(f"Applied {len(decisions)} reviewed decisions to {output}.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("val", "score-new", "oof", "review", "apply"):
        command = sub.add_parser(name)
        command.add_argument("--session", type=Path, required=True)
        if name != "apply":
            command.add_argument("--data-root", type=Path, default=Path("data"))
        if name in ("val", "score-new", "oof"):
            command.add_argument("--run", type=Path, required=True)
            command.add_argument("--split-dir", type=Path)
        if name == "score-new":
            command.add_argument("--slots", type=Path, required=True)
        elif name == "oof":
            command.add_argument("--folds", type=int, default=5)
            command.add_argument("--epochs", type=int)
        elif name == "review":
            command.add_argument("--max-label-score", type=float, default=.6)
            command.add_argument("--spot-check", type=int, default=30)
            command.add_argument("--port", type=int, default=0)
            command.add_argument("--no-open", action="store_true")
        elif name == "apply":
            command.add_argument("--out", type=Path, required=True)
            command.add_argument("--base-split", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "review":
            from game_frame_classifier.label_review_server import serve_review

            if not 0 <= args.max_label_score <= 1 or args.spot_check < 0 or not 0 <= args.port < 65536:
                raise ValueError("Invalid review cutoff, sample count or port.")
            serve_review(args)
        elif args.command == "apply":
            apply(args)
        else:
            prepare(args)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        parser.exit(2, f"Error: {exc}\n")
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
