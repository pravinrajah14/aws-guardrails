"""Export a small standalone pilot without experiment answers or run history."""

import argparse
import hashlib
import json
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from public_loop import SOURCES


def build(destination):
    if destination.exists():
        raise ValueError("Choose a new archive path")
    files = {name: ROOT / name for name in SOURCES}
    for name in (
        "policy",
        "policy_cli.py",
        "verify-policy",
        "pilot",
        "setup-pilot",
        "pilot_checks.py",
        "pilot_server.py",
        "requirements.txt",
        "static/pilot.html",
        "static/pilot.js",
        "static/pilot.css",
        "examples/refund-approval-24h.json",
        "examples/refund-approval-1h.json",
        "examples/refund-amount.json",
        "examples/refund-limit.json",
        "public_loop_examples/scoped-approval.request.json",
        "public_loop_examples/approval-focused.request.json",
        "public_loop_examples/amount-literal.request.json",
        "public_loop_examples/count-explicit.request.json",
        "public_loop_examples/count-focused.request.json",
        "public_loop_examples/approval-recovery.tasks.json",
        "public_loop_examples/amount-ceiling.tasks.json",
    ):
        files[name] = ROOT / name
    for path in (ROOT / "context").iterdir():
        if path.is_file():
            files[str(path.relative_to(ROOT))] = path
    files["README.md"] = ROOT / "packaging/PILOT_README.md"
    manifest = {
        name: hashlib.sha256(path.read_bytes()).hexdigest()
        for name, path in sorted(files.items())
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "x", zipfile.ZIP_DEFLATED) as archive:
        for name, path in sorted(files.items()):
            archive.write(path, "guardrails-pilot/" + name)
        archive.writestr(
            "guardrails-pilot/PACKAGE_MANIFEST.json",
            json.dumps(manifest, indent=2) + "\n",
        )
    digest = hashlib.sha256(destination.read_bytes()).hexdigest()
    destination.with_suffix(destination.suffix + ".sha256").write_text(
        digest + "  " + destination.name + "\n"
    )
    return {
        "archive": str(destination.resolve()),
        "files": len(files),
        "bytes": destination.stat().st_size,
        "sha256": digest,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    print(json.dumps(build(parser.parse_args().out), indent=2))
