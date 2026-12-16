# Frame demo · Screen and interaction specification

[Player requirements](frame-demo.md) · [Implementation sequence](frame-demo-build.md)

## What the audience sees

Design for a recorded 1920×1080 walkthrough first and live projection second. The presenter can pause anywhere and explain which class each model favours, how it scored the actual class and whether another class came close. All three answers must be visible without hovering, opening a drawer or changing tabs.

Use one QMainWindow with a QStackedWidget for Setup, Analysing and Player. Use Qt Widgets throughout. Keep the existing [label review](../../../src/game_frame_classifier/label_review.html) dark surfaces and system typography. No web view, separate video window or controls over gameplay.

## Setup and analysis

Use a labelled QFormLayout on the left and an aspect-fit preview on the right. Arrange fields in this order.

1. **Video** opens a file picker. Show basename, dimensions and the first decoded frame. Until then show “Choose a video to preview its first frame.” Release the preview decoder afterwards.
2. **CNN run** opens a directory picker. Show the run name and class count from metadata. **Compare baseline** starts unchecked. Checking it reveals a second directory picker and an unchecked “I trust this baseline file” box. Explain that loading a joblib file can execute code. Reset trust whenever that selection changes.
3. **Ground truth** starts at “Choose a source”. Offer One game, Frame ranges (CSV) and Unlabelled. Show a game selector populated from the CNN or a file picker with the [CSV example](frame-demo.md#ground-truth). Revalidate when the CNN changes.
4. **Device** defaults to Auto in development, with CPU available. In the portable build show “CPU” as read-only and prefill adjacent model folders when available. **Analyse** is the primary button. Disable until inputs are valid and any required trust is explicit. Put the first blocking reason beside its field. Validate metadata before deserialising either model.

Keep the preview fixed during analysis. Show the current phase (Loading models, Analysing frames, Preparing playback), completed predictions, elapsed time, frames/s and Cancel. Limit progress signals to 5 Hz plus the final count. Mark total frames as an estimate until EOF. Do not let the progress bar reach 100% before validation. Keep a failed selection editable with a specific reason, e.g. “CNN has 7 classes. Baseline has 6. Choose a matching run or turn off Compare baseline.”

## Player layout

Illustrative paused frame in the seven-class configuration. The bars below each percentage use the same horizontal scale.

~~~text
  New session   Edit labels       Summary                      Presentation  F11
  ┌───────────────────────────────────────┐    Class probabilities
  │                                       │    Class                CNN     Baseline
  │                                       │    Valorant             0.5%       3.0%
  │                                       │    League of Legends    0.5%       4.0%
  │          Source gameplay              │    CS2                  1.0%       2.0%
  │                                       │    Minecraft            0.5%       1.0%
  │                                       │    Overwatch 2         82.0%      21.0%
  │                                       │    Marvel Rivals       15.0%      68.0%
  └───────────────────────────────────────┘    Other                0.5%       1.0%

  Ground truth                 CNN                            Baseline
  Overwatch 2                  Overwatch 2   82.0%            Marvel Rivals   68.0%
  CSV                          Correct                        Incorrect

  Frame 428 / 1800   Index 427 ─────────●─────────────────────────── 00:00:14.233
  Previous    Play    Next     1×                  Next CNN error    Next disagreement
~~~

Use a vertical layout. The middle workspace takes all surplus height. Keep the answer strip, timeline and transport at their size hints. Layout sizes below are Qt logical pixels.

| Area | Implementation |
|---|---|
| Session toolbar | New session, Edit labels, Summary, Presentation. Pause before opening a dialog. Cancelling keeps the paused frame. Confirm before discarding completed analysis. |
| Workspace | QHBoxLayout, stretch 60:40. Left is a black video well with centred, uncropped image. Right is one grid with a title, column headings and six or seven equally spaced rows. Minimum grid width 440 with two models, 320 with one. |
| Answer strip | One continuous band separated by thin vertical rules. Equal columns for truth, CNN and optional baseline. Show full display names, winning scores, source and verdict. Reserve verdict height on unlabelled frames. |
| Timeline | Horizontal QSlider spans [0,N−1]. Fixed-width position and elapsed time fields. Show estimated timing explicitly. Disable slider for one frame. |
| Transport | Previous, Play/Pause/Replay, Next, speed selector, stretch, Next CNN error, Next disagreement. Disable unavailable actions. Avoid resizing buttons as captions change. |
| Summary | Model names, actual device, total and labelled counts, coverage and per-model correct counts and accuracy. Include “Scores describe this video only.” Close returns to the same frame. |

### Probability display

- Use the ordered labels from the run and [DISPLAY_NAMES](../../../src/game_frame_classifier/sourcing/labels.py). Keep rows stationary across frames. Removing the baseline removes its column, heading, summary and navigation. Expand the CNN column into the space.
- Each score cell has a right-aligned fixed-width numeric label and a 6 px track directly below. Fill width is round(track width × raw probability), from zero to one for **every** cell. Use passive paint, no animation, interpolation between frames or scale relative to the winner. Keep full precision in memory.
- Format as one decimal percent. Show `<0.1%` for positive values that round to zero and `>99.9%` for values below one that round to 100%. Use plain text labels. Round independently. Never adjust the final class to make rounded values sum to 100%.
- Bold the winning value in each model column and underline its number. Mark the true row with a leading rule and a visible “True” tag in reserved space. A wrong prediction still highlights its own winning cell. When unlabelled, remove the truth marker and verdicts. Explain model scores separately from measured accuracy. Do not apply a second softmax.
- Expose each cell's class, model, score and winner status via accessible text. Use non-focusable display widgets for scores. Tab visits only interactive controls.

### Presentation mode and keyboard

F11 enters full screen, hides the toolbar, transport, path information and draggable slider, and retains the picture, probability grid, answer strip and compact frame/time/speed line. Keep the current index, speed and play state. F11 or Escape restores the previous window geometry. No mouse-triggered overlays, focus jumps, toasts or auto-hiding labels. Recording uses an external screen recorder.

| Key | Action while player has focus |
|---|---|
| Space | Toggle playback. At EOF restart at zero. |
| Left / Right | Pause and step exactly one, clamped at either end. |
| Home / End | Pause on the first / last frame. |
| E / D | Pause on the next CNN error / disagreement, strictly after this index. No wrap. |
| 1 / 2 / 3 / 4 / 5 | Set 0.25× / 0.5× / 1× / 2× / 4× and reset the scheduling origin. |
| F11 / Escape | Toggle presentation / leave presentation. |

Scope shortcuts to the player. Let dialogs, editable fields, open menus and focused controls handle their native keys first. Restore focus to the player after mouse transport actions. Dragging pauses playback and shows a live preview with the matching frame number, truth and scores. Release to seek the original video at full resolution. If a preview is unavailable, show the target number and keep the previous picture and scores together until release.

During analysis, save a JPEG preview per frame from the model input, fitted to the source aspect ratio within 256×144. Keep up to 48 MiB of preview data in memory before moving it to temporary storage. Close the cache on cancellation, failure, session replacement or exit.

## Visual checks

Use window #12171D, panel #19222B, video #0B0F13, text #EDF1F6, secondary #ACBECE, CNN #80D7C3 and baseline #FFC68A. Use “Correct” in #86E2AA and “Incorrect” in #FF9C9C. Reserve model colours for headings and bars. Use a 2 px light focus outline. Use 16 px outer margins, 8 px internal gaps and controls at least 36 px high. Use the system sans family and tabular or fixed-pitch digits. Start at 16 px body, 20 px probabilities and 26 px answer values. At full HD presentation use 24 px scores and 32 px answers.

Check 1920×1080 and 1280×720 logical client sizes, plus a 1920×1080 monitor at 150% scaling. Below 1280 logical pixels reduce gaps and move secondary actions to a menu. At 1024×640 use 14 px body, 16 px scores and 20 px answers. Allow wrapping names before clipping. Never hide a class or require scrolling through scores at these sizes. Use Qt font metrics for minimum widths and test “League of Legends” in all three answer positions.

Capture the same paused example at each size with both models and CNN alone. Check the true row, different winners, near-tied scores, missing truth, focus visibility and long names. Watch ten seconds of playback at half-size. Reject a layout that jumps when a winner changes, clips a percentage or hides the HUD.
