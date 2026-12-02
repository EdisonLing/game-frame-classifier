"""System and parity tests for gfc-make-sources."""

from __future__ import annotations

import csv
import json
import shutil
from pathlib import Path

from game_frame_classifier.dataset_splitter import run_split
from game_frame_classifier.derive_frames import main as derive_main
from game_frame_classifier.frame_cleaner import clean_slots_table
from game_frame_classifier.clip_sorter.apply import plan, run
from game_frame_classifier.clip_sorter.scan import scan
from game_frame_classifier.clip_sorter.store import append
from game_frame_classifier.frame_export import cli as frame_export_cli
from game_frame_classifier.frame_export import paths as frame_export_paths
from game_frame_classifier.ingest_pack import main as ingest_main
from game_frame_classifier.make_sources import MIXED_SKIP_DETAIL, main
from game_frame_classifier.scene_splitter import LABELED_SCHEMA, main as scenes_main, review_path, save_review_payload
from game_frame_classifier.sourcing.ffbin import find_tools, run_capture
from game_frame_classifier.sourcing.hashing import sha256_file
from game_frame_classifier.sourcing.recipe import load_recipe
from tests.helpers.ffmpeg_fixtures import make_testsrc_video
from tests.helpers.make_sources_fixtures import RECIPE, ROOT, data_tree, make_raw_clip, requires_ffmpeg
from tests.helpers.splitter_fixtures import write_split_config

USER = {
    "schema": "gfc.user/1",
    "contributor_id": "00000000-0000-4000-8000-000000000001",
    "handle": "tester",
    "consent_data_use": True,
    "consent_public_examples": False,
    "consent_utc": "2026-01-01T00:00:00Z",
    "last_game": "",
    "frame_mode_override": None,
}


def _image_sha_list(clip_dir: Path) -> list[str]:
    paths = sorted(p for p in clip_dir.rglob("*.jpg") if p.is_file())
    return [sha256_file(p) for p in paths]


def _tree_snapshot(root: Path) -> dict[str, tuple[int, int]]:
    if not root.exists():
        return {}
    return {
        p.relative_to(root).as_posix(): (p.stat().st_size, p.stat().st_mtime_ns)
        for p in root.rglob("*")
        if p.is_file()
    }


@requires_ffmpeg
def test_mixed_video_needs_confirmed_ranges_and_preserves_clip_buckets(tmp_path):
    data_root, source_dir = data_tree(tmp_path)
    source = source_dir / "broadcast.mp4"
    tools = find_tools()
    video = run_capture([
        tools.ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=black:s=320x180:r=25:d=4",
        "-f", "lavfi", "-i", "color=white:s=320x180:r=25:d=8",
        "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0", "-c:v", "libx264", source,
    ])
    assert video.returncode == 0, video.stderr
    (source_dir / "content_types.csv").write_text(
        'file,content_type,content_type_origin\nbroadcast.mp4,"esports_vod,mixed",sorter\n',
        encoding="utf-8",
    )
    proposals = tmp_path / "suggestions.csv"
    assert scenes_main(["suggest", str(source), "--output", str(proposals)]) == 0
    assert "4.0,12.0" in proposals.read_text(encoding="utf-8")
    args = ["--data-root", str(data_root), "--recipe", str(RECIPE), "--cpu"]
    assert main(args) == 0
    assert not (data_root / "frame_sources" / "Valorant").exists()
    assert scenes_main(["confirm", str(source), "--keep", "0:04", "10"]) == 0
    assert scenes_main(["confirm", str(source), "--keep", "0", "10"]) == 1
    assert main(args) == 0
    key = "c" + sha256_file(source)[:12]
    clip = data_root / "frame_sources" / "Valorant" / "tester" / key
    metadata = json.loads((clip / "clip.json").read_text(encoding="utf-8"))
    assert metadata["scene_ranges_s"] == [[4, 10]]
    assert metadata["content_type"] == "esports_vod"
    assert {image.name for image in clip.rglob("*.jpg")} == {
        f"{key}_full_b000001.jpg", f"{key}_crf45_b000001.jpg",
    }
    assert main(args) == 0
    assert scenes_main(["confirm", str(source), "--keep", "0", "10", "--replace"]) == 0
    assert main(args) == 1
    assert len(list(clip.rglob("*.jpg"))) == 2


@requires_ffmpeg
def test_labeled_broadcast_keeps_both_classes_in_one_split(tmp_path):
    data_root, source_dir = data_tree(tmp_path)
    source = make_raw_clip(source_dir, "broadcast.mp4", duration_s=18.0)
    sha = sha256_file(source)
    key = "c" + sha[:12]
    payload = dict(schema=LABELED_SCHEMA, clip_sha256=sha, game="Valorant",
                   keep_ranges_s=[[0, 8]], other_ranges_s=[[9, 14]])
    save_review_payload(review_path(source), payload, replace=False)
    args = ["--data-root", str(data_root), "--recipe", str(RECIPE)]
    assert main([*args, "--cpu"]) == 0
    assert derive_main(args) == 0
    manifests = data_root / "manifests"
    clean_slots_table(manifests / "slots.csv", black_mean_max=0, blur_variance_min=0, phash_max_distance=0)
    config = write_split_config(tmp_path / "split.json", holdout_other=["broadcast_non_game"])
    run_split(data_root, config)
    with (manifests / "splits" / "v1" / "test_source.csv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert {(row["bucket"], row["game"], row["other_name"]) for row in rows} == {
        ("0", "Valorant", ""), ("1", "Valorant", ""), ("2", "Other", "broadcast_non_game"),
    }
    assert {row["clip_key"] for row in rows} == {key}
    assert len({row["session"] for row in rows}) == 1
    assert {row["label"] for row in rows} == {"0", "6"}
    payload.update(keep_ranges_s=[], other_ranges_s=[[4, 14]])
    save_review_payload(review_path(source), payload, replace=True)
    assert main([*args, "--cpu"]) == 1
    assert main([*args, "--cpu", "--rebuild", key]) == 0
    assert derive_main(args) == 0
    with (manifests / "slots.csv").open(encoding="utf-8", newline="") as stream:
        assert {row["game"] for row in csv.DictReader(stream)} == {"Other"}


@requires_ffmpeg
def test_two_clips_then_rerun_rebuild_dry_run(tmp_path):
    data_root, source_dir = data_tree(tmp_path)
    make_raw_clip(source_dir, "one.mp4", duration_s=12.0)
    make_raw_clip(source_dir / "nested", "two.mp4", duration_s=7.0)

    assert main(["--data-root", str(data_root), "--recipe", str(RECIPE)]) == 0

    fs = data_root / "frame_sources"
    clip_dirs = sorted((fs / "Valorant" / "tester").glob("c*"))
    assert len(clip_dirs) == 2
    for clip_dir in clip_dirs:
        assert (clip_dir / "clip.json").is_file()
        assert (clip_dir / "full").is_dir()
        assert (clip_dir / "crf45").is_dir()
        full = list((clip_dir / "full").glob("*.jpg"))
        crf = list((clip_dir / "crf45").glob("*.jpg"))
        assert full and crf and len(full) == len(crf)
        for jpg in full + crf:
            assert jpg.name.startswith(clip_dir.name + "_")
            assert "_b" in jpg.name
        clip = json.loads((clip_dir / "clip.json").read_text(encoding="utf-8"))
        assert clip["status"] == "ok"
        assert clip["slots"] == clip["expected_slots"] >= 1
        assert clip["original_relpath"] in ("one.mp4", "nested/two.mp4")

    index = json.loads((fs / "_index" / "by_sha256.json").read_text(encoding="utf-8"))
    assert len(index) == 2
    for sha, rec in index.items():
        assert rec["clip_key"] == "c" + sha[:12]
        assert rec["pack_id"].startswith("personal:")
        assert rec["game"] == "Valorant"
        assert rec["source"] == "tester"
        assert rec["rel_dir"] == f"Valorant/tester/{rec['clip_key']}"

    personal_runs = sorted((fs / "_personal").iterdir())
    assert len(personal_runs) == 1
    run_dir = personal_runs[0]
    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema"] == "gfc.personal_run/1"
    assert manifest["input"]["clips_ok"] == 2
    assert manifest["output"]["tiers"] == ["full", "crf45"]
    assert manifest["output"]["frame_mode"] == "native"
    assert (run_dir / "clips.json").is_file()
    assert (run_dir / "frames.json").is_file()
    frames = json.loads((run_dir / "frames.json").read_text(encoding="utf-8"))
    assert frames and all(not f["rel_path"].startswith("/") for f in frames)
    assert all(f["rel_path"].startswith("Valorant/tester/") for f in frames)

    before = _tree_snapshot(fs / "Valorant")
    index_before = (fs / "_index" / "by_sha256.json").read_text(encoding="utf-8")
    assert main(["--data-root", str(data_root), "--recipe", str(RECIPE)]) == 0
    assert _tree_snapshot(fs / "Valorant") == before
    assert (fs / "_index" / "by_sha256.json").read_text(encoding="utf-8") == index_before
    assert len(list((fs / "_personal").iterdir())) == 2
    second_manifest = json.loads(
        sorted((fs / "_personal").glob("*/run_manifest.json"))[-1].read_text(encoding="utf-8")
    )
    assert second_manifest["input"]["clips_ok"] == 0
    assert second_manifest["input"]["clips_skipped_existing"] == 2

    target = clip_dirs[0]
    clip_key = target.name
    old_hashes = _image_sha_list(target)
    assert main([
        "--data-root", str(data_root), "--recipe", str(RECIPE), "--rebuild", clip_key,
    ]) == 0
    assert target.is_dir()
    new_hashes = _image_sha_list(target)
    assert new_hashes == old_hashes
    rebuilt_index = json.loads((fs / "_index" / "by_sha256.json").read_text(encoding="utf-8"))
    assert any(rec["clip_key"] == clip_key for rec in rebuilt_index.values())

    snap = _tree_snapshot(fs)
    assert main([
        "--data-root", str(data_root), "--recipe", str(RECIPE), "--dry-run",
    ]) == 0
    assert _tree_snapshot(fs) == snap


@requires_ffmpeg
def test_dry_run_leaves_tree_unchanged(tmp_path):
    data_root, source_dir = data_tree(tmp_path)
    make_raw_clip(source_dir, "only.mp4", duration_s=6.0)
    fs = data_root / "frame_sources"
    before = _tree_snapshot(data_root)
    assert main(["--data-root", str(data_root), "--recipe", str(RECIPE), "--dry-run"]) == 0
    assert _tree_snapshot(data_root) == before
    assert not fs.exists()


@requires_ffmpeg
def test_parity_with_frame_export_and_ingest(tmp_path, monkeypatch):
    """Same clip via Frame Export Kit + ingest vs make-sources → identical image digests."""
    video_src = tmp_path / "shared"
    video_src.mkdir()
    make_raw_clip(video_src, "match.mp4", duration_s=12.0, width=320, height=180)

    # Path A: frame-export → zip → ingest
    home = tmp_path / "tool"
    (home / "config").mkdir(parents=True)
    shutil.copyfile(ROOT / "config" / "recipe.json", home / "config" / "recipe.json")
    (home / "config" / "user.json").write_text(json.dumps(USER), encoding="utf-8")
    monkeypatch.setattr(frame_export_paths, "app_home", lambda: home)
    export_clips = tmp_path / "export_clips"
    export_clips.mkdir()
    shutil.copyfile(video_src / "match.mp4", export_clips / "match.mp4")
    assert frame_export_cli.main([
        str(export_clips), "--yes", "--game", "Valorant", "--no-open", "--budget-hours", "0", "--cpu",
    ]) == 0
    zips = sorted((home / "output").glob("GFC_Valorant_tester_*.zip"))
    assert len(zips) == 1
    ingest_root = tmp_path / "ingest_data"
    assert ingest_main([
        str(zips[0]), "--data-root", str(ingest_root), "--recipe", str(RECIPE),
    ]) == 0
    ingest_clips = list((ingest_root / "frame_sources" / "Valorant" / "contributor_tester").glob("c*"))
    assert len(ingest_clips) == 1
    ingest_hashes = _image_sha_list(ingest_clips[0])
    assert ingest_hashes

    # Path B: make-sources
    personal_root, source_dir = data_tree(tmp_path / "personal")
    shutil.copyfile(video_src / "match.mp4", source_dir / "match.mp4")
    assert main(["--data-root", str(personal_root), "--recipe", str(RECIPE), "--cpu"]) == 0
    personal_clips = list((personal_root / "frame_sources" / "Valorant" / "tester").glob("c*"))
    assert len(personal_clips) == 1
    personal_hashes = _image_sha_list(personal_clips[0])

    assert personal_clips[0].name == ingest_clips[0].name
    assert personal_hashes == ingest_hashes


@requires_ffmpeg
def test_cpu_run_records_encoder_per_frame_and_clip(tmp_path):
    data_root, source_dir = data_tree(tmp_path)
    make_raw_clip(source_dir, "one.mp4", duration_s=12.0, width=320, height=180)
    assert main(["--data-root", str(data_root), "--recipe", str(RECIPE), "--cpu"]) == 0
    fs = data_root / "frame_sources"
    run_dir = next((fs / "_personal").iterdir())
    frames = json.loads((run_dir / "frames.json").read_text(encoding="utf-8"))
    low = [f for f in frames if f["tier"] != "full"]
    full = [f for f in frames if f["tier"] == "full"]
    assert low and all(f["encoder"] == "libx264" and f["encoder_rc"] == "crf45" for f in low)
    assert full and all(f["encoder"] == "" and f["encoder_rc"] == "" for f in full)
    clip = json.loads(next((fs / "Valorant" / "tester").glob("c*/clip.json")).read_text(encoding="utf-8"))
    assert clip["low_encoder"] == "libx264" and clip["gpu_fallback"] == ""
    manifest = json.loads((run_dir / "run_manifest.json").read_text(encoding="utf-8"))
    assert manifest["encoder"]["requested"] == "cpu"
    assert manifest["encoder"]["clips_cpu"] == 1


@requires_ffmpeg
def test_budget_hours_spreads_days_and_tops_up(tmp_path):
    data_root, source_dir = data_tree(tmp_path)
    for name in ("a_2026.01.01-10.00.mp4", "b_2026.01.01-11.00.mp4", "c_2026.01.02-10.00.mp4"):
        make_raw_clip(source_dir, name, duration_s=12.0)
    base = ["--data-root", str(data_root), "--recipe", str(RECIPE), "--cpu"]
    clips = data_root / "frame_sources" / "Valorant" / "tester"

    assert main(base + ["--budget-hours", str(25 / 3600)]) == 0
    first = sorted(json.loads((d / "clip.json").read_text(encoding="utf-8"))["original_relpath"] for d in clips.glob("c*"))
    assert len(first) == 2 and "c_2026.01.02-10.00.mp4" in first

    assert main(base + ["--budget-hours", str(25 / 3600)]) == 0
    assert len(list(clips.glob("c*"))) == 2

    assert main(base + ["--budget-hours", str(40 / 3600)]) == 0
    assert len(list(clips.glob("c*"))) == 3
    assert main(base + ["--budget-hours", "0"]) == 2


@requires_ffmpeg
def test_sorter_mixed_apply_then_make_sources_skips(tmp_path):
    """Label+mixed apply shelves into raw; make-sources must not extract it."""
    inbox = tmp_path / "inbox"
    data_root = tmp_path / "data"
    session = data_root / "sorting" / "mixed_gate"
    make_testsrc_video(inbox / "clip.mp4", duration_s=6.0)
    tools = find_tools()
    recipe = load_recipe(RECIPE)
    clips = scan(inbox, recipe, tools, {}, source="tester")
    qid = clips[0].quick_id
    append(session, qid, "clip.mp4", "content", content_type="mixed")
    append(session, qid, "clip.mp4", "label", game="Valorant")
    report = run(plan(session, inbox, clips, "tester", data_root), dry_run=False)
    assert report["counts"]["copied"] == 1
    raw = data_root / "raw" / "Valorant" / "tester" / "clip.mp4"
    assert raw.is_file()
    assert "mixed" in (raw.parent / "content_types.csv").read_text(encoding="utf-8")

    assert main(["--data-root", str(data_root), "--recipe", str(RECIPE), "--cpu"]) == 0
    assert not (data_root / "frame_sources" / "Valorant" / "tester").exists()
    rows = json.loads(
        next((data_root / "frame_sources" / "_personal").glob("*/clips.json")).read_text(encoding="utf-8")
    )
    by_name = {r["original_relpath"]: r for r in rows}
    assert by_name["clip.mp4"]["status"] == "skipped"
    assert by_name["clip.mp4"]["status_detail"] == MIXED_SKIP_DETAIL
    manifest = json.loads(
        next((data_root / "frame_sources" / "_personal").glob("*/run_manifest.json")).read_text(
            encoding="utf-8"
        )
    )
    assert manifest["input"]["clips_ok"] == 0
