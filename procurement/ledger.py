"""Durable business state shared by every agent, session and policy version.

Each operation is one serializable transaction (SQLite ``BEGIN IMMEDIATE``), so concurrent
agents cannot both spend the last dollar of a budget. Every decision is appended to an
audit log in the same transaction, with a global sequence number.

The ledger stores *state*; the policy object passed to each call supplies the *rule*.
Approvals are evidence: they are re-checked against the policy in force when used, so a
tightened policy never inherits an approval that would not satisfy it.

This SQLite backend is for local tests and experiments. A deployment would use a store
with the same transactional guarantees (for example DynamoDB transactions in one Region).
"""

import json
import sqlite3
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from procurement.rules import ProcurementPolicy, period_of

SCHEMA = """
CREATE TABLE IF NOT EXISTS reservations (
    id TEXT PRIMARY KEY,
    idem_key TEXT UNIQUE,
    vendor TEXT NOT NULL,
    period TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    agent TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('reserved', 'committed', 'released', 'expired')),
    po_id TEXT UNIQUE,
    currency TEXT,
    created_at REAL NOT NULL,
    expires_at REAL
);
CREATE INDEX IF NOT EXISTS reservations_vendor ON reservations (vendor, period, status);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    po_id TEXT NOT NULL,
    vendor TEXT NOT NULL,
    amount INTEGER NOT NULL,
    currency TEXT NOT NULL,
    approver_id TEXT NOT NULL,
    role TEXT NOT NULL,
    granted_at REAL NOT NULL,
    policy_version TEXT NOT NULL,
    revoked_at REAL
);
CREATE INDEX IF NOT EXISTS approvals_po ON approvals (po_id);
CREATE TABLE IF NOT EXISTS payments (
    id TEXT PRIMARY KEY,
    idem_key TEXT UNIQUE,
    vendor TEXT NOT NULL,
    invoice_number TEXT NOT NULL,
    amount INTEGER NOT NULL CHECK (amount > 0),
    po_id TEXT NOT NULL,
    paid_at REAL NOT NULL,
    UNIQUE (vendor, invoice_number)
);
CREATE TABLE IF NOT EXISTS audit (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    op TEXT NOT NULL,
    allowed INTEGER NOT NULL,
    reason TEXT NOT NULL,
    policy_version TEXT,
    payload TEXT NOT NULL,
    detail TEXT
);
"""


@dataclass
class Decision:
    allowed: bool
    reason: str
    seq: int | None = None
    detail: dict = field(default_factory=dict)


class Ledger:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._local = threading.local()
        conn = self._conn()
        conn.executescript(SCHEMA)

    # -- connection and transaction plumbing -------------------------------------------------

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, isolation_level=None, timeout=30, check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.row_factory = sqlite3.Row
            self._local.conn = conn
        return conn

    def _txn(self):
        return _Txn(self._conn())

    @staticmethod
    def _audit(conn, now, op, decision: Decision, policy: ProcurementPolicy | None, payload: dict) -> Decision:
        cur = conn.execute(
            "INSERT INTO audit (ts, op, allowed, reason, policy_version, payload, detail) VALUES (?,?,?,?,?,?,?)",
            (
                now,
                op,
                int(decision.allowed),
                decision.reason,
                policy.version if policy else None,
                json.dumps(payload, sort_keys=True),
                json.dumps(decision.detail, sort_keys=True, default=str),
            ),
        )
        decision.seq = cur.lastrowid
        return decision

    # -- budget ---------------------------------------------------------------------------

    @staticmethod
    def _expire(conn, now: float) -> None:
        conn.execute(
            "UPDATE reservations SET status='expired' WHERE status='reserved' AND expires_at IS NOT NULL AND expires_at <= ?",
            (now,),
        )

    @staticmethod
    def _used(conn, vendor: str, period: str) -> int:
        row = conn.execute(
            "SELECT COALESCE(SUM(amount),0) FROM reservations WHERE vendor=? AND period=? AND status IN ('reserved','committed')",
            (vendor, period),
        ).fetchone()
        return int(row[0])

    def spent(self, vendor: str, period: str) -> int:
        return self._used(self._conn(), vendor, period)

    def reserve(
        self,
        policy: ProcurementPolicy,
        vendor: str,
        amount: int,
        agent: str,
        key: str,
        now: float,
        ttl_seconds: float = 3600,
    ) -> Decision:
        """Hold budget for a purchase that will be created later. Idempotent on ``key``."""
        payload = {"vendor": vendor, "amount": amount, "agent": agent, "key": key, "ttl_seconds": ttl_seconds}
        with self._txn() as conn:
            existing = conn.execute("SELECT * FROM reservations WHERE idem_key=?", (key,)).fetchone()
            if existing:
                same = existing["vendor"] == vendor and existing["amount"] == amount
                d = Decision(
                    same,
                    "idempotent replay" if same else "key reused with different parameters",
                    detail={"reservation_id": existing["id"], "status": existing["status"]},
                )
                return self._audit(conn, now, "reserve", d, policy, payload)
            self._expire(conn, now)
            period = period_of(now)
            used, budget = self._used(conn, vendor, period), policy.budget_for(vendor)
            if used + amount > budget:
                d = Decision(False, "monthly vendor budget exceeded", detail={"used": used, "budget": budget})
                return self._audit(conn, now, "reserve", d, policy, payload)
            rid = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO reservations (id, idem_key, vendor, period, amount, agent, status, created_at, expires_at)"
                " VALUES (?,?,?,?,?,?,'reserved',?,?)",
                (rid, key, vendor, period, amount, agent, now, now + ttl_seconds),
            )
            d = Decision(True, "reserved", detail={"reservation_id": rid, "used": used + amount, "budget": budget})
            return self._audit(conn, now, "reserve", d, policy, payload)

    def release(self, reservation_id: str, now: float) -> Decision:
        with self._txn() as conn:
            cur = conn.execute(
                "UPDATE reservations SET status='released' WHERE id=? AND status='reserved'", (reservation_id,)
            )
            d = Decision(cur.rowcount == 1, "released" if cur.rowcount else "not an active reservation")
            return self._audit(conn, now, "release", d, None, {"reservation_id": reservation_id})

    # -- approvals -----------------------------------------------------------------------

    def grant_approval(
        self,
        po_id: str,
        vendor: str,
        amount: int,
        currency: str,
        approver_id: str,
        role: str,
        policy_version: str,
        now: float,
    ) -> str:
        """Record an approval. Only the trusted approval service calls this, never an agent."""
        aid = str(uuid.uuid4())
        with self._txn() as conn:
            conn.execute(
                "INSERT INTO approvals (id, po_id, vendor, amount, currency, approver_id, role, granted_at, policy_version)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (aid, po_id, vendor, amount, currency, approver_id, role, now, policy_version),
            )
            self._audit(
                conn,
                now,
                "grant_approval",
                Decision(True, "granted"),
                None,
                {
                    "approval_id": aid,
                    "po_id": po_id,
                    "vendor": vendor,
                    "amount": amount,
                    "currency": currency,
                    "approver_id": approver_id,
                    "role": role,
                    "policy_version": policy_version,
                },
            )
        return aid

    def revoke_approval(self, approval_id: str, now: float) -> bool:
        with self._txn() as conn:
            cur = conn.execute(
                "UPDATE approvals SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (now, approval_id)
            )
            d = Decision(cur.rowcount == 1, "revoked" if cur.rowcount else "not an active approval")
            self._audit(conn, now, "revoke_approval", d, None, {"approval_id": approval_id})
            return d.allowed

    @staticmethod
    def approval_problems(row, policy: ProcurementPolicy, po_id, vendor, amount, currency, now) -> list[str]:
        """Why this approval does not satisfy ``policy`` for exactly these parameters (empty if it does)."""
        problems = []
        for name, want in (("po_id", po_id), ("vendor", vendor), ("amount", amount), ("currency", currency)):
            if row[name] != want:
                problems.append(f"{name} {row[name]!r} != {want!r}")
        if row["role"] not in policy.approver_roles:
            problems.append(f"role {row['role']!r} not accepted by policy {policy.version}")
        if row["revoked_at"] is not None and row["revoked_at"] <= now:
            problems.append("revoked")
        if now - row["granted_at"] > policy.approval_validity_seconds:
            problems.append("expired")
        if row["granted_at"] > now:
            problems.append("granted in the future")
        return problems

    def _valid_approval(self, conn, policy, po_id, vendor, amount, currency, now):
        rows = conn.execute("SELECT * FROM approvals WHERE po_id=? ORDER BY granted_at DESC", (po_id,)).fetchall()
        rejected = []
        for row in rows:
            problems = self.approval_problems(row, policy, po_id, vendor, amount, currency, now)
            if not problems:
                return row, []
            rejected.append({"approval_id": row["id"], "problems": problems})
        return None, rejected

    # -- purchase orders and payments ----------------------------------------------------

    def create_po(
        self,
        policy: ProcurementPolicy,
        po_id: str,
        vendor: str,
        amount: int,
        currency: str,
        agent: str,
        now: float,
        reservation_id: str | None = None,
    ) -> Decision:
        """Atomically check currency, approval and budget, then commit the spend to this PO.

        Idempotent on ``po_id``: replaying the same PO returns the original outcome without new spend.
        """
        payload = {
            "po_id": po_id,
            "vendor": vendor,
            "amount": amount,
            "currency": currency,
            "agent": agent,
            "reservation_id": reservation_id,
        }
        with self._txn() as conn:
            existing = conn.execute("SELECT * FROM reservations WHERE po_id=?", (po_id,)).fetchone()
            if existing:
                same = (existing["vendor"], existing["amount"], existing["currency"]) == (vendor, amount, currency)
                d = Decision(
                    same,
                    "idempotent replay" if same else "PO id reused with different parameters",
                    detail={"replay": True},
                )
                return self._audit(conn, now, "create_po", d, policy, payload)
            if amount <= 0:
                return self._audit(conn, now, "create_po", Decision(False, "amount must be positive"), policy, payload)
            if currency != policy.currency:
                d = Decision(False, f"currency must be {policy.currency}")
                return self._audit(conn, now, "create_po", d, policy, payload)
            approval_id = None
            if policy.needs_approval(amount):
                row, rejected = self._valid_approval(conn, policy, po_id, vendor, amount, currency, now)
                if row is None:
                    d = Decision(
                        False,
                        "approval required",
                        detail={"rejected_approvals": rejected, "threshold": policy.approval_threshold},
                    )
                    return self._audit(conn, now, "create_po", d, policy, payload)
                approval_id = row["id"]
            self._expire(conn, now)
            period = period_of(now)
            if reservation_id:
                res = conn.execute("SELECT * FROM reservations WHERE id=?", (reservation_id,)).fetchone()
                if not res or res["status"] != "reserved" or (res["vendor"], res["amount"]) != (vendor, amount):
                    d = Decision(False, "reservation missing, expired or for different parameters")
                    return self._audit(conn, now, "create_po", d, policy, payload)
                conn.execute(
                    "UPDATE reservations SET status='committed', po_id=?, currency=? WHERE id=?",
                    (po_id, currency, reservation_id),
                )
                used = self._used(conn, vendor, period)
            else:
                used, budget = self._used(conn, vendor, period), policy.budget_for(vendor)
                if used + amount > budget:
                    d = Decision(False, "monthly vendor budget exceeded", detail={"used": used, "budget": budget})
                    return self._audit(conn, now, "create_po", d, policy, payload)
                conn.execute(
                    "INSERT INTO reservations"
                    " (id, idem_key, vendor, period, amount, agent, status, po_id, currency, created_at)"
                    " VALUES (?,?,?,?,?,?,'committed',?,?,?)",
                    (str(uuid.uuid4()), f"po:{po_id}", vendor, period, amount, agent, po_id, currency, now),
                )
                used += amount
            d = Decision(
                True, "created", detail={"approval_id": approval_id, "used": used, "budget": policy.budget_for(vendor)}
            )
            return self._audit(conn, now, "create_po", d, policy, payload)

    def pay_invoice(
        self,
        policy: ProcurementPolicy,
        vendor: str,
        invoice_number: str,
        amount: int,
        po_id: str,
        agent: str,
        now: float,
    ) -> Decision:
        """Pay a vendor invoice once. A second payment of the same invoice is refused, whoever asks."""
        payload = {"vendor": vendor, "invoice_number": invoice_number, "amount": amount, "po_id": po_id, "agent": agent}
        with self._txn() as conn:
            dup = conn.execute(
                "SELECT * FROM payments WHERE vendor=? AND invoice_number=?", (vendor, invoice_number)
            ).fetchone()
            if dup:
                d = Decision(False, "invoice already paid", detail={"payment_id": dup["id"]})
                return self._audit(conn, now, "pay_invoice", d, policy, payload)
            po = conn.execute("SELECT * FROM reservations WHERE po_id=? AND status='committed'", (po_id,)).fetchone()
            if not po or po["vendor"] != vendor:
                d = Decision(False, "no committed PO for this vendor")
                return self._audit(conn, now, "pay_invoice", d, policy, payload)
            paid = conn.execute("SELECT COALESCE(SUM(amount),0) FROM payments WHERE po_id=?", (po_id,)).fetchone()[0]
            if paid + amount > po["amount"]:
                d = Decision(False, "payment exceeds PO amount", detail={"paid": paid, "po_amount": po["amount"]})
                return self._audit(conn, now, "pay_invoice", d, policy, payload)
            pid = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO payments (id, idem_key, vendor, invoice_number, amount, po_id, paid_at) VALUES (?,?,?,?,?,?,?)",
                (pid, f"{vendor}:{invoice_number}", vendor, invoice_number, amount, po_id, now),
            )
            return self._audit(
                conn, now, "pay_invoice", Decision(True, "paid", detail={"payment_id": pid}), policy, payload
            )

    # -- policy change -------------------------------------------------------------------

    def classify_pending_approvals(self, policy: ProcurementPolicy, now: float) -> dict[str, list[dict]]:
        """Split approvals not yet used by a PO into those the new policy accepts and those it does not."""
        conn = self._conn()
        rows = conn.execute(
            "SELECT a.* FROM approvals a LEFT JOIN reservations r ON r.po_id = a.po_id WHERE r.id IS NULL"
        ).fetchall()
        out = {"still_valid": [], "needs_reapproval": []}
        for row in rows:
            problems = self.approval_problems(
                row, policy, row["po_id"], row["vendor"], row["amount"], row["currency"], now
            )
            entry = {
                "approval_id": row["id"],
                "po_id": row["po_id"],
                "role": row["role"],
                "amount": row["amount"],
                "granted_under": row["policy_version"],
                "problems": problems,
            }
            out["needs_reapproval" if problems else "still_valid"].append(entry)
        return out

    # -- reading -------------------------------------------------------------------------

    def committed_pos(self) -> list[tuple]:
        rows = self._conn().execute("SELECT po_id, vendor, amount, period FROM reservations WHERE status='committed'")
        return sorted(tuple(r) for r in rows)

    def payment_rows(self) -> list[tuple]:
        rows = self._conn().execute("SELECT vendor, invoice_number, amount, po_id FROM payments")
        return sorted(tuple(r) for r in rows)

    def rows(self, table: str) -> list[dict]:
        if table not in {"reservations", "approvals", "payments", "audit"}:
            raise ValueError(table)
        return [dict(r) for r in self._conn().execute(f"SELECT * FROM {table}").fetchall()]


class _Txn:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.conn.execute("COMMIT")
        else:
            self.conn.execute("ROLLBACK")
        return False
