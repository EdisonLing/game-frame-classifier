"""Local browser interface for a single label review session."""

from __future__ import annotations

import json
import os
import secrets
import webbrowser
from collections import defaultdict
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

from game_frame_classifier.label_review import (
    decision, frame_path, load_session, ranked_queue, saved_decisions,
)
from game_frame_classifier.scene_splitter import save_review_payload
from game_frame_classifier.sourcing.hashing import sha256_file
from game_frame_classifier.sourcing.labels import DISPLAY_NAMES

PAGE = Path(__file__).with_name("label_review.html")


@contextmanager
def session_lock(folder):
    with (folder / ".review.lock").open("a+b") as stream:
        try:
            if os.name == "nt":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("This review session is already open.") from exc
        yield


class Review:
    def __init__(self, args):
        self.folder = args.session
        self.root = args.data_root.resolve()
        data, self.rows = load_session(self.folder)
        self.digest = sha256_file(self.folder / "session.json")
        self.target = self.folder / "decisions.json"
        self.scores = data["scores"]
        self.queue, self.spots = ranked_queue(self.rows, self.scores, args.max_label_score, args.spot_check)
        self.decisions = saved_decisions(self.folder, self.rows, self.digest)
        self.skipped = set()
        self.number = {slot: index for index, slot in enumerate(self.rows)}
        self.slots = list(self.rows)
        self.clips = defaultdict(list)
        for slot, row in self.rows.items():
            self.clips[row["clip_key"]].append(slot)
        self.positions = {}
        for slots in self.clips.values():
            slots.sort(key=lambda slot: float(self.rows[slot]["target_time_s"]))
            self.positions.update((slot, index) for index, slot in enumerate(slots))
        self.token = secrets.token_urlsafe(24)
        self.revision = 0
        self.lock = Lock()
        self.active_slot = self.next_slot()

    def next_slot(self):
        return next((slot for slot in self.queue if slot not in self.decisions and slot not in self.skipped), None)

    def state(self, preferred=None):
        slot = preferred or self.next_slot()
        item = None
        if slot is not None:
            row = self.rows[slot]
            values = self.scores[slot]
            index = self.positions[slot]
            nearby = self.clips[row["clip_key"]][max(0, index - 2):index + 3]
            item = dict(slot_id=slot, clip=row["clip_key"], game=row["game"],
                        probability=values[row["game"]], source=row["source"],
                        time=float(row["target_time_s"]), image=self.number[slot],
                        scores=sorted(values.items(), key=lambda entry: -entry[1])[:3],
                        nearby=[dict(image=self.number[key], time=float(self.rows[key]["target_time_s"]))
                                for key in nearby], spot_check=slot in self.spots)
        return dict(item=item, revision=self.revision, token=self.token, names=DISPLAY_NAMES,
                    reviewed=len(self.decisions), skipped=len(self.skipped),
                    remaining=sum(slot not in self.decisions and slot not in self.skipped for slot in self.queue),
                    can_undo=bool(self.decisions))

    def edit(self, request):
        if request.get("revision") != self.revision:
            raise ValueError("Review changed in another tab. Reload this page.")
        action = request.get("action")
        slot = request.get("slot_id")
        preferred = None
        edits = self.decisions.copy()
        if action == "undo":
            if not edits:
                raise ValueError("There are no decisions to undo.")
            preferred, _ = edits.popitem()
            self.skipped.discard(preferred)
        elif (not isinstance(slot, str) or slot not in self.rows or slot in edits
              or slot in self.skipped or slot != self.active_slot):
            raise ValueError("The displayed frame is no longer available. Reload this page.")
        elif action == "skip":
            self.skipped.add(slot)
        else:
            change = decision(action, self.rows[slot]["game"], request.get("game", ""), request.get("detail", ""))
            edits[slot] = dict(change, spot_check=slot in self.spots)
        if action != "skip":
            payload = dict(session_sha256=self.digest, history=[
                dict(edit, slot_id=key) for key, edit in edits.items()
            ])
            save_review_payload(self.target, payload, self.target.exists())
            self.decisions = edits
        self.active_slot = preferred or self.next_slot()
        self.revision += 1
        return self.state(self.active_slot)


def make_handler(review):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def setup(self):
            self.request.settimeout(15)
            super().setup()

        def body(self, status, data, mime):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def reply(self, status, data):
            self.body(status, json.dumps(data).encode(), "application/json; charset=utf-8")

        def local(self):
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def do_GET(self):
            if not self.local() or self.headers.get("Sec-Fetch-Site") == "cross-site":
                self.reply(403, {"error": "Use the local review URL."})
            elif self.path == "/":
                self.body(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                with review.lock:
                    state = review.state(review.active_slot)
                self.reply(200, state)
            elif self.path.startswith("/frame/"):
                index = self.path.removeprefix("/frame/")
                try:
                    if not index.isascii() or not index.isdecimal():
                        raise ValueError("Invalid image number.")
                    slot = review.slots[int(index)]
                    data = frame_path(review.rows[slot], review.root).read_bytes()
                except (ValueError, IndexError, OSError):
                    self.reply(404, {"error": "Frame image is unavailable."})
                else:
                    self.body(200, data, "image/jpeg")
            else:
                self.reply(404, {"error": "Not found."})

        def do_POST(self):
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if (not self.local() or self.headers.get("Origin") != origin
                    or self.headers.get("X-Review-Token") != review.token
                    or self.headers.get_content_type() != "application/json"):
                self.reply(403, {"error": "Use the local review page to record decisions."})
                return
            if self.path != "/api/edit":
                self.reply(404, {"error": "Not found."})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096:
                    raise ValueError("Invalid request size.")
                request = json.loads(self.rfile.read(length))
                if not isinstance(request, dict):
                    raise ValueError("Invalid request.")
                with review.lock:
                    state = review.edit(request)
            except (OSError, ValueError) as exc:
                self.reply(400, {"error": str(exc)})
            else:
                self.reply(200, state)

    return Handler


def serve_review(args):
    with session_lock(args.session):
        review = Review(args)
        with ThreadingHTTPServer(("127.0.0.1", args.port), make_handler(review)) as server:
            url = f"http://127.0.0.1:{server.server_port}/"
            print(f"Label review: {url}", flush=True)
            if not args.no_open:
                webbrowser.open(url)
            server.serve_forever()
