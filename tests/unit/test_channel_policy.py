import csv
import json

from game_frame_classifier.channel_policy import disabled_clip_hashes


def test_disabled_channel_excludes_by_uploader_even_for_shared_player(tmp_path):
    local = tmp_path / "docs" / "local"
    local.mkdir(parents=True)
    state = local / "channel-shortlist-state.json"
    state.write_text(json.dumps({
        "https://www.youtube.com/channel/UCexample1": {"channel_status": "disabled"},
        "https://www.youtube.com/channel/UCexample2": {"channel_status": "archived"},
    }), encoding="utf-8")
    log = tmp_path / "data" / "incoming_clips" / "fetch_log.csv"
    log.parent.mkdir(parents=True)
    with log.open("w", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        writer.writerows([
            ["site", "status", "source", "uploader_id", "sha256"],
            ["youtube", "ok", "yt_player_p15", "yt:UCexample1", "disabled-clip"],
            ["youtube", "ok", "yt_player_p15", "yt:UCexample2", "archived-clip"],
        ])
    assert disabled_clip_hashes(tmp_path / "data") == {"disabled-clip"}
