# Evaluation evidence

`RESULTS.md` explains the results and their limits. `summary.json` retains the
measured counts. The compressed archive preserves original frozen inputs, implementations, raw
model outputs, seals, scorecards, failed attempts and smoke receipts; it includes
synthetic data only. Absolute local paths inside historical records are provenance,
not portable commands. No values in the historical records have been rewritten.

From `context_pilot/` (after `uv sync` at the repository root, `../.venv/bin/python`
works wherever `.venv/bin/python` appears below), unpack with:

```sh
.venv/bin/python -m tarfile -e evidence/slot-extraction-evidence.tar.xz .
```

Copy the sealed results before scoring so historical records remain unchanged:

```sh
.venv/bin/python -c "import shutil; shutil.copytree('eval/slot-extraction/final-replay-results', 'eval/replayed-final')"
.venv/bin/python eval/typed_proposals.py score --packet eval/slot-extraction/final-replay-packet --out eval/replayed-final
```

This verifies frozen records; it is not fresh generation. To repeat the original
paired local-model experiment, choose a new output directory:

```sh
.venv/bin/python eval/approval_comparison.py run --packet eval/slot-extraction/paired-v2-packet --out eval/repeated-pair
```

That packet contains the original 6/8 candidate, before two posthoc repairs. The
current source includes those repairs. Fresh final-source testing needs a newly
frozen packet and an untouched set of independently authored cases. Do not describe
8/8 replay as 8/8 on a new independent sample.
