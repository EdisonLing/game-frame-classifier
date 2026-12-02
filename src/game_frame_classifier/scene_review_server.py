"""Serve and save a review of one local recording."""

from __future__ import annotations

import json
import mimetypes
import re
import secrets
import shutil
import webbrowser
from bisect import bisect_left
from hashlib import sha256
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

from game_frame_classifier.scene_splitter import (
    LABELED_SCHEMA, SCHEMA, load_review, model_samples, review_path, save_review_payload, suggest_cuts,
)
from game_frame_classifier.sourcing.hashing import sha256_file

DRAFT_SCHEMA = "gfc.scene_draft/1"
PAGE = Path(__file__).with_name("scene_review.html")


def labeled_ranges(scenes: list[dict], label: str) -> list[list[float]]:
    ranges: list[list[float]] = []
    for scene in scenes:
        if scene["label"] != label:
            continue
        start, end = scene["start"], scene["end"]
        if ranges and ranges[-1][1] == start:
            ranges[-1][1] = end
        else:
            ranges.append([start, end])
    return ranges


class Review:
    def __init__(self, args, tools, info) -> None:
        self.video = args.video.resolve(strict=True)
        stat = self.video.stat()
        self.video_signature = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
        self.sha = sha256_file(self.video)
        self.check_video()
        self.target = review_path(self.video)
        self.draft = self.target.with_suffix(".draft.json")
        self.confirmed = self.target.read_bytes() if self.target.exists() else None
        self.draft_contents = self.draft.read_bytes() if self.draft.exists() else None
        self.game = args.game
        self.stat = stat
        self.threshold = args.confidence
        self.revision = 0
        self.lock = Lock()
        self.token = secrets.token_urlsafe(24)
        self.saved = self.confirmed is not None and self.draft_contents is None
        model = {"checkpoint_sha": sha256_file(args.model_run / "best.pt"),
                 "run_sha": sha256_file(args.model_run / "run.json"),
                 "recipe_sha": sha256_file(args.recipe)} if args.model_run else None
        previous = None
        if self.confirmed is not None:
            load_review(self.video, self.sha, info.duration_s, self.game)
            previous = json.loads(self.confirmed)
        snapshot = json.loads(self.draft_contents) if self.draft_contents is not None else previous
        if (self.draft_contents is not None or snapshot is not None) and not isinstance(snapshot, dict):
            raise ValueError("invalid saved scene review")
        if self.draft_contents is not None and snapshot.get("base_review_sha256") != self.confirmation_digest():
            # A finished review can leave an identical draft behind if cleanup was interrupted.
            if not previous or any(snapshot.get(key) != previous.get(key) for key in ("scenes", "samples", "model")):
                raise ValueError("The confirmation changed since this draft began. Move the draft aside before reviewing again.")
            self.saved = True
        if snapshot and snapshot.get("schema") != SCHEMA:
            if (snapshot.get("schema") not in (DRAFT_SCHEMA, LABELED_SCHEMA)
                    or snapshot.get("clip_sha256") != self.sha or snapshot.get("game") != self.game):
                raise ValueError("saved review does not match this recording and game")
            self.scenes = snapshot.get("scenes")
            self.samples = snapshot.get("samples")
            if not isinstance(self.scenes, list) or not self.scenes or not isinstance(self.samples, list):
                raise ValueError("saved review is missing scenes or model samples")
            self.model = snapshot.get("model")
            if model and model != self.model:
                print("Scoring the saved scenes with the selected model...", flush=True)
                self.samples = model_samples(tools, self.video, info, args.model_run, args.game, args.recipe)
                self.model = model
                self.saved = False
            return
        print("Detecting cuts in the recording...", flush=True)
        kept = previous["keep_ranges_s"] if previous else []
        cuts = {0.0, info.duration_s, *suggest_cuts(tools, self.video, info, args.threshold)}
        cuts.update(time for pair in kept for time in pair)
        boundaries = sorted(cuts)
        self.scenes = [
            {"start": start, "end": end, "label": "game" if any(a <= start < end <= b for a, b in kept) else ""}
            for start, end in zip(boundaries, boundaries[1:])
        ]
        self.model = model
        if self.model:
            print("Scoring scene samples with the saved model...", flush=True)
        self.samples = (
            model_samples(tools, self.video, info, args.model_run, args.game, args.recipe) if self.model else []
        )

    def check_video(self) -> None:
        stat = self.video.stat()
        if (stat.st_size, stat.st_mtime_ns, stat.st_ino) != self.video_signature:
            raise ValueError("The video changed. Close the reviewer and check the source file.")

    def confirmation_digest(self) -> str | None:
        return sha256(self.confirmed).hexdigest() if self.confirmed is not None else None

    def state(self) -> dict:
        timestamps = [sample[0] for sample in self.samples]
        scenes = [
            dict(scene, samples=self.samples[bisect_left(timestamps, scene["start"]):bisect_left(timestamps, scene["end"])])
            for scene in self.scenes
        ]
        return dict(scenes=scenes, revision=self.revision, game=self.game, name=self.video.name,
                    saved=self.saved, threshold=self.threshold, model=bool(self.model), token=self.token,
                    draft=self.draft_contents is not None)

    def edit(self, request: dict) -> dict:
        with self.lock:
            if request.get("revision") != self.revision:
                raise ValueError("Review changed in another tab. Reload the page before editing.")
            self.check_video()
            for path, contents in ((self.target, self.confirmed), (self.draft, self.draft_contents)):
                if (path.read_bytes() if path.exists() else None) != contents:
                    raise ValueError("Review files changed on disk. Restart the reviewer to load them.")
            action = request.get("action")
            scenes = self.scenes.copy()
            if action in ("label", "split"):
                index = request.get("index")
                if type(index) is not int or not 0 <= index < len(scenes):
                    raise ValueError("Choose an existing scene.")
                scene = scenes[index]
                if action == "label":
                    label = request.get("label")
                    if label not in ("game", "other", ""):
                        raise ValueError("Choose Game or Not game.")
                    scenes[index] = dict(scene, label=label)
                else:
                    time = request.get("time")
                    if type(time) not in (float, int) or not scene["start"] + .1 < time < scene["end"] - .1:
                        raise ValueError("Move the playhead at least 0.1 seconds inside both scene edges.")
                    scenes[index:index + 1] = [dict(scene, end=time), dict(scene, start=time)]
            elif action != "finish":
                raise ValueError("Unknown review action.")
            payload = dict(schema=DRAFT_SCHEMA, clip_sha256=self.sha, game=self.game,
                           model=self.model, samples=self.samples, scenes=scenes,
                           base_review_sha256=self.confirmation_digest())
            if action == "finish":
                keep, other = labeled_ranges(scenes, "game"), labeled_ranges(scenes, "other")
                if not keep and not other:
                    raise ValueError("Label at least one scene before finishing.")
                payload.update(schema=LABELED_SCHEMA, keep_ranges_s=keep, other_ranges_s=other)
                save_review_payload(self.target, payload, self.confirmed is not None)
                self.confirmed = self.target.read_bytes()
                self.saved = True
                # A leftover draft after an interrupted cleanup describes the same scenes.
                try:
                    self.draft.unlink(missing_ok=True)
                except OSError:
                    pass
                self.draft_contents = self.draft.read_bytes() if self.draft.exists() else None
            else:
                save_review_payload(self.draft, payload, self.draft_contents is not None)
                self.draft_contents = self.draft.read_bytes()
                self.saved = False
            self.scenes = scenes
            self.revision += 1
            return self.state()


def byte_range(value: str, size: int) -> tuple[int, int]:
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", value)
    if not match or not any(match.groups()):
        raise ValueError("Invalid byte range")
    first, last = match.groups()
    if not first:
        start, end = max(0, size - int(last)), size - 1
    else:
        start, end = int(first), min(size - 1, int(last)) if last else size - 1
    if not 0 <= start <= end < size:
        raise ValueError("Byte range outside the video")
    return start, end


def make_handler(review: Review) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args) -> None:
            pass

        def handle(self) -> None:
            self.connection.settimeout(30)
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass

        def _body(self, status: int, data: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status: int, data: dict) -> None:
            self._body(status, json.dumps(data).encode(), "application/json; charset=utf-8")

        def _local(self) -> bool:
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def _video(self, *, head: bool = False) -> None:
            with review.video.open("rb") as stream:
                size = review.stat.st_size
                position = self.headers.get("Range")
                try:
                    start, end = byte_range(position, size) if position else (0, size - 1)
                except ValueError:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(HTTPStatus.PARTIAL_CONTENT if position else HTTPStatus.OK)
                mime = mimetypes.guess_type(review.video.name)[0] or ""
                self.send_header("Content-Type", mime if mime.startswith("video/") else "application/octet-stream")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("Cross-Origin-Resource-Policy", "same-origin")
                if position:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if head:
                    return
                if not position:
                    shutil.copyfileobj(stream, self.wfile, length=1024 * 1024)
                    return
                stream.seek(start)
                remaining = end - start + 1
                while remaining and (chunk := stream.read(min(remaining, 1024 * 1024))):
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def do_HEAD(self) -> None:
            if self._local() and self.path == "/video":
                self._video(head=True)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_GET(self) -> None:
            if not self._local():
                self._json(403, {"error": "Use the local review URL."})
            elif self.path == "/":
                self._body(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                with review.lock:
                    state = review.state()
                self._json(200, state)
            elif self.path == "/video":
                self._video()
            else:
                self._json(404, {"error": "Not found."})

        def do_POST(self) -> None:
            origin = f"http://127.0.0.1:{self.server.server_port}"
            if (not self._local() or self.headers.get("Origin") != origin
                    or self.headers.get("X-Review-Token") != review.token
                    or self.headers.get_content_type() != "application/json"):
                self._json(403, {"error": "Use the local review page to save changes."})
                return
            if self.path != "/api/edit":
                self._json(404, {"error": "Not found."})
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                if not 0 < length <= 4096:
                    raise ValueError("Invalid edit size.")
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError("Invalid edit.")
                state = review.edit(data)
            except (OSError, ValueError) as exc:
                self._json(400, {"error": str(exc)})
                return
            self._json(200, state)

    return Handler


def run_review(args, tools, info) -> int:
    review = Review(args, tools, info)
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(review)) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"Scene review: {url}\nPress Ctrl+C in this terminal to close the reviewer.", flush=True)
        if not args.no_browser:
            webbrowser.open(url)
        server.serve_forever()
    return 0
