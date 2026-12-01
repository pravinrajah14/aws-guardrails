"""Apply the frozen new reviewer to sealed old drafts without any model calls."""

import argparse
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def run(baseline, public_path, out):
    import engine
    import typed_intent

    def forbidden(*args, **kwargs):
        raise AssertionError("Replay must not call a model")

    engine._post = forbidden
    sealed = json.loads((baseline / "sealed-outputs.json").read_text())
    for name, expected in sealed.items():
        path = (baseline / name).resolve()
        if (
            not path.is_relative_to(baseline.resolve())
            or hashlib.sha256(path.read_bytes()).hexdigest() != expected
        ):
            raise ValueError("Baseline output changed: " + name)
    out.mkdir(parents=True, exist_ok=False)
    for case in json.loads(public_path.read_text()):
        identity = case["id"]
        request = {k: v for k, v in case.items() if k != "id"}
        extraction_name = identity + "/output/proposal/extraction.json"
        result = {
            "id": identity,
            "status": "error",
            "released_policies": 0,
            "release_disabled": True,
            "model_calls": 0,
        }
        if extraction_name not in sealed:
            result["error"] = "Baseline did not produce a sealed extraction"
        else:
            try:
                extraction = json.loads((baseline / extraction_name).read_text())
                proposal = typed_intent.propose(
                    request, out / identity / "output/proposal", extraction
                )
                result.update(
                    status=proposal["review"]["status"], review=proposal["review"]
                )
                if result["status"] == "needs_confirmation":
                    result.update(
                        form=proposal["review"]["form"],
                        policy=(
                            out / identity / "output/proposal/candidate.dw"
                        ).read_text(),
                    )
            except Exception as problem:  # noqa: BLE001 -- invalid drafts remain visible as errors.
                result["error"] = str(problem)
        write(out / identity / "output/submission.json", result)
    write(
        out / "sealed-outputs.json",
        {
            str(p.relative_to(out)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(out.rglob("*"))
            if p.is_file()
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--public", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    run(args.baseline, args.public, args.out)
