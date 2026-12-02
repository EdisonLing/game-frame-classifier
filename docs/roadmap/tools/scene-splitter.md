# Scene splitter (`gfc-split-scenes`)

**Stage:** 2 — Data quality  
**Status:** CLI and confirmed-range extraction implemented

**Back to:** [ROADMAP.md](../ROADMAP.md) · [clip sorter](clip-sorter.md) · [label review](label-review.md) · [Web video links and content types](clip-link-web.md)

## What it would do

The clip sorter labels a whole video with one game. Broadcasts can also contain desk shots, player cams, sponsor segments, and other games. The scene splitter proposes cut timestamps and lets a reviewer confirm time ranges to keep under the clip's existing game label.

## What stays the game's class

Menus, lobbies, loading screens, scoreboards and the game's own replays stay the game's class (D06): they are frames of that game. "Not the game" means content that is not the game at all, such as broadcast desk, camera shots of people, ads and other games' footage.

## Review a recording

```text
gfc-split-scenes suggest "<video>" --output "<review.csv>"
gfc-split-scenes suggest "<video>" --output "<model-review.csv>" --model-run "<run-dir>" --game Overwatch_2
gfc-split-scenes confirm "<video>" --keep 00:03:12 00:11:40 --keep 00:15:02 00:22:18
gfc-make-sources --game Overwatch_2 --source "<source>"
```

From a checkout, run `python -m game_frame_classifier.scene_splitter` in place of `gfc-split-scenes`. Stage the local recording under its ordinary raw game and source folder before confirming, since the confirmation file is written beside it.

1. **Suggest.** FFmpeg detects visual cuts. The CSV lists intervals between cuts. Optional saved-model inference samples every five seconds and flags timestamps where the expected game has low probability or the top prediction is Other. Shot cuts can be ordinary camera switches. Surprising classifications can be valid gameplay. Use model-free review for footage intended to test the same model.
2. **Confirm.** Watch the recording and specify the ranges to keep. Times are seconds or player-style timestamps. The start is inclusive and the end is exclusive. The sidecar includes the source video SHA-256 and the confirmed ranges. Use `--replace` to revise a review.
3. **Extract.** Make-sources reads the review and verifies the hash. It retains only slots whose original bucket target and all paired tier timestamps fall inside a confirmed range. The clip keeps its original ID and timeline, and later stages keep its excerpts together. A mixed clip without a review remains shelved.

Review changes on an already extracted clip require `gfc-make-sources --rebuild <clip-key>`, followed by deriving and cleaning again. If a frozen split refers to that clip's images, keep those images and use a separate data root for the revised ranges. Long recordings can still require decoding or encoding across the recording because range filtering acts on paired samples. Footage budgets use the original recording duration.

## Why it matters

- Esports and stream VODs become usable training data without throwing away whole videos or teaching the model that a caster desk is Valorant.
- It yields confirmed active-play excerpts for evaluating observer footage separately from player POV.

## Follow-up

- A timeline review page for long recordings.
- Measuring cut suggestions and review time on labeled broadcasts.
- Confirmed Other sections with content names and split grouping across game and Other labels.
