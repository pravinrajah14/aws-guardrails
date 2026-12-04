"""The bounded check and the race check pass on the ledger and catch planted bugs."""

import pytest

from procurement import bounded_check, mutation


def test_ledger_matches_the_reference_spec_to_depth_3():
    report = bounded_check.exhaustive(mutation.load(None), depth=3)
    assert report.findings == []
    assert report.sequences > 0


def test_ledger_survives_the_race():
    assert mutation.race_check(mutation.load(None)) is None


@pytest.mark.parametrize(
    "name",
    [
        "approval not bound to amount",
        "revocation ignored",
        "approval never expires",
        "replay ignores parameters",
        "payment vendor not checked",
        "currency not checked",
    ],
)
def test_bounded_check_catches_planted_bugs(name):
    mutant = next(m for m in mutation.MUTANTS if m.name == name)
    report = bounded_check.exhaustive(mutation.load(mutant), depth=3, max_findings=1)
    assert report.findings, f"{name} survived"


def test_race_check_catches_check_then_write_across_transactions():
    mutant = next(m for m in mutation.MUTANTS if m.name == "check and write in separate transactions")
    assert mutation.race_check(mutation.load(mutant)) is not None


def test_every_mutant_matches_the_source_once():
    for m in mutation.MUTANTS:
        mutation.load(m)  # raises if the planted change no longer applies


def test_only_an_atomic_conditional_write_holds_the_budget():
    from procurement.z3_budget_protocol import check

    assert check("session_view", 2)["overspend_possible"]
    assert check("check_then_write", 2)["overspend_possible"]
    assert not check("conditional_write", 4)["overspend_possible"]
