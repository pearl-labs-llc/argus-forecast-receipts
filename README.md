# ARGUS forecast receipts

A public, append-only record of ARGUS's weekly forecasts of the Ukraine front line. Each record is committed **before** the outcome is known and scored **after**, under a rule written in advance.

## What is forecast
- **Question.** For each 20 km cell along the front, the probability that Russian forces gain any ground (at least 0.05 km²) in the next 7 days, as shown on the DeepStateMap (DSM) front-line map.
- **Size.** About 176 cells per week.
- **Models.** G (ground state only) is the pre-registered primary model. M (ground state plus event reports) is a secondary model.

## How a week works
1. **Issue.** A forecast is issued from one DSM map date. Its sha256 hash is published in `receipts.csv` as soon as it is issued.
2. **Confirm.** A confirmer other than the operator confirms, before the outcome map exists, that the forecast was committed in time. Today the operator and the confirmer are separate automated agents run by ARGUS. This is separation of duties, not third-party audit.
3. **Reveal and score.** Seven days later, against the next DSM map:
   - the per-cell probabilities are revealed in `reveals/`, so anyone can recompute the hash with `verify.py`;
   - a new `receipts.csv` line for the same forecast records its status as `resolved; revealed`. Every commitment field (hash, dates, counted flag, publication date) is copied unchanged from the first line, and the earlier line is never edited. The newest line is the current status;
   - the scores are added to `scores.csv`. A score is accepted only once the forecast's newest status is `resolved`.
4. **Nothing is edited or deleted.** Misses stay. Missed weeks are recorded as missed.

## The rule
- `SCORING-RULE-v1.md`, sha256 `49f3dffb2d502a04a6297bb5a1bfcf98cd29199d8f1f8790be6b7d775e119dbb`, approved 2026-10-12 before the first counted forecast resolved.
- **Skill claim.** After 8 independently confirmed weeks, ARGUS claims skill for G only if G beats climatology in Brier score with a week-blocked bootstrap 95% interval entirely above zero.
- **Otherwise** this page will say there is no demonstrated skill.

## Advance forecast (second record)
From 2026-10-25 a separate, pre-registered forecast of how much ground (km² per cell) is gained each week runs in `advance/`. It has its own rule (sha256 `2e78412f…e320`) and its own receipts. Its honest expectation is stated up front in `advance/README.md`.

## Reference baseline (`baselines.csv`)
From the forecast issued on 2026-10-25, each resolved week can also get one row in `baselines.csv` for PERS, a "same as last week" reference baseline. Its method is fixed in `SCORING-RULE-v1-ADDENDUM-2.md` (sha256 `da72220e…53fa`), which is published here byte for byte and pinned by the integrity check. The owner approved that hash in writing on 2026-10-25, so it is in force.
- **What PERS is.** A cell that recorded a gain in the 7 days before the issue map gets the historical rate of a gain in the week after a gain. Every other cell gets the historical rate of a gain in the week after no gain. Both rates come from the 52 weeks before the issue map, so PERS reads no map after it.
- **A reference baseline, not a model.** PERS is not part of the sealed forecast and is not in the reveal. G alone is counted under rule v1, `scores.csv` stays G-only, and PERS never changes the rule v1 result.
- **What each row holds.** The forecast id, the hash of the sealed PERS file (`persistence_sha256`), the cell and gain counts (equal to G's for the same week), and PERS's Brier score, log loss and AUC. The last column is PERS's top-10 hits averaged over random tie-breaking: PERS gives only two probability values per week, so many cells tie at tenth place and the count can be fractional.
- **What is not published.** Per-cell PERS values. They amount to last week's gain map.
- **Which weeks.** Only weeks issued on or after 2026-10-25. The weeks 2026-10-02, 2026-10-11 and 2026-10-18 never get a row, because the baseline was chosen after their outcomes were known.
- **Comparison.** After 8 counted weeks, addendum 2 section 4 compares G's Brier score with PERS's. That result is reported beside the rule v1 result and never replaces it.

## What this is not
- **Not evidence of skill yet.** 5 weeks counted; not evidence of skill (mdo-front-2026-10-11, mdo-front-2026-10-18, mdo-front-2026-10-25, mdo-front-2026-11-01 and mdo-front-2026-11-08, scored on the 2026-10-18, 2026-10-25, 2026-11-01, 2026-11-08 and 2026-11-15 maps). The rule's test runs after 8 counted weeks.
  - The first row (2026-10-02) was issued before an independent confirmer existed, so it never counts.
  - Single weeks are not evidence.
- **A research model.** It is not calibrated against any public benchmark and is not an operational product.
- **Inputs are not published.** No DSM or event-report data appear here, only hashes, per-cell probabilities and scores.
- **Disclosure.** The 2026-10-11 hash was first published here on 2026-10-12, one day after issue. Its earlier commitment is a private git commit (2026-10-11T16:21:14Z) and the separate confirmer's record. From now on, each hash is published here when it is issued.

Pearl Labs LLC · ARGUS.

## Verify the public record

Before publishing, run `python3 check_integrity.py --base origin/main` and
`python3 -m unittest discover -s tests -p 'test_*.py'`. These use only Python's
standard library and Git; they do not fetch source data, run models or rescore
forecasts. Fetch `origin/main` first if your checkout is behind.

The integrity check preserves the exact published CSV prefix and reveal bytes,
verifies reveal hashes against receipts, validates table schemas and numeric
ranges, and pins the four published scoring-rule files, including the
documented editing artifact in rule v1. Corrections belong in a new version or
an erratum; do not rewrite an existing receipt, score, reveal or approved rule.
This validates publication integrity, not the truth of outcomes or the
independence of confirmations.

The `receipt-integrity` pull-request status uses one standard Linux runner with
a two-minute timeout, cancels superseded runs and skips validators for unrelated
paths. There are no scheduled or post-merge runs, dependency installs, database
services or model jobs. Public-repository standard GitHub-hosted runners have no
Actions minute charge. The workflow runs on every PR so requiring this status
does not leave documentation-only PRs waiting on a path-filtered check.

## Errata
- **2026-10-12, `SCORING-RULE-v1.md`.** The file's last two lines (`EOF` and a `cd … shasum` shell command) are an editing artifact from when the file was written. They are not part of the rule.
  - The file is kept byte-for-byte as approved and published, so its sha256 `49f3dffb…9dbb` stays verifiable.
  - The rule is everything above those two lines.
- **2026-10-12, proposed `SCORING-RULE-v1-ADDENDUM-1.md`** (sha256 `c5949b414c08934d709b28621f67b640ed7782a4e088a784eca9692cd1e0a943`).
  - **What it does:** pins the bootstrap method that rule v1 §4 left unspecified: the random generator, the resampling and the percentile method. No decision threshold changes.
  - **Timing:** published before the first counted week resolves on 2026-10-18.
  - **Status:** proposed, pending owner approval.
  - **Approved by the owner on 2026-10-12, before any counted week resolved.** It is in force with rule v1.
