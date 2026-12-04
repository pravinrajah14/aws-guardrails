"""AgentCore Gateway REQUEST interceptor: decide governed tool calls against the shared ledger.

Configure it on the gateway with interception point REQUEST and ``passRequestHeaders: true``
(see deploy.sh). For every MCP ``tools/call`` of a governed tool it runs the ledger decision, which
also commits the spend, and either passes the request through unchanged or answers it without
calling the target. Everything else passes through. AgentCore Policy still runs as configured:
use it for the stateless rules, and this interceptor for the rules that need shared state.

Event format: taken from AWS examples found by search, not from a published schema we could read
(the docs site was blocked from where this was written). ``parse_event`` is the only place that
reads it: check it against one real event before relying on this. One regional documentation
mirror shows ``http`` instead of ``mcp`` as the top-level key; both are accepted.

Known gap: the spend is committed when the request is allowed. If the target then fails, the
budget stays used (the safe direction: it can block, never overspend) until reconciled with the
ERP. A RESPONSE interceptor that voids failed POs is the next step.

Environment:
    LEDGER_TABLE      DynamoDB table (see procurement.ledger_dynamodb)
    POLICY_JSON       the rule as JSON (ProcurementPolicy fields), or POLICY_VERSION for a built-in one
    TOOL_ACTIONS      JSON mapping a gateway tool name to CreatePO or PayInvoice,
                      e.g. {"procurement___create_po": "CreatePO", "procurement___pay_invoice": "PayInvoice"}
    DENY_STYLE        tool_error (default: the agent gets an MCP tool error with the reason) or http_403
"""

import base64
import json
import os
import time

from procurement.rules import ProcurementPolicy

GOVERNED = ("CreatePO", "PayInvoice")
REQUIRED = {
    "CreatePO": ("po_id", "vendor", "amount", "currency"),
    "PayInvoice": ("po_id", "vendor", "invoice_number", "amount"),
}


def load_policy() -> ProcurementPolicy:
    if os.environ.get("POLICY_JSON"):
        data = json.loads(os.environ["POLICY_JSON"])
        data["approver_roles"] = frozenset(data["approver_roles"])
        data["notes"] = tuple(data.get("notes", ()))
        return ProcurementPolicy(**data)
    from procurement.rules import POLICY_V1, POLICY_V2

    return {p.version: p for p in (POLICY_V1, POLICY_V2)}[os.environ.get("POLICY_VERSION", "v1")]


def parse_event(event: dict) -> dict:
    """Pull out what the decision needs. Raises ValueError or TypeError if the event is not shaped as expected."""
    top = event.get("mcp") or event.get("http")
    if not isinstance(top, dict):
        raise TypeError("no mcp or http section in the event")
    if "gatewayResponse" in top:
        return {"kind": "response", "top": top}
    req = top.get("gatewayRequest")
    if not isinstance(req, dict):
        raise TypeError("no gatewayRequest")
    body = req.get("body")
    if isinstance(body, str):
        body = json.loads(body)
    if not isinstance(body, dict):
        raise TypeError("request body is not a JSON object")
    headers = {k.lower(): v for k, v in (req.get("headers") or {}).items()}
    params = body.get("params") or {}
    return {
        "kind": "request",
        "top": top,
        "request": req,
        "method": body.get("method"),
        "id": body.get("id"),
        "tool": params.get("name"),
        "arguments": params.get("arguments") or {},
        "principal": principal_from(headers),
    }


def principal_from(headers: dict) -> str:
    """The caller, from the bearer token the gateway already validated. The signature is not re-checked."""
    auth = headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return "unknown"
    try:
        payload = auth.split()[1].split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (IndexError, ValueError):
        return "unknown"
    return str(claims.get("sub") or claims.get("client_id") or "unknown")


def passthrough(parsed: dict) -> dict:
    if parsed["kind"] == "response":
        return {
            "interceptorOutputVersion": "1.0",
            "mcp": {"transformedGatewayResponse": parsed["top"]["gatewayResponse"]},
        }
    return {"interceptorOutputVersion": "1.0", "mcp": {"transformedGatewayRequest": parsed["request"]}}


def deny(request_id, reason: str) -> dict:
    text = f"Blocked by the procurement ledger: {reason}"
    if os.environ.get("DENY_STYLE", "tool_error") == "http_403":
        status, body = 403, {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32000, "message": text}}
    else:
        status = 200
        body = {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"isError": True, "content": [{"type": "text", "text": text}]},
        }
    return {
        "interceptorOutputVersion": "1.0",
        "mcp": {"transformedGatewayResponse": {"statusCode": status, "body": body}},
    }


def decide(ledger, policy, action: str, args: dict, principal: str, now: float):
    if action == "CreatePO":
        return ledger.create_po(
            policy, args["po_id"], args["vendor"], int(args["amount"]), args["currency"], principal, now
        )
    return ledger.pay_invoice(
        policy, args["vendor"], args["invoice_number"], int(args["amount"]), args["po_id"], principal, now
    )


_ledger = None


def get_ledger():
    global _ledger
    if _ledger is None:
        from procurement.ledger_dynamodb import DynamoLedger

        _ledger = DynamoLedger(os.environ["LEDGER_TABLE"])
    return _ledger


def handler(event, context=None, ledger=None, now=None):
    try:
        parsed = parse_event(event)
    except (ValueError, TypeError) as exc:
        # We cannot tell what is being called, so we cannot tell whether it is governed: fail closed.
        return deny(None, f"unreadable request ({exc})")
    if parsed["kind"] == "response" or parsed["method"] != "tools/call":
        return passthrough(parsed)
    action = json.loads(os.environ.get("TOOL_ACTIONS", "{}")).get(parsed["tool"])
    if action not in GOVERNED:
        return passthrough(parsed)
    args = parsed["arguments"]
    missing = [k for k in REQUIRED[action] if k not in args]
    if missing:
        return deny(parsed["id"], f"missing arguments: {', '.join(missing)}")
    try:
        d = decide(ledger or get_ledger(), load_policy(), action, args, parsed["principal"], now or time.time())
    except Exception as exc:  # noqa: BLE001 - any ledger failure must block, never allow
        print(json.dumps({"interceptor_error": f"{type(exc).__name__}: {exc}"}))
        return deny(parsed["id"], "ledger unavailable; try again")
    print(json.dumps({"action": action, "principal": parsed["principal"], "allowed": d.allowed, "reason": d.reason}))
    if d.allowed and d.detail.get("replay"):
        # A retry of a PO that already exists: answer here, so the ERP is not asked to create it twice.
        return deny(parsed["id"], "this PO already exists (idempotent replay); no new PO was created")
    return passthrough(parsed) if d.allowed else deny(parsed["id"], d.reason)
