import json

from game_frame_classifier.clip_fetch import link_preview
from game_frame_classifier.clip_fetch.download import Summary


def test_link_review_fetches_metadata_and_applies_each_sections_budget(monkeypatch, tmp_path):
    links = tmp_path / "review.txt"
    links.write_text(
        "https://www.youtube.com/watch?v=example0001\n"
        "https://www.youtube.com/watch?v=example0002\n"
        "https://www.youtube.com/watch?v=example0003&list=PLexample\n",
        encoding="utf-8",
    )
    observed = []

    def metadata(url):
        return {"title": "Recorded gameplay", "duration": 3600 if url.endswith("1") else 18000,
                "channel_id": "UCexample", "channel": "Example"}

    def playlist(url):
        assert url == "https://www.youtube.com/playlist?list=PLexample"
        return [{"id": "example0001"}, {"id": "example0003", "title": "Long recording", "duration": 18000}]

    def choose(sections, *, aliases):
        direct, listed = sections
        assert all(s.budget_h == 3 and s.budget_toggle for s in sections)
        assert [(c.title, c.duration_s) for c in direct.candidates] == [
            ("Recorded gameplay", 3600), ("Recorded gameplay", 18000),
        ]
        assert [c.video_id for c in listed.candidates] == ["example0003"]
        listed.budget_h = None
        return {direct.key: {"example0001": "p20", "example0002": "p21"}, listed.key: {"example0003": "p22"}}

    def fake_run(jobs, _incoming, *, source_by_url, **_kwargs):
        observed.extend((job.url.rsplit("=", 1)[-1], job.game, source_by_url[job.url]) for job in jobs)
        return Summary()

    monkeypatch.setattr(link_preview, "run", fake_run)
    code, _ = link_preview.run_link_review(
        links, game="Minecraft", data_root=tmp_path, users_path=tmp_path / "users.csv",
        metadata=metadata, list_playlist=playlist, preview=choose, pause_s=0,
    )
    assert code == 0
    assert observed == [("example0001", "Minecraft", "yt_player_p20"), ("example0003", "Minecraft", "yt_player_p22")]
    receipt = next(tmp_path.glob("review-selections-*.json"))
    assert len(json.loads(receipt.read_text(encoding="utf-8"))) == 3


def test_playlist_pages_are_only_consumed_on_request():
    consumed = []
    def pages(_url):
        for index in range(3):
            consumed.append(index)
            yield [{"id": f"example{index:04d}", "duration": 60}]
    sections = link_preview._sections(
        ["https://www.youtube.com/playlist?list=PLexample"], "Minecraft", 3,
        lambda _url: {}, pages,
    )
    assert consumed == [0]
    assert sections[0].attribution_toggle and not sections[0].multiple_players
    assert len(sections[0].load_more()) == 1
    assert consumed == [0, 1]


def test_individual_links_get_separate_budgets_by_uploader():
    links = ["https://www.youtube.com/watch?v=example0001",
             "https://www.youtube.com/watch?v=example0002",
             "https://www.youtube.com/watch?v=example0003"]
    def metadata(url):
        creator = "a" if url.endswith(("1", "3")) else "b"
        return {"channel_id": creator, "channel": creator, "duration": 3600}
    sections = link_preview._sections(links, "Minecraft", 3, metadata, lambda _: [])
    assert [(s.name, len(s.candidates), s.budget_h) for s in sections] == [("a", 2, 3), ("b", 1, 3)]
