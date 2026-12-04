"""The test-gateway script sends requests botocore accepts, in order, and reuses what exists."""

import pytest

boto3 = pytest.importorskip("boto3")
from botocore.stub import ANY, Stubber

from aws_kit import create_gateway

ACCOUNT, REGION = "111122223333", "us-east-1"
GW_ID = "procurement-ledger-test-abcdefghij"
T = "2026-12-04T00:00:00Z"


def clients():
    return {
        "iam": boto3.client("iam", region_name=REGION),
        "lambda": boto3.client("lambda", region_name=REGION),
        "agentcore": boto3.client("bedrock-agentcore-control", region_name=REGION),
        "sts": boto3.client("sts", region_name=REGION),
    }


def role(name):
    return {
        "Role": {
            "Path": "/",
            "RoleName": name,
            "RoleId": "AROAEXAMPLEEXAMPLE01",
            "CreateDate": T,
            "Arn": f"arn:aws:iam::{ACCOUNT}:role/{name}",
        }
    }


def gateway(status="READY"):
    return {
        "gatewayArn": f"arn:aws:bedrock-agentcore:{REGION}:{ACCOUNT}:gateway/{GW_ID}",
        "gatewayId": GW_ID,
        "createdAt": T,
        "updatedAt": T,
        "status": status,
        "name": "procurement-ledger-test",
        "authorizerType": "AWS_IAM",
    }


def test_apply_from_scratch(monkeypatch):
    monkeypatch.setattr(create_gateway.time, "sleep", lambda s: None)
    c = clients()
    s = {k: Stubber(v) for k, v in c.items()}
    s["sts"].add_response(
        "get_caller_identity", {"Account": ACCOUNT, "Arn": "arn:aws:iam::111122223333:user/x", "UserId": "AIDAEXAMPLE"}
    )
    s["iam"].add_client_error("get_role", "NoSuchEntity", http_status_code=404)
    s["iam"].add_response("create_role", role("procurement-ledger-erp-role"))
    s["iam"].add_response("attach_role_policy", {})
    s["lambda"].add_client_error("get_function", "ResourceNotFoundException", http_status_code=404)
    s["lambda"].add_response(
        "create_function",
        {},
        {
            "FunctionName": "procurement-ledger-erp",
            "Runtime": "python3.12",
            "Handler": "erp_lambda.handler",
            "Role": f"arn:aws:iam::{ACCOUNT}:role/procurement-ledger-erp-role",
            "Code": {"ZipFile": ANY},
            "Timeout": 10,
        },
    )
    s["iam"].add_client_error("get_role", "NoSuchEntity", http_status_code=404)
    s["iam"].add_response("create_role", role("procurement-ledger-gateway"))
    s["iam"].add_response("put_role_policy", {})
    s["agentcore"].add_response("list_gateways", {"items": []})
    s["agentcore"].add_response("create_gateway", gateway("CREATING"))
    s["agentcore"].add_response("get_gateway", gateway("CREATING"))
    s["agentcore"].add_response("get_gateway", gateway("READY"))
    s["agentcore"].add_response(
        "create_gateway_target",
        {
            "gatewayArn": gateway()["gatewayArn"],
            "targetId": "TARGET0123",
            "createdAt": T,
            "updatedAt": T,
            "status": "CREATING",
            "name": "procurement",
            "targetConfiguration": {
                "mcp": {
                    "lambda": {
                        "lambdaArn": f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:procurement-ledger-erp",
                        "toolSchema": {"inlinePayload": create_gateway.TOOLS},
                    }
                }
            },
            "credentialProviderConfigurations": [{"credentialProviderType": "GATEWAY_IAM_ROLE"}],
        },
    )
    for st in s.values():
        st.activate()
    out = create_gateway.run(True, REGION, c)
    for st in s.values():
        st.assert_no_pending_responses()
    assert out["gateway_id"] == GW_ID and out["gateway_role"] == "procurement-ledger-gateway"


def test_plan_changes_nothing():
    c = clients()
    s = {k: Stubber(v) for k, v in c.items()}
    s["sts"].add_response(
        "get_caller_identity", {"Account": ACCOUNT, "Arn": "arn:aws:iam::111122223333:user/x", "UserId": "AIDAEXAMPLE"}
    )
    s["iam"].add_client_error("get_role", "NoSuchEntity", http_status_code=404)
    s["lambda"].add_client_error("get_function", "ResourceNotFoundException", http_status_code=404)
    s["iam"].add_client_error("get_role", "NoSuchEntity", http_status_code=404)
    s["agentcore"].add_response("list_gateways", {"items": []})
    for st in s.values():
        st.activate()
    out = create_gateway.run(False, REGION, c)  # any write call would fail: none is stubbed
    assert out["applied"] is False


def test_erp_stand_in_answers_both_tools():
    from aws_kit.erp_lambda import handler

    assert handler({"po_id": "p", "vendor": "acme", "amount": 1, "currency": "USD"})["erp_id"].startswith("ERP-")
    assert handler({"po_id": "p", "vendor": "acme", "invoice_number": "I", "amount": 1})["payment_id"].startswith(
        "PAY-"
    )
