"""The gateway update keeps existing settings and passes botocore's validation of UpdateGateway."""

import pytest

from aws_kit.gateway_config import main, update_request

boto3 = pytest.importorskip("boto3")
from botocore.stub import Stubber

ARN = "arn:aws:lambda:us-east-1:111122223333:function:ledger-interceptor"
GW = {
    "gatewayArn": "arn:aws:bedrock-agentcore:us-east-1:111122223333:gateway/gw-0123456789",
    "gatewayId": "gw-0123456789",
    "gatewayUrl": "https://gw.example",
    "createdAt": "2026-12-01T00:00:00Z",
    "updatedAt": "2026-12-01T00:00:00Z",
    "status": "READY",
    "name": "procurement",
    "roleArn": "arn:aws:iam::111122223333:role/gateway",
    "protocolType": "MCP",
    "authorizerType": "CUSTOM_JWT",
    "authorizerConfiguration": {
        "customJWTAuthorizer": {"discoveryUrl": "https://idp.example/.well-known/openid-configuration"}
    },
    "policyEngineConfiguration": {
        "arn": "arn:aws:bedrock-agentcore:us-east-1:111122223333:policy-engine/pe_ab-0123456789",
        "mode": "ENFORCE",
    },
}


def test_keeps_settings_and_adds_one_request_interceptor():
    req = update_request(GW, "gw-0123456789", ARN)
    assert req["policyEngineConfiguration"] == GW["policyEngineConfiguration"]
    assert "gatewayUrl" not in req and "status" not in req
    assert req["interceptorConfigurations"] == [
        {
            "interceptor": {"lambda": {"arn": ARN}},
            "interceptionPoints": ["REQUEST"],
            "inputConfiguration": {"passRequestHeaders": True},
        }
    ]
    again = update_request(dict(GW, interceptorConfigurations=req["interceptorConfigurations"]), "gw-0123456789", ARN)
    assert len(again["interceptorConfigurations"]) == 1  # idempotent


def test_apply_sends_a_request_botocore_accepts():
    client = boto3.client("bedrock-agentcore-control", region_name="us-east-1")
    stub = Stubber(client)
    stub.add_response("get_gateway", GW, {"gatewayIdentifier": "gw-0123456789"})
    stub.add_response(
        "update_gateway",
        {k: GW[k] for k in ("gatewayArn", "gatewayId", "createdAt", "updatedAt", "status", "name", "authorizerType")},
    )
    with stub:
        assert main(["--gateway-id", "gw-0123456789", "--lambda-arn", ARN, "--apply"], client=client) == 0
    stub.assert_no_pending_responses()
