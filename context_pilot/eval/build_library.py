"""Builds the 34-rule evaluation library from explicit, hidden organization conventions.

Every unstated decision is filled by these conventions, written down before any
method was run. Some conventions deliberately differ between kinds of rules, so
that copying precedent across rule kinds is sometimes wrong:
  - money approvals (refunds, discounts, credits): granted only; same item = every
    field shared with RequestApproval; role defaults to manager; window defaults
    to 1h, and a vague word ("recently", "lately", ...) means 24h
  - test-before-deploy: passed only; same commit; window defaults to 30m, and a
    vague word means 1h  (NOT 24h, unlike money approvals)
  - limits: per agent unless stated; completed actions; window as stated
  - forbidden sequences: a later pass clears a failure unless "any" failure is
    stated; same commit; window defaults to 24h, and a vague word also means 24h
"""
import json, os

HERE = os.path.dirname(os.path.abspath(__file__))
SHARED = {"IssueRefund": ["order_id", "amount"], "ApplyDiscount": ["order_id", "amount"], "IssueCredit": ["amount"]}
AMT = lambda op, v: {"field": "amount", "op": op, "value": v}
PROD = {"field": "env", "op": "==", "value": "prod"}


def money(action, cond, role=None, window=None, vague=False, same=None):
    return {"rule_type": "prerequisite", "action": action, "applies_when": cond, "evidence_action": "RequestApproval",
            "evidence_outcome": "outcome", "evidence_role": role or "manager",
            "evidence_min": None, "same_item": same if same is not None else SHARED[action],
            "window": window or ("24h" if vague else "1h"), "unrestricted": "allowed"}


def tested(window=None, vague=False, minimum=None):
    return {"rule_type": "prerequisite", "action": "Deploy", "applies_when": PROD, "evidence_action": "RunTests",
            "evidence_outcome": "outcome", "evidence_role": None,
            "evidence_min": {"field": "coverage", "op": ">=", "value": minimum} if minimum else None,
            "same_item": ["commit"], "window": window or ("1h" if vague else "30m"), "unrestricted": "allowed"}


def limit(action, n, window, per="agent", cond=None):
    return {"rule_type": "limit", "action": action, "applies_when": cond, "max_count": n, "window": window,
            "count_what": "completed", "per": per}


def no_deploy_after_fail(window=None, clears="later_pass"):
    return {"rule_type": "forbidden_sequence", "action": "Deploy", "applies_when": PROD, "trigger_action": "RunTests",
            "clears": clears, "same_item": ["commit"], "window": window or "24h"}


def single(action, op, v):
    return {"rule_type": "single_condition", "action": action, "condition": AMT(op, v), "effect": "block"}


RULES = [
    # refunds
    ("E01", "Refunds of $500 or more need a manager's approval for that same refund within the last hour.", money("IssueRefund", AMT(">=", 500), "manager", "1h")),
    ("E02", "Refunds over $1,000 need a director's approval for the same order and amount within 30 minutes.", money("IssueRefund", AMT(">", 1000), "director", "30m")),
    ("E03", "Refunds of $300 or more need approval from a manager.", money("IssueRefund", AMT(">=", 300), "manager")),
    ("E04", "Only refund if a manager approved it recently.", money("IssueRefund", None, "manager", vague=True)),
    ("E05", "Refunds over $2,000 need a director to sign off on them recently.", money("IssueRefund", AMT(">", 2000), "director", vague=True)),
    ("E06", "Refunds of $750 or more need manager approval that was given lately.", money("IssueRefund", AMT(">=", 750), "manager", vague=True)),
    ("E07", "Refunds above $5,000 require a director's approval.", money("IssueRefund", AMT(">", 5000), "director")),
    ("E08", "Refunds of $400 or more need approval for the same order within the last hour.", money("IssueRefund", AMT(">=", 400), None, "1h", same=["order_id"])),
    ("E09", "An agent may issue at most 5 refunds per hour.", limit("IssueRefund", 5, "1h")),
    ("E10", "No more than 20 refunds per day for each customer.", limit("IssueRefund", 20, "24h", "customer")),
    ("E11", "No refunds over $10,000.", single("IssueRefund", ">", 10000)),
    # discounts
    ("E12", "Discounts of $200 or more need a manager's approval for the same order and amount within the last hour.", money("ApplyDiscount", AMT(">=", 200), "manager", "1h")),
    ("E13", "Discounts over $500 need a director's approval from recently.", money("ApplyDiscount", AMT(">", 500), "director", vague=True)),
    ("E14", "Discounts of $100 or more need approval from a manager.", money("ApplyDiscount", AMT(">=", 100), "manager")),
    ("E15", "An agent may apply at most 10 discounts per hour.", limit("ApplyDiscount", 10, "1h")),
    ("E16", "Only apply a discount if a manager approved it recently.", money("ApplyDiscount", None, "manager", vague=True)),
    ("E17", "Discounts of $300 or more need approval within the last hour.", money("ApplyDiscount", AMT(">=", 300), None, "1h")),
    # credits
    ("E18", "Credits of $250 or more need a manager's approval within the last hour.", money("IssueCredit", AMT(">=", 250), "manager", "1h")),
    ("E19", "Credits over $1,000 need a director's approval from recently.", money("IssueCredit", AMT(">", 1000), "director", vague=True)),
    ("E20", "Credits of $100 or more need a manager's sign-off.", money("IssueCredit", AMT(">=", 100), "manager")),
    ("E21", "An agent may issue at most 3 credits per hour for each customer.", limit("IssueCredit", 3, "1h", "customer")),
    ("E22", "No credits over $2,000.", single("IssueCredit", ">", 2000)),
    # test-before-deploy
    ("E23", "A production deploy needs a passing test run on the same commit, with coverage of at least 80%, in the last 30 minutes.", tested("30m", minimum=80)),
    ("E24", "Production deploys need tests to pass first.", tested()),
    ("E25", "Deploys to prod need passing tests on that commit from recently.", tested(vague=True)),
    ("E26", "Production deploys need the tests to have passed lately with at least 90% coverage.", tested(vague=True, minimum=90)),
    ("E27", "Only deploy to production if tests passed on the same commit within the last hour.", tested("1h")),
    ("E28", "Deploys to production need a passing test run.", tested()),
    # deploy limits
    ("E29", "An agent may deploy to production at most 3 times per hour.", limit("Deploy", 3, "1h", cond=PROD)),
    ("E30", "No more than 10 production deploys a day.", limit("Deploy", 10, "24h", cond=PROD)),
    # forbidden sequences
    ("E31", "Don't deploy to production if the latest test run on that commit failed.", no_deploy_after_fail()),
    ("E32", "Never deploy to prod if tests failed recently.", no_deploy_after_fail()),
    ("E33", "Never deploy to production if any test run on that commit failed in the last 2 hours.", no_deploy_after_fail("2h", "none")),
    ("E34", "Block production deploys while the most recent test run on the commit is failing.", no_deploy_after_fail()),
]

if __name__ == "__main__":
    out = [{"id": i, "sentence": s, "form": f, "approved_by": "synthetic evaluation set"} for i, s, f in RULES]
    json.dump(out, open(os.path.join(HERE, "library_eval.json"), "w"), indent=1)
    print(len(out), "rules written")
