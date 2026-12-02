"""Review a saved shortlist together, then run its downloads serially."""

from __future__ import annotations

import csv
import json
import random
import re
import time
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from secrets import token_hex

from game_frame_classifier.sourcing.labels import CLASSES, DISPLAY_NAMES, normalize_handle

from .channel import _channel_meta, ytdlp_flat_list
from .download import LOG_NAME, RateLimited, Summary
from .preview import PreviewSection, run_batch_preview
from .sample import (
    DEFAULT_MAX_TIME_H,
    DEFAULT_RECENCY_BIAS,
    PLAYER_ALIAS,
    PLAYER_SOURCE_PREFIX,
    _ok_sources_for_channel,
    is_channel_url,
    plan_sample,
    run_sample,
)
from .users import load_users


@dataclass
class QueuedChannel:
    url: str
    entries: list[dict]
    seed: int
    section: PreviewSection


def saved_player_aliases(fetch_log: Path) -> list[str]:
    if not fetch_log.is_file():
        return []
    with fetch_log.open(encoding="utf-8", newline="") as stream:
        sources = {(row.get("source") or "") for row in csv.DictReader(stream)
                   if row.get("status") == "ok"}
    aliases = (source.removeprefix(PLAYER_SOURCE_PREFIX) for source in sources
               if source.startswith(PLAYER_SOURCE_PREFIX))
    return sorted(alias for alias in aliases if PLAYER_ALIAS.fullmatch(alias))


def run_channel_queue(
    state_path: Path,
    *,
    data_root: Path,
    users_path: Path,
    pause_s: float = 3.0,
    lister=ytdlp_flat_list,
    preview=run_batch_preview,
    sample=run_sample,
    sleep=time.sleep,
) -> tuple[int, Summary]:
    """Collect one approval across channels; stop the serial queue on rate limit."""
    totals = Summary()
    try:
        state = json.loads(state_path.read_text(encoding="utf-8-sig"))
        if not isinstance(state, dict) or any(not isinstance(row, dict) for row in state.values()):
            raise ValueError("Expected saved channel shortlist choices.")
    except (OSError, ValueError) as exc:
        print(f"error: could not read channel queue: {exc}", flush=True)
        return 2, totals

    approved = [(url, row) for url, row in state.items()
                if row.get("channel_status") not in ("archived", "disabled")
                and any(row.get(g) == "use" for g in CLASSES)]
    if not approved:
        print("No channels marked Use.", flush=True)
        return 0, totals
    if any(not is_channel_url(url) for url, _ in approved):
        print("error: every approved entry must be a supported uploader URL", flush=True)
        return 2, totals

    users = load_users(users_path)
    fetch_log = data_root / "incoming_clips" / LOG_NAME
    batch_id = f"{date.today().isoformat()}_{token_hex(6)}"
    queued: list[QueuedChannel] = []
    channel_ids: set[str] = set()
    had_errors = False
    for index, (url, row) in enumerate(approved):
        if index and pause_s > 0:
            sleep(pause_s)
        print(f"Listing approved channel {index + 1}/{len(approved)}...", flush=True)
        try:
            entries = lister(url)
        except Exception as exc:  # Extractor exceptions surface as an exit code.
            if isinstance(exc, RateLimited) or re.search(
                r"HTTP (?:error |status )?429\b|429 Too Many Requests", str(exc), re.IGNORECASE,
            ):
                print("Channel queue stopped: the source rate-limited listing.", flush=True)
                return 3, totals
            print(f"Could not list approved channel {index + 1}: {exc}", flush=True)
            had_errors = True
            continue
        channel_id, name, handle = _channel_meta(entries, url)
        if not channel_id:
            print(f"Could not determine the channel id for entry {index + 1}.", flush=True)
            had_errors = True
            continue
        if channel_id in channel_ids:
            continue
        channel_ids.add(channel_id)
        uploader_id = f"yt:{channel_id}"
        if users.get(uploader_id, {}).get("allowed", "").strip().lower() == "no":
            print(f"Skipping blocked uploader: {name or handle or channel_id}", flush=True)
            continue
        budget_h = None if row.get("uncapped") is True else DEFAULT_MAX_TIME_H
        seed = random.SystemRandom().randint(0, 2**31 - 1)
        plan = plan_sample(
            entries, held={}, mode="new", max_time_h=budget_h,
            bias=DEFAULT_RECENCY_BIAS, seed=seed,
            ok_ids=set(_ok_sources_for_channel(fetch_log, uploader_id)),
            review_all=True,
        )
        if not plan.preview_pool:
            print(f"No new videos: {name or handle or channel_id}", flush=True)
            continue
        games = [DISPLAY_NAMES[g] for g in CLASSES if row.get(g) == "use"]
        section = PreviewSection(
            channel_id, name or handle or channel_id, games, budget_h, plan.preview_pool,
        )
        queued.append(QueuedChannel(url, entries, seed, section))

    if not queued:
        print("No channels with videos available to review.", flush=True)
        return int(had_errors), totals
    choices = preview([item.section for item in queued], aliases=saved_player_aliases(fetch_log))
    submitted = [item for item in queued if choices.get(item.section.key)]
    selected_count = sum(len(choices[item.section.key]) for item in submitted)
    print(f"Batch submitted: {selected_count} videos selected across {len(submitted)} channels.", flush=True)
    # Persist before any download so a killed run can resume without re-picking.
    if submitted:
        receipt_items = []
        for item in submitted:
            section = item.section
            selection = choices[section.key]
            by_id = {c.video_id: c for c in section.candidates}
            for vid, alias in selection.items():
                cand = by_id.get(vid)
                receipt_items.append({
                    "channel_url": item.url,
                    "channel_key": section.key,
                    "channel_name": section.name,
                    "clip_id": vid,
                    "url": cand.url if cand else f"https://www.youtube.com/watch?v={vid}",
                    "alias": alias,
                    "budget_h": section.budget_h,
                    "game": (section.games[0] if section.games else ""),
                })
        receipt_dir = data_root / "clip_links"
        receipt_dir.mkdir(parents=True, exist_ok=True)
        receipt = receipt_dir / f"{batch_id}_selections.json"
        receipt.write_text(
            json.dumps({
                "utc": datetime.now().isoformat(timespec="seconds"),
                "batch_id": batch_id,
                "selected_count": selected_count,
                "items": receipt_items,
            }, indent=2),
            encoding="utf-8",
        )
        print(f"Wrote selection receipt {receipt}", flush=True)
    for index, item in enumerate(submitted, 1):
        if index > 1 and pause_s > 0:
            sleep(pause_s)
        section = item.section
        print(f"Downloading channel {index}/{len(submitted)}: {section.name}", flush=True)
        selection = choices[section.key]
        name = normalize_handle(section.name) or "channel"
        out = data_root / "clip_links" / f"{batch_id}_{index:02d}_{name}_sample.txt"
        code, result = sample(
            item.url, max_time_h=section.budget_h, seed=item.seed, pause_s=pause_s,
            data_root=data_root, users_path=users_path, out=out,
            lister=lambda _url: item.entries,
            preview_fn=lambda _pool: list(selection),
            player_preview_fn=lambda _pool: selection,
            review_all=True,
        )
        if result is not None:
            totals.by_status.update(result.by_status)
            totals.by_game.update(result.by_game)
            totals.by_source.update(result.by_source)
            totals.unlabelled += result.unlabelled
        if code == 3 or (result is not None and result.rate_limited):
            totals.rate_limited = True
            print("Channel queue stopped: the source rate-limited downloading.", flush=True)
            return 3, totals
        had_errors = had_errors or code != 0
    return int(had_errors), totals
