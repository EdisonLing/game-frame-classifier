"""Suggest broadcast cuts and confirm time ranges for one local recording."""

from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from game_frame_classifier.ingest_pack import atomic_write_json
from game_frame_classifier.sourcing.derive import derive_filter
from game_frame_classifier.sourcing.extract import pre_filters
from game_frame_classifier.sourcing.ffbin import FFTools, ToolError, find_tools, run_capture
from game_frame_classifier.sourcing.hashing import sha256_file
from game_frame_classifier.sourcing.labels import CLASSES, GAMES, OTHER
from game_frame_classifier.sourcing.probe import ProbeInfo, probe_file
from game_frame_classifier.sourcing.recipe import load_recipe
from game_frame_classifier.sourcing.sampler import parse_showinfo

SCHEMA = "gfc.scene_review/1"
LABELED_SCHEMA = "gfc.scene_review/2"
SAMPLE_SECONDS = 5
REVIEW_FIELDS = ("start_s", "end_s", "samples", "mean_game_probability", "other_samples", "review_at_s")


def review_path(video: Path) -> Path:
    return video.with_name(video.name + ".scenes.json")


def parse_time(value: str) -> float:
    parts = value.split(":")
    if not 1 <= len(parts) <= 3:
        raise ValueError(f"invalid time: {value!r}")
    seconds = float(parts[-1])
    if not math.isfinite(seconds) or seconds < 0 or (len(parts) > 1 and seconds >= 60):
        raise ValueError(f"invalid time: {value!r}")
    for exponent, part in enumerate(reversed(parts[:-1]), 1):
        if not part.isdecimal() or (exponent == 1 and len(parts) == 3 and int(part) >= 60):
            raise ValueError(f"invalid time: {value!r}")
        seconds += int(part) * 60**exponent
    return seconds


def validate_ranges(raw: object, duration_s: float) -> list[list[float]]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("confirm at least one gameplay range")
    ranges = []
    for pair in raw:
        if not isinstance(pair, list) or len(pair) != 2 or any(type(t) not in (int, float) for t in pair):
            raise ValueError("each range needs two numeric timestamps")
        start, end = map(float, pair)
        if not 0 <= start < end <= duration_s or not math.isfinite(end):
            raise ValueError(f"range {start:g} to {end:g} is outside the recording or empty")
        ranges.append([start, end])
    ranges.sort()
    if any(left[1] > right[0] for left, right in zip(ranges, ranges[1:])):
        raise ValueError("confirmed gameplay ranges overlap")
    return ranges


@dataclass(frozen=True)
class SceneRanges:
    game: list[list[float]]
    other: list[list[float]]

    def index_fields(self) -> dict:
        fields = {"scene_ranges_s": self.game}
        if self.other:
            fields["scene_other_ranges_s"] = self.other
        return fields


def load_review(video: Path, sha: str, duration_s: float, game: str) -> SceneRanges:
    path = review_path(video)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or payload.get("clip_sha256") != sha:
        raise ValueError("scene review does not match this recording")
    if payload.get("schema") == SCHEMA:
        return SceneRanges(validate_ranges(payload.get("keep_ranges_s"), duration_s), [])
    if payload.get("schema") != LABELED_SCHEMA or game not in GAMES or payload.get("game") != game:
        raise ValueError("scene review does not match the recording's game")
    keep, other = payload.get("keep_ranges_s"), payload.get("other_ranges_s")
    keep = [] if keep == [] else validate_ranges(keep, duration_s)
    other = [] if other == [] else validate_ranges(other, duration_s)
    validate_ranges(keep + other, duration_s)
    return SceneRanges(keep, other)


def save_review(target: Path, sha: str, ranges: list[list[float]], replace: bool) -> None:
    save_review_payload(target, {"schema": SCHEMA, "clip_sha256": sha, "keep_ranges_s": ranges}, replace)


def save_review_payload(target: Path, payload: dict, replace: bool) -> None:
    with TemporaryDirectory(prefix=".scene-review-", dir=target.parent) as folder:
        staged = Path(folder) / target.name
        atomic_write_json(staged, payload)
        if replace:
            staged.replace(target)
        elif sys.platform == "win32":
            staged.rename(target)
        else:
            target.hardlink_to(staged)


def ffmpeg_input(tools: FFTools, video: Path, info: ProbeInfo) -> list[object]:
    return [
        tools.ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "info", "-nostats",
        "-protocol_whitelist", "file", "-i", video, "-map", f"0:{info.stream_index}",
        "-an", "-sn", "-dn",
    ]


def filter_times(args: list[object], duration_s: float) -> list[float]:
    proc = run_capture(args, timeout=max(120, duration_s * 2))
    if proc.returncode:
        last = proc.stderr.strip().splitlines()[-1:] or ["unknown error"]
        raise ToolError(f"FFmpeg scene analysis failed: {last[0]}")
    return parse_showinfo(proc.stderr)


def suggest_cuts(tools: FFTools, path: Path, info: ProbeInfo, threshold: float) -> list[float]:
    filters = f"scale=320:-2,scdet=threshold={threshold:g}:sc_pass=1,showinfo"
    times = filter_times(
        ffmpeg_input(tools, path, info) + ["-vf", filters, "-fps_mode", "passthrough", "-f", "null", "-"],
        info.duration_s,
    )
    return sorted({time for time in times if 0 < time < info.duration_s})


def model_samples(
    tools: FFTools, video: Path, info: ProbeInfo, run: Path, game: str, recipe_path: Path,
) -> list[tuple[float, float, bool]]:
    from game_frame_classifier.split_manifest import SlotRow
    from game_frame_classifier.train import load_cnn_predictor

    predictor = load_cnn_predictor(run)
    if game not in predictor.labels:
        raise ValueError(f"{game} is unavailable in the selected model")
    game_index = predictor.labels.index(game)
    recipe = load_recipe(recipe_path)
    width, height = (info.height, info.width) if info.rotation % 180 else (info.width, info.height)
    if info.even_crop:
        width, height = width // 2 * 2, height // 2 * 2
    filters = [
        f"fps=1/{SAMPLE_SECONDS}:round=up",
        *pre_filters(info), derive_filter(width, height, recipe), "showinfo",
    ]
    with TemporaryDirectory(prefix="gfc-scene-") as folder:
        work = Path(folder)
        times = filter_times(
            ffmpeg_input(tools, video, info) + [
                "-vf", ",".join(filters), "-fps_mode", "passthrough", "-c:v", "mjpeg",
                "-q:v", str(recipe.jpeg_qscale), "-start_number", "0", work / "%06d.jpg",
            ],
            info.duration_s,
        )
        files = sorted(work.glob("*.jpg"))
        if len(files) != len(times):
            raise ValueError("sample frame and timestamp counts differ")
        rows = [
            SlotRow(
                slot_id=str(i), clip_key="preview", game=game, label=CLASSES.index(game),
                source="", source_kind="", session="", split="", tier="full",
                path=frame.name, path_full=frame.name, path_low="", bucket=i,
                target_time_s=time, public_examples_ok=False,
            )
            for i, (time, frame) in enumerate(zip(times, files))
        ]
        probs = predictor.predict_proba(rows, work)
        if probs.shape != (len(times), len(predictor.labels)):
            raise ValueError("model returned unexpected prediction dimensions")
        return [
            (time, float(row[game_index]), predictor.labels[int(row.argmax())] == OTHER)
            for time, row in zip(times, probs)
        ]


def proposal_rows(
    cuts: list[float], duration_s: float, samples: list[tuple[float, float, bool]], confidence: float,
) -> Iterator[dict[str, float | int | str]]:
    timestamps = [item[0] for item in samples]
    boundaries = [0.0, *cuts, duration_s]
    for start, end in zip(boundaries, boundaries[1:]):
        section = samples[bisect_left(timestamps, start):bisect_left(timestamps, end)]
        yield {
            "start_s": start,
            "end_s": end,
            "samples": len(section),
            "mean_game_probability": round(sum(item[1] for item in section) / len(section), 4) if section else "",
            "other_samples": sum(item[2] for item in section),
            "review_at_s": " ".join(f"{t:g}" for t, prob, other in section if prob < confidence or other),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    suggest = commands.add_parser("suggest", help="Write candidate boundaries and optional model scores")
    suggest.add_argument("video", type=Path)
    suggest.add_argument("--output", required=True, type=Path, help="New CSV file for review")
    review = commands.add_parser("review", help="Review and label scenes in a local browser")
    review.add_argument("video", type=Path)
    review.add_argument("--game", choices=GAMES, required=True, help="Game shown in the recording")
    suggest.add_argument("--game", choices=GAMES, help="Expected game for the model hints")
    for command in (suggest, review):
        command.add_argument("--threshold", type=float, default=10, help="FFmpeg hard-cut threshold (0 to 100)")
        command.add_argument("--model-run", type=Path, help="Optional saved CNN run folder for review hints")
        command.add_argument("--confidence", type=float, default=0.55, help="Flag samples below this game probability")
        command.add_argument("--recipe", type=Path, default=Path("config/recipe.json"))
    review.add_argument("--no-browser", action="store_true", help="Print the localhost URL without opening it")
    confirm = commands.add_parser("confirm", help="Save explicitly reviewed gameplay time ranges")
    confirm.add_argument("video", type=Path)
    confirm.add_argument("--keep", required=True, action="append", nargs=2, metavar=("START", "END"))
    confirm.add_argument("--replace", action="store_true", help="Replace an existing scene review")
    args = parser.parse_args(argv)
    try:
        if not args.video.is_file():
            raise ValueError("provide a readable local video file")
        tools = find_tools()
        info = probe_file(args.video, tools)
        if not math.isfinite(info.duration_s) or info.duration_s <= 0:
            raise ValueError("could not determine the recording duration")
        if args.command == "confirm":
            target = review_path(args.video)
            if target.exists() and not args.replace:
                raise ValueError("scene review already exists; use --replace to revise it")
            ranges = validate_ranges([[parse_time(t) for t in pair] for pair in args.keep], info.duration_s)
            save_review(target, sha256_file(args.video), ranges, args.replace)
        else:
            if args.command == "suggest" and bool(args.model_run) != bool(args.game):
                raise ValueError("--model-run and --game must be used together")
            if not 0 <= args.threshold <= 100 or not 0 <= args.confidence <= 1:
                raise ValueError("threshold must be 0 to 100 and confidence must be 0 to 1")
            if args.command == "review":
                from game_frame_classifier.scene_review_server import run_review

                return run_review(args, tools, info)
            target = args.output
            if target.exists():
                raise ValueError("proposal file already exists; choose a new output file")
            cuts = suggest_cuts(tools, args.video, info, args.threshold)
            samples = (
                model_samples(tools, args.video, info, args.model_run, args.game, args.recipe)
                if args.model_run else []
            )
            with target.open("x", newline="", encoding="utf-8") as stream:
                writer = csv.DictWriter(stream, fieldnames=REVIEW_FIELDS)
                writer.writeheader()
                writer.writerows(proposal_rows(cuts, info.duration_s, samples, args.confidence))
        print(f"wrote {target}")
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError, ValueError, OverflowError) as exc:
        print(f"gfc-split-scenes: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
