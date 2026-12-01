"""Exercise an exported archive in a fresh Python environment with offline wheels."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


def run(archive, wheels, out):
    out.mkdir(parents=True, exist_ok=False)
    results = []
    with tempfile.TemporaryDirectory(prefix="guardrails pilot clean ") as directory:
        base = Path(directory)
        with zipfile.ZipFile(archive) as stream:
            for info in stream.infolist():
                target = (base / info.filename).resolve()
                if not target.is_relative_to(base.resolve()):
                    raise ValueError("Unsafe archive path")
                stream.extract(info, base)
                if not info.is_dir():
                    target.chmod((info.external_attr >> 16) & 0o777)
        root = base / "guardrails-pilot"
        manifest = json.loads((root / "PACKAGE_MANIFEST.json").read_text())
        for name, expected in manifest.items():
            if hashlib.sha256((root / name).read_bytes()).hexdigest() != expected:
                raise ValueError("Package fingerprint mismatch: " + name)
        env = {
            **os.environ,
            "PILOT_SETUP_PYTHON": sys.executable,
            "PILOT_WHEELHOUSE": str(wheels.resolve()),
            "CONTEXT_ENGINE_PYTHON": str(root / ".venv/bin/python"),
            "PYTHONPATH": "",
            "PYTHONNOUSERSITE": "1",
            "PIP_NO_INDEX": "1",
        }
        commands = [
            ("setup", [str(root / "setup-pilot")]),
            (
                "create",
                [
                    str(root / "policy"),
                    "create",
                    "--request",
                    "public_loop_examples/scoped-approval.request.json",
                    "--out",
                    "policy-runs/install-smoke",
                ],
            ),
            (
                "test",
                [
                    str(root / "policy"),
                    "test",
                    "policy-runs/install-smoke",
                    "--tasks",
                    "public_loop_examples/approval-recovery.tasks.json",
                    "--scripted-only",
                    "--out",
                    "policy-runs/install-test",
                ],
            ),
        ]
        for phase, command in commands:
            result = subprocess.run(
                command,
                cwd=root,
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            (out / (phase + ".stdout.txt")).write_text(result.stdout)
            (out / (phase + ".stderr.txt")).write_text(result.stderr)
            results.append({"phase": phase, "exit_code": result.returncode})
            if result.returncode:
                raise RuntimeError(
                    "Clean installation failed: " + phase + "; see " + str(out)
                )
        config = (root / ".venv/pyvenv.cfg").read_text()
        if "include-system-site-packages = false" not in config:
            raise ValueError("Virtual environment is not isolated")
        scorecard = json.loads(
            (root / "policy-runs/install-test/scorecard.json").read_text()
        )
        runtime = json.loads((root / "policy-runs/install-test/runtime.json").read_text())
        expected_python = subprocess.check_output([str(root / ".venv/bin/python"), "-c", "import sys;print(sys.version)"], cwd=root, env=env, text=True).strip()
        if runtime["python"] != expected_python:
            raise ValueError("Smoke test escaped the extracted package interpreter")
        summary = {
            "passed": True,
            "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "fresh_venv": True,
            "offline_dependency_install": True,
            "venv_configuration": config,
            "actual_smoke_python": runtime["python"],
            "phases": results,
            "scripted_checks": scorecard["summary"],
            "limits": "Fresh extracted application and isolated Python environment on this host. Uses the host's existing Dogwood binary; no fresh-machine, live-model, 8 GB or cross-platform qualification.",
        }
        (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--wheels", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(run(args.archive, args.wheels, args.out), indent=2))
