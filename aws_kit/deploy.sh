#!/usr/bin/env bash
# Deploy the shared ledger and its gateway interceptor. NOT RUN YET: written without AWS access.
#
# Prints every command and changes nothing unless --apply is given. Needs the AWS CLI v2, uv,
# credentials for the target account, and an existing AgentCore gateway.
#
#   GATEWAY_ID=gw-... GATEWAY_ROLE=my-gateway-role aws_kit/deploy.sh            # dry run
#   GATEWAY_ID=gw-... GATEWAY_ROLE=my-gateway-role aws_kit/deploy.sh --apply
#
# Optional: REGION (default from the CLI), TABLE (procurement-ledger), FUNCTION (procurement-ledger-interceptor),
# POLICY_VERSION (v1), TOOL_ACTIONS (JSON map of gateway tool name to CreatePO/PayInvoice).
set -euo pipefail
cd "$(dirname "$0")/.."

APPLY=0; [[ "${1:-}" == "--apply" ]] && APPLY=1
: "${GATEWAY_ID:?set GATEWAY_ID}" "${GATEWAY_ROLE:?set GATEWAY_ROLE (the gateway execution role name)}"
REGION="${REGION:-$(aws configure get region)}"
TABLE="${TABLE:-procurement-ledger}"
FUNCTION="${FUNCTION:-procurement-ledger-interceptor}"
POLICY_VERSION="${POLICY_VERSION:-v1}"
TOOL_ACTIONS="${TOOL_ACTIONS:-{\"procurement___create_po\":\"CreatePO\",\"procurement___pay_invoice\":\"PayInvoice\"}}"
ACCOUNT="$(aws sts get-caller-identity --query Account --output text)"
ROLE="${FUNCTION}-role"
BUILD="$(mktemp -d)"

run() { echo "+ $*"; if (( APPLY )); then "$@"; fi; }

echo "account $ACCOUNT, region $REGION, table $TABLE, function $FUNCTION, gateway $GATEWAY_ID"
(( APPLY )) || echo "DRY RUN: nothing will change. Re-run with --apply."

# 1. The ledger table (on-demand). Point-in-time recovery, because it is the record of spend.
run aws dynamodb create-table --region "$REGION" --table-name "$TABLE" \
  --attribute-definitions AttributeName=PK,AttributeType=S AttributeName=SK,AttributeType=S \
  --key-schema AttributeName=PK,KeyType=HASH AttributeName=SK,KeyType=RANGE \
  --billing-mode PAY_PER_REQUEST
run aws dynamodb wait table-exists --region "$REGION" --table-name "$TABLE"
run aws dynamodb update-continuous-backups --region "$REGION" --table-name "$TABLE" \
  --point-in-time-recovery-specification PointInTimeRecoveryEnabled=true

# 2. The function's role: logs, and only the item operations the ledger uses, on this table only.
cat > "$BUILD/trust.json" <<JSON
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Service":"lambda.amazonaws.com"},"Action":"sts:AssumeRole"}]}
JSON
cat > "$BUILD/table.json" <<JSON
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":["dynamodb:GetItem","dynamodb:PutItem","dynamodb:UpdateItem",
"dynamodb:ConditionCheckItem","dynamodb:Query","dynamodb:Scan"],"Resource":"arn:aws:dynamodb:$REGION:$ACCOUNT:table/$TABLE"}]}
JSON
run aws iam create-role --role-name "$ROLE" --assume-role-policy-document "file://$BUILD/trust.json"
run aws iam attach-role-policy --role-name "$ROLE" \
  --policy-arn arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole
run aws iam put-role-policy --role-name "$ROLE" --policy-name ledger-table --policy-document "file://$BUILD/table.json"

# 3. The function: the ledger and the interceptor, nothing else (boto3 comes with the runtime).
mkdir -p "$BUILD/pkg/procurement" "$BUILD/pkg/aws_kit"
cp procurement/__init__.py procurement/rules.py procurement/ledger.py procurement/ledger_dynamodb.py "$BUILD/pkg/procurement/"
cp aws_kit/__init__.py aws_kit/interceptor.py "$BUILD/pkg/aws_kit/"
(cd "$BUILD/pkg" && zip -qr ../function.zip .)
echo "packaged $(unzip -l "$BUILD/function.zip" | tail -1)"
TABLE="$TABLE" POLICY_VERSION="$POLICY_VERSION" TOOL_ACTIONS="$TOOL_ACTIONS" python3 -c '
import json, os
print(json.dumps({"Variables": {"LEDGER_TABLE": os.environ["TABLE"], "POLICY_VERSION": os.environ["POLICY_VERSION"],
                                "TOOL_ACTIONS": json.dumps(json.loads(os.environ["TOOL_ACTIONS"]))}}))' > "$BUILD/env.json"
(( APPLY )) && sleep 10  # a new IAM role takes a few seconds before Lambda accepts it
run aws lambda create-function --region "$REGION" --function-name "$FUNCTION" \
  --runtime python3.12 --handler aws_kit.interceptor.handler --timeout 10 --memory-size 256 \
  --role "arn:aws:iam::$ACCOUNT:role/$ROLE" --zip-file "fileb://$BUILD/function.zip" \
  --environment "file://$BUILD/env.json"
LAMBDA_ARN="arn:aws:lambda:$REGION:$ACCOUNT:function:$FUNCTION"

# 4. Let the gateway's execution role invoke it. (Assumption: the gateway invokes interceptors with its
#    own role, as it does targets. Check against the AgentCore interceptor docs before --apply.)
cat > "$BUILD/invoke.json" <<JSON
{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Action":"lambda:InvokeFunction","Resource":"$LAMBDA_ARN"}]}
JSON
run aws iam put-role-policy --role-name "$GATEWAY_ROLE" --policy-name invoke-ledger-interceptor \
  --policy-document "file://$BUILD/invoke.json"

# 5. Attach it to the gateway as a REQUEST interceptor, keeping every other gateway setting.
if (( APPLY )); then
  uv run python -m aws_kit.gateway_config --gateway-id "$GATEWAY_ID" --lambda-arn "$LAMBDA_ARN" --apply
else
  echo "+ uv run python -m aws_kit.gateway_config --gateway-id $GATEWAY_ID --lambda-arn $LAMBDA_ARN --apply"
  uv run python -m aws_kit.gateway_config --gateway-id "$GATEWAY_ID" --lambda-arn "$LAMBDA_ARN" || true
fi

echo "Next: log one real interceptor event and compare it with aws_kit/interceptor.py:parse_event;"
echo "then run: uv run python -m aws_kit.race_live --table $TABLE --cleanup"
