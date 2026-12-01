# Guardrails local authoring preview

Write a refund rule, inspect the context behind its interpretation, and run a
local agent through the exact verified policy. Everything executes on your
machine against a fake store.

Start with a supplied example for refund approvals, amount conditions or count
limits. Known patterns use an independent requirements parser. Unfamiliar wording
can produce a grounded typed proposal, requiring explicit author confirmation.
Missing or conflicting fields remain blocked. This preview does not guarantee
unrestricted natural-language accuracy or production authorization.

## Install and open

Use Python 3.10+ and Dogwood 1.1.0. Install Dogwood separately if needed:

```sh
cargo install dogwood-cli --version 1.1.0 --locked
./setup-pilot
./pilot
```

Open **http://127.0.0.1:8774**. `PORT=8775 ./pilot` chooses another local port.
Setup installs the pinned Python dependency into `.venv`. For an offline wheel
directory, use `PILOT_WHEELHOUSE=/absolute/path/to/wheels ./setup-pilot`.

Live model execution needs an already installed Ollama model. In a separate
terminal, start Ollama and, when required, download the default model yourself:

```sh
ollama serve
ollama pull qwen2.5:7b
```

The 7B model needs memory in addition to the Python process and operating system.
An 8 GB laptop is not qualified by this package. `CHAT_MODEL` selects another
installed local model, whose quality must be evaluated separately.

## Try the workflow

1. Keep **Recent manager approval** selected and click **Create & verify policy**.
2. Inspect the resolved one-hour window, manager role, same-order relation and
   actual-approved-amount binding. Expand the evidence and verification details.
3. Choose the one-hour approval test contract and click **Run saved policy**.
4. Inspect each real tool call, denial, approval response, guidance and final store
   state. One scenario completes; three should stop without a refund.
5. Use **New run** to repeat the same rule with a fresh snapshot. Nothing is learned
   or promoted silently. Saved runs remain in the history and can be downloaded.

The approval scenarios deliberately seed an initial guard denial, then a live
model chooses recovery actions. The seed is not counted as a model decision.
**Fixed checks only** skips the model and does not claim live-agent success.

The source approval records are synthetic local declarations, not authenticated
organizational approvals. Context is explicit; no company systems are connected.
The test contract is independent of the policy. A changed rule may legitimately
disagree with its fixed expected answers.

## Console alternative

```sh
./policy create --request public_loop_examples/scoped-approval.request.json --out policy-runs/my-policy
./policy test policy-runs/my-policy --tasks public_loop_examples/approval-recovery.tasks.json
```

Use a new output directory each time. Add `--verbose` to inspect intermediate
steps. The released policy stays fixed throughout execution. The agent has six
model turns and at most two denied tool calls; it must preserve the original
refund target. Approval-tool permission is saved separately.

Creation artifacts contain public inputs, provenance, repairs, checks, policy
and file hashes. Execution artifacts contain scorecards, actual model calls,
tool traces and the policy fingerprints. Read failures and review states as
failures or unresolved results, even when a background job has finished.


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

`PACKAGE_MANIFEST.json` fingerprints the shipped files. These hashes detect
accidental changes; they are not an authenticated release signature.
