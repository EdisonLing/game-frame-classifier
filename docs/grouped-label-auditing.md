# Grouped cross-validation for label auditing

A model can memorize an incorrect training label and then assign it high
confidence. Holding out individual frames can produce a similar result when
nearby frames from the same recording are still in training. Grouped
cross-validation holds related footage out together and gives each eligible
training frame a score from a model that was fitted without its group.

This score is an **out-of-fold prediction**. The reviewer uses the probability
assigned to the existing label, along with disagreements between the recorded
label and the top prediction, to prioritize a human review. A low score can
also indicate a hard example or an unfamiliar overlay. Confident Learning
describes low probability on the given label as a heuristic for finding
label errors. [Northcutt, Jiang, and Chuang, *Confident Learning* (2021)](https://doi.org/10.1613/JAIR.1.12125)

## How the folds work

1. Assign whole source groups to folds. Aliases associated with the same
   producer belong in the same group. With five similarly sized folds, each
   model uses roughly four fifths of the training slots and scores the
   remaining fifth. Group sizes can make the actual proportions differ.
2. Train a fresh CNN for each fold with the reference run's configuration.
   The reviewer excludes the held-out groups, matching clips, recording
   sessions, and frame paths from both fitting and early stopping. Each
   fold needs training examples for every supported class and independent
   validation rows for early stopping.
3. Score only the held-out slots with that fold's checkpoint. Combine the
   results so each eligible slot has exactly one prediction. The session
   records the fold assignments, checkpoint hashes, and model configuration.
4. Review model disagreements and low scores on the recorded label. Sample
   higher-scoring agreements too, so errors the ranking misses can still
   surface. Keep, relabel, or exclude each reviewed slot based on the frame
   and its context.

The fold runner uses configured source groups and known recording identifiers
and paths. Duplicate footage under unrelated identifiers can still cross
folds. A reused configuration may also reflect earlier tuning on this
dataset. Treat fold predictions as a triage signal and reserve fresh
recordings for an independent comparison of reviewers.

## Running the audit

```text
gfc-review-labels oof --run <reference-cnn-run> --folds 5 --session <review-session>
gfc-review-labels review --session <review-session>
gfc-review-labels apply --session <review-session> --out <reviewed-development-split>
```

Keep the session and reviewed split under `data/review/` or another private
location. The reviewer applies decisions to a separate development split
for retraining. Benchmark test rows are outside the audit.
[Label review tool spec](roadmap/tools/label-review.md)

## Measuring the audit

| Question | Measurement |
|---|---|
| Does ranking save review time? | Track confirmed label errors per 100 reviews and per review minute. Compare against a random review sample drawn from the same eligible pool. |
| What does the queue miss? | Spot-check higher-scoring agreements and report the number sampled and the error rate in that sample. Break out results by class where sample sizes permit. |
| Do the corrections improve classification? | Retrain on the original and reviewed data using the same configuration and comparable optimizer budgets. Report label changes and exclusions separately, then compare both models on the same frozen test splits. |
| Does a model trained on cleaner data find more errors? | Score the same independently labeled recordings with both checkpoints. Keep those recordings outside either model's training and tuning. Compare confirmed label errors found within the same review budget. |

Record the dataset snapshot, grouping rules, fold sizes and class coverage,
review criteria, number of decisions, and any changes in class balance.
The last two questions measure different outcomes. A model may classify
frames more accurately while still missing some types of label error.
