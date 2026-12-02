"""Local channel inventory policy for future dataset splits."""

import csv
import json
from pathlib import Path

from .sourcing.labels import normalize_handle


def disabled_clip_hashes(data_root: Path) -> set[str]:
    state_path = data_root.parent / "docs" / "local" / "channel-shortlist-state.json"
    log_path = data_root / "incoming_clips" / "fetch_log.csv"
    if not state_path.is_file() or not log_path.is_file():
        return set()
    state = json.loads(state_path.read_text(encoding="utf-8-sig"))
    disabled = [url.rstrip("/") for url, row in state.items()
                if row.get("channel_status") == "disabled"]
    if not disabled:
        return set()
    ids = {f"yt:{url.rsplit('/', 1)[-1]}" for url in disabled if "/channel/" in url}
    handles = {normalize_handle(url.rsplit("/@", 1)[-1]) for url in disabled if "/@" in url}
    with log_path.open(encoding="utf-8-sig", newline="") as stream:
        rows = [row for row in csv.DictReader(stream)
                if row.get("status") == "ok" and row.get("site") == "youtube"]
    if handles:
        matches = {handle: set() for handle in handles}
        for row in rows:
            name = normalize_handle(row.get("uploader") or "")
            source = (row.get("source") or "").removeprefix("yt_")
            for handle in {name, source} & handles:
                if row.get("uploader_id"):
                    matches[handle].add(row["uploader_id"])
        ambiguous = [handle for handle, found in matches.items() if len(found) != 1]
        if ambiguous:
            raise ValueError("Cannot resolve a disabled channel handle to one uploader. Use its /channel/ URL in the shortlist.")
        ids.update(next(iter(found)) for found in matches.values())
    return {row["sha256"] for row in rows if row.get("uploader_id") in ids and row.get("sha256")}
