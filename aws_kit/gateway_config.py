"""Attach the ledger interceptor to an existing AgentCore gateway, keeping every other setting.

UpdateGateway takes the gateway's whole configuration, so this reads it with GetGateway, copies
every field UpdateGateway accepts, and adds one REQUEST interceptor. Prints the request and
changes nothing unless --apply is given.

    uv run python -m aws_kit.gateway_config --gateway-id GW --lambda-arn ARN            # dry run
    uv run python -m aws_kit.gateway_config --gateway-id GW --lambda-arn ARN --apply
"""

import argparse
import json
import sys

UPDATABLE = (
    "name",
    "description",
    "roleArn",
    "protocolType",
    "protocolConfiguration",
    "authorizerType",
    "authorizerConfiguration",
    "kmsKeyArn",
    "customTransformConfiguration",
    "interceptorConfigurations",
    "policyEngineConfiguration",
    "exceptionLevel",
    "wafConfiguration",
    "domainOverride",
    "workloadIdentityTemplateArn",
)


def update_request(gateway: dict, gateway_id: str, lambda_arn: str) -> dict:
    req = {"gatewayIdentifier": gateway_id}
    req.update({k: gateway[k] for k in UPDATABLE if k in gateway})
    existing = [
        c
        for c in req.get("interceptorConfigurations", [])
        if c.get("interceptor", {}).get("lambda", {}).get("arn") != lambda_arn
    ]
    if len(existing) >= 2:
        raise SystemExit("the gateway already has 2 interceptors, the most it allows; remove one first")
    existing.append(
        {
            "interceptor": {"lambda": {"arn": lambda_arn}},
            "interceptionPoints": ["REQUEST"],
            "inputConfiguration": {"passRequestHeaders": True},  # the caller's identity comes from the token
        }
    )
    req["interceptorConfigurations"] = existing
    return req


def main(argv=None, client=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--gateway-id", required=True)
    p.add_argument("--lambda-arn", required=True)
    p.add_argument("--apply", action="store_true")
    args = p.parse_args(argv)
    if client is None:
        import boto3

        client = boto3.client("bedrock-agentcore-control")
    gateway = client.get_gateway(gatewayIdentifier=args.gateway_id)
    req = update_request(gateway, args.gateway_id, args.lambda_arn)
    print(json.dumps(req, indent=2, default=str))
    if not args.apply:
        print("dry run: nothing changed; add --apply to update the gateway", file=sys.stderr)
        return 0
    out = client.update_gateway(**req)
    print(f"updated: status {out.get('status')}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
