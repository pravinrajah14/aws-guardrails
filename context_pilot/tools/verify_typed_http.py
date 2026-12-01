"""Exercise a public smoke rule through local proposal, assent, release and execution."""

import argparse
import json
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


def run(url, out, live=False, browser=False, profile="amount"):
    if urlsplit(url).hostname != "127.0.0.1" or urlsplit(url).scheme != "http":
        raise ValueError("Use the numeric loopback preview URL")
    out.mkdir(parents=True, exist_ok=False)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def api(path, body=None):
        request = urllib.request.Request(
            url + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"},
        )
        with opener.open(request, timeout=10) as response:
            return json.load(response)

    def rejected(path, body):
        try:
            api(path, body)
        except urllib.error.HTTPError as error:
            if error.code != 400:
                raise
        else:
            raise AssertionError("Unresolved or incorrect assent was accepted")

    def wait(job):
        deadline = time.monotonic() + 180
        while job["state"] in ("queued", "running"):
            if time.monotonic() > deadline:
                raise TimeoutError("Local job exceeded smoke budget")
            time.sleep(0.2)
            job = api("/api/pilot/jobs/" + job["id"])
        if job["state"] != "complete":
            raise AssertionError(job)
        return job

    catalog = api("/api/pilot/catalog")
    request = next(p["request"] for p in catalog["profiles"] if p["id"] == profile)
    suite = "approval" if profile == "approval_focused" else "amount"
    if profile == "amount":
        request.update(
            sentence="Please reject a refund whenever its amount goes above 1375 units.",
            sources=[],
        )
    created = wait(api("/api/pilot/create", {"request": request}))
    if (
        created["result"]["status"] != "needs_confirmation"
        or "policy" in created["details"]
    ):
        raise AssertionError(created)
    expected = {
        "rule_type": "single_condition",
        "action": "IssueRefund",
        "condition": {"field": "amount", "op": ">", "value": 1375},
        "effect": "block",
    }
    if profile == "approval_focused":
        expected = {
            "rule_type": "prerequisite",
            "action": "IssueRefund",
            "applies_when": None,
            "evidence_action": "RequestApproval",
            "evidence_outcome": "outcome",
            "evidence_role": "manager",
            "evidence_min": None,
            "same_item": ["order_id"],
            "evidence_bindings": {"approved_amount": "amount"},
            "window": "1h",
            "unrestricted": "allowed",
        }
    if created["result"]["proposal"]["form"] != expected:
        raise AssertionError(
            "Public smoke interpretation differs from its declared intent"
        )
    rejected(
        "/api/pilot/test",
        {
            "bundle_id": created["id"],
            "suite": suite,
            "scripted_only": True,
            "guidance": True,
        },
    )
    body = {
        "proposal_id": created["id"],
        "proposal_sha256": created["result"]["proposal"]["proposal_sha256"],
        "accepted": True,
    }
    rejected("/api/pilot/confirm", {**body, "accepted": False})
    rejected("/api/pilot/confirm", {**body, "proposal_sha256": "stale"})
    confirmed = wait(api("/api/pilot/confirm", body))
    if (
        confirmed["result"]["status"] != "verified"
        or confirmed["result"].get("authority_mode")
        != "author_confirmed_interpretation"
    ):
        raise AssertionError(confirmed)
    rejected("/api/pilot/confirm", body)
    executed = wait(
        api(
            "/api/pilot/test",
            {
                "bundle_id": confirmed["id"],
                "suite": suite,
                "scripted_only": not live,
                "guidance": True,
            },
        )
    )
    summary = executed["result"]
    if (
        summary["generated_policy_sha256"] != confirmed["result"]["policy_sha256"]
        or summary["scripted_passed"] != (15 if suite == "approval" else 5)
        or summary["errors"]
    ):
        raise AssertionError(executed)
    if live and (
        summary["agent_total"] != (4 if suite == "approval" else 2)
        or summary["live_model_calls"] <= 0
    ):
        raise AssertionError("Live scenarios did not actually execute")
    views = {
        "proposal": url + "/#run=" + created["id"],
        "confirmed": url + "/#run=" + confirmed["id"],
        "execution": url + "/#run=" + executed["id"],
    }
    if browser:
        for name, view in views.items():
            with tempfile.TemporaryDirectory(
                prefix="typed-preview-isolated-"
            ) as browser_profile:
                result = subprocess.run(
                    [
                        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                        "--headless=new",
                        "--disable-gpu",
                        "--no-first-run",
                        "--no-default-browser-check",
                        "--disable-background-networking",
                        "--disable-component-update",
                        "--disable-sync",
                        "--disable-extensions",
                        "--proxy-server=http://127.0.0.1:9",
                        "--proxy-bypass-list=127.0.0.1;localhost",
                        "--user-data-dir=" + browser_profile,
                        "--window-size=1440,1200",
                        "--hide-scrollbars",
                        "--virtual-time-budget=6000",
                        "--screenshot=" + str((out / (name + ".png")).resolve()),
                        "--dump-dom",
                        view,
                    ],
                    capture_output=True,
                    text=True,
                    timeout=45,
                    check=True,
                )
                (out / (name + ".html")).write_text(result.stdout)
                if name == "proposal" and (
                    'id="confirm"' not in result.stdout or 'id="test"' in result.stdout
                ):
                    raise AssertionError("Proposal UI lacks the confirmation barrier")
                if name == "confirmed" and (
                    'id="test"' not in result.stdout
                    or "Your confirmed interpretation" not in result.stdout
                ):
                    raise AssertionError(
                        "Confirmed UI does not expose the saved policy"
                    )
    report = {
        "passed": summary["passed"]
        if live
        else summary["status"] == "component_checks_passed",
        "integration_passed": True,
        "profile": profile,
        "kind": "Declared public smoke fixture; programmatic assent for integration testing, not a human-intent accuracy trial",
        "model_draft_observed": True,
        "unconfirmed_execution_rejected": True,
        "stale_false_duplicate_assent_rejected": True,
        "views": views,
        "creation": created["id"],
        "confirmed": confirmed["id"],
        "execution": executed["id"],
        "released_policy_sha256": confirmed["result"]["policy_sha256"],
        "execution_summary": summary,
        "screenshots": browser,
    }
    for name, value in (
        ("creation", created),
        ("confirmed", confirmed),
        ("execution", executed),
        ("summary", report),
    ):
        (out / (name + ".json")).write_text(json.dumps(value, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8775")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--browser", action="store_true")
    parser.add_argument(
        "--profile", choices=("amount", "approval_focused"), default="amount"
    )
    args = parser.parse_args()
    result = run(args.url, args.out, args.live, args.browser, args.profile)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] else 1)
