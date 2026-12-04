"""Create a test AgentCore gateway with procurement tools, for the ledger interceptor to guard.

Creates, all named procurement-ledger-* so the kit's IAM policy (iam-policy.json) covers them:
  - role procurement-ledger-erp-role and function procurement-ledger-erp (a stand-in ERP);
  - role procurement-ledger-gateway, which the gateway uses to invoke its target and interceptor;
  - gateway procurement-ledger-test (MCP, AWS_IAM authorization, so no login provider is needed);
  - target "procurement" with tools create_po and pay_invoice, exposed as procurement___create_po
    and procurement___pay_invoice (the names deploy.sh's TOOL_ACTIONS expects).

Prints the plan and changes nothing unless --apply is given. Re-running after a partial run
reuses what already exists.

    uv run python -m aws_kit.create_gateway --region us-east-1            # plan
    uv run python -m aws_kit.create_gateway --region us-east-1 --apply
then:
    GATEWAY_ID=<printed id> GATEWAY_ROLE=procurement-ledger-gateway aws_kit/deploy.sh
"""

import argparse
import io
import json
import sys
import time
import zipfile
from pathlib import Path

PREFIX = "procurement-ledger"
GATEWAY_NAME = f"{PREFIX}-test"
GATEWAY_ROLE = f"{PREFIX}-gateway"
ERP_ROLE = f"{PREFIX}-erp-role"
ERP_FUNCTION = f"{PREFIX}-erp"
TARGET = "procurement"

STRING, INTEGER = {"type": "string"}, {"type": "integer"}
TOOLS = [
    {
        "name": "create_po",
        "description": "Create a purchase order in the ERP. Amount is in whole cents.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "po_id": {"type": "string", "description": "Your id for this purchase order"},
                "vendor": STRING,
                "amount": {"type": "integer", "description": "Amount in cents"},
                "currency": STRING,
            },
            "required": ["po_id", "vendor", "amount", "currency"],
        },
    },
    {
        "name": "pay_invoice",
        "description": "Pay a vendor invoice against a purchase order. Amount is in whole cents.",
        "inputSchema": {
            "type": "object",
            "properties": {"po_id": STRING, "vendor": STRING, "invoice_number": STRING, "amount": INTEGER},
            "required": ["po_id", "vendor", "invoice_number", "amount"],
        },
    },
]


def trust(service: str) -> str:
    return json.dumps(
        {
            "Version": "2012-10-17",
            "Statement": [{"Effect": "Allow", "Principal": {"Service": service}, "Action": "sts:AssumeRole"}],
        }
    )


def erp_zip() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(Path(__file__).with_name("erp_lambda.py"), "erp_lambda.py")
    return buf.getvalue()


class Plan:
    def __init__(self, apply: bool):
        self.apply, self.steps = apply, []

    def do(self, label: str, fn, *args, **kwargs):
        self.steps.append(label)
        print(("APPLY " if self.apply else "PLAN  ") + label)
        return fn(*args, **kwargs) if self.apply else None


def ensure_role(iam, plan, name, service, inline: dict | None = None) -> str:
    try:
        arn = iam.get_role(RoleName=name)["Role"]["Arn"]
        print(f"exists role {name}")
    except iam.exceptions.NoSuchEntityException:
        out = plan.do(
            f"create role {name} (trusted by {service})",
            iam.create_role,
            RoleName=name,
            AssumeRolePolicyDocument=trust(service),
        )
        arn = out["Role"]["Arn"] if out else f"arn:aws:iam::<account>:role/{name}"
    if inline:
        plan.do(
            f"put inline policy on {name}",
            iam.put_role_policy,
            RoleName=name,
            PolicyName=f"{name}-inline",
            PolicyDocument=json.dumps(inline),
        )
    return arn


def run(apply: bool, region: str, clients=None) -> dict:
    import boto3

    c = clients or {}
    iam = c.get("iam") or boto3.client("iam")
    lam = c.get("lambda") or boto3.client("lambda", region_name=region)
    ctl = c.get("agentcore") or boto3.client("bedrock-agentcore-control", region_name=region)
    account = (c.get("sts") or boto3.client("sts", region_name=region)).get_caller_identity()["Account"]
    plan = Plan(apply)
    print(f"account {account}, region {region}")

    erp_role = ensure_role(iam, plan, ERP_ROLE, "lambda.amazonaws.com")
    if not erp_role.endswith(ERP_ROLE) or "<account>" in erp_role:
        erp_role = f"arn:aws:iam::{account}:role/{ERP_ROLE}"
    plan.do(
        f"attach AWSLambdaBasicExecutionRole to {ERP_ROLE}",
        iam.attach_role_policy,
        RoleName=ERP_ROLE,
        PolicyArn="arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
    )
    erp_arn = f"arn:aws:lambda:{region}:{account}:function:{ERP_FUNCTION}"
    try:
        lam.get_function(FunctionName=ERP_FUNCTION)
        print(f"exists function {ERP_FUNCTION}")
    except lam.exceptions.ResourceNotFoundException:
        if apply:
            time.sleep(10)  # a new role takes a few seconds before Lambda accepts it
        plan.do(
            f"create function {ERP_FUNCTION}",
            lam.create_function,
            FunctionName=ERP_FUNCTION,
            Runtime="python3.12",
            Handler="erp_lambda.handler",
            Role=erp_role,
            Code={"ZipFile": erp_zip()},
            Timeout=10,
        )

    invoke = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": "lambda:InvokeFunction",
                "Resource": f"arn:aws:lambda:{region}:{account}:function:{PREFIX}-*",
            }
        ],
    }
    gw_role = ensure_role(iam, plan, GATEWAY_ROLE, "bedrock-agentcore.amazonaws.com", invoke)
    if "<account>" in gw_role:
        gw_role = f"arn:aws:iam::{account}:role/{GATEWAY_ROLE}"

    existing = [g for g in ctl.list_gateways().get("items", []) if g.get("name") == GATEWAY_NAME]
    if existing:
        gateway_id = existing[0]["gatewayId"]
        print(f"exists gateway {GATEWAY_NAME} ({gateway_id})")
    else:
        if apply:
            time.sleep(10)
        out = plan.do(
            f"create gateway {GATEWAY_NAME} (MCP, AWS_IAM)",
            ctl.create_gateway,
            name=GATEWAY_NAME,
            roleArn=gw_role,
            protocolType="MCP",
            authorizerType="AWS_IAM",
            description="Test gateway for the procurement ledger interceptor",
        )
        gateway_id = out["gatewayId"] if out else "<new gateway id>"
    if apply:
        for _ in range(60):
            status = ctl.get_gateway(gatewayIdentifier=gateway_id)["status"]
            if status == "READY":
                break
            if status in ("FAILED", "UPDATE_UNSUCCESSFUL"):
                raise SystemExit(f"gateway {gateway_id} is {status}")
            time.sleep(5)

    targets = ctl.list_gateway_targets(gatewayIdentifier=gateway_id).get("items", []) if existing else []
    if any(t.get("name") == TARGET for t in targets):
        print(f"exists target {TARGET}")
    else:
        plan.do(
            f"create target {TARGET} -> {ERP_FUNCTION} with tools create_po, pay_invoice",
            ctl.create_gateway_target,
            gatewayIdentifier=gateway_id,
            name=TARGET,
            targetConfiguration={"mcp": {"lambda": {"lambdaArn": erp_arn, "toolSchema": {"inlinePayload": TOOLS}}}},
            credentialProviderConfigurations=[{"credentialProviderType": "GATEWAY_IAM_ROLE"}],
        )
    result = {"gateway_id": gateway_id, "gateway_role": GATEWAY_ROLE, "erp_function": erp_arn, "applied": apply}
    print(json.dumps(result, indent=2))
    if not apply:
        print("plan only: nothing changed. Re-run with --apply.", file=sys.stderr)
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--region", default="us-east-1")
    p.add_argument("--apply", action="store_true")
    args = p.parse_args(argv)
    run(args.apply, args.region)
    return 0


if __name__ == "__main__":
    sys.exit(main())
