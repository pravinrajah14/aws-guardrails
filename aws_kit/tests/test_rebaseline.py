"""The re-baseline scorer: calibrated on reference policies, sensitive to wrong ones, and the AWS plumbing."""

import json
import shutil

import pytest

from aws_kit import rebaseline
from procurement.tests.dogwood_bin import find

DOGWOOD = find("DOGWOOD")
needs_dogwood = pytest.mark.skipif(not DOGWOOD, reason="dogwood CLI not installed")


@pytest.fixture(scope="module")
def reference(tmp_path_factory):
    if not DOGWOOD:
        pytest.skip("dogwood CLI not installed")
    out = tmp_path_factory.mktemp("arms") / "reference"
    rebaseline.reference_arm(out, rebaseline.load_examples())
    return out


@needs_dogwood
def test_reference_policies_score_perfectly(reference):
    r = rebaseline.score([rebaseline.load_arm("ref", reference)], rebaseline.load_examples(), DOGWOOD, 1)
    arm = r["arms"]["ref"]
    assert (arm["correct"], arm["decisions"]) == (35, 35)


@needs_dogwood
def test_wrong_window_and_missing_generations_are_caught(reference, tmp_path):
    wrong = tmp_path / "wrong"
    shutil.copytree(reference, wrong)
    # The 24-hour policy offered for the 1-hour rule: approvals 3 hours old are wrongly accepted.
    shutil.copy(reference / "refund-approval-24h" / "g0.dw", wrong / "refund-approval-1h" / "g0.dw")
    shutil.rmtree(wrong / "refund-limit")
    r = rebaseline.score([rebaseline.load_arm("wrong", wrong)], rebaseline.load_examples(), DOGWOOD, 1)
    arm = r["arms"]["wrong"]
    assert arm["false_allows"] >= 2 and arm["abstained"] == 6
    assert not arm["by_example"]["refund-approval-1h"]["all_generations_perfect"]


def test_prepare_writes_valid_start_policy_generation_requests(tmp_path):
    paths = rebaseline.prepare(rebaseline.load_examples(), "engine_ab-0123456789", "arn:aws:x", 3, tmp_path)
    assert len(paths) == 12
    body = json.loads(paths[0].read_text())
    assert set(body) == {"policyEngineId", "resource", "content", "name"}
    assert len(body["name"]) <= 48 and body["name"][0].isalpha() and len(body["content"]["rawText"]) <= 2000


def test_collect_writes_generated_statements(tmp_path):
    boto3 = pytest.importorskip("boto3")
    from botocore.stub import Stubber

    client = boto3.client("bedrock-agentcore-control", region_name="us-east-1")
    stub = Stubber(client)
    gen = "gen_ab-0123456789"
    stub.add_response(
        "get_policy_generation",
        {
            "policyEngineId": "engine_ab-0123456789",
            "policyGenerationId": gen,
            "name": "rb_refund_limit_g0",
            "policyGenerationArn": (
                "arn:aws:bedrock-agentcore:us-east-1:111122223333:policy-engine/engine_ab-0123456789"
                "/policy-generation/gen_ab-0123456789"
            ),
            "resource": {"arn": "arn:aws:bedrock-agentcore:us-east-1:111122223333:gateway/g"},
            "createdAt": "2026-12-04T00:00:00Z",
            "updatedAt": "2026-12-04T00:00:00Z",
            "status": "GENERATED",
            "statusReasons": [],
        },
    )
    stub.add_response(
        "list_policy_generation_assets",
        {
            "policyGenerationAssets": [
                {
                    "policyGenerationAssetId": "asset_ab-0123456789",
                    "definition": {"cedar": {"statement": "permit (principal, action, resource);"}},
                    "rawTextFragment": "refunds",
                    "findings": [],
                }
            ]
        },
    )
    with stub:
        summary = rebaseline.collect(client, "engine_ab-0123456789", {"rb_refund_limit_g0": gen}, tmp_path)
    assert summary["rb_refund_limit_g0"] == {"status": "GENERATED", "statements": 1}
    assert (tmp_path / "refund-limit" / "g0.dw").read_text().startswith("permit")
