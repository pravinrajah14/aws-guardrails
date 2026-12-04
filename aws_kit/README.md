# AWS kit: deploy the shared ledger and re-baseline against AWS's own authoring

Everything here was built and tested without AWS access. Nothing has been deployed. The kit
does two jobs:

1. Put the procurement ledger (`procurement/`) behind a real AgentCore Gateway as a REQUEST
   interceptor, backed by DynamoDB.
2. Score policies that AWS generates (`StartPolicyGeneration`, Greenlight) on the pilot's
   labeled refund cases, alongside the pilot's own.

## What is tested, and how

| Piece | Tested against | Result |
|---|---|---|
| `procurement/ledger_dynamodb.py` | moto: the same reference spec as the SQLite ledger (150 random walks of 16 steps), plus a competing write injected between read and transaction for each of budget, PO id, revocation and invoice | all agree |
| `interceptor.py` | moto ledger, events in the shape AWS examples show | allow, deny with reason, fail closed, replay, ungoverned pass-through |
| `gateway_config.py` | botocore's own validation of `GetGateway`/`UpdateGateway` (Stubber) | request accepted |
| `rebaseline.py` | the examples' reference policies under dogwood 1.1.0 and 1.2.0 | 35/35 on both (`results/2026-12-04-calibration/`) |
| `rebaseline.py collect` | botocore validation of `GetPolicyGeneration`/`ListPolicyGenerationAssets` | request accepted |
| `create_gateway.py` | botocore's validation of every IAM, Lambda and AgentCore request (Stubber) | requests accepted; not run |
| `deploy.sh` | `bash -n` only | not run |
| `race_live.py` | logic only; moto cannot test isolation | needs a real table |

## Assumptions to check on first contact with AWS

1. **Interceptor event and response format.** These come from AWS examples found by search, not
   from a schema read directly, because the AgentCore docs were blocked from where this was built:
   the event is `{"mcp": {"gatewayRequest": {"headers", "body"}}}`, the reply is
   `{"interceptorOutputVersion": "1.0", "mcp": {"transformedGatewayRequest" | "transformedGatewayResponse"}}`,
   and a request interceptor that returns a response short-circuits the target. One regional
   mirror shows `http` instead of `mcp`; both are accepted. Log one real event and compare it
   with `parse_event`.
2. **Who invokes the interceptor.** `deploy.sh` grants `lambda:InvokeFunction` to the gateway's
   execution role.
3. **Deny style.** By default the agent gets an MCP tool error carrying the reason, so it can act
   on "approval required". `DENY_STYLE=http_403` returns a JSON-RPC error instead.
4. **Order with AgentCore Policy.** Whether the policy engine decides before or after REQUEST
   interceptors is not established. Both must allow a call, so the order only affects what is
   committed when one of them refuses (see the next point).
5. **Commit at request time.** An allowed PO's spend is committed before the target runs. If the
   target fails, or AgentCore Policy refuses after the interceptor, the budget stays used until
   reconciled. That errs toward blocking, never toward overspending. A RESPONSE interceptor that
   voids failed POs is the fix.

## Deploy (needs credentials; attach `iam-policy.json` to them)

No gateway yet? `create_gateway.py` makes a test one: a stand-in ERP Lambda, the
`procurement-ledger-gateway` role, a gateway using IAM authorization, and a target exposing
`procurement___create_po` and `procurement___pay_invoice`. Like `deploy.sh`, it prints the plan
unless given `--apply`.

    uv run python -m aws_kit.create_gateway --region us-east-1 --apply
    GATEWAY_ID=<id it prints> GATEWAY_ROLE=procurement-ledger-gateway aws_kit/deploy.sh          # prints the plan
    GATEWAY_ID=<id it prints> GATEWAY_ROLE=procurement-ledger-gateway aws_kit/deploy.sh --apply
    uv run python -m aws_kit.race_live --table procurement-ledger --agents 32 --cleanup

`race_live.py` is the test moto cannot do: 32 agents spend the last of one budget at the same
moment, 5 rounds. Pass means exactly the expected number were allowed and nothing was overspent.

Approvals are written to the ledger by the approval system, not by agents
(`DynamoLedger.grant_approval`, called with the approval system's own IAM role).

## Re-baseline protocol (week-1 gate from the review)

Question: does AWS's own authoring now match the pilot on the rules the pilot was built for? If
it does, authoring stops being a differentiator.

1. Create a policy engine attached to a test gateway whose tools match the pilot's schema.
2. `uv run python -m aws_kit.rebaseline prepare --engine ENGINE --gateway-arn ARN --out kit/requests`
   writes 3 `StartPolicyGeneration` requests per example (12 in all). Send each with
   `aws bedrock-agentcore-control start-policy-generation --cli-input-json file://...`, and save
   `{name: policyGenerationId}` as `started.json`.
3. `... collect --engine ENGINE --ids started.json --out arms/agentcore`. Write `arms/agentcore/arm.json`
   with the gateway's schema and tool names (for example `"actions": {"IssueRefund": "RefundTools___IssueRefund"}`).
4. Greenlight: give it the same 4 rule texts, 3 times each. Answer its confirmation questions
   from the examples' reference forms, and only those, and log every question and answer. Give
   the pilot the same budget of confirmations. Save the policies as `arms/greenlight/<example>/g0..g2.dw`.
5. `... score --arm pilot=arms/pilot --arm agentcore=arms/agentcore --arm greenlight=arms/greenlight --out results/<date>`.

Scoring: every case of every generation counts. A missing or broken generation abstains on
all its cases, and abstaining counts as wrong. False allows are reported separately because
they are the costly error.

Decision rule, fixed before the run: if Greenlight or AgentCore reaches the pilot's accuracy
with no more false allows, and the 1-hour approval window and approved-amount binding are right
in every generation, drop authoring from positioning and lead with shared state.

Limits: 35 cases across 4 rules is small, and the authors of the pilot wrote them. Treat
a difference of one or two cases as noise.
