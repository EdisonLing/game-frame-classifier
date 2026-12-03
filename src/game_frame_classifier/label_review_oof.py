"""Score whole source groups with CNNs that never train or tune on them."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from copy import deepcopy

from game_frame_classifier.label_review import SLOT_COLUMNS, frame_path, probabilities, write_csv, write_json
from game_frame_classifier.sourcing.hashing import sha256_file


def assign_folds(rows, group_for, folds, seed):
    sizes = defaultdict(int)
    for row in rows:
        sizes[group_for(row)] += 1
    if not 2 <= folds <= len(sizes):
        raise ValueError("Use at least two folds and at most one per training source group.")
    loads = [0] * folds
    order = sorted(sizes, key=lambda group: (-sizes[group], hashlib.sha256(f"{seed}:{group}".encode()).digest()))
    assigned = {}
    for group in order:
        fold = loads.index(min(loads))
        assigned[group] = fold
        loads[fold] += sizes[group]
    return assigned


def score_folds(args, run, rows, validation, groups):
    from game_frame_classifier.train import load_cnn_predictor, train_run

    if run["model_type"] != "cnn":
        raise ValueError("Out-of-fold scoring requires a CNN run.")
    config = deepcopy(run["config"])
    if args.epochs is not None:
        if args.epochs < 1:
            raise ValueError("Fold epochs must be at least one.")
        config["epochs"] = args.epochs
        config["early_stop_patience"] = min(args.epochs, config["early_stop_patience"])

    def group_for(row):
        return groups.get(row["source"], row["source"])

    assignment = assign_folds(rows.values(), group_for, args.folds, config["seed"])
    plans = []
    all_labels = set(run["labels"])
    for fold in range(args.folds):
        held = [row for row in rows.values() if assignment[group_for(row)] == fold]
        held_groups = {group_for(row) for row in held}
        held_clips = {row["clip_key"] for row in held}
        held_sessions = {row["session"] for row in held}
        held_paths = {row[key] for row in held for key in ("path", "path_full", "path_low") if row[key]}

        def eligible(row):
            return (group_for(row) not in held_groups
                    and row["clip_key"] not in held_clips and row["session"] not in held_sessions
                    and not held_paths.intersection((row["path"], row["path_full"], row["path_low"]))
                    and row["game"] in all_labels)

        train = [row for row in rows.values() if eligible(row)]
        val = [row for row in validation.values() if eligible(row)]
        if {row["game"] for row in train} != all_labels or not val:
            raise ValueError(f"Fold {fold + 1} needs all training classes and independent validation rows.")
        plans.append((held, train, val))

    scores, checkpoints = {}, []
    for row in (*rows.values(), *validation.values()):
        frame_path(row, args.data_root)
    for fold, (held, train, val) in enumerate(plans, start=1):
        print(f"Fold {fold}/{args.folds}: training on {len(train)} slots, then scoring {len(held)}.", flush=True)
        folder = args.session / f"fold-{fold}"
        split = folder / "split"
        split.mkdir(parents=True)
        columns = SLOT_COLUMNS
        write_csv(split / "train.csv", train, columns)
        write_csv(split / "val.csv", val, columns)
        write_json(split / "summary.json", dict(split_id=split.name, split_hashes={
            name: sha256_file(split / f"{name}.csv") for name in ("train", "val")
        }))
        run_dir = folder / "cnn"
        train_run(split_dir=split, data_root=args.data_root, config=config,
                  run_dir=run_dir, run_id=folder.name)
        scores.update(probabilities(held, load_cnn_predictor(run_dir), args.data_root))
        checkpoints.append(sha256_file(run_dir / "best.pt"))
    return scores, dict(source_groups=assignment, checkpoint_sha256=checkpoints, config=config)
