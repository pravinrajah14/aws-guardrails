"""One isolated authoring arm, given public inputs only."""

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.comparison_worker import prompt, response_schema, retrieve


def run(request, arm, out):
    import engine
    import model_audit
    import public_loop
    import verifier

    started = time.monotonic()
    out.mkdir(parents=True, exist_ok=False)
    if set(request) != {"id", "sentence", "scope", "as_of", "sources"}:
        raise ValueError("Only public fields are accepted")
    if (
        len(request["sources"]) > 4
        or len(json.dumps(request["sources"]).encode()) > 7000
    ):
        raise ValueError("Source pool exceeds the shared context budget")
    selected = retrieve({**request, "records": request["sources"]})
    public_request = {key: request[key] for key in ("sentence", "scope", "as_of")}
    public_request["sources"] = selected
    public_loop.write(out / "public-request.json", public_request)
    result = {"id": request["id"], "arm": arm, "status": "error"}
    calls = []
    try:
        if arm == "full_engine":
            checked = public_loop.run(public_request, out / "bundle")
            log = out / "bundle/draft-workspace/model-calls.json"
            calls = json.loads(log.read_text()) if log.exists() else []
            result.update(checked)
            result["status"] = (
                "ready" if checked["status"] == "verified" else checked["status"]
            )
            if checked["status"] == "verified":
                result["policy"] = (out / "bundle/policy.dw").read_text()
        else:
            calls = model_audit.install(engine, out / "model-calls.json")
            system, user = prompt(
                request,
                engine.read_schema(),
                [
                    {"sentence": row["sentence"], "form": row["form"]}
                    for row in engine.load("library.json")
                ],
                selected,
            )
            for attempt in range(3):
                public_loop.write(
                    out / f"prompt-{attempt}.json", {"system": system, "user": user}
                )
                try:
                    response, _, raw = engine.chat_json(system, user, response_schema())
                    (out / f"response-{attempt}.txt").write_text(raw)
                    result.update(response)
                    if result["status"] != "ready":
                        break
                    verifier.validate_form(result["form"])
                    result["policy"] = verifier.compile_form(result["form"])
                    break
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    AttributeError,
                    json.JSONDecodeError,
                ) as problem:
                    result.update(status="error", error=str(problem))
                    user += (
                        "\nCompiler/schema diagnostics only: "
                        + str(problem)
                        + ". Retry the CURRENT_RULE without changing its meaning."
                    )
    except Exception as problem:  # noqa: BLE001 -- errors remain visible, never substitute a reference policy.
        result.update(status="error", error=f"{type(problem).__name__}: {problem}")
    result["seconds"] = time.monotonic() - started
    result["chat_calls"] = sum(row["path"] == "/api/chat" for row in calls)
    result["generated_tokens"] = sum(
        row.get("response", {}).get("eval_count", 0) for row in calls
    )
    result["prompt_tokens"] = sum(
        row.get("response", {}).get("prompt_eval_count", 0) for row in calls
    )
    public_loop.write(out / "submission.json", result)
    return {
        key: result[key] for key in ("id", "arm", "status", "seconds", "chat_calls")
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--arm", choices=("retrieval_validate", "full_engine"), required=True
    )
    args = parser.parse_args()
    print(json.dumps(run(json.loads(args.request.read_text()), args.arm, args.out)))
