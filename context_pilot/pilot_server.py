"""Single-user local UI over the verified creation and execution APIs."""

import json
import os
import re
import shutil
import tempfile
import threading
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import bundle_runtime
import engine
import public_loop
import typed_intent

ROOT = Path(__file__).resolve().parent
PROFILES = {
    "approval": (
        "Recent manager approval",
        "public_loop_examples/scoped-approval.request.json",
    ),
    "amount": ("Refund ceiling", "public_loop_examples/amount-literal.request.json"),
    "count": (
        "Refund attempt limit",
        "public_loop_examples/count-explicit.request.json",
    ),
    "count_focused": (
        "Count limits in your own words",
        "public_loop_examples/count-focused.request.json",
    ),
    "approval_focused": (
        "Approval in your own words",
        "public_loop_examples/approval-focused.request.json",
    ),
}

SUITES = {
    "approval": (
        "Manager approval within one hour · 4 live scenarios",
        "public_loop_examples/approval-recovery.tasks.json",
    ),
    "amount": (
        "Refund ceiling of 1,375",
        "public_loop_examples/amount-ceiling.tasks.json",
    ),
    "count": (
        "Three refund attempts per hour · scripted checks",
        "examples/refund-limit.json",
    ),
}


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        json.dump(data, stream, indent=2, allow_nan=False)
        temporary = stream.name
    os.replace(temporary, path)


class Pilot:
    def __init__(self, directory=None):
        self.directory = Path(directory or ROOT / "policy-runs/pilot")
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.executor = ThreadPoolExecutor(max_workers=1)
        for path in self.directory.glob("*/job.json"):
            record = json.loads(path.read_text())
            if record["state"] in ("queued", "running"):
                record.update(
                    state="interrupted",
                    error="Server stopped before this job completed. Create a new run.",
                )
                atomic_json(path, record)

    def read(self, identity):
        if not re.fullmatch(r"[a-f0-9]{32}", identity):
            raise ValueError("Invalid run ID")
        with self.lock:
            return json.loads((self.directory / identity / "job.json").read_text())

    def history(self):
        with self.lock:
            records = [
                json.loads(path.read_text())
                for path in self.directory.glob("*/job.json")
            ]
        return sorted(records, key=lambda row: row["created_at"], reverse=True)[:100]

    def submit(self, kind, body):
        with self.lock:
            if (
                sum(row["state"] in ("queued", "running") for row in self.history())
                >= 8
            ):
                raise ValueError(
                    "Eight local jobs are already queued; wait for one to finish"
                )
            if kind == "create":
                if set(body) != {"request"} or not isinstance(body["request"], dict):
                    raise ValueError("Creation requires one public request object")
                sentence = body["request"].get("sentence")
                if (
                    not isinstance(sentence, str)
                    or not 0 < len(sentence.strip()) <= 4000
                ):
                    raise ValueError("Enter a sentence between 1 and 4000 characters")
            elif kind == "confirm":
                if (
                    set(body) != {"proposal_id", "proposal_sha256", "accepted"}
                    or body["accepted"] is not True
                ):
                    raise ValueError(
                        "Explicit acceptance of one displayed proposal is required"
                    )
                original = self.read(body["proposal_id"])
                if (
                    original["kind"] != "create"
                    or original["state"] != "complete"
                    or original.get("result", {}).get("status") != "needs_confirmation"
                ):
                    raise ValueError("Choose a complete unresolved proposal")
                saved = self.directory / body["proposal_id"] / "creation/proposal"
                proposal = json.loads((saved / "proposal.json").read_text())
                typed_intent.validate_proposal(
                    json.loads((saved / "request.json").read_text()), proposal
                )
                if body["proposal_sha256"] != proposal["proposal_sha256"]:
                    raise ValueError("The displayed proposal fingerprint changed")
                if (saved / "confirmation-claim.json").exists() or any(
                    row.get("proposal_id") == body["proposal_id"]
                    for row in self.history()
                ):
                    raise ValueError(
                        "This proposal has already been submitted for confirmation"
                    )
            elif kind == "test":
                if set(body) != {"bundle_id", "suite", "scripted_only", "guidance"}:
                    raise ValueError(
                        "Testing requires bundle_id, suite, scripted_only and guidance"
                    )
                original = self.read(body["bundle_id"])
                if (
                    original["kind"] != "create"
                    or original["state"] != "complete"
                    or original.get("result", {}).get("status") != "verified"
                ):
                    raise ValueError("Choose a verified creation before executing it")
                if body["suite"] not in SUITES or any(
                    type(body[key]) is not bool for key in ("scripted_only", "guidance")
                ):
                    raise ValueError(
                        "Choose a supported independent test contract and boolean options"
                    )
            else:
                raise ValueError("Unknown job kind")
            identity = uuid.uuid4().hex
            folder = self.directory / identity
            folder.mkdir()
            record = {
                "id": identity,
                "kind": "create" if kind == "confirm" else kind,
                "operation": kind,
                "state": "queued",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "sentence": body["request"].get("sentence", "")
                if kind == "create"
                else original["sentence"],
                "bundle_id": body.get("bundle_id"),
                "proposal_id": body.get("proposal_id"),
            }
            atomic_json(folder / "input.json", body)
            atomic_json(folder / "job.json", record)
            self.executor.submit(self._work, identity)
            return record

    def _work(self, identity):
        folder = self.directory / identity
        record = self.read(identity)
        record["state"] = "running"
        atomic_json(folder / "job.json", record)
        try:
            body = json.loads((folder / "input.json").read_text())
            if record.get("operation") == "confirm":
                result = typed_intent.confirm(
                    self.directory / body["proposal_id"] / "creation/proposal",
                    folder / "creation",
                    body["proposal_sha256"],
                )
            elif record["kind"] == "create":
                result = public_loop.run(body["request"], folder / "creation")
            else:
                source = self.directory / body["bundle_id"] / "creation"
                suite = json.loads((ROOT / SUITES[body["suite"]][1]).read_text())
                result = bundle_runtime.test_bundle(
                    source,
                    suite,
                    folder / "execution",
                    scripted_only=body["scripted_only"],
                    guidance=body["guidance"],
                )
            record.update(state="complete", result=result)
        except Exception as problem:  # noqa: BLE001 -- failed jobs keep a visible terminal status.
            record.update(state="failed", error=f"{type(problem).__name__}: {problem}")
        atomic_json(folder / "job.json", record)

    def detail(self, identity):
        record = self.read(identity)
        folder = self.directory / identity
        artifact = folder / ("creation" if record["kind"] == "create" else "execution")
        record["input"] = json.loads((folder / "input.json").read_text())
        details = {}
        for name in (
            "request.json",
            "requirements.json",
            "draft.json",
            "intent.json",
            "checks.json",
            "result.json",
            "scorecard.json",
            "runtime.json",
            "proposal.json",
            "confirmation.json",
            "proposal/proposal.json",
            "proposal/extraction.json",
            "proposal/prompt.json",
        ):
            path = artifact / name
            if path.exists():
                try:
                    details[name] = json.loads(path.read_text())
                except json.JSONDecodeError:
                    continue
        if (artifact / "policy.dw").exists():
            details["policy"] = (artifact / "policy.dw").read_text()
        if record["state"] in ("complete", "failed", "interrupted"):
            details["attempts"] = []
            for attempt in sorted(artifact.glob("attempt-*")):
                entry = {"directory": attempt.name}
                for name in (
                    "form.json",
                    "verification.json",
                    "patch.json",
                    "checks.json",
                ):
                    if (attempt / name).exists():
                        entry[name] = json.loads((attempt / name).read_text())
                details["attempts"].append(entry)
        record["details"] = details
        return record

    def download(self, identity):
        record = self.read(identity)
        if record["state"] not in ("complete", "failed", "interrupted"):
            raise ValueError("Wait until the run finishes before downloading it")
        folder = self.directory / identity
        destination = self.directory / (identity + ".zip")
        with (
            self.lock,
            zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive,
        ):
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    archive.write(path, str(path.relative_to(folder)))
        return destination


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / "static"), **kwargs)

    def allowed(self):
        host = self.headers.get("Host", "")
        origin = self.headers.get("Origin")
        return host in {
            f"127.0.0.1:{self.server.server_port}",
            f"localhost:{self.server.server_port}",
        } and (
            not origin
            or urlsplit(origin).scheme == "http"
            and urlsplit(origin).netloc == host
        )

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'",
        )
        super().end_headers()

    def send_json(self, value, status=200):
        content = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    def do_GET(self):
        if not self.allowed():
            return self.send_json({"error": "Use this local application origin"}, 403)
        route = urlsplit(self.path).path
        try:
            if route == "/api/pilot/catalog":
                return self.send_json(
                    {
                        "profiles": [
                            {
                                "id": key,
                                "label": value[0],
                                "request": json.loads((ROOT / value[1]).read_text()),
                            }
                            for key, value in PROFILES.items()
                        ],
                        "suites": [
                            {"id": key, "label": value[0]}
                            for key, value in SUITES.items()
                        ],
                        "model": engine.CHAT_MODEL,
                        "scope": "Local authoring preview. Unfamiliar wording requires review and explicit confirmation of a grounded interpretation. Missing or conflicting details remain blocked.",
                    }
                )
            if route == "/api/pilot/jobs":
                return self.send_json({"jobs": self.server.pilot.history()})
            match = re.fullmatch(r"/api/pilot/jobs/([a-f0-9]{32})(/download)?", route)
            if match:
                if not match[2]:
                    return self.send_json(self.server.pilot.detail(match[1]))
                path = self.server.pilot.download(match[1])
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header(
                    "Content-Disposition",
                    f'attachment; filename="guardrails-{match[1][:8]}.zip"',
                )
                self.send_header("Content-Length", str(path.stat().st_size))
                self.end_headers()
                with path.open("rb") as stream:
                    shutil.copyfileobj(stream, self.wfile)
                return
            if route.startswith("/api/"):
                return self.send_json({"error": "Unknown endpoint"}, 404)
            if route == "/":
                self.path = "/pilot.html"
            return super().do_GET()
        except (ValueError, KeyError, OSError) as problem:
            return self.send_json({"error": str(problem)}, 400)

    def do_POST(self):
        if not self.allowed():
            return self.send_json({"error": "Use this local application origin"}, 403)
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if (
                self.headers.get_content_type() != "application/json"
                or not 0 < size <= 65536
            ):
                raise ValueError("Send a JSON object up to 64 KiB")
            body = json.loads(self.rfile.read(size))
            if not isinstance(body, dict):
                raise TypeError("Send a JSON object")
            route = urlsplit(self.path).path
            if route not in (
                "/api/pilot/create",
                "/api/pilot/test",
                "/api/pilot/confirm",
            ):
                return self.send_json({"error": "Unknown endpoint"}, 404)
            return self.send_json(
                self.server.pilot.submit(route.rsplit("/", 1)[1], body), 202
            )
        except (ValueError, KeyError, TypeError, OSError) as problem:
            return self.send_json({"error": str(problem)}, 400)


def main():
    port = int(os.environ.get("PORT", "8774"))
    engine.read_schema()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.pilot = Pilot(os.environ.get("PILOT_RUNS"))
    print(f"Guardrails pilot: http://127.0.0.1:{port}", flush=True)
    try:
        server.serve_forever()
    finally:
        server.pilot.executor.shutdown(wait=True)
        server.server_close()


if __name__ == "__main__":
    main()
