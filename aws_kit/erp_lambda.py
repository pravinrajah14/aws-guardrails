"""A stand-in ERP behind the test gateway: it records nothing and answers every call with an id.

The gateway passes the tool's arguments as the event. Which tool was called is read from the
client context when present (``bedrockAgentCoreToolName``, as AWS examples show); otherwise it
is inferred from the arguments.
"""

import uuid


def handler(event, context=None):
    tool = ""
    custom = getattr(getattr(context, "client_context", None), "custom", None) or {}
    tool = custom.get("bedrockAgentCoreToolName", "")
    if tool.endswith("pay_invoice") or "invoice_number" in event:
        return {"payment_id": f"PAY-{uuid.uuid4().hex[:10]}", "po_id": event.get("po_id")}
    return {"erp_id": f"ERP-{uuid.uuid4().hex[:10]}", "po_id": event.get("po_id")}
