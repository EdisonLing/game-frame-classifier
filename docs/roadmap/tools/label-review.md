# Label review (`gfc-review-labels`)

Score extracted frames and prioritize suspected label errors for human review.
Recognizable menus, lobbies and loading screens still belong to their game
([D06](../../design-decisions.md)). Relabel clear cutaways as Other and exclude
frames that are unusable or too ambiguous to label.

Northcutt, Jiang, and Chuang (2021), *Confident Learning: Estimating Uncertainty
in Dataset Labels*, supports ranking suspected label errors using out-of-sample
class probabilities. This reviewer uses the probability assigned to the existing
label as a ranking signal.
[Journal of Artificial Intelligence Research, 70, 1373–1411](https://doi.org/10.1613/jair.1.12125).

## Scoring

- `val` uses existing validation predictions and checks them against the
  run's recorded validation manifest.
- `score-new` scores an explicit CSV of new training slots. It checks the
  run's development manifests for overlapping clips, sessions and source
  groups, and the split ledger for protected clips. Use a checkpoint that
  has never seen the new footage, including in earlier training or tuning.
- `oof` scores existing training slots with independently trained CNN folds.
  Aliases in a configured source group stay together. Each fold trains on
  the other groups and excludes held-out groups from early stopping.
  [Grouped cross-validation for label auditing](../../grouped-label-auditing.md)
- Test splits are unavailable in the reviewer. Its scoring commands read
  only development rows and split membership metadata.

## Review

The queue shows disagreements and agreements whose current-label score is
below an adjustable cutoff (default 0.6). It also includes a reproducible
random sample of higher-scoring agreements. Clips are ranked by their lowest
queued current-label score. The localhost page shows the assigned-tier frame,
nearby slots, clip time and top three predictions. Keep (`K`), Relabel (`R`),
Exclude (`X`), Skip (`S`) and Undo (`U`) work with the keyboard. Skip leaves
the slot undecided. Review each affected slot before changing its label.
Relabel defaults to Other for frames with a game label. The Other name
defaults to `cutaway` and can be edited before saving. Press Enter from
the label or name field to save a relabel, or from the reason field to
save an exclusion.

A cleaner model might find more label errors in the next round. Measure that
separately from classification accuracy. Compare the original and retrained
model on the same independently reviewed pool of recordings that neither
model saw. Track confirmed errors found within a fixed review budget, plus
the error rate in randomly sampled agreements. Review capacity, per-class
yield and missed errors determine any change to the cutoff. Reusing the
corrected training slots to measure the reviewer would reward memorization.

## Applying decisions

The explicit `apply` step creates a new development split for retraining.
It keeps the original slot identifiers, paths and split assignments. It also
exports cleaner-compatible `quarantine.csv`, slot-level
`label_overrides.csv` and a JSON review report. Existing benchmarks retain
their original labels. For final evaluation, pass the original frozen split
to `gfc-evaluate --split-dir` so both models are scored against the same split.

```text
gfc-review-labels val --run <run-dir> --session <review-dir>
gfc-review-labels score-new --run <run-dir> --slots <new-train.csv> --session <review-dir>
gfc-review-labels oof --run <cnn-run-dir> --folds 5 --session <review-dir>
gfc-review-labels review --session <review-dir> --max-label-score 0.6 --spot-check 30
gfc-review-labels apply --session <review-dir> --out <reviewed-split-dir>
```

Keep session and output directories under `data/review/` or another private
location. By default, `apply` starts from the run's original development
split. `--base-split` can supply a verified copy of that split. For
`score-new`, the new slots are added to training. Each application needs
a new output directory.
