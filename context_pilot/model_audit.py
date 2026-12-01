"""Bound local-model work and retain requests, responses and usage."""

import json
import os
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit


def install(engine, path, max_calls=3):
    if urlsplit(engine.OLLAMA).hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValueError("Only an existing loopback model server is allowed")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    original, calls = engine._post, []

    def save():
        with tempfile.NamedTemporaryFile(
            mode="w", dir=path.parent, delete=False
        ) as stream:
            json.dump(calls, stream, indent=2, allow_nan=False)
            temporary = stream.name
        os.replace(temporary, path)

    def audited(endpoint, body, timeout=150):
        if endpoint not in ("/api/chat", "/api/embed"):
            raise ValueError("Unsupported local-model endpoint")
        if endpoint == "/api/chat":
            if sum(row["path"] == endpoint for row in calls) >= max_calls:
                raise RuntimeError("Model-call budget exhausted")
            body = {
                **body,
                "options": {
                    **body.get("options", {}),
                    "num_predict": 1000,
                    "num_ctx": 8192,
                    "seed": 7,
                    "temperature": 0,
                },
            }
        row = {"path": endpoint, "request": body}
        calls.append(row)
        save()
        started = time.monotonic()
        try:
            response = original(endpoint, body, timeout=min(timeout, 150))
            row["response"] = response
            if endpoint == "/api/chat" and response.get("prompt_eval_count", 0) >= 7192:
                raise RuntimeError("Prompt exceeded the declared context budget")
            return response
        except Exception as error:
            row["error"] = f"{type(error).__name__}: {error}"
            raise
        finally:
            row["seconds"] = time.monotonic() - started
            save()

    engine._post = audited
    save()
    return calls
