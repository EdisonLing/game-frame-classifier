"""Channel queue previews and serial downloads with fake network calls."""

import json

from game_frame_classifier.clip_fetch.batch import run_channel_queue
from game_frame_classifier.clip_fetch.download import Summary

FIRST, SECOND, THIRD, SKIPPED = (
    f"https://www.youtube.com/@example{index}" for index in range(1, 5)
)


def test_batch_submits_once_and_downloads_only_selected_channels(tmp_path):
    choices = tmp_path / "choices.json"
    choices.write_text(json.dumps({
        FIRST: {"Minecraft": "use"},
        SECOND: {"Marvel_Rivals": "use", "uncapped": True},
        THIRD: {"CS2": "use"},
        SKIPPED: {"Valorant": "skip"},
    }), encoding="utf-8")
    events = []
    fetch_log = tmp_path / "incoming_clips" / "fetch_log.csv"
    fetch_log.parent.mkdir()
    fetch_log.write_text(
        "source,status\nyt_player_p15,ok\nyt_player_p15,ok\nyt_player_p16,failed\nyt_channel,ok\n",
        encoding="utf-8",
    )
    bounded_pick = None

    def list_channel(url):
        events.append(("list", url))
        n = url[-1]
        return [
            {"id": f"example{n}{i:03d}", "duration": 3600, "channel_id": f"UCexample{n}",
             "channel": f"Example {n}"}
            for i in range(10)
        ]

    def choose(sections, *, aliases):
        nonlocal bounded_pick
        assert aliases == ["p15"]
        events.append(("preview", len(sections)))
        first, second, third = sections
        assert first.games == ["Minecraft"]
        assert len(first.candidates) == 10
        assert len(second.candidates) == 10
        assert third.games == ["CS2"]
        bounded_pick = first.candidates[9].video_id
        return {
            first.key: {bounded_pick: ""},
            second.key: {second.candidates[3].video_id: "p20"},
        }

    def sample(url, *, max_time_h, preview_fn, player_preview_fn, out, **_kwargs):
        events.append(("download", url))
        assert out.parent == tmp_path / "clip_links"
        if url == FIRST:
            assert max_time_h == 3
            assert preview_fn([]) == [bounded_pick]
        else:
            assert max_time_h is None
            assert player_preview_fn([]) == {"example2003": "p20"}
        summary = Summary()
        summary.by_status["ok"] = 1
        summary.unlabelled = 1
        return 0, summary

    code, summary = run_channel_queue(
        choices, data_root=tmp_path, users_path=tmp_path / "users.csv",
        lister=list_channel, preview=choose, sample=sample, pause_s=0,
    )
    assert (code, summary.by_status["ok"], summary.unlabelled) == (0, 2, 2)
    assert events == [
        ("list", FIRST), ("list", SECOND), ("list", THIRD),
        ("preview", 3), ("download", FIRST), ("download", SECOND),
    ]
    receipts = list((tmp_path / "clip_links").glob("*_selections.json"))
    assert len(receipts) == 1
    payload = json.loads(receipts[0].read_text(encoding="utf-8"))
    assert payload["selected_count"] == 2
    assert {row["clip_id"] for row in payload["items"]} == {bounded_pick, "example2003"}
    assert any(row["alias"] == "p20" for row in payload["items"])


def test_batch_stops_after_rate_limit(tmp_path):
    choices = tmp_path / "choices.json"
    choices.write_text(json.dumps({FIRST: {"CS2": "use"}, SECOND: {"CS2": "use"}}), encoding="utf-8")
    attempted = []

    def sample(url, **_kwargs):
        attempted.append(url)
        return 3, Summary(rate_limited=True)

    code, summary = run_channel_queue(
        choices, data_root=tmp_path, users_path=tmp_path / "users.csv", pause_s=0,
        lister=lambda url: [{"id": "example0001", "channel_id": f"UCexample{url[-1]}", "duration": 60}],
        preview=lambda sections, **_kwargs: {s.key: {s.candidates[0].video_id: ""} for s in sections},
        sample=sample,
    )
    assert code == 3 and summary.rate_limited
    assert attempted == [FIRST]
