# Scene splitter (`gfc-split-scenes`)

**Stage:** 2 — Data quality  
**Status:** Local browser review and labeled-range extraction implemented

**Back to:** [ROADMAP.md](../ROADMAP.md) · [clip sorter](clip-sorter.md) · [label review](label-review.md) · [Web video links and content types](clip-link-web.md)

## Review a broadcast

Open a recording from its ordinary raw game and source folder. The reviewer binds to the loopback address, streams the local video, and opens the browser.

```text
gfc-split-scenes review "<video>" --game Overwatch_2
gfc-split-scenes review "<video>" --game Overwatch_2 --model-run "<run-dir>" --confidence 0.45
gfc-make-sources --game Overwatch_2 --source "<source>"
```

- **Game (`G`)** labels the scene with the selected game. Menus, lobbies, loading screens, scoreboards and in-game replays stay with their game (D06).
- **Not game (`N`)** labels desk shots, player-only camera shots, ads, and footage outside the six supported games as `Other` (D24). Leave another supported game's footage unlabeled. Use **Split at playhead** when a proposed scene contains more than one type.
- Labels and boundary edits autosave to a draft beside the video. Reload or relaunch to resume. **Finish review** writes the confirmed review beside the video. Unlabeled ranges are excluded. Stop the server with `Ctrl+C` after finishing.
- Playback requires a format the browser supports. H.264 MP4 and WebM are common options. Review the same file that make-sources will extract, since the confirmation is tied to its SHA-256.

## Tune the review queue

`--threshold` adjusts the FFmpeg cut sensitivity. The default is 10 and lower values propose more cuts. Once a review has saved scenes, it resumes with the saved boundaries.

`--model-run` optionally scores the expected game at five-second intervals. The page shows the individual scores with jump links, the minimum and average for each scene, and the total number and duration of flagged scenes. Adjust the score cutoff in the browser and compare how many scored scenes you labeled Not game would be flagged. Top predictions of `Other` are always flagged, and scenes with no sampled frame are counted separately. The slider only filters review hints. The confirmation stores the individual scores and human labels so thresholds can be compared later. Include some unflagged scenes when checking for missed exclusions. Use a fresh, model-free review for footage intended to test the same model.

## Extract reviewed scenes

Make-sources verifies the recording hash and selected game. It keeps a slot when the bucket target and all paired frame timestamps fit inside one confirmed range. Game and Other slots retain the recording's clip ID and original timestamps. The splitter assigns the entire clip and its session together, and names the Other subset `broadcast_non_game` in training manifests. Source filters, cleaning, balancing, and holdout policies still apply.

## Review from the command line

```text
gfc-split-scenes suggest "<video>" --output "<review.csv>"
gfc-split-scenes suggest "<video>" --output "<model-review.csv>" --model-run "<run-dir>" --game Overwatch_2
gfc-split-scenes confirm "<video>" --keep 00:03:12 00:11:40 --keep 00:15:02 00:22:18
```

From a checkout, run `python -m game_frame_classifier.scene_splitter` in place of `gfc-split-scenes`. `confirm --keep` remains available for gameplay-only timestamp lists. Times are seconds or player-style timestamps. Start times are inclusive and end times are exclusive. Use `--replace` to replace an existing review from the command line. A mixed clip with only a draft or a suggestions CSV remains shelved.

Review changes on an already extracted clip require `gfc-make-sources --rebuild <clip-key>`, followed by deriving and cleaning again. If a frozen split refers to that clip's images, keep those images and use a separate data root for the revised ranges. Long recordings can still require decoding or encoding across the recording because range filtering acts on paired samples. Footage budgets use the original recording duration.

## Why it matters

- Esports and stream VODs become usable training data without throwing away whole videos or teaching the model that a caster desk is Valorant.
- It yields confirmed active-play excerpts for evaluating observer footage separately from player POV.

## Follow-up

- Measuring cut suggestions and review time on labeled broadcasts.
