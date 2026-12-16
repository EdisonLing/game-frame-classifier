# Frame demo · Implementation sequence

[Requirements and performance targets](frame-demo.md) · [Screens and shortcuts](frame-demo-ui.md)

Build in the following order. Finish each check before moving on. All paths under `demo/` below are relative to `src/game_frame_classifier/`. Keep imports of the GUI out of training and evaluation. No change to existing run formats or dataset manifests.

## 1. Package and pure data

In [pyproject.toml](../../../pyproject.toml) add `demo = ["PySide6", "av"]` under optional dependencies and `gfc-demo = "game_frame_classifier.demo.__main__:main"` under project scripts. Create an empty package initializer. The entry point creates one QApplication, holds a reference to MainWindow, shows it and returns app.exec(). Use a main guard. For a fresh CPU development environment run these commands after implementation.

~~~powershell
python -m pip install -e ".[dev,train,demo]"
python -m game_frame_classifier.demo
gfc-demo
~~~

Use a compatible existing Torch installation for accelerator testing. Never replace it during app startup. If a dependency is missing, identify the missing package and installation extra. The demo has no network or model download step.

Define frozen dataclasses in `demo/types.py`. The following are constructor fields. Use Python 3.10 syntax. A label index always refers to the ordered labels of this session.

~~~text
RunSpec(video: Path, cnn: Path, baseline: Path | None, device: str)
Span(start: int, end: int, label: int, line: int)
Stamp(index: int, pts: int | None, time_base: Fraction | None,
      elapsed_ns: int, estimated: bool)
Result(stamp: Stamp, cnn: tuple[float, ...], baseline: tuple[float, ...] | None)
Analysis(spec: RunSpec, labels: tuple[str, ...], device_used: str,
         video_size: int, video_mtime_ns: int, rows: tuple[Result, ...])
Comparison(truth: tuple[int | None, ...], errors: tuple[int, ...],
           disagreements: tuple[int, ...], labelled: int, cnn_correct: int,
           baseline_correct: int | None)
~~~

Keep truth separate so relabelling never mutates predictions. `demo/truth.py` owns parse_csv(path, labels), expand(source, count) and compare(analysis, truth). Source is None for unlabelled, an integer for a constant class or a tuple of Span for CSV. Test explicitly for None because Valorant is index zero. Read CSV with utf-8-sig, newline="", exact header and three fields per data row. Reject empty files, header-only files and unknown IDs. Ignore empty lines. Match IDs case-sensitively after trimming surrounding whitespace. Use the [interval rules](frame-demo.md#ground-truth).

Expand into a length-N tuple. For each model compute the first argmax on raw scores. Append a CNN error only for a known, mismatched truth. Count disagreements independently of truth. Use bisect_right on sorted index tuples for Next. Summary accuracy is correct / labelled and coverage is labelled / N. Use “No labelled frames” instead of dividing by zero.

**Check** in `tests/unit/test_demo_truth.py` using truth [0, 0, None, 1, 1], CNN winners [0, 1, 1, 1, 0] and baseline winners [1, 1, 0, 1, 1]. Expect coverage 4/5, CNN 2/4, baseline 2/4, errors (1, 4) and disagreements (0, 2, 4). From frame 2, D goes to 4. From frame 4 it is disabled. Test a raw tie, all gaps, a six-class run rejecting Other and a span ending exactly at N.

## 2. In-memory predictors

In `demo/predict.py` load once per analysis. Read both run.json files first. Require the CNN label tuple to equal GAMES or CLASSES and the baseline tuple to match exactly. Validate run type and required files. Only accept a baseline from the explicit trusted selection described in [Setup](frame-demo-ui.md#setup-and-analysis).

1. Extend [load_cnn_predictor](../../../src/game_frame_classifier/train.py) with keyword-only device_override defaulting to None. Preserve existing device selection when omitted. Pass "auto" or "cpu" explicitly for the player. Keep weights_only=True. In the demo validation path check payload labels, config["model"] and normalisation against run metadata and NORMALISATION. Avoid rereading checkpoints per batch.
2. Extract the existing CnnPredictor forward, transfer and softmax into a method taking normalised NCHW tensors. Call it from both paths without changing manifest order restoration. For video, apply eval_transform() once to each contiguous uint8 CHW frame and stack. Use inference_mode in the worker and model.eval().
3. In [BaselinePredictor](../../../src/game_frame_classifier/baseline.py) extract predict_features(x) from the pipeline call through column remapping and row normalisation. Keep the original manifest feature builder. For video stack histogram_features(rgb, bins) for the same frames. Verify n_features_in_ equals 3 × bins and classes_ contains each expected integer index exactly once for the demo. Keep the existing histogram until parity and timing tests justify an optimisation.
4. Expose predict_batch(images) returning CNN and optional baseline arrays shaped (B,K). Require finite values in [0,1], row sums within 1e-5 of one, B matching the input and K matching the run. Fail the batch as a unit. Convert to immutable rows before publishing. Record effective device, including CPU fallback.

**Check** in `tests/unit/test_demo_predict.py` by building temporary runs using patterns from [baseline tests](../../../tests/unit/test_baseline.py) and [CNN tests](../../../tests/system/test_train.py). Compare lossless fixture inputs with the original manifest APIs and independently check a known permutation of baseline columns. Exercise a missing file, bad feature count, NaN, class mismatch, explicit CPU and a CNN-only run where the baseline loader would raise if called.

## 3. Analysis without widgets

`demo/video.py` owns PyAV stream selection, preview, timestamps and indexed reading. `demo/analyse.py` exposes analyse(spec, cancel, progress) returning Analysis. Use a context manager for each container. A preview must never consume index zero of the analysis stream.

~~~text
snapshot video byte size and mtime_ns
load predictors and open video
for index, frame in enumerate(container.decode(stream)):
    check cancellation and reject corrupt frames
    append (stamp, resized RGB array) to pending
    if pending has 16 entries: flush()
if pending: flush()
verify source unchanged, nonempty results and consecutive indices
return Analysis
~~~

Flush checks a threading.Event before and after prediction, associates outputs by position with the original stamps, reports the completed count and clears pending. Use [PyAV bicubic reformat](https://pyav.org/docs/stable/api/video.html) to width 256, height 144, format rgb24 and a contiguous uint8 array. No full-size frames in Analysis. Never derive N from duration or container metadata.

Set elapsed_ns[0] to zero. For each later frame subtract the two adjacent raw presentation times (pts × time_base as fractions). Add the positive delta to the accumulated elapsed time. If either time is missing or the delta is non-positive, add 1 / positive stream average rate or 1/30 second. Accumulate rationally and round the cumulative value to nanoseconds. Mark estimated from the first substitution onward. Keep raw timestamps for seeking.

**Check** in `tests/unit/test_demo_analysis.py` using fake frames with times in milliseconds [100, 140, 140, missing, 260, 340] at 25 fps. Expect elapsed [0, 40, 80, 120, 160, 240]. Verify batch calls [16, 16, 3] for 35 frames, [16] for 16 and [1] for one. Exercise EOF, cancellation during a batch, decoder failure and source replacement.

## 4. Controller and worker lifetime

`demo/controller.py` owns state, session generation, requested index, displayed index, speed, clock and comparison. `demo/workers.py` owns the background operations. Use [QObject workers moved to QThread](https://doc.qt.io/qtforpython-6/PySide6/QtCore/QThread.html) with queued signals to GUI slots. Never update widgets from workers. Share only immutable results, owned image buffers and cancellation events. Retain worker and thread references until finished.

| State | Event | Required transition |
|---|---|---|
| Setup | Valid inputs, Analyse | Increment generation, freeze inputs, start worker, enter Analysing |
| Analysing | Cancel | Set event directly, enter Cancelling, ignore late success, return to Setup after cleanup |
| Analysing | Success | Validate truth against N. If invalid enter Repair labels with results retained. Otherwise request frame zero. |
| Repair labels | Valid replacement or explicit Unlabelled | Recompute comparison and request zero without inference |
| Seeking | Current reply | Commit the complete view, enter Paused or resume requested playback |
| Paused | Play | Start from displayed index or seek zero for Replay |
| Playing | Pause, last frame or step | Stop timer, invalidate pending playback, pause or seek the step target |
| Paused or Playing | Manual seek | Pause, clamp target, issue a new request, enter Seeking |
| Paused | Apply labels | Replace comparison atomically and redraw current frame. Invalid edits leave prior labels intact. |
| Any | Confirmed new session or close | Invalidate generation, stop timer, cancel, release workers and clear state before replacement or exit |

Use one terminal signal per job (succeeded, cancelled or failed), followed by cleanup in finally. Cancel cannot depend on a queued slot running inside a busy loop. Ask the thread to quit after work returns, connect finished to deleteLater cleanup and defer window close until threads finish. Never terminate threads forcibly. Report setup and analysis failures in Setup. For playback errors pause on the last good image, allow retry by reopening, or return to Setup if the source changed.

## 5. Indexed playback

`demo/playback.py` owns a separate decoder on its own worker. Keep it open for sequential reads. Requests and replies carry (generation, request_id, index). Increment request_id for each new target, pause or replacement. Discard replies unless all three fields match. Coalesce queued seeks to the latest target. Check cancellation during long forward scans.

- Cache display images by index with LRU eviction, at most 12 images and 96 MiB. Return an oversized image without caching it. Use RGB888, actual row stride and QImage.copy() before the source array goes out of scope. Only create QPixmap on the GUI thread.
- For a sequential miss, decode the next picture. For a random miss, use the [seek rules](frame-demo.md#synchronisation-and-recovery) with offsets converted to stream time-base units. Require a unique raw timestamp match at or before the target and validate subsequent timestamps. For unreliable timestamps, failed seek or overshoot reopen and count from zero. Never let a cache hit change the decoder cursor.
- Build a single view from image and analysis.rows[index] plus comparison.truth[index]. Commit on the GUI thread in one slot. The displayed index changes only here. On slow seeks leave the previous complete view intact. On repeated steps advance from the pending target.
- Use a monotonic clock and [single-shot QTimer](https://doc.qt.io/qtforpython-6/PySide6/QtCore/QTimer.html). Schedule the next deadline from the accumulated timestamp difference divided by speed. Request the next image early and present only once both ready and due. Require a paint acknowledgement from the video widget before advancing again. If late, rebase instead of skipping indices or queuing catch-up paints. Pause on minimise. Reset the origin on resume, seek and speed change.
- At N=1 keep the image visible with playback, step and seek disabled. At EOF keep the last frame until Replay. Replay includes frame zero.

**Check** in `tests/unit/test_demo_playback.py` using a fake clock and decoder. Exercise stale replies after pause, seek and replacement, a delayed paint, a cache hit followed by a sequential miss, ambiguous PTS and replay. Assert consecutive presentation indices under slow continuous playback. Ignore incidental repaints of an unchanged frame.

## 6. Wire the window and verify

Implement `demo/window.py` and `demo/widgets.py` from the [screen spec](frame-demo-ui.md). Pass a fake analysis and fake image provider through the same controller for deterministic GUI tests. Use QtTest and signal waits with deadlines instead of fixed sleeps. Skip optional integration tests when dependencies are absent in a base install. Require them to run in the demo environment.

Add `tests/system/test_demo_player.py`. Generate temporary numbered pictures with a high-contrast binary index patch, encode an H.264 MP4 with B-frames and use ffprobe -count_frames for an independent count. Decode the patch using thresholded block means so lossy compression is harmless. Keep duplicate-image and variable-time cases in separate fixtures. Compare visible index, both winners, every probability cell, true marker and timeline against expected values after forward and backward navigation. Include cancellation, invalid CSV repair, F11, Escape and closing during decode.

~~~powershell
python -m pytest -q tests/unit/test_demo_truth.py tests/unit/test_demo_predict.py tests/unit/test_demo_analysis.py tests/unit/test_demo_playback.py
python -m pytest -q tests/system/test_demo_player.py tests/unit/test_baseline.py tests/system/test_train.py
python -m pytest -q
~~~

Run the [performance check](frame-demo.md#performance-check) separately from correctness tests. Rehearse the [recording sequence](../frame-demo-proposal.md#recording-sequence) with cleared footage. Record any missed targets and actual device. Do not publish local recordings, run paths or screenshots.

## 7. Portable Windows build

Deliver a ZIP containing a [PyInstaller one-folder bundle](https://pyinstaller.org/en/stable/operating-mode.html) for Windows 11 x64. Extract the entire folder and launch GameFrameDemo.exe. The executable needs its sibling runtime directory. No installer, administrator access, internet, system Python, repository, training data, GPU or external FFmpeg executable is required on the target machine.

~~~text
GameFrameDemo/
  GameFrameDemo.exe
  _internal/
  README.txt
  notices/
  models/
    cnn/
      run.json
      best.pt
    baseline/          optional
      run.json
      model.joblib
~~~

### Portable inputs

- When frozen, locate models relative to [sys.executable](https://pyinstaller.org/en/stable/runtime-information.html), independent of the working directory and _internal. Prefill models/cnn when complete. Otherwise list missing files and allow browsing to another run. Offer models/baseline as a candidate only. Keep comparison off until enabled and require trust before loading.
- Pass CPU explicitly before model construction even for accelerator-trained runs. With a valid CNN the only required media input is a local video. Choose Unlabelled for predictions alone, select one game manually or supply CSV for ground truth.
- Provide a packaging helper taking explicit CNN and optional baseline directories. Stage copies in fresh output and reject overwrites. Create reduced run.json copies with model_type, labels and label_set. Include CNN normalisation and config containing model and batch_size. Include baseline versions and config containing bins. Use folder names when run_id is absent. Test the copies with the loaders. Never follow split_dir or copy the whole run tree.
- Compare the baseline's recorded scikit-learn, NumPy and joblib versions with the build before loading. Report mismatches and allow CNN-only operation. Use [matching dependencies for persisted estimators](https://scikit-learn.org/stable/model_persistence.html). Preserve model attribution and dependency notices. Keep weights and local footage out of source control. Only package explicitly selected, cleared models.

### Build on Windows

Create packaging/demo/launcher.py with a main guard. Call multiprocessing.freeze_support() before importing the app, then invoke the same main() as gfc-demo using absolute imports. In packaging/demo/build.ps1 use a fresh x64 environment with CPU Torch, matching torchvision, train and demo extras, PyInstaller and its hook package. Lock tested versions including Python. Build from the repository root into fresh output.

~~~powershell
python -m PyInstaller --onedir --windowed --name GameFrameDemo --paths src packaging/demo/launcher.py
~~~

Keep generated build outputs local. Verify collection of the Qt Windows platform plugin, PyAV codec libraries, Torch CPU libraries and fitted scikit-learn classes. Add targeted hidden imports for dynamically loaded estimators missed by analysis. Show startup failures in a dialog. Stage README.txt, notices and selected models beside the executable, then archive the entire directory. Document extraction, launch, model replacement and the need to retain _internal.

### Release gate

1. In a clean offline Windows VM without development tools or GPU acceleration, extract to a path containing spaces. Launch by double-click and from another working directory. Confirm no console, installer prompt or missing DLL.
2. Run a numbered MP4 with CNN alone and Unlabelled. Verify CPU selection, complete analysis, seeking, replay and presentation. Repeat with manual and CSV labels.
3. Add the trusted baseline. Compare packaged and source CPU results for all 35 fixture frames using identical inputs and weights. Require equal counts and winners and absolute error at most 1e-5 for every probability. Use a test harness or diagnostic mode outside the presentation UI.
4. Move the folder, replace the CNN and remove the baseline. Verify new predictions. Test missing weights, incompatible baseline and a read-only app folder. Errors must permit correction or CNN-only operation.
5. Record OS, ZIP size, cold launch time and packaged [performance results](frame-demo.md#performance-check). Treat the build as unverified until these checks pass.
