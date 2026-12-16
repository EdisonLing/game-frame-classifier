# Frame classifier player (`gfc-demo`)

**Stage 7 · Proposed** · [Proposal and stack comparison](../frame-demo-proposal.md) · [Roadmap](../ROADMAP.md)

## Scope

Implement a local **Python + PySide6 Qt Widgets** player. Read this page for required behaviour, the [screen spec](frame-demo-ui.md) for layout and controls and the [build sequence](frame-demo-build.md) for algorithms and tests. The earlier stack comparison is background. Ship one desktop implementation. Exclude training, annotation editing beyond label selection, capture, rendered exports, audio, persistent caches and clip-level votes.

## Presenter workflow

1. Launch `gfc-demo` from source or `GameFrameDemo.exe` from the [portable Windows folder](frame-demo-build.md#7-portable-windows-build) and select a local video, a CNN run folder and optionally a baseline run folder. Show the run names, selected device and first frame. Offer Auto and CPU in development. The portable build uses CPU only. Use the existing device resolver for Auto and show the effective device.
2. Select a whole-video label, load a range CSV or explicitly choose Unlabelled. Show the source of the ground truth. Enable Analyse after validation.
3. Show decoded frame count, elapsed time, throughput and Cancel. Use an indeterminate progress bar when duration is unknown. Open playback paused on frame 0 after a successful analysis.
4. Press Space to play or pause, Left/Right to pause and step one frame, or drag the timeline to inspect a frame. Offer 0.25×, 0.5×, 1×, 2× and 4× speeds, full screen, Next CNN error and Next disagreement. Stop at the last frame. Replay starts at zero.
5. Press F11 for presentation mode before starting external capture. Keep the full distribution visible beside the video in both windowed and presentation modes. Exit with Escape. See the [paused example](frame-demo-ui.md#player-layout).

## Frame output

For each decoded frame display the original picture, frame position, elapsed time, supplied truth, predicted class and top probability, plus every class probability. Add the same outputs for the baseline when enabled. Model confidence means the winning probability. Always use the unsmoothed scores for the current frame.

Keep the labels outside the picture so the HUD stays visible. Display the top class and its probability from each enabled model. Compare exact class IDs before formatting names or rounding scores. Use text as well as colour. Hide all baseline controls and results when absent. Disable navigation when no later match exists. Disagreement compares predictions even on unlabelled frames. Error navigation requires known truth.

## Ground truth

Use the exact labels in the CNN run. A whole-video choice applies to every decoded frame. For montages, accept UTF-8 CSV with zero-based frame numbers and exclusive ends.

```csv
start_frame,end_frame,label
0,450,Overwatch_2
450,900,Marvel_Rivals
```

Frame 449 belongs to Overwatch 2 and 450 to Marvel Rivals. Reject malformed headers, non-integers, negative starts, empty or reversed intervals, unsorted or overlapping rows, and unsupported classes. Report the line number. Check ends against the actual decoded count at EOF. Allow correction without rerunning the models.

Gaps display **Unlabelled** with no correctness indicator. Never infer truth from the filename, a prediction or nearby sampled stills. `Other` is a real class only for a run that includes it. No confidence threshold, smoothing or voting. Summarise correct / labelled frames separately per model with coverage (labelled / total). Omit accuracy at zero coverage. These are descriptive counts for this video, which can contain many near-identical frames.

## Model and video contracts

- Install the existing `train` extra plus an optional `demo` extra for PySide6 and av. Verify both loaders in the same environment before rehearsal. Keep baseline imports lazy for CNN-only use.
- Use [load_cnn_predictor](../../../src/game_frame_classifier/train.py) with `run.json` and `best.pt`. Add a device override so CPU selection applies before moving weights. Validate checkpoint labels, architecture and normalisation against the run and evaluation code.
- Use [load_baseline_predictor](../../../src/game_frame_classifier/baseline.py) with `run.json` and `model.joblib`. Require identical ordered labels and valid feature dimensions. Warn before loading and accept only trusted runs because [joblib can execute code during loading](https://scikit-learn.org/stable/model_persistence.html). On failure offer to remove the baseline explicitly.
- Support local H.264 MP4 first. Decode the first non-cover video stream in presentation order through EOF, including delayed frames. Keep repeated images. No audio, sampling, frame-rate conversion, cleaning or quality-tier generation. Display at source aspect ratio. For inference use the same decoded picture resized bicubically to 256×144 RGB uint8, matching the extractor geometry.
- Existing evaluation methods take manifest rows and paths. Factor out in-memory batch helpers shared with evaluation. Send contiguous CHW tensors through [eval_transform](../../../src/game_frame_classifier/dataset.py), model.eval(), inference mode and softmax. Feed the same RGB bytes to histogram_features with the run's bins and pipeline.predict_proba. Reuse the baseline class-column mapping and normalisation. Take the first maximum in label order on ties.
- Start at batch 16, flush the final partial batch and reject malformed or non-finite outputs. Store one session row per frame with index, presentation timestamp and time base, plus ordered probability vectors for enabled models. Keep optional truth in a parallel array keyed by the same index. Require consecutive indices and matching output counts before marking ready.

## Synchronisation and recovery

Run analysis on a worker with bounded input batches. Keep results in memory and discard full-size pictures after processing. Use an independent playback decoder with a bounded cache of nearby pictures. One UI update commits the image, timestamp, labels and timeline cursor for the same index. Discard stale worker replies after a seek or session change.

Drive playback by presentation time relative to the first frame using a monotonic clock. Never compute frame identity from nominal fps. For variable-rate video preserve the timestamp gaps. For missing or non-increasing timestamps use a positive nominal frame duration for that step (otherwise 1/30 s), mark timing estimated and retain the original timestamps. If playback falls behind, request the frame due at the current media time. Every analysed frame remains available for stepping and scrubbing.

For a cache miss, [seek backward to a keyframe and decode forward](https://pyav.org/docs/stable/api/container.html). Match a unique indexed timestamp before counting to the target. If ambiguous or unavailable, reopen and count from zero. Check source size and modification time before reopening. Invalidate results if the source or selected runs change. Label edits only recompute comparisons.

Cancel releases the worker, decoder and partial session. Report an empty stream, decode error, invalid run or device failure with the affected input and last successful index where available. Never report partial results as complete. Offer a CPU retry after device failure. Leave source files and run folders untouched.

## Acceptance tests

- The [seven implementation stages and release checks](frame-demo-build.md) pass. Complete the [visual checks](frame-demo-ui.md#visual-checks) with the longest class name and both baseline settings. Verify F11 keeps all numeric scores readable while hiding filenames and controls. A viewer can identify the true class, both winners and both scores for the true class from one paused frame.

- Compare a 35-frame numbered fixture against an independent decoded frame count. Inspect frames 0, 15, 16 and 34, seek in both directions and replay. Include repeated pictures, reordered encoded frames and variable timestamps. Verify the displayed number and both prediction rows always agree.
- Compare both adapters on identical lossless RGB inputs against manifest evaluation. Require equal top classes and probabilities within 1e-5 absolute on CPU. Test six and seven classes, permuted baseline columns, mismatched runs and CNN alone.
- Check the CSV boundary above, a gap, invalid rows and past-EOF ranges. Confirm correct denominators, navigation and hidden baseline UI. Cancel mid-batch, replace the clip and verify no stale results appear.

## Performance check

On the presentation computer, run a 60-second 1080p30 clip and a 1080p60 stress clip three times each with and without the baseline. Separate cold startup from warm analysis. Log device, batch size, decode/resize, transforms, CNN, baseline, peak memory, playback duration and seek-to-paint latency. Synchronise accelerator timings. Check the decoded count against an independent FFmpeg pass.

Proposed targets for 1080p30 with both models are median warm analysis within 60 seconds, all 1,800 frames presented in 60 ± 2 seconds at 1× for a constant-rate fixture, and cached step-to-paint under 100 ms at the 95th percentile over 100 steps. Report 60 fps separately. Preserve every frame even when a target is missed.
