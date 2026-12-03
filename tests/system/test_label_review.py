"""Exercise saved review decisions through the HTTP API and split export."""

import json
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest
from PIL import Image

from game_frame_classifier.label_review import (
    SCHEMA, SLOT_COLUMNS, apply, load_session, ranked_queue, read_csv, read_json, write_csv, write_json,
)
from game_frame_classifier.label_review_oof import assign_folds
from game_frame_classifier.label_review_server import Review, make_handler, session_lock
from game_frame_classifier.sourcing.hashing import sha256_file
from game_frame_classifier.sourcing.labels import GAMES


def row(slot, game, split, source="example"):
    return dict(
        slot_id=slot, clip_key=source, bucket="1", target_time_s="5.0", game=game,
        label=str(GAMES.index(game)), source=source, other_name="", source_kind="local",
        session=source, split=split, tier="full", path="frames/item.jpg",
        path_full="frames/item.jpg", path_low="", public_examples_ok="false",
    )


@pytest.fixture
def audit(tmp_path):
    frames = tmp_path / "frames"
    frames.mkdir()
    Image.new("RGB", (256, 144), "teal").save(frames / "item.jpg")
    base, session = tmp_path / "base", tmp_path / "session"
    base.mkdir()
    session.mkdir()
    rows = [row("one", "Valorant", "val"), row("two", "Valorant", "val")]
    write_csv(base / "train.csv", [row("train-one", "CS2", "train", "second")], SLOT_COLUMNS)
    write_csv(base / "val.csv", rows, SLOT_COLUMNS)
    hashes = {split: sha256_file(base / f"{split}.csv") for split in ("train", "val")}
    write_json(session / "session.json", dict(
        schema=SCHEMA, mode="val", base=str(base), base_hashes=hashes, split="val",
        rows=rows, labels=GAMES, run_id="fixture",
        scores={
            "one": {name: float(name == "CS2") for name in GAMES},
            "two": {name: float(name == "Valorant") for name in GAMES},
        },
    ))
    return SimpleNamespace(data_root=tmp_path, session=session, max_label_score=.6, spot_check=1,
                           base_split=None, out=tmp_path / "out")


def test_review_and_apply(audit):
    review = Review(audit)
    with ThreadingHTTPServer(("127.0.0.1", 0), make_handler(review)) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        client = HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        headers = {
            "Origin": f"http://127.0.0.1:{server.server_port}",
            "Content-Type": "application/json", "X-Review-Token": review.token,
        }

        def request(method, path, payload=None, custom=None):
            client.request(method, path, json.dumps(payload) if payload is not None else None,
                           headers=custom or {})
            response = client.getresponse()
            body = response.read()
            return response.status, body

        def edit(revision, slot, action, **extra):
            status, body = request("POST", "/api/edit", dict(revision=revision, slot_id=slot, action=action, **extra),
                                   headers)
            return status, json.loads(body)

        try:
            assert request("GET", "/")[0] == 200
            image_status, pixels = request("GET", "/frame/0")
            assert image_status == 200 and pixels.startswith(b"\xff\xd8")
            assert request("GET", "/frame/../item.jpg")[0] == 404
            assert request("POST", "/api/edit", {"revision": 0})[0] == 403
            status, state = edit(0, "one", "relabel", game="Other", detail="cutaway")
            assert status == 200 and state["item"]["slot_id"] == "two" and state["item"]["spot_check"]
            assert edit(0, "two", "keep")[0] == 400
            assert edit(1, "two", "exclude", detail="unusable")[0] == 200
            assert edit(2, "two", "undo")[1]["item"]["slot_id"] == "two"
            assert edit(3, "two", "exclude", detail="ambiguous")[0] == 200
        finally:
            client.close()
            server.shutdown()
            worker.join()

    assert Review(audit).state()["reviewed"] == 2
    apply(audit)
    output = read_csv(audit.out / "val.csv")
    assert [(item["slot_id"], item["game"], item["other_name"]) for item in output] == [("one", "Other", "cutaway")]
    assert read_csv(audit.out / "quarantine.csv")[0]["reason"] == "ambiguous"
    assert read_json(audit.out / "review_report.json")["counts"][1]["spot_check"] is False
    base_rows = read_csv(audit.data_root / "base" / "val.csv")
    assert [item["game"] for item in base_rows] == ["Valorant", "Valorant"]
    assert not (audit.out / "test_session.csv").exists()
    with pytest.raises(ValueError, match="new output"):
        apply(audit)


def test_protected_rows_are_refused(audit):
    path = audit.session / "session.json"
    data = read_json(path)
    data["rows"][0]["split"] = "test_source"
    write_json(path, data)
    with pytest.raises(ValueError, match="development slots"):
        load_session(audit.session)


def test_folds_and_spot_checks(audit):
    data, rows = load_session(audit.session)
    assert ranked_queue(rows, data["scores"], .6, 1) == (["one", "two"], {"two"})
    slots = [row("1", "Valorant", "train", "alias"), row("2", "CS2", "train", "primary"),
             row("3", "Minecraft", "train", "separate")]
    group = {"alias": "same", "primary": "same", "separate": "other"}
    by_group = lambda slot: group[slot["source"]]
    assignments = assign_folds(slots, by_group, 2, 7)
    assert assignments == assign_folds(reversed(slots), by_group, 2, 7)
    assert assignments["same"] != assignments["other"]
    with pytest.raises(ValueError, match="already open"), session_lock(audit.session), session_lock(audit.session):
        pass
