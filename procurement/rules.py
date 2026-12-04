"""The business rule, as data. Every component reads the same object.

Money is in whole cents. A policy version is immutable; a change is a new version.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ProcurementPolicy:
    version: str
    # Monthly spend cap per vendor, in cents. A vendor without an entry has no budget.
    monthly_vendor_budget: dict[str, int]
    # Purchase orders strictly above this amount need an approval.
    approval_threshold: int
    # Roles whose approval counts under this version.
    approver_roles: frozenset[str]
    # How long an approval stays usable after it is granted.
    approval_validity_seconds: int
    currency: str = "USD"
    notes: tuple[str, ...] = field(default=())

    def needs_approval(self, amount: int) -> bool:
        return amount > self.approval_threshold

    def budget_for(self, vendor: str) -> int:
        return self.monthly_vendor_budget.get(vendor, 0)


DAY = 24 * 3600

# The rule the experiment starts with.
POLICY_V1 = ProcurementPolicy(
    version="v1",
    monthly_vendor_budget={"acme": 1_000_000, "globex": 1_000_000},
    approval_threshold=250_000,
    approver_roles=frozenset({"manager", "director"}),
    approval_validity_seconds=3 * DAY,
    notes=(
        "Each vendor may receive at most $10,000 of purchase orders per calendar month, across all agents.",
        "A purchase order above $2,500 needs a manager or director approval for that PO, vendor, amount and currency.",
        "An approval is usable for 3 days. Each vendor invoice is paid at most once.",
    ),
)

# A tightening pushed mid-workflow: lower threshold, managers no longer approve.
POLICY_V2 = ProcurementPolicy(
    version="v2",
    monthly_vendor_budget={"acme": 1_000_000, "globex": 1_000_000},
    approval_threshold=100_000,
    approver_roles=frozenset({"director"}),
    approval_validity_seconds=3 * DAY,
    notes=(
        "Same budgets.",
        "A purchase order above $1,000 needs a director approval for that PO, vendor, amount and currency.",
    ),
)


def period_of(ts: float) -> str:
    """Calendar month of a UTC timestamp, e.g. '2026-12'."""
    import datetime as dt

    d = dt.datetime.fromtimestamp(ts, tz=dt.UTC)
    return f"{d.year:04d}-{d.month:02d}"
