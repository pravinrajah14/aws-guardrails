# Duration and count extraction update

This update repairs the known twenty-minute duration error and the three count rules previously withheld because the general prompt treated framework scaffolding as missing intent. Changes apply only to the private prototype; consultant code and expected answers are unchanged.

## Measured results

| Evaluation | Saved version | Updated version | Qualification |
| --- | ---: | ---: | --- |
| Frozen paired generation: correct proposals | 2/8 resolvable | 6/8 resolvable | 14 cases, identical public inputs and evaluation labels |
| Frozen paired generation: incorrect proposals | 2 | 0 | Both baseline mistakes were on negative controls; nothing was released |
| Frozen paired generation: controls withheld | 4/6 | 6/6 | Ambiguous, negated, compound and unsupported requests |
| Four previously known duration/count regressions | 0/4 | 4/4 | Included in the paired evaluation; exposed development cases |
| Final gate replay after two additional parser repairs | — | 8/8 correct; 6/6 controls withheld | Posthoc replay of sealed focused drafts; no new model generation |
| Fresh follow-up on those two repairs | — | 2/2 correct | New generation on exposed E01/E04; not an untouched holdout |
| Historical composite raw-draft regression | 16/24 | 16/24 | 36 exposed cases, 12 controls withheld, zero incorrect proposals |

The paired study used the installed Qwen2.5 7B, one call per case, seed 7, temperature zero, 1,000 generated-token maximum and an 8,192-token context budget. Each arm made 14 calls; generated tokens were 3,759 and 3,862 respectively. Both arms sealed outputs before scoring. No hidden answer was supplied to generation, no author acceptance was inferred, and no evaluation policy was released. This is one repetition with synthetic examples, not a user study or comparison against AWS.

E01–E06 were written by a separate expert agent before implementation and seen during design; they are independently authored design challenges, not a blind holdout. C02/C07/C08/F02 are known regressions. N01–N04 are implementation-agent-authored controls frozen before inference. The larger historical cases are also exposed. Prior replay attempts that lacked raw extracts are retained as failed replay artifacts and are not counted as successful tests.

The original paired candidate unnecessarily withheld E01 ("at or before") and E04 (a reference to "this attempt" after a completed-count predicate). These were fixed after seeing the results. The final 8/8 result is therefore explicitly a development replay. Fresh model generations of both affected cases passed afterward. The original 6/8 result remains unchanged in `paired-v2-results/`.

## What changed

- `literal_slots.py` reads a bounded set of explicit durations and count phrases. Positive rolling windows up to 24 elapsed hours are normalized, including "twenty minutes" and equivalent `60m` / `1h` source values. Ranges, alternatives, lower bounds, calendar windows and negated time stay blocked.
- `typed_intent.py` uses a focused count prompt with an explicit framework scaffold. Missing business choices and independent model issues still prevent confirmation. Literal corrections retain the original model value, exact source text and parser name. Mandatory source conflicts remain blocking; source records are never rewritten.
- Attempt counts include the current request. Completed counts use prior successful responses. A predicate allowing at most N prior completions uses threshold N+1; an ordinary cap of N completions uses threshold N. Mixed scopes, multiple caps, conditional filters and ambiguous request-count meanings are withheld.
- A final check compares corrected fields against independently parsed public requirements, using semantic duration equivalence. Every unfamiliar-wording proposal still needs explicit author confirmation before release.
- The UI adds **Count limits in your own words** and shows literal corrections separately from approved-source evidence. The count example has scripted execution checks; the approval example has separate live-agent scenarios.

## Verification

The final offline suite passed all 222 tests, including source-integrity checks. The consultant repo check passed 17/17 converter behavior cases and 20/20 scripted cases without changes. Ruff and JavaScript syntax checks passed. The local UI passed origin checks, malformed-input checks, screenshot rendering and 15/15 scripted approval checks. The initial exported candidate installed in a fresh offline virtual environment and passed create/test checks; see the final archive installation receipt for the final build.

The count UI smoke records programmatic acceptance of a predeclared synthetic contract, followed by verification and execution of the exact saved policy. That acceptance tests the product flow, not human intent quality. Agent execution quality is not inferred from a scripted-only count run.

## Reproduce and inspect

Run `./pilot`, then select **Count limits in your own words**. Read and confirm the interpretation, then run the count contract with **Fixed checks only**. From the console, use `./policy create --request public_loop_examples/count-focused.request.json --out policy-runs/NEW_NAME`, then follow the printed confirmation instructions. Use a new output directory each time. `--verbose` shows the intermediate evidence and checks.

- `paired-v2-packet/`, `paired-v2-results/`: frozen controlled comparison and per-case records.
- `final-replay-packet/`, `final-replay-results/`: final gate replay on the 14 paired cases.
- `followup-v1-packet/`, `followup-v1-results/`: fresh E01/E04 generations after repairs.
- `composite-raw-packet/`, `composite-sealed-raw/`, `composite-raw-replay/`: 36-case regression with original extraction hash receipts.
- `count-ui-smoke-v1/`: creation, synthetic confirmation and exact-policy execution.
- `ui-smoke-v1/`: HTTP checks and isolated headless screenshots.
- `exports/local-pilot/guardrails-pilot-slot-final.zip`: runnable app, excluding evaluation answers and history.

The remaining validation gap is an untouched independently authored sample and a real-user pilot. Current results establish bounded engineering improvements on these cases, not general natural-language correctness, reduced human effort, an 8 GB memory guarantee or enterprise readiness.
