"""Check local prerequisites without downloading models or contacting services."""

import json
import platform
import sys

import z3

import engine


def main():
    code, version = engine.dogwood("--version")
    valid = code == 0 and version.strip() == "dogwood 1.1.0"
    result = {
        "python": sys.version,
        "platform": platform.platform(),
        "z3": z3.get_version_string(),
        "dogwood": version.strip(),
        "ready": valid,
        "next": "Run ./pilot and open http://127.0.0.1:8774"
        if valid
        else "Install Dogwood 1.1.0: cargo install dogwood-cli --version 1.1.0 --locked",
        "model": "Live execution requires an existing local Ollama server with "
        + engine.CHAT_MODEL
        + ". Setup does not download or start it.",
    }
    print(json.dumps(result, indent=2))
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
