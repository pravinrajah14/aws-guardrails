"""The interceptor against a moto DynamoDB ledger, with events in the shape AWS examples show."""

import base64
import json

import pytest

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from aws_kit import interceptor
from procurement.ledger_dynamodb import DynamoLedger, create_table

NOW = 1_796_112_000.0
TOOLS = {"procurement___create_po": "CreatePO", "procurement___pay_invoice": "PayInvoice"}


@pytest.fixture
def ledger(monkeypatch):
    for k, v in {"AWS_ACCESS_KEY_ID": "t", "AWS_SECRET_ACCESS_KEY": "t", "AWS_DEFAULT_REGION": "us-east-1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("TOOL_ACTIONS", json.dumps(TOOLS))
    monkeypatch.setenv("POLICY_VERSION", "v1")
    with moto.mock_aws():
        client = boto3.client("dynamodb", region_name="us-east-1")
        create_table(client, "ledger")
        yield DynamoLedger("ledger", client)


def token(sub):
    payload = base64.urlsafe_b64encode(json.dumps({"sub": sub}).encode()).decode().rstrip("=")
    return f"Bearer h.{payload}.s"


def event(tool, arguments, sub="agent-1", method="tools/call", key="mcp", body_as_text=False):
    body = {"jsonrpc": "2.0", "id": 7, "method": method, "params": {"name": tool, "arguments": arguments}}
    return {
        key: {
            "gatewayRequest": {
                "headers": {"Authorization": token(sub)},
                "body": json.dumps(body) if body_as_text else body,
            }
        }
    }


def po(po_id, amount, vendor="acme", currency="USD"):
    return {"po_id": po_id, "vendor": vendor, "amount": amount, "currency": currency}


def allowed(out):
    return "transformedGatewayRequest" in out["mcp"]


def reason(out):
    return out["mcp"]["transformedGatewayResponse"]["body"]["result"]["content"][0]["text"]


def test_allowed_call_passes_through_unchanged(ledger):
    ev = event("procurement___create_po", po("p1", 200_000))
    out = interceptor.handler(ev, ledger=ledger, now=NOW)
    assert out["interceptorOutputVersion"] == "1.0"
    assert out["mcp"]["transformedGatewayRequest"] == ev["mcp"]["gatewayRequest"]
    assert ledger.committed_pos()[0][:3] == ("p1", "acme", 200_000)


def test_budget_is_shared_across_callers_and_the_reason_reaches_the_agent(ledger):
    for i in range(4):
        assert allowed(
            interceptor.handler(event("procurement___create_po", po(f"p{i}", 240_000), f"a{i}"), ledger=ledger, now=NOW)
        )
    out = interceptor.handler(event("procurement___create_po", po("p9", 240_000), "a9"), ledger=ledger, now=NOW)
    assert not allowed(out) and reason(out).endswith("monthly vendor budget exceeded")
    assert out["mcp"]["transformedGatewayResponse"]["body"]["id"] == 7


def test_approval_required_and_granted_out_of_band(ledger):
    ev = event("procurement___create_po", po("big", 300_000))
    assert reason(interceptor.handler(ev, ledger=ledger, now=NOW)).endswith("approval required")
    ledger.grant_approval("big", "acme", 300_000, "USD", "m1", "manager", "v1", NOW)  # the approval system writes this
    assert allowed(interceptor.handler(ev, ledger=ledger, now=NOW + 60))


def test_duplicate_payment_from_another_agent_is_blocked(ledger):
    interceptor.handler(event("procurement___create_po", po("p1", 200_000)), ledger=ledger, now=NOW)
    pay = {"po_id": "p1", "vendor": "acme", "invoice_number": "I1", "amount": 200_000}
    assert allowed(interceptor.handler(event("procurement___pay_invoice", pay, "a1"), ledger=ledger, now=NOW))
    out = interceptor.handler(event("procurement___pay_invoice", pay, "a2"), ledger=ledger, now=NOW)
    assert reason(out).endswith("invoice already paid")


def test_po_replay_is_answered_without_calling_the_target(ledger):
    ev = event("procurement___create_po", po("p1", 200_000))
    assert allowed(interceptor.handler(ev, ledger=ledger, now=NOW))
    assert "already exists" in reason(interceptor.handler(ev, ledger=ledger, now=NOW + 1))


def test_ungoverned_calls_and_other_methods_pass(ledger):
    assert allowed(interceptor.handler(event("crm___lookup", {"q": "x"}), ledger=ledger, now=NOW))
    assert allowed(interceptor.handler(event("x", {}, method="tools/list"), ledger=ledger, now=NOW))
    resp = {"mcp": {"gatewayResponse": {"statusCode": 200, "body": {"ok": True}}}}
    assert (
        interceptor.handler(resp, ledger=ledger)["mcp"]["transformedGatewayResponse"] == resp["mcp"]["gatewayResponse"]
    )


def test_alternate_event_shape_and_text_body(ledger):
    ev = event("procurement___create_po", po("p1", 200_000), key="http", body_as_text=True)
    assert allowed(interceptor.handler(ev, ledger=ledger, now=NOW))


def test_fails_closed(ledger, monkeypatch):
    assert "unreadable" in reason(interceptor.handler({"unexpected": 1}, ledger=ledger))
    assert "missing arguments" in reason(
        interceptor.handler(event("procurement___create_po", {"po_id": "x"}), ledger=ledger)
    )

    class Broken:
        def create_po(self, *a, **k):
            raise ConnectionError("dynamodb unreachable")

    out = interceptor.handler(event("procurement___create_po", po("p1", 1)), ledger=Broken(), now=NOW)
    assert "ledger unavailable" in reason(out)


def test_http_403_style(ledger, monkeypatch):
    monkeypatch.setenv("DENY_STYLE", "http_403")
    out = interceptor.handler(event("procurement___create_po", po("big", 300_000)), ledger=ledger, now=NOW)
    resp = out["mcp"]["transformedGatewayResponse"]
    assert resp["statusCode"] == 403 and "approval required" in resp["body"]["error"]["message"]


def test_race_live_logic_runs_sequentially_against_moto(ledger):
    from aws_kit.race_live import run

    r = run(ledger, agents=1)  # one agent: moto is not thread-safe, so only the bookkeeping is checked here
    assert r["ok"] and r["allowed"] == 1
