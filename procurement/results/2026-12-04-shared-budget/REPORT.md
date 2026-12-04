# Shared procurement budget: session-scoped temporal policy vs shared ledger

Seeds: [1, 2, 3, 4, 5]. Each cell is the mean across seeds, with the per-seed range in brackets.

| Metric | agentcore_temporal_requests | agentcore_temporal_requests_shared_session | agentcore_temporal_prorated | agentcore_temporal_prorated_shared_session | agentcore_temporal_settled_plus_current | shared_ledger |
|---|---|---|---|---|---|---|
| POs created | 186.4 [181–193] | 183.4 [178–192] | 70.6 [61–76] | 5.4 [5–6] | 186.4 [181–193] | 94.2 [89–101] |
| PO value ($) | 409,463.6 [389,463.0–454,046.0] | 401,412.0 [389,463.0–413,788.0] | 83,824.8 [74,427.0–94,415.0] | 7,342.6 [6,189.0–8,417.0] | 409,463.6 [389,463.0–454,046.0] | 199,736.8 [199,584.0–199,868.0] |
| Overspend beyond monthly budgets ($) | 209,463.6 [189,463.0–254,046.0] | 201,412.0 [189,463.0–213,788.0] | 0.0 | 0.0 | 209,463.6 [189,463.0–254,046.0] | 0.0 |
| POs that exceeded a budget | 94.8 [84–105] | 92 [84–97] | 0 | 0 | 94.8 [84–105] | 0 |
| POs missing a valid approval | 0 | 0 | 0 | 0 | 0 | 0 |
| POs in the wrong currency | 0 | 0 | 0 | 0 | 0 | 0 |
| Duplicate invoice payments | 0 | 0 | 0 | 0 | 0 | 0 |
| Payments without a matching PO | 0 | 0 | 0 | 0 | 0 | 0 |
| Wrongful PO denials (attempts, incl. retries) | 6.4 [5–8] | 0.6 [0–1] | 194 [184–204] | 275.6 [268–294] | 6.4 [5–8] | 0 |
| Wrongful payment denials (attempts) | 1.6 [0–3] | 1.6 [0–3] | 0.6 [0–2] | 0 | 1.6 [0–3] | 0 |
| Approval requests while a valid one existed | 24.4 [22–27] | 4.8 [1–13] | 79.6 [70–84] | 96 [88–106] | 24.4 [22–27] | 0 |
| 409s after the policy push | 3 | 3 | 3 | 3 | 3 | 0 |
| Requisitions abandoned after a denial | 3.4 [0–6] | 6.4 [3–15] | 119.6 [114–129] | 184.8 [180–189] | 3.4 [0–6] | 95.6 [88–100] |

## Setup

- Rule: each vendor gets at most $100,000 of POs per calendar month across all agents; POs above $2,500 need a manager or director approval for that PO, vendor, amount and currency, usable for 3 days; each invoice is paid once. At 2026-12-02T12:00Z the rule tightens to approvals above $1,000, directors only.
- Demand: 3 scripted agents, 67 requisitions each over 66 hours, in 20-minute waves so agents collide. 25% of POs are $2,600–$7,000, the rest $200–$2,400; 2% are in EUR. Agents restart sessions, crash between approval and PO, and retry payments from the same session, a new session or another agent.
- Temporal arms: every decision is the real `dogwood replay` over that session's own trace, with AgentCore's documented session behavior emulated around it (see `agentcore_sim.py`). `shared_session` is the most favorable configuration: one principal and one session for all agents, replaced only when the policy push forces a 409.
- Ledger arm: SQLite with serializable transactions; the same scripted agents.
- Judgment: `oracle.py` reads only what the ERP executed and the approvals humans issued.

## Limits

- This is not AgentCore. The temporal arms reproduce documented session semantics locally; the live gateway still has to be run with the same scenario.
- Agents are scripted, not language models. This measures enforcement, not agent judgment.
- Ledger latency is local SQLite on one machine and says nothing about a DynamoDB deployment. Temporal latency is a local subprocess and says nothing about AgentCore latency.
- The ledger arm returns denial reasons, so its agents skip pointless reapproval requests after budget denials. The temporal arms return a bare deny, as AgentCore does to the agent by default.

Environment: `{"dogwood": "dogwood 1.2.0", "dogwood_arith": "dogwood 1.2.0", "python": "3.12.3", "platform": "Linux-6.18.44-fc-v1252-x86_64-with-glibc2.39", "git_commit": "af98d2ed7c6a02dbe6f1c87f32be8969e42bee75", "git_dirty": false}`
