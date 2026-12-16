# Frame classifier demo proposal

**Stage 7 · Proposed** · [App specification](tools/frame-demo.md) · [Roadmap](ROADMAP.md)

## Product brief

The primary deliverable is a desktop player for **recorded walkthroughs**. The secondary use is live projection. Build the Python + PySide6 option below. Use PyAV for both decode passes so the application owns frame identity. Use Qt Widgets for the view and existing training code for model loading. The recording tool stays outside the app.

The question for each pause is “Which game did each model favour, and how much probability did it assign to the actual game?” Give the distribution a permanent place beside the footage. A label alone cannot distinguish a narrow win from a confident miss. Show every class on the same scale and in the same order throughout playback.

| Document | What it specifies |
|---|---|
| [Player requirements](tools/frame-demo.md) | Inputs, frame identity, correctness, failure handling and release checks |
| [Screen specification](tools/frame-demo-ui.md) | Setup, player, probability grid, recording mode, layout and keyboard behaviour |
| [Build sequence](tools/frame-demo-build.md) | Package layout, data contracts, worker lifecycle, playback algorithm and test fixtures |
| [Portable Windows build](tools/frame-demo-build.md#7-portable-windows-build) | Offline distribution, replaceable models and clean-machine tests |

## Recording sequence

1. Before capture, select a short labelled clip and compatible runs. Analyse, check coverage and rehearse the stops. If a chosen clip has no disagreement, use a different example or explain agreement.
2. Enter presentation mode on frame zero and start external capture. Introduce the ground truth, the two winning scores and the matching rows in the distribution.
3. Play at normal speed. Pause on a disagreement with D. Read the probabilities assigned to the true game, then compare each model’s strongest alternative.
4. Step across a change in prediction. Replay the moment at quarter speed. Use E to show a CNN error when available. Avoid attributing a decision to the HUD or colour from scores alone.
5. End capture before leaving presentation mode. For a live audience, optionally open Summary to explain the labelled denominator. A short recording illustrates behaviour and cannot establish generalisation.

A successful take needs no visible file selection, mouse hovering or post-production score overlays. Keep source paths, run identifiers, diagnostics and transport controls out of the captured view. Preserve truth, scores, frame number and time. The capture rate can differ from the video rate. Use stepping or slower playback to demonstrate individual frames.

## What to show

Open a labelled gameplay video, pause at a moment where the CNN gets the game right and the colour baseline misses, then step through the transition. The audience sees the original frame, the supplied answer and each model's own prediction together. A second useful stop is a CNN mistake. A presenter should be able to find either without scrubbing through minutes of footage.

Build a local desktop player in **Python with PySide6, PyAV, PyTorch and scikit-learn**. Analyse once before playback. This lets a slower laptop present a prepared clip smoothly and lets the presenter revisit a frame without running inference again. The trade-off is a wait before the first complete playback. Show progress and a preview during analysis. Keep the app open for the presentation.

This proposal assumes local files, trusted project runs and a short, silent demo on Windows. No server, retraining or change to the [clip tagger](tools/clip-tagger.md) is required. A sampled vote would hide the brief errors this demo should expose.

## Stack decision and alternatives

| Stack | Good fit | Main cost here |
|---|---|---|
| Python + [Qt Widgets via PySide6](https://doc.qt.io/qtforpython-6/) + PyAV | One process owns decoding, frame identity, controls and both existing model loaders | New GUI and decoder dependencies. Keep work off the UI thread and test installation on the demo machine. |
| Python + local HTTP server + TypeScript and Canvas | Browser presentation, especially if reusing the label review UI | Exact stepping needs an indexed frame service or a controlled browser decoder. A separate video clock can drift from results. |
| Python + Streamlit + rendered video | Quick walkthrough with text baked into a shareable movie | Encoding adds a wait. Interactive stepping and disagreement navigation need custom controls. |
| Rust + egui + FFmpeg + ONNX Runtime | A standalone product where distributing Python is a problem | Export and verify the CNN, package a compatible runtime, reproduce the histogram and fitted pipeline, and test device support. Keeping a Python worker instead retains both environments. |

## Would Rust make it faster?

The first target is 1080p30. That gives 33.3 ms per frame at source speed, or 16.7 ms at 60 fps. With separate passes, analysis can exceed either budget without losing a prediction. Playback has its own decode and paint budget.

A local CPU probe used the tuned seed 361 seven-class CNN and a seven-class 16-bin baseline. These timings measure compute on already resized frames. They say nothing about model quality or full player throughput.

| Warm work, ms per frame | Batch 1 | Batch 16 | Batch 32 |
|---|---:|---:|---:|
| CNN forward and softmax on prepared tensors | 6.38 | 5.83 | 6.06 |
| Histogram and fitted pipeline probabilities | 3.40 | 3.20 | 3.24 |
| Evaluation transform and both predictors together | 10.00 | 8.70 | 8.47 |

Method (2026-12-16): CPU PyTorch 2.14.1, eight Torch threads, evaluation and inference modes. Generate 96 uniform random uint8 RGB images at 256×144 with NumPy default_rng(42). Time one warm-up pass and take the median of three further passes per batch size divided by 96. Time the combined path separately. Exclude file I/O, loading, decoding, resizing, label mapping and rendering. Random colours can cost a different amount to histogram than gameplay.

At batch 32 the combined rate was about 118 frames/s. Even eliminating **everything except** the measured CNN work would give roughly 1.4× on that compute path if CNN time stayed fixed. Replacing the Python shell alone leaves the PyTorch operations in place. A different inference runtime could change CNN time and should be benchmarked separately.

A cheaper experiment worked on the same 96 inputs. Count each channel's 256 byte values with NumPy bincount, sum contiguous groups of 16 and normalise as in the baseline. The feature arrays matched exactly. In a separate feature-only test the median fell from 2.63 to 0.17 ms/frame. Validate on real clips and retain the reference implementation for other bin counts before considering this optimisation.

**Recommendation:** defer Rust. No Rust, GPU or end-to-end player comparison has been run. First measure the [acceptance targets](tools/frame-demo.md#performance-check) with real footage. If analysis is slow, compare batching, the histogram change and the available PyTorch GPU path. If decoding dominates, measure resizing and frame copies. If the same non-model step still consumes at least a quarter of wall time and a target is missed, prototype just that step in Rust. Require identical frame results and a repeatable end-to-end improvement large enough to meet the target before adding a second build system.

## Delivery order

1. Prove frame coverage and model parity in a headless runner. Record per-stage timings.
2. Add the player, labelled ranges, stepping and error navigation. Rehearse once with each model configuration.
3. Profile the presentation machine and prepare a short cleared clip with known labels. Retain an example of each model failing if the clip contains one. Keep demo accuracy separate from [held-out results](../results.md).
