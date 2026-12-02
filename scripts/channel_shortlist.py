"""Review the private acquisition shortlist at http://127.0.0.1:8770/."""

from __future__ import annotations

import argparse
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from secrets import token_urlsafe
from tempfile import NamedTemporaryFile
from urllib.parse import urlparse

from game_frame_classifier.sourcing.labels import CLASSES, DISPLAY_NAMES, normalize_handle
from game_frame_classifier.clip_fetch.users import load_users

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / "docs" / "local"
CHANNEL_PATH = re.compile(r"/(?:channel/UC[A-Za-z0-9_-]{22}|@[\w.-]+)/?(?:videos/?)?")
MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\((https://[^)]+)\)")
STATUSES = ("review", "use", "skip", "collected")
CHANNEL_STATUSES = ("new", "in_use", "archived", "disabled")


def channel_url(url: str) -> str | None:
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.netloc not in ("youtube.com", "www.youtube.com"):
        return None
    if not CHANNEL_PATH.fullmatch(parsed.path) or parsed.query or parsed.fragment:
        return None
    path = parsed.path.rstrip("/").removesuffix("/videos")
    return "https://www.youtube.com" + path


def load_shortlist(path: Path) -> dict:
    """Use the recommended links first, followed by the game-specific tables."""
    games = {DISPLAY_NAMES[game]: game for game in CLASSES}
    channels = {}

    def add(name: str, link: str, game: str, recommended: bool) -> None:
        url = channel_url(link)
        if url is None:
            return
        entry = channels.setdefault(url, {"name": name, "games": [], "recommended": recommended})
        if game not in entry["games"]:
            entry["games"].append(game)

    section = ""
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        if line.startswith("## "):
            section = line[3:].strip()
        if not line.startswith("|"):
            continue
        fields = [cell.strip() for cell in line.strip("|").split("|")]
        if len(fields) == 3 and fields[0] in games:
            for name, link in MARKDOWN_LINK.findall(fields[1]):
                add(name, link, games[fields[0]], True)
        elif len(fields) == 5 and section in games and fields[-1].startswith("https://"):
            add(fields[0], fields[-1], games[section], False)
    return channels


def serve(shortlist: Path, state_file: Path, port: int) -> None:
    channels = load_shortlist(shortlist)
    decisions = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    handles = {normalize_handle(url.split("/@")[-1]) for url in channels if "/@" in url}
    for uploader_id, row in load_users(ROOT / "data" / "clip_links" / "medal_users.csv").items():
        if not uploader_id.startswith("yt:UC"):
            continue
        url = channel_url("https://www.youtube.com/channel/" + uploader_id[3:])
        name = row.get("uploader") or uploader_id[3:]
        if url and normalize_handle(name) not in handles:
            channels.setdefault(url, {"name": name, "games": [], "recommended": False, "known": True})
    page = Path(__file__).with_suffix(".html").read_bytes()
    token = token_urlsafe(24)
    lock = threading.Lock()
    queue_path = state_file.resolve().as_posix().replace("'", "''")
    queue_command = f"python -m game_frame_classifier.clip_fetch --channel-queue '{queue_path}'"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args: object) -> None:
            pass

        def send_body(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, status: int, payload: dict) -> None:
            self.send_body(status, json.dumps(payload).encode("utf-8"), "application/json")

        def is_local_request(self) -> bool:
            port = self.server.server_port
            if self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}"):
                return True
            self.send_error(403)
            return False

        def do_GET(self) -> None:
            if not self.is_local_request():
                return
            if self.path == "/":
                self.send_body(200, page, "text/html; charset=utf-8")
            elif self.path == "/api/shortlist":
                with lock:
                    self.send_json(200, {
                        "games": {game: DISPLAY_NAMES[game] for game in CLASSES},
                        "channels": channels,
                        "decisions": decisions,
                        "queue_command": queue_command,
                        "token": token,
                    })
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            if not self.is_local_request():
                return
            if self.path != "/api/decisions":
                self.send_error(404)
                return
            if self.headers.get("X-Shortlist-Token") != token:
                self.send_error(403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096:
                    raise ValueError
                choice = json.loads(self.rfile.read(length))
                url = choice["channel"]
                if url not in channels:
                    raise ValueError
                if "channel_status" in choice:
                    key = "channel_status"
                    value = choice[key]
                    if value not in CHANNEL_STATUSES:
                        raise ValueError
                elif "uncapped" in choice:
                    key = "uncapped"
                    value = choice[key]
                    if not isinstance(value, bool):
                        raise ValueError
                else:
                    key, value = choice["game"], choice["status"]
                    if key not in CLASSES or value not in STATUSES:
                        raise ValueError
            except (KeyError, TypeError, ValueError):
                self.send_json(400, {"error": "Invalid channel choice."})
                return

            with lock:
                current = {**decisions.get(url, {})}
                if value is False or value == "review":
                    current.pop(key, None)
                else:
                    current[key] = value
                updated = {**decisions, url: current}
                if not current:
                    updated.pop(url)
                temp = None
                try:
                    with NamedTemporaryFile(
                        mode="w", encoding="utf-8", dir=state_file.parent, delete=False
                    ) as output:
                        temp = Path(output.name)
                        json.dump(updated, output, indent=2)
                        output.write("\n")
                    temp.replace(state_file)
                except OSError:
                    if temp is not None:
                        temp.unlink(missing_ok=True)
                    self.send_json(500, {"error": "Could not save decisions."})
                    return
                decisions.clear()
                decisions.update(updated)
            self.send_json(200, {"ok": True})

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Channel shortlist: http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shortlist", type=Path, default=LOCAL / "channel-shortlist.md")
    parser.add_argument("--port", type=int, default=8770)
    args = parser.parse_args()
    state_file = args.shortlist.with_name(args.shortlist.stem + "-state.json")
    try:
        serve(args.shortlist, state_file, args.port)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
