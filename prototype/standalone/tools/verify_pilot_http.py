"""Local HTTP integration and isolated headless screenshots; no signed-in profile."""

import argparse
import json
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


def run(url, out, browser, live=False):
    if urlsplit(url).hostname != "127.0.0.1" or urlsplit(url).scheme != "http":
        raise ValueError("Use the local numeric-loopback pilot URL")
    out.mkdir(parents=True, exist_ok=False)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def api(path, body=None, origin=None):
        headers = {"Content-Type": "application/json"}
        if origin:
            headers["Origin"] = origin
        request = urllib.request.Request(
            url + path,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers,
        )
        with opener.open(request, timeout=10) as response:
            return json.load(response)

    catalog = api("/api/pilot/catalog")
    try:
        api(
            "/api/pilot/create",
            {"request": catalog["profiles"][0]["request"]},
            "https://unrelated.example",
        )
    except urllib.error.HTTPError as problem:
        if problem.code != 403:
            raise
    else:
        raise ValueError("Cross-origin mutation was accepted")
    try:
        api("/api/pilot/create", {"request": {"sentence": []}})
    except urllib.error.HTTPError as problem:
        if problem.code != 400:
            raise
    else:
        raise ValueError("A malformed sentence was persisted")

    def wait(record):
        deadline = time.monotonic() + (180 if live else 30)
        while record["state"] in ("running", "queued"):
            if time.monotonic() > deadline:
                raise TimeoutError("Local grammar/check job did not finish")
            time.sleep(0.1)
            record = api("/api/pilot/jobs/" + record["id"])
        return record

    creation = wait(
        api("/api/pilot/create", {"request": catalog["profiles"][0]["request"]})
    )
    if creation["result"]["status"] != "verified":
        raise ValueError("UI creation did not verify")
    execution = wait(
        api(
            "/api/pilot/test",
            {
                "bundle_id": creation["id"],
                "suite": "approval",
                "scripted_only": not live,
                "guidance": True,
            },
        )
    )
    if live and (
        execution["state"] != "complete"
        or execution["result"]["agent_total"] != 4
        or execution["result"]["live_model_calls"] <= 0
    ):
        raise ValueError(
            "The live UI did not execute its four configured agent scenarios"
        )
    if not live and (
        execution["result"]["status"] != "component_checks_passed"
        or execution["result"]["passed"]
        or execution["result"]["agent_total"]
    ):
        raise ValueError("Scripted-only UI status incorrectly claims a live pass")
    if (
        execution["result"]["generated_policy_sha256"]
        != creation["result"]["policy_sha256"]
    ):
        raise ValueError("Creation and execution used different policies")
    views = {
        "start": url,
        "verified": url + "/#run=" + creation["id"],
        "execution": url + "/#run=" + execution["id"],
    }
    if browser:
        executable = Path(
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        )
        for name, view in views.items():
            with tempfile.TemporaryDirectory(prefix="guardrails-headless-") as profile:
                command = [
                    str(executable),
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
                    "--user-data-dir=" + profile,
                    "--window-size=1440,1200",
                    "--hide-scrollbars",
                    "--virtual-time-budget=6000",
                    "--screenshot=" + str((out / (name + ".png")).resolve()),
                    "--dump-dom",
                    view,
                ]
                result = subprocess.run(
                    command, capture_output=True, text=True, timeout=45, check=False
                )
                (out / (name + ".html")).write_text(result.stdout)
                (out / (name + ".stderr.txt")).write_text(result.stderr)
                if (
                    result.returncode
                    or not (out / (name + ".png")).exists()
                    or "Create &amp; verify policy" not in result.stdout
                ):
                    raise ValueError("Headless UI did not render: " + name)
    report = {
        "passed": True,
        "origin_check": True,
        "malformed_sentence_rejected": True,
        "creation": creation["id"],
        "execution": execution["id"],
        "policy_sha256": creation["result"]["policy_sha256"],
        "scripted_checks": execution["result"]["scripted_passed"],
        "live_agent_tested": live,
        "agent_quality_passed": execution["result"]["passed"] if live else None,
        "agent_passed": execution["result"]["agent_passed"],
        "agent_total": execution["result"]["agent_total"],
        "screenshots": browser,
        "views": views,
    }
    (out / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8774")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--browser", action="store_true")
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.url, args.out, args.browser, args.live), indent=2))
