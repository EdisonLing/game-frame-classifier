# game-frame-classifier

CNN that maps a single gameplay frame to a game label (or **unknown**). Target games: Valorant, League of Legends, CS2, Minecraft, Overwatch 2, Marvel Rivals. Aimed at clip libraries and long VODs: auto-tag by game, or report % time per title, without forcing every frame into a title.

Menus and HUD stay in the data (they are still gameplay). Non-game junk (lobby, desktop, and similar) is out of scope for the game classes and may be dropped in cleaning and/or labeled **unknown** at inference.

## Dataset at a glance

The December 8, 2026 benchmark contains 57,497 assigned frames across seven classes.

| Metric | Amount |
|---|---:|
| Video clips represented | 1,069 |
| Video footage represented | 9,189.3 minutes (153.2 hours) |
| Frame samples before image cleaning | 111,219 |
| Frame samples kept after image cleaning | 83,790 |
| Training frames | 35,046 |
| Validation frames | 9,424 |
| Session-test frames | 7,695 |
| Source-test frames | 5,332 |
| **Total assigned frames** | **57,497** |

Footage totals use the full duration of each video represented in the benchmark.
Sample counts cover all inputs. The split counts reflect review and assignment after
image cleaning.

## The trained model

Most of this repo is data tooling (extract, clean, quality tiers, splits). The **trained model** itself is a single-frame image classifier:

| | |
|---|---|
| **Input** | One gameplay still (RGB frame) |
| **Output** | One of **seven** labels: the six games above, or **unknown** |

```mermaid
flowchart LR
  In["Input: gameplay frame"] --> CNN["Trained classifier"]
  CNN --> Out["Output: game or unknown"]
```

**Why unknown:** auto-tagging and VOD breakdowns should not invent a game when the frame is a different title, desktop chrome, or just ambiguous. Unknown frames can be skipped or bucketed when I aggregate clip-level tags.

This is **not** a video sequence model. For clip auto-tagging or “% time per game” on a VOD, I sample frames, run this same classifier on each, then aggregate (unknown does not count as a game).

## Results

The seven-class CNN and the RGB-histogram logistic regression baseline were evaluated on the same frozen test frames. Model selection used validation. The source test contains only source groups absent from training.

| Test split | Frames | CNN accuracy | CNN macro-F1 | Baseline accuracy | Baseline macro-F1 |
|---|---:|---:|---:|---:|---:|
| Held-out sessions | 7,695 | 97.36% | 97.47% | 49.02% | 42.92% |
| Held-out sources | 5,332 | 93.27% | 90.90% | 51.05% | 44.44% |
| **Combined** | 13,027 | 95.69% | 95.22% | 49.85% | 45.79% |

Across both tests, CNN accuracy was 97.69% on frames from sources seen in training and 94.67% on frames from sources absent from training.

## Pipeline

How I turn raw clips into train/eval data (and eventually train the model above). Clips are the source of truth; frames are derived.

```mermaid
flowchart LR
  Raw["data/raw<br/>Game / source / clips"]
  Cat[Catalog]
  Ext[Extract frames]
  Clean[Clean + dedupe]
  Qual["Quality (full / low)"]
  Split[Split by video]
  Aug[Augment train]
  Models[Baseline + CNN]

  Raw --> Cat --> Ext --> Clean --> Qual --> Split --> Aug --> Models
```

Status: [pipeline status](docs/pipeline-status.md).

## Going deeper

Places I didn’t take the first convenient approach. Split into **across all games** (method choices) and **per-game special considerations** (what can confound a title, and what I actually did about it).

### Across all games

#### Quality levels

**Decision**

- **On disk / friends / eval:** keep **full** and **low (CRF 45)** stills.
- **Every frame used:** half full, half low, fixed per slot (not both). The model-size gap is small enough that 2× data is not worth it.
- **Eval:** headline numbers on that mix; full and low scored separately as a diagnostic.
- **Method:** re-encode the **source video** at CRF, then extract and downscale to 256×144 (not CRF on tiny JPEGs).

**Why this shape:** at model input size, even a harsh encode barely moves the pixels. On the Valorant still below, CRF 45 is only **3.5%** mean absolute difference vs full at 256×144 (`Δ = mean(|diff|) / 255`). 1080p looks much worse; the CNN never sees that. One hard degraded setting is enough. **Medium (CRF 38)** appears in the tables only as a reference so that gap is visible.

**Alternatives rejected**

- Still-frame JPEG CRF (mush, not real stream damage)
- No quality tiers at all
- A full / medium / low **ops** ladder (too little functional difference after downscale)

More detail: [quality-encoder.md](docs/roadmap/tools/quality-encoder.md).

Same timestamp · buy-phase barrier (Valorant). Top: docs view. Bottom: **256×144** (classifier input).

**1080p**

| Full | Medium (CRF 38, ref) | Low (CRF 45, used) |
|:---:|:---:|:---:|
| ![Buy-phase full](docs/examples/quality-ladder/action_buyphase_barrier__full.jpg) | ![Buy-phase medium](docs/examples/quality-ladder/action_buyphase_barrier__medium_crf38.jpg) | ![Buy-phase low](docs/examples/quality-ladder/action_buyphase_barrier__low_crf45.jpg) |
| Δ vs full **0%** | **2.9%** | **4.9%** |

**256×144**

| Full | Medium (CRF 38, ref) | Low (CRF 45, used) |
|:---:|:---:|:---:|
| ![Buy-phase full 256](docs/examples/quality-ladder/model_input_256x144/action_buyphase_barrier__full_256x144.jpg) | ![Buy-phase medium 256](docs/examples/quality-ladder/model_input_256x144/action_buyphase_barrier__medium_crf38_256x144.jpg) | ![Buy-phase low 256](docs/examples/quality-ladder/model_input_256x144/action_buyphase_barrier__low_crf45_256x144.jpg) |
| Δ vs full **0%** | **1.8%** | **3.5%** |

#### Leak-free splits

Split by **video/session**, not by frame, so near-duplicate frames from the same clip cannot leak across train and test.

#### What counts as a frame

Keep menus and HUD (still gameplay). Filter lobby / desktop / facecam-heavy separately; that is not the same as “anything with a UI.”

#### Baseline before CNN

Colour histogram + logistic regression first, then a small CNN, so I can see what spatial / HUD structure actually adds.

### Per-game special considerations

Game identity is not only “the art style.” Many cues are **user- or settings-specific**. If training data mostly shares one setup, the model can overweight those pixels and fail when settings differ. For each game I track **overfit risk** vs **what I actually did** (including “not yet”).

#### Valorant

| Factor | May affect the model | What I did |
|---|---|---|
| Enemy outline / highlight color (incl. color-blind modes) | Overfit to one outline color; other colors look “less Valorant” | Not diversified yet; mostly my settings in personal clips |
| Corner FPS / net / shooting-error graphs | Overfit to my recorder overlay habit; clips without graphs (or different layouts) look different | Often on in my captures; not stripped; need other sources without them |
| Map overlay / scoreboard / buy menu open | Large UI depends on what the player toggles; easy to overfit to “menu-heavy” frames from one person | Kept as valid gameplay (cross-game rule); must mix open vs closed UI across sources |
| Crosshairs, HUD scale, agents, skins | Overfit to my crosshair / agents / cosmetics instead of stable game chrome | Left in; no normalization; rely on more players / sources later |
| In-game graphics quality | Overfit to one softness / FX level before CRF tiers | Not locked; need clips from other graphics presets when possible |

Other titles get the same two-column treatment when I add clips for them.

## Docs

- [Docs index](docs/INDEX.md)
- [Pipeline status](docs/pipeline-status.md) (done vs missing; interim batch vs frame_sources)
- [Pipeline timing](docs/pipeline-timing.md) (extract wall-time rates)
- [Handoff sizes](docs/handoff-sizes.md) (contributor pack size/time)
- [Data layout](docs/data-layout.md) (`data/raw/<Game>/<source>/...`)
- [Frame Export Kit](docs/roadmap/tools/frame-export-kit.md) · [Ingest pack](docs/roadmap/tools/ingest-pack.md)
- [Project roadmap](docs/roadmap/ROADMAP.md)
- [Design decisions](docs/design-decisions.md)

## Appendix: Dataset by class

| Class | Video clips | Video minutes | Train | Validation | Session test | Source test | Total frames | Source groups |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Valorant | 323 | 1,349.5 | 8,542 | 598 | 537 | 324 | 10,001 | 52 |
| League of Legends | 204 | 1,302.5 | 3,374 | 1,633 | 1,664 | 722 | 7,393 | 10 |
| CS2 | 146 | 1,156.9 | 1,781 | 331 | 339 | 2,119 | 4,570 | 14 |
| Minecraft | 69 | 1,407.1 | 3,810 | 1,943 | 1,105 | 1,300 | 8,158 | 14 |
| Overwatch 2 | 117 | 1,282.5 | 3,284 | 2,067 | 2,033 | 239 | 7,623 | 23 |
| Marvel Rivals | 67 | 1,345.5 | 10,727 | 1,106 | 877 | 343 | 13,053 | 52 |
| Other | 143 | 1,345.3 | 3,528 | 1,746 | 1,140 | 285 | 6,699 | 79 |
| **Total** | **1,069** | **9,189.3** | **35,046** | **9,424** | **7,695** | **5,332** | **57,497** | **166** |

Video counts use the class recorded for each clip. Frame and source-group counts follow
the assigned frame labels. A source group can contribute to more than one class.
The total counts each source group once.
