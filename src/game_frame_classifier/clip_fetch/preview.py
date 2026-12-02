"""Local keep/skip preview page for channel sampling."""

from __future__ import annotations

import json
import threading
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable
from urllib.parse import urlparse

from .sample import DEFAULT_MAX_TIME_H

if TYPE_CHECKING:
    from .sample import SampleCandidate

PAGE_PATH = Path(__file__).with_name("preview.html")
BATCH_PAGE = Path(__file__).with_name("batch_preview.html")


@dataclass
class PreviewSection:
    key: str
    name: str
    games: list[str]
    budget_h: float | None
    candidates: list[SampleCandidate]
    budget_toggle: bool = False
    attribution_toggle: bool = False
    multiple_players: bool = False
    load_more: Callable[[], list[SampleCandidate]] | None = None


def thumbnail_url(video_id: str) -> str:
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def _payload(
    candidates: list[SampleCandidate], *, uncapped: bool, initially_on: bool | None = None
) -> dict[str, Any]:
    items = []
    for i, c in enumerate(candidates):
        items.append(
            {
                "i": i,
                "id": c.video_id,
                "title": c.title,
                "duration_s": c.duration_s,
                "url": c.url,
                "thumb": thumbnail_url(c.video_id),
                "on": not uncapped if initially_on is None else initially_on,
            }
        )
    return {"items": items, "uncapped": uncapped}


def run_preview(
    candidates: list[SampleCandidate],
    *,
    open_browser: bool = True,
    port: int = 0,
) -> list[str]:
    """Open the preview page; block until Enter/submit. Return kept video ids."""
    return list(_run_preview(candidates, uncapped=False, open_browser=open_browser, port=port))


def run_player_preview(candidates: list[SampleCandidate]) -> dict[str, str]:
    """Return the selected video ids and their verified player aliases."""
    return _run_preview(candidates, uncapped=True, open_browser=True, port=0)


def _run_preview(
    candidates: list[SampleCandidate], *, uncapped: bool, open_browser: bool, port: int
) -> dict[str, str]:
    if not candidates:
        return {}
    valid = {c.video_id for c in candidates}
    return _serve_preview(
        PAGE_PATH, _payload(candidates, uncapped=uncapped), len(candidates),
        lambda data: _selection(data, valid, uncapped=uncapped),
        "Select videos: one player alias each, or mark Multi-source (no aliases). Every video starts off."
        if uncapped else "Digits 1-9,0 toggle; [ ] pages; Enter submits. Toggled-off are skipped.",
        open_browser=open_browser, port=port,
    )


def _selection(data: dict, valid: set[str], *, uncapped: bool) -> dict[str, str]:
    kept = data.get("kept")
    if not isinstance(kept, list) or any(not isinstance(vid, str) for vid in kept):
        raise ValueError("Invalid video selection.")
    selected = dict.fromkeys((vid for vid in kept if vid in valid), "")
    if data.get("multi_source") is True:
        return selected
    if uncapped:
        from .sample import parse_player_aliases

        players = data.get("players")
        if not isinstance(players, dict) or selected.keys() != players.keys():
            raise ValueError("Enter a player alias or mark Multi-source for each selected video.")
        normalised: dict[str, str] = {}
        for vid, alias in players.items():
            if not isinstance(alias, str):
                raise ValueError("Enter a player alias or mark Multi-source for each selected video.")
            if not alias.strip():
                normalised[vid] = ""
                continue
            parts = parse_player_aliases(alias)
            normalised[vid] = parts[0]
        selected.update(normalised)
    return selected


def run_batch_preview(
    sections: list[PreviewSection], *, aliases: list[str] | None = None, open_browser: bool = True
) -> dict[str, dict[str, str]]:
    """Collect one explicit selection across all channel sections."""
    state: dict[str, Any] = {"sections": [], "aliases": aliases or []}
    valid = {}
    for section in sections:
        payload = _payload(section.candidates, uncapped=section.budget_h is None, initially_on=False)
        payload.update(
            key=section.key, name=section.name, games=section.games, budget_h=section.budget_h,
            budget_toggle=section.budget_toggle,
            attribution_toggle=section.attribution_toggle, multiple_players=section.multiple_players,
            has_more=section.load_more is not None,
        )
        state["sections"].append(payload)
        valid[section.key] = (
            {item["id"] for item in payload["items"]}, section, section.budget_h,
        )
    count = sum(len(section.candidates) for section in sections)

    def validate(data: dict) -> dict[str, dict[str, str]]:
        choices = data.get("sections")
        if not isinstance(choices, dict) or not choices.keys() <= valid.keys():
            raise ValueError("Invalid channel selection.")
        result = {}
        budgets = []
        for key, choice in choices.items():
            if not isinstance(choice, dict):
                raise ValueError("Invalid video selection.")
            ids, section, initial_budget = valid[key]
            if section.budget_toggle:
                uncapped = choice.get("uncapped")
                if not isinstance(uncapped, bool):
                    raise ValueError("Choose a download budget.")
                budgets.append((section, None if uncapped else initial_budget or DEFAULT_MAX_TIME_H))
            multiple = choice.get("multiple_players", section.multiple_players)
            if section.attribution_toggle and not isinstance(multiple, bool):
                raise ValueError("Choose a player attribution mode.")
            if choice.get("multi_source") is True or (
                section.attribution_toggle and multiple is True
            ):
                # Anonymous Multi-source: no player aliases.
                kept = choice.get("kept")
                if not isinstance(kept, list) or any(not isinstance(vid, str) for vid in kept):
                    raise ValueError("Invalid video selection.")
                result[key] = dict.fromkeys((vid for vid in kept if vid in ids), "")
                continue
            need_alias = (
                False if section.attribution_toggle else initial_budget is None
            )
            result[key] = _selection(choice, ids, uncapped=need_alias)
        for section, budget in budgets:
            section.budget_h = budget
        return result

    def load_page(key: str) -> dict:
        ids, section, _ = valid[key]
        if section.load_more is None:
            return {"items": [], "has_more": False}
        more = section.load_more()
        existing = {c.video_id for c in section.candidates}
        more = [c for c in more if c.video_id not in existing]
        section.candidates.extend(more)
        ids.update(c.video_id for c in more)
        payload = _payload(more, uncapped=True, initially_on=False)
        return {"items": payload["items"], "has_more": section.load_more is not None}

    return _serve_preview(
        BATCH_PAGE, state, count, validate,
        f"Review all {len(sections)} channel sections, then submit once.",
        open_browser=open_browser, port=0, load_page=load_page,
    )


def _serve_preview(
    page_path: Path, state: dict, count: int, validate: Callable[[dict], dict], instructions: str,
    *, open_browser: bool, port: int, load_page: Callable[[str], dict] | None = None,
) -> dict:
    result: dict = {}
    done = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
            return

        def _send(self, code: int, body: bytes, content_type: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, payload: Any) -> None:
            data = json.dumps(payload).encode("utf-8")
            self._send(code, data, "application/json; charset=utf-8")

        def _local_host(self) -> bool:
            port = self.server.server_port
            return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

        def do_GET(self) -> None:  # noqa: N802
            if not self._local_host():
                self._json(403, {"error": "Use the loopback preview URL."})
                return
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                body = page_path.read_bytes()
                self._send(200, body, "text/html; charset=utf-8")
                return
            if path == "/api/state":
                self._json(200, state)
                return
            if path.startswith("/api/more/") and load_page is not None:
                try:
                    with submit_lock:
                        self._json(200, load_page(path.removeprefix("/api/more/")))
                except Exception as exc:  # Surface playlist network failures in the page.
                    self._json(400, {"error": str(exc)})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._local_host() or self.headers.get_content_type() != "application/json":
                self._json(403, {"error": "Use the loopback preview page to submit."})
                return
            if urlparse(self.path).path != "/api/submit":
                self._json(404, {"error": "not found"})
                return
            if done.is_set():
                self._json(409, {"error": "Selection was already submitted."})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= 4 * 1024 * 1024:
                    raise ValueError("Invalid submission size.")
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError("Invalid selection.")
            except (ValueError, TypeError) as exc:
                self._json(400, {"error": str(exc)})
                return
            with submit_lock:
                if done.is_set():
                    self._json(409, {"error": "Selection was already submitted."})
                    return
                try:
                    selected = validate(data)
                except (ValueError, TypeError) as exc:
                    self._json(400, {"error": str(exc)})
                    return
                result.update(selected)
                self._json(200, {"ok": True})
                done.set()

    submit_lock = threading.Lock()
    httpd: ThreadingHTTPServer | None = None
    if port == 0:
        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    else:
        for candidate in range(port, port + 50):
            try:
                httpd = ThreadingHTTPServer(("127.0.0.1", candidate), Handler)
                break
            except OSError:
                continue
        if httpd is None:
            raise OSError(f"no free port near {port}")

    bound = httpd.server_address[1]
    url = f"http://127.0.0.1:{bound}/"
    print(f"sample preview: {url}  ({count} videos)", flush=True)
    print(f"  {instructions}", flush=True)
    if open_browser:
        webbrowser.open(url)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    done.wait()
    # Shut down from this thread after submit; avoid server_close racing select (WinError 10038).
    httpd.shutdown()
    thread.join(timeout=5.0)
    try:
        httpd.server_close()
    except OSError:
        pass
    return result
