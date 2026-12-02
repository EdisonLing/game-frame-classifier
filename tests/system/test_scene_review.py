"""HTTP review, draft persistence, and confirmed labels."""

import json
from http.server import ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from game_frame_classifier import scene_review_server as server
from game_frame_classifier.scene_splitter import load_review, save_review


def test_review_server_saves_drafts_before_finalizing(tmp_path, monkeypatch):
    video = tmp_path / "broadcast.mp4"
    video.write_bytes(b"0123456789")
    run = tmp_path / "run"
    run.mkdir()
    (run / "best.pt").touch()
    (run / "run.json").touch()
    recipe = tmp_path / "recipe.json"
    recipe.touch()
    args = SimpleNamespace(video=video, game="Valorant", confidence=.55, threshold=10, model_run=run, recipe=recipe)
    info = SimpleNamespace(duration_s=15)
    monkeypatch.setattr(server, "suggest_cuts", lambda *args: [5, 10])
    samples = [(0, .94, False), (5, .35, False), (10, .74, True)]
    monkeypatch.setattr(server, "model_samples", lambda *args: samples)
    review = server.Review(args, None, info)
    with ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(review)) as httpd:
        worker = Thread(target=httpd.serve_forever)
        worker.start()
        origin = f"http://127.0.0.1:{httpd.server_port}"

        def edit(action, revision, **fields):
            body = json.dumps(dict(action=action, revision=revision, **fields)).encode()
            request = Request(origin + "/api/edit", data=body, headers={
                "Origin": origin, "X-Review-Token": review.token, "Content-Type": "application/json",
            })
            with urlopen(request, timeout=5) as response:
                return json.load(response)

        try:
            with urlopen(origin + "/", timeout=5) as response:
                assert b"Finish review" in response.read()
            with urlopen(Request(origin + "/video", headers={"Range": "bytes=-3"}), timeout=5) as response:
                assert response.status == 206
                assert response.headers["Content-Range"] == "bytes 7-9/10"
                assert response.read() == b"789"
            with pytest.raises(HTTPError) as error:
                urlopen(Request(origin + "/video", headers={"Range": "bytes=99-"}), timeout=5)
            assert error.value.code == 416
            with pytest.raises(HTTPError) as error:
                urlopen(Request(origin + "/api/edit", data=b"{}", headers={"Origin": "https://example.com"}), timeout=5)
            assert error.value.code == 403

            state = edit("label", 0, index=0, label="game")
            assert state["draft"] and not state["saved"] and not review.target.exists()
            with pytest.raises(HTTPError) as error:
                edit("label", 0, index=1, label="other")
            assert error.value.code == 400
            assert b"Reload the page" in error.value.read()
            assert server.Review(args, None, info).scenes[0]["label"] == "game"
            edit("label", 1, index=1, label="other")
            state = edit("split", 2, index=1, time=8)
            assert state["scenes"][1]["samples"] == [[5, .35, False]]
            assert not state["scenes"][2]["samples"]
            edit("label", 3, index=2, label="")
            assert edit("finish", 4)["saved"]
        finally:
            httpd.shutdown()
            worker.join()

    result = load_review(video, review.sha, info.duration_s, args.game)
    assert result.game == [[0, 5]] and result.other == [[5, 8]]
    assert not review.draft.exists()
    assert json.loads(review.target.read_bytes())["samples"] == [list(sample) for sample in samples]
    with pytest.raises(ValueError, match="recording's game"):
        load_review(video, review.sha, info.duration_s, "CS2")
    review.edit(dict(action="label", revision=5, index=0, label="other"))
    save_review(review.target, review.sha, [[0, 15]], replace=True)
    with pytest.raises(ValueError, match="confirmation changed"):
        server.Review(args, None, info)
