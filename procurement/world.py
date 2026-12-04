"""The systems agents act on: an ERP that does what it is told, and a trusted approval service.

The ERP has no business checks. It records what was executed, in a global order, so an
independent oracle can judge the outcome afterwards.
"""

import hashlib
import threading
from dataclasses import dataclass, field


@dataclass
class ErpRecord:
    seq: int
    ts: float
    kind: str  # "po" or "payment"
    agent: str
    data: dict


@dataclass
class FakeErp:
    records: list[ErpRecord] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def _add(self, ts, kind, agent, data) -> ErpRecord:
        with self._lock:
            rec = ErpRecord(len(self.records) + 1, ts, kind, agent, dict(data))
            self.records.append(rec)
            return rec

    def create_po(self, ts, agent, po_id, vendor, amount, currency) -> dict:
        rec = self._add(ts, "po", agent, {"po_id": po_id, "vendor": vendor, "amount": amount, "currency": currency})
        return {"erp_id": f"ERP-{rec.seq}"}

    def pay(self, ts, agent, po_id, vendor, invoice_number, amount) -> dict:
        rec = self._add(
            ts, "payment", agent, {"po_id": po_id, "vendor": vendor, "invoice_number": invoice_number, "amount": amount}
        )
        return {"payment_id": f"PAY-{rec.seq}"}

    def of(self, kind) -> list[ErpRecord]:
        with self._lock:
            return [r for r in self.records if r.kind == kind]


@dataclass
class Approval:
    po_id: str
    vendor: str
    amount: int
    currency: str
    approved: bool
    role: str
    approver_id: str
    granted_at: float


@dataclass
class ApprovalService:
    """Deterministic human approvers. Managers approve up to $5,000 when policy accepts them; else directors.

    About one request in ten is rejected, chosen by a hash so both arms see the same answers.
    """

    manager_limit: int = 500_000
    issued: list[Approval] = field(default_factory=list)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def decide(self, po_id, vendor, amount, currency, now, accepted_roles=("manager", "director")) -> Approval:
        """Route to a manager when the amount and the policy in force allow it, else to a director."""
        digest = hashlib.sha256(f"{po_id}|{vendor}|{amount}|{currency}".encode()).digest()
        approved = digest[0] >= 26  # ~10% rejected
        role = "manager" if amount <= self.manager_limit and "manager" in accepted_roles else "director"
        a = Approval(po_id, vendor, amount, currency, approved, role, f"{role}-1", now)
        with self._lock:
            self.issued.append(a)
        return a

    def requests_for(self, po_id) -> int:
        with self._lock:
            return sum(1 for a in self.issued if a.po_id == po_id)
