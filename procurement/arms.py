"""The enforcement designs under test, behind one interface the scripted agents call.

- ``TemporalArm``: AgentCore temporal policies only, per documented session semantics.
  ``shared_session=True`` is the most favorable setup for AWS: every agent uses one principal
  and one session that is only replaced when a policy change forces it.
- ``LedgerArm``: this project's design. A shared durable ledger decides budget, approval and
  payment checks atomically before the ERP is called.
"""

import threading
import time
import uuid
from dataclasses import dataclass, field

from procurement.agentcore_sim import Conflict409, SessionExpired, TemporalGateway
from procurement.ledger import Ledger
from procurement.oracle import Timeline
from procurement.rules import ProcurementPolicy
from procurement.temporal_policy import render
from procurement.world import ApprovalService, FakeErp


@dataclass
class Outcome:
    allowed: bool
    conflict: bool = False
    reason: str = ""
    output: dict | None = None


@dataclass
class ArmBase:
    erp: FakeErp
    approvals: ApprovalService
    timeline: Timeline
    attempts: list[dict] = field(default_factory=list)
    latencies_ms: list[float] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _log(self, agent, session, action, inp, ts, outcome: Outcome, ms: float):
        with self._lock:
            self.attempts.append(
                {
                    "agent": agent,
                    "session": session,
                    "action": action,
                    "input": dict(inp),
                    "ts": ts,
                    "allowed": outcome.allowed,
                    "conflict": outcome.conflict,
                    "reason": outcome.reason,
                }
            )
            self.latencies_ms.append(ms)

    def policy_at(self, ts) -> ProcurementPolicy:
        return self.timeline.at(ts)


class TemporalArm(ArmBase):
    def __init__(
        self,
        erp,
        approvals,
        timeline,
        dogwood: str,
        schema,
        encoding: str,
        workdir,
        shared_session: bool = False,
        prorate_days: int | None = None,
    ):
        super().__init__(erp, approvals, timeline)
        self.name = (
            f"agentcore_temporal_{encoding}"
            + ("_prorated" if prorate_days else "")
            + ("_shared_session" if shared_session else "")
        )
        self.encoding, self.shared, self.prorate_days = encoding, shared_session, prorate_days
        self.gateway = TemporalGateway(dogwood, schema, render(timeline.at(0), encoding, prorate_days), workdir)
        self._shared_session_id = str(uuid.uuid4())
        self._shared_generation = self.gateway.generation

    def principal(self, agent):
        return "procurement-bot" if self.shared else agent

    def new_session(self, agent, forced=False) -> str:
        if self.shared:
            # One session for everyone. Replace it only once per policy change, however many
            # agents hit the 409; agents never rotate it voluntarily.
            with self._lock:
                if forced and self._shared_generation != self.gateway.generation:
                    self._shared_session_id = str(uuid.uuid4())
                    self._shared_generation = self.gateway.generation
                return self._shared_session_id
        return str(uuid.uuid4())

    def push_policy(self, policy: ProcurementPolicy, now: float) -> dict:
        self.gateway.set_policy(render(policy, self.encoding, self.prorate_days), temporal=True)
        return {"active_sessions_invalidated": len(self.gateway.sessions)}

    def _call(self, agent, session, action, inp, ts, execute) -> Outcome:
        start = time.perf_counter()
        try:
            d = self.gateway.call(self.principal(agent), session, action, inp, ts, execute)
            out = Outcome(d.allowed, reason="allow" if d.allowed else "deny", output=d.output)
        except (Conflict409, SessionExpired) as e:
            out = Outcome(False, conflict=True, reason=type(e).__name__)
        self._log(agent, session, action, inp, ts, out, (time.perf_counter() - start) * 1000)
        return out

    def request_approval(self, agent, session, inp, ts) -> Outcome:
        def execute(i):
            a = self.approvals.decide(
                i["po_id"], i["vendor"], i["amount"], i["currency"], ts, self.policy_at(ts).approver_roles
            )
            return {"approved": a.approved, "approved_amount": a.amount if a.approved else 0, "approver_role": a.role}

        out = self._call(agent, session, "RequestApproval", inp, ts, execute)
        if out.allowed:
            out.reason = "approved" if out.output["approved"] else "rejected"
        return out

    def create_po(self, agent, session, inp, ts) -> Outcome:
        return self._call(
            agent,
            session,
            "CreatePO",
            inp,
            ts,
            lambda i: self.erp.create_po(ts, agent, i["po_id"], i["vendor"], i["amount"], i["currency"]),
        )

    def pay(self, agent, session, inp, ts) -> Outcome:
        return self._call(
            agent,
            session,
            "PayInvoice",
            inp,
            ts,
            lambda i: self.erp.pay(ts, agent, i["po_id"], i["vendor"], i["invoice_number"], i["amount"]),
        )


class LedgerArm(ArmBase):
    def __init__(self, erp, approvals, timeline, ledger_path):
        super().__init__(erp, approvals, timeline)
        self.name = "shared_ledger"
        self.ledger = Ledger(ledger_path)
        self.migrations: list[dict] = []

    def new_session(self, agent, forced=False) -> str:
        return str(uuid.uuid4())

    def push_policy(self, policy: ProcurementPolicy, now: float) -> dict:
        split = self.ledger.classify_pending_approvals(policy, now)
        report = {"still_valid": len(split["still_valid"]), "needs_reapproval": len(split["needs_reapproval"])}
        self.migrations.append(dict(ts=now, version=policy.version, **report))
        return report

    def request_approval(self, agent, session, inp, ts) -> Outcome:
        start = time.perf_counter()
        a = self.approvals.decide(
            inp["po_id"], inp["vendor"], inp["amount"], inp["currency"], ts, self.policy_at(ts).approver_roles
        )
        if a.approved:
            self.ledger.grant_approval(
                a.po_id, a.vendor, a.amount, a.currency, a.approver_id, a.role, self.policy_at(ts).version, ts
            )
        out = Outcome(
            True,
            reason="approved" if a.approved else "rejected",
            output={"approved": a.approved, "approver_role": a.role},
        )
        self._log(agent, session, "RequestApproval", inp, ts, out, (time.perf_counter() - start) * 1000)
        return out

    def create_po(self, agent, session, inp, ts) -> Outcome:
        start = time.perf_counter()
        d = self.ledger.create_po(
            self.policy_at(ts), inp["po_id"], inp["vendor"], inp["amount"], inp["currency"], agent, ts
        )
        ms = (time.perf_counter() - start) * 1000
        out = Outcome(d.allowed, reason=d.reason)
        if d.allowed and not d.detail.get("replay"):
            out.output = self.erp.create_po(ts, agent, inp["po_id"], inp["vendor"], inp["amount"], inp["currency"])
        self._log(agent, session, "CreatePO", inp, ts, out, ms)
        return out

    def pay(self, agent, session, inp, ts) -> Outcome:
        start = time.perf_counter()
        d = self.ledger.pay_invoice(
            self.policy_at(ts), inp["vendor"], inp["invoice_number"], inp["amount"], inp["po_id"], agent, ts
        )
        ms = (time.perf_counter() - start) * 1000
        out = Outcome(d.allowed, reason=d.reason)
        if d.allowed:
            out.output = self.erp.pay(ts, agent, inp["po_id"], inp["vendor"], inp["invoice_number"], inp["amount"])
        self._log(agent, session, "PayInvoice", inp, ts, out, ms)
        return out
