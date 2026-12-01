# Context Engine

Create a Dogwood policy from a sentence and approved context, check its interpretation,
then let a local agent execute a task through that exact saved policy.

## Run the complete demo

Open the local visual pilot with:

```sh
./pilot
```

Visit **http://127.0.0.1:8774**. Create a rule, inspect its evidence and repairs,
then run the exact saved bundle. The UI keeps a history and downloadable run
artifacts. **Fixed checks only** does not claim live-agent success. Context is
supplied explicitly; this pilot does not ingest company systems.

Start with a supplied example. Supported sentence patterns use the independent
requirements parser. Unfamiliar wording is drafted as a typed interpretation
that you must review and explicitly confirm before a policy can be released.
Missing fields, conflicting approved context and unsupported semantics stay blocked.
This is a local preview, not a general natural-language correctness guarantee.

The **Count limits in your own words** example drafts a count rule for confirmation.
Literal duration and count checks show the original model value beside any correction.
They support a bounded set of rolling-window phrases; calendar windows, conflicting
constraints and unresolved counting choices require clarification. Count checks use
scripted traces; the approval example also has live-agent scenarios.

For a clean exported copy, follow [the pilot setup guide](packaging/PILOT_README.md).
Build a new archive with `tools/package_pilot.py --out NEW.zip` using the local
Python environment. Exported archives exclude evaluation answers and run history.

The same workflow is available in the console.

From this folder, create a verified policy:

```sh
./policy create --request public_loop_examples/scoped-approval.request.json --out policy-runs/my-policy
```

Then test that saved policy:

```sh
./policy test policy-runs/my-policy --tasks public_loop_examples/approval-recovery.tasks.json
```

Use a new creation directory each time. Omit the creation directory from `test`
to use the latest creation. Add `--verbose` to either command to see context
selection, evidence, weights, extracted fields, verification, repairs, and tool
calls. Diagnostics are saved without the flag too.

The demo asks for a refund after recent manager approval. Its approved context
specifies a one-hour window, the same order, and an exact match to the actual
approved amount. Creation prints the resolved form and Dogwood code.

The test suite covers successful approval, rejection, the wrong amount, and the
wrong approver role. Each recovery scenario starts with a real guard denial,
then a live local model chooses what to do. This seeded first request is reported
as a preflight, not a model decision. A preflight is refused if its request would
already be allowed; it cannot issue a refund itself.

## What happens after a denial

Guidance comes from the verified policy fields and actual tool history. It can
suggest obtaining approval for the original order and amount, or stopping when
an external prerequisite is unsatisfied. Feedback also accompanies a refused or
incompatible approval response before another refund is proposed. The original
tool output is preserved separately from guidance. The agent has six model turns and at
most two denied tool calls. It can still acknowledge a blocked task after the
denial budget is reached. It cannot change the policy, the task target, or the
expected answers. Tool errors never count as successful refunds.

To compare against a basic denial without structured guidance:

```sh
./policy test policy-runs/my-policy --tasks public_loop_examples/approval-recovery.tasks.json --deny-only
```

To run fixed checks without a model:

```sh
./policy test policy-runs/my-policy --tasks public_loop_examples/approval-recovery.tasks.json --scripted-only
```

`component_checks_passed` means only component checks passed. A complete `passed`
result requires the configured live-agent tasks too. Test failures, task drift,
false completion claims, and exhausted budgets remain in the scorecard.

## Change the rule or context

Copy `public_loop_examples/scoped-approval.request.json`. Edit its `sentence`,
`scope`, `as_of`, or `sources`, then create again with that file. The request
contains public requirements only; it does not need a complete reference policy
or require the user to label situations. Approval metadata is a local declaration,
not authenticated organizational authority.

Supported wording includes refund ceilings (`Block refunds over $1,375`,
`Refunds above $1375 are prohibited`), inclusive boundaries (`Refunds of $1375 or
more are prohibited`), explicit attempt/completion limits, approval windows, and
the approved-ceiling/count context forms. Missing values must come from eligible
approved sources. Contradictions stop for clarification. Unfamiliar wording can enter the
confirmation flow below; unsupported semantics remain blocked. Broader natural
language is not guaranteed.

The independent requirements grammar does not use the generated draft as truth.
Incomplete structured drafts can be repaired only where public evidence supplies
the missing or invalid fields. Unknown fields and empty drafts stop for review.
At most two evidence-backed patches are allowed. Solver counterexamples are
confirmed by the real Dogwood interpreter and retained as checks. Every assembled
field must match; a six-event solver bound cannot hide a different count limit.

To inspect a separately drafted form, add `--candidate DRAFT.json` to creation.
The candidate may be a form or `{ "form": ..., "policy": "..." }`.
`./verify-policy REQUEST.json` remains a standalone creation shortcut.


## Review unfamiliar wording

For wording outside the independent grammar, creation can return
`needs_confirmation`. No executable `policy.dw` exists at that point. Read the
complete interpretation, including thresholds, boundaries, approval bindings,
time windows and any defaults. In the UI, click **Confirm interpretation & verify
policy** only if that is the rule you intend. Otherwise edit the sentence or
approved context and create a new run.

In the console:

```sh
./policy create --request my-request.json --out policy-runs/my-draft
./policy confirm policy-runs/my-draft/proposal --out policy-runs/my-confirmed
./policy test policy-runs/my-confirmed --tasks public_loop_examples/approval-recovery.tasks.json
```

`confirm` prints the interpretation and asks `Use this exact interpretation?
[y/N]`. For deliberate noninteractive acceptance, supply `--accept` and
`--proposal-sha256` with the exact displayed fingerprint. A proposal can be
submitted for confirmation once; a failed or interrupted attempt requires a new
proposal. Changing its request, sources, schema or implementation requires a
new proposal too. Existing bundles created before a code update must be recreated.

Choose **Approval in your own words** in the UI to try this path with a supplied
paraphrase and approved context. You can edit its sentence before creating a new
run.

Approval-related wording uses a focused approval extractor with the same local
model and one-call budget. It handles the approval response, approver, order,
actual approved amount and window together. Approved context can resolve a
model-declared unknown when its value is consistent; conflicting values and
independent unresolved warnings remain blocked. This does not remove the
confirmation step. Literal approver-role contradictions and recognized requests
for multiple approvals or combined approval/count policies are checked separately
from the model. These bounded checks do not establish complete understanding of
arbitrary language.

A quote is traceability, not a semantic proof. Confirmation makes the displayed
typed interpretation authoritative for this local run. The resulting policy is
rendered canonically, sampled against Dogwood, and checked against retained
approved-source tests. This does not prove the original sentence meant the same
thing or authenticate the author's identity. Local file hashes detect accidental
changes; someone with full write access can rewrite the artifacts.

Only released verified bundles can be tested. A proposed form, a completed background
job, or a generated `candidate.dw` is not an executable verified policy.

## Read the saved results

| Creation artifact | Contents |
|---|---|
| `request.json`, `requirements.json` | Public inputs, selected sources and field provenance. |
| `draft.json` | Original authoring diagnostics, when the authoring service ran. |
| `attempt-*/` | Forms, policies, verification, checks and justified patches. |
| `intent.json`, `policy.dw` | Final verified form and released policy. |
| `proposal/` | Unreleased extraction, provenance, summary and candidate policy for unfamiliar wording. |
| `proposal.json`, `confirmation.json` | Exact proposal and local author receipt in a confirmed bundle. |
| `checks.json`, `manifest.json` | Required checks, retained witnesses and artifact hashes. |

| Test artifact | Contents |
|---|---|
| `SUMMARY.md`, `scorecard.json` | Check decisions, task outcomes, errors and budgets. |
| `policy.dw`, `base.dw`, `enforced.dw` | Exact released refund policy, separate approval-tool permission, and combined enforcement policy. |
| `traces/agent-*.json`, `traces/agent-*.txt` | Actual tool calls, guidance, guard decisions and final fake-store state. |
| `model-calls.json`, `runtime.json` | Local model requests/responses, token usage and runtime identity. |
| `manifest.json` | Artifact fingerprints and the creation-manifest fingerprint. |

Testing checks bundle integrity, public requirements, required checks, canonical
policy text, schema and implementation before execution. It checks the bundle
again afterwards. The final policy is released only after creation artifacts are
written. Manifests detect changes; they are not signatures against an attacker
who can rewrite the entire local request and bundle.

The agent executes only against a fake store. A valid approval still cannot
change the original refund target. The approval-tool permission is recorded
separately and never broadens the generated refund rule.

## Run a fresh authoring comparison

Freeze cases, independent evaluation answers, source snapshots and budgets before
model generation:

```sh
.venv/bin/python eval/end_to_end.py prepare --packet eval/fresh-e2e/my-run/packet
.venv/bin/python eval/end_to_end.py run --packet eval/fresh-e2e/my-run/packet --out eval/fresh-e2e/my-run/results
```

The two arms receive the same public inputs, retrieval pool, model and upper
call budget. The baseline uses retrieval, constrained generation, compilation,
Dogwood validation, and retries on schema/compiler errors. The full engine adds
independent requirements, bounded verification and source-backed repair; it can
avoid model inference through supported grammar. This compares products, not
identical amounts of computation or a learned-attention ablation.

Every submission is sealed before evaluation answers are loaded. `REPORT.md`
shows correct/incorrect releases, abstentions, false allows/blocks, latency,
model calls and tokens. The grading implementation is frozen too. These are
synthetic development-family cases, not an AWS benchmark or a user study.

To compare recovery with and without guidance on the same saved policy:

```sh
.venv/bin/python eval/recovery_comparison.py --bundle policy-runs/my-policy --tasks public_loop_examples/approval-recovery.tasks.json --out eval/recovery-comparison/my-run
```

This uses a fresh fake store per scenario and counterbalances arm order. Read its
`REPORT.md`, `summary.json` and per-scenario traces. Completing the permitted refund
and correctly stopping the three blocked scenarios are reported separately.
Latency includes model/prompt caches and is exploratory, not a production guarantee.

## Interactive examples

The earlier interactive workflow remains available with `./policy create`
without `--request`. It asks for a context and independent demo contract, then
`./policy test` runs that contract. Use the explicit-request commands above for
the complete verified-bundle and denial-guidance workflow.

## First-time setup

Python 3.10+, Dogwood and Ollama are required:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cargo install dogwood-cli --version 1.1.0 --locked
ollama pull qwen2.5:7b
```

Start Ollama in another terminal if it is not already running:

```sh
ollama serve
```

The launcher uses `.venv/bin/python` or `python3` with Z3 installed. `CONTEXT_ENGINE_PYTHON` selects another interpreter. `DOGWOOD` selects another Dogwood executable. `CHAT_MODEL` selects another installed local model.

Supported-grammar creation works without model inference. Other wording and the live agent use Ollama. No AWS account or cloud API key is needed.

## Validate locally

The offline suite also requires Node.js on PATH for JavaScript syntax checks.

```sh
.venv/bin/python eval/standalone_validation.py
```

This runs regression tests, UI syntax checks, evidence stress cases, independent
behavioral probes and solver questions without calling a model. Read the saved
`eval/standalone/<run>/summary.json` and phase logs. Injected planners in unit tests
are explicitly marked and do not count as live-agent measurements.

Use the complete demo commands above for real verified-bundle agent execution.
The earlier `eval/local_comparison.py` and `eval/public_loop_acceptance.py` remain
available for reproducing the older authoring pilot and paired-draft replay.
Fresh end-to-end experiments use `eval/end_to_end.py` and new output directories.

## Optional browser UI

```sh
./start.sh
```

Open [the browser UI](http://127.0.0.1:8772) for interactive authoring examples.
The complete verified-bundle and recovery flow uses the console commands above;
it does not require the browser server.

Source modules and the commands above cover the supported local workflow.

## Run from the AWS Guardrails repository

From the repository root, after `uv sync` (see the root README):

```sh
./pilot                 # visual pilot at http://127.0.0.1:8774
./pilot policy create --request context_pilot/public_loop_examples/scoped-approval.request.json
./pilot policy test --tasks context_pilot/public_loop_examples/approval-recovery.tasks.json
./pilot test            # offline unit tests
./pilot validate        # full offline validation suite
```

These use the repository's shared uv environment, so no separate `.venv` or
`./setup-pilot` is needed. The launchers in this folder (`./pilot`, `./policy`,
`./verify-policy`, `./start.sh`) also fall back to that environment, and the
commands above that start with `.venv/bin/python` work as `../.venv/bin/python`.
`./setup-pilot` and `requirements.txt` remain for the exported archive.

This application keeps its own flat-module layout because creation copies these
source files into sealed workspaces and records their hashes. For that reason it
is excluded from the repository's ruff and pytest runs and is tested with
`./pilot test`, which `scripts/check.sh` runs. The repository's converter, store
and `./demo` remain separate. Dogwood 1.1.0, Python 3.10+ and an installed local
Qwen2.5 7B model are the tested configuration.

Read [the measured results](evidence/RESULTS.md) for the controlled comparison,
posthoc repairs, unresolved cases and reproduction instructions.
