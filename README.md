# game-frame-classifier

CNN that maps a single gameplay frame to a game label (or **unknown**). Target games: Valorant, League of Legends, CS2, Minecraft, Overwatch 2, Marvel Rivals. Aimed at clip libraries and long VODs: auto-tag by game, or report % time per title, without forcing every frame into a title.

Menus and HUD stay in the data (they are still gameplay). Non-game junk (lobby, desktop, and similar) is out of scope for the game classes and may be dropped in cleaning and/or labeled **unknown** at inference.

## Dataset at a glance

| Metric | Amount |
|---|---:|
| Video clips processed | 1,010 |
| Video footage processed | 7,653.5 minutes (127.6 hours) |
| Frame samples before cleaning | 92,776 |
| Frame samples kept after cleaning | 67,980 |

These counts come from the November 22, 2026 dataset build.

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

| Class | Video clips | Video minutes | Frame samples kept | Source labels |
|---|---:|---:|---:|---:|
| Valorant | 269 | 373.6 | 4,005 | 12 |
| League of Legends | 207 | 1,303.1 | 11,778 | 9 |
| CS2 | 128 | 581.3 | 4,842 | 10 |
| Minecraft | 69 | 1,407.1 | 11,081 | 14 |
| Overwatch 2 | 117 | 1,282.5 | 13,663 | 23 |
| Marvel Rivals | 67 | 1,345.5 | 14,521 | 52 |
| Other | 153 | 1,360.4 | 8,090 | 22 |
| **Total** | **1,010** | **7,653.5** | **67,980** | **123** |

Video counts and durations cover recordings. Frame and source label counts also include standalone screenshots. A source label identifies a group of recordings or images and can cover more than one class. The total counts each label once across the dataset.
