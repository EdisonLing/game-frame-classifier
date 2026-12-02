"""Review explicit YouTube video links and playlists without sampling the uploader."""

from __future__ import annotations

import json
import math
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from .batch import saved_player_aliases
from .channel import ytdlp_flat_list
from .download import RateLimited, Summary, run, ytdlp_download, ytdlp_metadata
from .links import LinkEntry, parse_game_field, parse_link
from .preview import PreviewSection, run_batch_preview
from .sample import (
    DEFAULT_MAX_TIME_H, SampleCandidate, candidates_from_entries, fill_to_budget,
)

PAGE_SIZE = 24


def playlist_pages(url):
    """Keep the lazy playlist iterator open while the operator reviews it."""
    import yt_dlp

    with yt_dlp.YoutubeDL({"extract_flat": "in_playlist", "lazy_playlist": True, "quiet": True}) as ydl:
        info = ydl.extract_info(url, download=False) or {}
        entries = iter(info.get("entries") or ())
        while True:
            page = []
            for _ in range(PAGE_SIZE):
                try:
                    entry = next(entries)
                except StopIteration:
                    break
                if isinstance(entry, dict):
                    page.append(entry)
            if not page:
                return
            yield page


def _sections(links, game, budget_h, metadata, list_playlist, pause=lambda: None) -> list[PreviewSection]:
    direct = {}
    playlists = {}
    for link in links:
        link = link.strip()
        if not link or link.startswith("#"):
            continue
        location = urlparse(link)
        info = parse_link(link)
        if info.site != "youtube":
            raise ValueError("Video review requires a supported link.")
        playlist_id = parse_qs(location.query).get("list", [""])[0]
        if playlist_id:
            playlists[playlist_id] = f"https://www.youtube.com/playlist?{urlencode({'list': playlist_id})}"
        elif info.clip_id:
            direct[info.clip_id] = f"https://www.youtube.com/watch?v={info.clip_id}"
        else:
            raise ValueError("Provide a supported video or playlist link.")

    sections = []
    direct_groups = {}
    for rank, (vid, url) in enumerate(direct.items()):
        if rank:
            pause()
        try:
            info = metadata(url)
            info = {**info, "id": vid}
        except Exception as exc:
            if _access_challenge(exc):
                raise RateLimited("The source requested sign-in or rate-limited metadata.") from exc
            print(f"Could not read metadata for link {rank + 1}: {exc}", flush=True)
            info = {"id": vid, "title": f"Link {rank + 1} · metadata unavailable"}
        item = candidates_from_entries([info])
        if item:
            uploader_id = str(info.get("channel_id") or info.get("uploader_id") or "")
            group = uploader_id or f"unknown-{vid}"
            display = str(info.get("channel") or info.get("uploader") or f"Video {rank + 1}")
            if group not in direct_groups:
                direct_groups[group] = (display, [])
            direct_groups[group][1].extend(item)
    for index, (display, candidates) in enumerate(direct_groups.values(), 1):
        sections.append(PreviewSection(f"links-{index}", display, [game], budget_h, candidates, True, True))
    seen = set(direct)
    for index, url in enumerate(playlists.values(), 1):
        if direct or index > 1:
            pause()
        try:
            pages = iter(list_playlist(url))
            first = next(pages, [])
            if isinstance(first, dict):
                first = [first, *pages]
                pages = iter(())
            candidates = candidates_from_entries(first, exclude_ids=seen)
        except Exception as exc:
            if _access_challenge(exc):
                raise RateLimited("The source requested sign-in or rate-limited playlist listing.") from exc
            print(f"Could not list playlist {index}: {exc}", flush=True)
            continue
        if candidates:
            section = PreviewSection(f"playlist-{index}", f"Playlist {index}", [game], budget_h, candidates, True, True)
            def more(section=section, pages=pages, seen=seen):
                try:
                    page = next(pages)
                except StopIteration:
                    section.load_more = None
                    return []
                result = candidates_from_entries(page, exclude_ids=seen)
                seen.update(c.video_id for c in result)
                return result
            section.load_more = more
            sections.append(section)
            seen.update(c.video_id for c in candidates)
    return sections


def _access_challenge(exc: Exception) -> bool:
    message = str(exc).lower()
    return "not a bot" in message or "http error 429" in message


def run_link_review(
    links_path: Path, *, game: str, data_root: Path, users_path: Path,
    budget_h: float = DEFAULT_MAX_TIME_H, pause_s: float = 3.0,
    metadata=ytdlp_metadata, list_playlist=playlist_pages, preview=run_batch_preview,
) -> tuple[int, Summary]:
    try:
        game, other_name = parse_game_field(game)
        if not game or not math.isfinite(budget_h) or budget_h <= 0:
            raise ValueError("Video review requires a game and a positive download budget.")
        links = links_path.read_text(encoding="utf-8-sig").splitlines()
        sections = _sections(
            links, game.replace("_", " "), budget_h, metadata, list_playlist,
            pause=lambda: time.sleep(max(0.0, pause_s)),
        )
    except RateLimited as exc:
        print(f"Review stopped: {exc}", flush=True)
        return 3, Summary(rate_limited=True)
    except (OSError, ValueError) as exc:
        print(f"Cannot prepare video review: {exc}", flush=True)
        return 2, Summary()
    if not sections:
        print("No videos to review.", flush=True)
        return 0, Summary()
    incoming = data_root / "incoming_clips"
    choices = preview(sections, aliases=saved_player_aliases(incoming / "fetch_log.csv"))
    selected = []
    jobs = []
    for section in sections:
        aliases = choices.get(section.key, {})
        videos = [c for c in section.candidates if c.video_id in aliases]
        selected.extend({"url": c.url, "alias": aliases[c.video_id], "budget_h": section.budget_h} for c in videos)
        if section.budget_h is not None:
            known = [c for c in videos if c.duration_s > 0]
            if len(known) < len(videos):
                print(f"{section.name}: skipped {len(videos) - len(known)} selections with unknown duration.", flush=True)
            videos, _ = fill_to_budget(known, accrued_s=0, target_s=section.budget_h * 3600)
        jobs.extend((c, aliases[c.video_id], section.budget_h) for c in videos)
    if selected:
        receipt = links_path.with_name(f"{links_path.stem}-selections-{datetime.now():%Y%m%d-%H%M%S-%f}.json")
        with receipt.open("x", encoding="utf-8") as stream:
            json.dump(selected, stream, indent=2)
        print(f"Submitted {len(selected)} videos; {len(jobs)} fit the selected budgets.", flush=True)
    if not jobs:
        return 0, Summary()

    def download(url, out_dir, temp_name, **kwargs):
        try:
            return ytdlp_download(url, out_dir, temp_name, **kwargs)
        except Exception as exc:
            if _access_challenge(exc):
                raise RateLimited("The source requested sign-in or rate-limited downloading.") from exc
            raise

    summary = Summary()
    for c, alias, budget_h in jobs:
        source_name = None
        players = ""
        players_by_url = {}
        # Uncapped blank alias → Multi-source. Non-blank → one player. Capped blanks → no attribution.
        if isinstance(alias, str) and (alias.strip() or budget_h is None):
            from .sample import attributed_source
            source_name, player_list = attributed_source(c.video_id, alias)
            players = ",".join(player_list)
            players_by_url = {c.url: players}
        result = run(
            [LinkEntry(url=c.url, game=game, other_name=other_name)], incoming,
            source_override=source_name,
            source_by_url={c.url: source_name} if source_name else {},
            players_by_url=players_by_url or None,
            users_path=users_path, downloader=download, max_minutes=None, pause_s=pause_s,
        )
        summary.by_status.update(result.by_status)
        summary.by_game.update(result.by_game)
        summary.by_source.update(result.by_source)
        summary.unlabelled += result.unlabelled
        summary.rate_limited = result.rate_limited
        if result.rate_limited:
            break
        time.sleep(max(0.0, pause_s))
    return summary.exit_code, summary
