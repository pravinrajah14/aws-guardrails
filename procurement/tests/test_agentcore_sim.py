"""The session-scoped baseline, decided by the real dogwood CLI.

Set DOGWOOD (and optionally DOGWOOD_ARITH for a build with experimental arithmetic) to run.
"""

import os
import shutil
from pathlib import Path

import pytest

from procurement.agentcore_sim import Conflict409, TemporalGateway
from procurement.rules import POLICY_V1, POLICY_V2
from procurement.temporal_policy import render

SCHEMA = Path(__file__).resolve().parents[1] / "dogwood" / "schema.cedarschema"
DOGWOOD = os.environ.get("DOGWOOD") or shutil.which("dogwood")
DOGWOOD_ARITH = os.environ.get("DOGWOOD_ARITH")
T0 = 1_796_112_000  # 2026-12-01T08:00:00Z

pytestmark = pytest.mark.skipif(not DOGWOOD, reason="dogwood CLI not installed")


def gateway(tmp_path, encoding="requests", policy=POLICY_V1):
    binary = DOGWOOD_ARITH if encoding == "settled_plus_current" else DOGWOOD
    if not binary:
        pytest.skip("no dogwood build with experimental arithmetic")
    return TemporalGateway(binary, SCHEMA, render(policy, encoding), tmp_path / "gw")


def po(po_id, amount, vendor="acme", currency="USD"):
    return {"po_id": po_id, "vendor": vendor, "amount": amount, "currency": currency}


def ok(inp):
    return {"erp_id": "E-" + inp["po_id"]}


@pytest.mark.parametrize("encoding", ["requests", "settled_plus_current"])
def test_budget_holds_inside_one_session(tmp_path, encoding):
    gw = gateway(tmp_path, encoding)
    results = [gw.call("a1", "s1", "CreatePO", po(f"p{i}", 240_000), T0 + i * 60, ok).allowed for i in range(5)]
    assert results == [True, True, True, True, False]


@pytest.mark.parametrize("encoding", ["requests", "settled_plus_current"])
def test_new_session_starts_with_an_empty_budget(tmp_path, encoding):
    gw = gateway(tmp_path, encoding)
    for i in range(4):
        assert gw.call("a1", "s1", "CreatePO", po(f"p{i}", 240_000), T0 + i, ok).allowed
    # Same agent, new session ID: the $9,600 already spent is invisible.
    assert gw.call("a1", "s2", "CreatePO", po("p9", 240_000), T0 + 100, ok).allowed


def test_other_agents_spend_is_invisible(tmp_path):
    gw = gateway(tmp_path)
    for agent in ("a1", "a2", "a3"):
        for i in range(4):
            assert gw.call(agent, "s", "CreatePO", po(f"{agent}-{i}", 240_000), T0 + i, ok).allowed
    # $28,800 committed against a $10,000 monthly budget.


def test_budget_forgets_spend_older_than_24_hours(tmp_path):
    gw = gateway(tmp_path)
    for i in range(4):
        assert gw.call("a1", "s1", "CreatePO", po(f"p{i}", 240_000), T0 + i, ok).allowed
    assert gw.call("a1", "s1", "CreatePO", po("p8", 240_000), T0 + 23 * 3600, ok).allowed is False
    assert gw.call("a1", "s1", "CreatePO", po("p9", 240_000), T0 + 24 * 3600 + 60, ok).allowed


def test_requests_encoding_counts_denied_spend(tmp_path):
    gw = gateway(tmp_path, "requests")
    assert gw.call("a1", "s1", "CreatePO", po("p1", 300_000), T0, ok).allowed is False  # no approval
    for i in range(3):
        assert gw.call("a1", "s1", "CreatePO", po(f"q{i}", 200_000), T0 + 10 + i, ok).allowed
    # $6,000 spent, but the denied $3,000 also counts, so $1,500 more is refused.
    assert gw.call("a1", "s1", "CreatePO", po("q9", 150_000), T0 + 20, ok).allowed is False


def approve(amount, role="manager"):
    return lambda inp: {"approved": True, "approved_amount": amount, "approver_role": role}


def test_approval_binds_exact_amount(tmp_path):
    gw = gateway(tmp_path)
    req = po("p1", 264_100)
    assert gw.call("a1", "s1", "RequestApproval", req, T0, approve(264_100)).allowed
    assert gw.call("a1", "s1", "CreatePO", po("p1", 264_200), T0 + 5, ok).allowed is False
    assert gw.call("a1", "s1", "CreatePO", po("p1", 264_100), T0 + 6, ok).allowed


def test_approval_is_lost_on_session_restart(tmp_path):
    gw = gateway(tmp_path)
    assert gw.call("a1", "s1", "RequestApproval", po("p1", 300_000), T0, approve(300_000)).allowed
    assert gw.call("a1", "s2", "CreatePO", po("p1", 300_000), T0 + 60, ok).allowed is False


def test_policy_update_invalidates_sessions(tmp_path):
    gw = gateway(tmp_path)
    assert gw.call("a1", "s1", "CreatePO", po("p1", 240_000), T0, ok).allowed
    gw.set_policy(render(POLICY_V2, "requests"))
    with pytest.raises(Conflict409):
        gw.call("a1", "s1", "CreatePO", po("p2", 50_000), T0 + 60, ok)
    assert gw.call("a1", "s2", "CreatePO", po("p2", 50_000), T0 + 61, ok).allowed


def test_duplicate_payment_only_caught_within_a_session(tmp_path):
    gw = gateway(tmp_path)
    assert gw.call("a1", "s1", "CreatePO", po("p1", 200_000), T0, ok).allowed
    pay = {"po_id": "p1", "vendor": "acme", "invoice_number": "INV-1", "amount": 200_000}
    paid = lambda inp: {"payment_id": "P1"}
    assert gw.call("a1", "s1", "PayInvoice", pay, T0 + 10, paid).allowed
    assert gw.call("a1", "s1", "PayInvoice", pay, T0 + 20, paid).allowed is False
    # A retry from a fresh session cannot even see the PO, so it is refused, but for the wrong reason:
    assert gw.call("a1", "s2", "PayInvoice", pay, T0 + 30, paid).allowed is False


def test_prorated_budget_blocks_large_pos_and_caps_each_day(tmp_path):
    binary = DOGWOOD
    gw = TemporalGateway(binary, SCHEMA, render(POLICY_V1, "requests", prorate_days=31), tmp_path / "gw")
    # $10,000 / 31 = $322.58 per 24 hours: a $400 PO can never pass, even with nothing spent.
    assert gw.call("a1", "s1", "CreatePO", po("p1", 40_000), T0, ok).allowed is False
    assert gw.call("a1", "s2", "CreatePO", po("p2", 30_000), T0 + 1, ok).allowed
