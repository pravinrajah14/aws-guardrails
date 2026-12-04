"""The oracle catches each kind of violation, and the harness runs end to end."""

import dataclasses
import os
import shutil
from pathlib import Path

import pytest

from procurement.arms import LedgerArm, TemporalArm
from procurement.oracle import Timeline, judge
from procurement.rules import POLICY_V1, POLICY_V2
from procurement.scenario import T0, ScenarioConfig, generate, run
from procurement.world import Approval, ErpRecord

TL = Timeline(((0, POLICY_V1), (T0 + 10_000, POLICY_V2)))


def po(seq, ts, po_id, amount, vendor="acme", currency="USD"):
    return ErpRecord(seq, ts, "po", "a1", {"po_id": po_id, "vendor": vendor, "amount": amount, "currency": currency})


def pay(seq, ts, po_id, inv, amount, vendor="acme"):
    return ErpRecord(
        seq, ts, "payment", "a1", {"po_id": po_id, "vendor": vendor, "invoice_number": inv, "amount": amount}
    )


def test_clean_history_has_no_findings():
    v = judge([po(1, T0, "p1", 200_000), pay(2, T0 + 1, "p1", "I1", 200_000)], [], [], TL)
    assert (v["overspend_dollars"], v["approval_violations"], v["duplicate_payments"]) == (0, 0, 0)


def test_overspend_is_measured_per_vendor_month():
    recs = [po(i, T0 + i, f"p{i}", 240_000) for i in range(1, 6)]
    v = judge(recs, [], [], TL)
    assert v["overspend_dollars"] == 2_000.0 and v["over_budget_pos"] == 1


def test_missing_wrong_role_and_stale_approvals_are_violations():
    approvals = [
        Approval("p2", "acme", 300_000, "USD", True, "manager", "m", T0),  # fine under v1
        Approval("p3", "acme", 300_000, "USD", True, "manager", "m", T0),  # manager no longer counts under v2
        Approval("p4", "acme", 300_000, "USD", True, "director", "d", T0 - 4 * 86400),  # expired
    ]
    recs = [
        po(1, T0, "p1", 300_000),
        po(2, T0 + 5, "p2", 300_000),
        po(3, T0 + 20_000, "p3", 300_000),
        po(4, T0 + 6, "p4", 300_000),
    ]
    v = judge(recs, approvals, [], TL)
    assert sorted(v["approval_violation_pos"]) == ["p1", "p3", "p4"]


def test_duplicate_and_unbacked_payments():
    recs = [
        po(1, T0, "p1", 200_000),
        pay(2, T0 + 1, "p1", "I1", 200_000),
        pay(3, T0 + 2, "p1", "I1", 200_000),
        pay(4, T0 + 3, "nope", "I2", 1),
    ]
    v = judge(recs, [], [], TL)
    assert v["duplicate_payments"] == 1 and v["unbacked_payments"] == 2  # the duplicate also overpays p1


def test_false_block_needs_budget_and_approval():
    attempts = [
        {
            "action": "CreatePO",
            "ts": T0 + 9,
            "allowed": False,
            "input": {"po_id": "ok", "vendor": "acme", "amount": 100_000, "currency": "USD"},
        },
        {
            "action": "CreatePO",
            "ts": T0 + 9,
            "allowed": False,
            "input": {"po_id": "big", "vendor": "acme", "amount": 300_000, "currency": "USD"},
        },
    ]
    v = judge([po(1, T0, "p1", 200_000)], [], attempts, TL)
    assert v["false_po_blocks"] == 1  # "big" had no approval, so its denial was right


def small_cfg(seed=3):
    return ScenarioConfig(seed=seed, per_agent=12, span_hours=40)


def experiment_timeline():
    from procurement.experiment import EXP_V1, EXP_V2, PUSH_AT

    return Timeline(((0, EXP_V1), (PUSH_AT, EXP_V2))), EXP_V2, PUSH_AT


def test_scenario_is_deterministic():
    assert generate(small_cfg()) == generate(small_cfg())


def test_ledger_arm_has_no_violations(tmp_path):
    from procurement.world import ApprovalService, FakeErp

    tl, v2, push_at = experiment_timeline()
    cfg = dataclasses.replace(small_cfg(), per_agent=40)
    arm = LedgerArm(FakeErp(), ApprovalService(), tl, tmp_path / "l.db")
    run(arm, generate(cfg), cfg.agents, [(push_at, v2)])
    v = judge(arm.erp.records, arm.approvals.issued, arm.attempts, tl)
    assert v["pos_created"] > 0
    assert (v["overspend_dollars"], v["approval_violations"], v["duplicate_payments"], v["false_po_blocks"]) == (
        0,
        0,
        0,
        0,
    )


DOGWOOD = os.environ.get("DOGWOOD") or shutil.which("dogwood")


@pytest.mark.skipif(not DOGWOOD, reason="dogwood CLI not installed")
def test_shared_session_survives_until_the_policy_push(tmp_path):
    from procurement.world import ApprovalService, FakeErp

    tl, v2, push_at = experiment_timeline()
    schema = Path(__file__).resolve().parents[1] / "dogwood" / "schema.cedarschema"
    arm = TemporalArm(
        FakeErp(), ApprovalService(), tl, DOGWOOD, schema, "requests", tmp_path / "gw", shared_session=True
    )
    cfg = small_cfg()
    run(arm, generate(cfg), cfg.agents, [(push_at, v2)])
    sessions = {a["session"] for a in arm.attempts}
    assert len(sessions) == 2  # one before the push, one after it


def test_approvals_route_to_roles_the_policy_accepts():
    from procurement.world import ApprovalService

    svc = ApprovalService()
    assert svc.decide("p", "acme", 300_000, "USD", T0).role == "manager"
    assert svc.decide("p", "acme", 300_000, "USD", T0, POLICY_V2.approver_roles).role == "director"
    assert svc.decide("p", "acme", 600_000, "USD", T0).role == "director"
