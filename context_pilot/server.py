"""Local JSON API and UI for the private context-engine prototype."""
import json, os, sys, urllib.request
from urllib.parse import urlsplit
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import engine
import workflow
import authoring
import evidence

STATIC = os.path.join(engine.HERE, "static")


def status():
    out = {"model": engine.CHAT_MODEL, "embed": engine.EMBED_MODEL, "dogwood": None, "ollama": False}
    code, v = engine.dogwood("--version")
    out["dogwood"] = v if code == 0 else None
    try:
        with urllib.request.urlopen(engine.OLLAMA + "/api/tags", timeout=3) as r:
            names = [m["name"] for m in json.load(r)["models"]]
        out["ollama"] = True
        out["model_ready"] = any(n.startswith(engine.CHAT_MODEL) for n in names)
        out["embed_ready"] = any(n.startswith(engine.EMBED_MODEL) for n in names)
    except Exception:
        pass
    return out


def knowledge():
    schema = engine.read_schema()
    return {"status": status(),
            "schema": {"namespace": schema["namespace"], "tools": list(schema["tools"].values()), "source": schema["source"]},
            "glossary": engine.load("glossary.json"), "defaults": engine.load("defaults.json"),
            "library": [{**r, "type_label": engine.TYPES[r["form"]["rule_type"]]["label"],
                         "decisions": [{"label": l, "display": engine.display(k, r["form"].get(k))}
                                       for k, l, _ in engine.TYPES[r["form"]["rule_type"]]["decisions"] if k in r["form"]]}
                        for r in engine.load("library.json")],
            "answers": [{**a, "display": engine.display(a["decision"], a["value"]) if a["cue"] != "no_direction"
                         else ("a bare amount means at least it" if a["value"] == ">=" else "a bare amount means over it"),
                         "label": dict((k, l) for t in engine.TYPES.values() for k, l, _ in t["decisions"]).get(a["decision"], a["decision"])}
                        for a in engine.load("answers.json", [])],
            'records': engine.load('records.json', []),
            'default_scope': evidence.DEFAULT_SCOPE,
            'schema_version': schema['version'],
            "types": {k: v["label"] for k, v in engine.TYPES.items()}}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=STATIC, **kw)

    def log_message(self, fmt, *args):
        sys.stderr.write("  " + (fmt % args) + "\n")

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_json(self, obj, code=200):
        data = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == '/api/workflow/catalog':
            return self.send_json(workflow.catalog())
        if self.path == "/api/knowledge":
            return self.send_json(knowledge())
        return super().do_GET()

    def do_POST(self):
        try:
            host = self.headers.get('Host', '')
            allowed = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
            origin = self.headers.get('Origin')
            if host not in allowed or (origin and urlsplit(origin).netloc != host):
                return self.send_json({'error': 'Use this local application origin.'}, 403)
            if self.headers.get_content_type() != 'application/json':
                return self.send_json({'error': 'Send an application/json object.'}, 400)
            n = int(self.headers.get("Content-Length") or 0)
            if not 0 < n <= 65536:
                return self.send_json({'error': 'Request size must be between 1 and 65536 bytes.'}, 400)
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError('Request body must be an object.')
            if self.path == '/api/workflow/current' and 'draft_id' in body:
                return self.send_json(authoring.service.compare(body['draft_id'], body['revision'], body['reference']))
            if self.path.startswith('/api/workflow/'):
                with workflow.LOCK:
                    if self.path == '/api/workflow/run':
                        return self.send_json(workflow.run_demo(body['reference'],body.get('mutation','none'),max_repairs=body.get('max_repairs',1)))
                    if self.path == '/api/workflow/current':
                        return self.send_json(workflow.from_sentence(body['sentence'],body['reference']))
                    if self.path == '/api/workflow/question':
                        result=(workflow.answer_question(body['question_id'],body['answer']) if 'answer' in body else
                                workflow.new_question(body['reference'],body['mutation']))
                        return self.send_json(result)
                    if self.path == '/api/workflow/recover':
                        return self.send_json(workflow.recover_run(body['run_id'],body.get('mode','approve')))
            if self.path == "/api/read":
                s = (body.get("sentence") or "").strip()
                if not s:
                    return self.send_json({"error": "Type a rule first."}, 400)
                return self.send_json(authoring.service.start(s, body.get('scope')))
            if self.path == "/api/answer":
                return self.send_json(authoring.service.answer(body['draft_id'], body['revision'], body['key'], body['value']))
            if self.path == '/api/clarification':
                return self.send_json(authoring.service.question(body['draft_id'], body['revision'], body['key']))
            if self.path == '/api/clarification/answer':
                return self.send_json(authoring.service.answer_question(body['question_id'], body['allow']))
            if self.path == '/api/conventions/approve':
                return self.send_json(authoring.service.promote(body['draft_id'], body['revision'], body['key'],
                                      body['replace_ids'], body['approved_by']))
            if self.path == "/api/answers/delete":
                with engine.ANSWER_LOCK:
                    answers = engine.load('answers.json', [])
                    i = body.get('index')
                    answers = [] if i is None else [a for j, a in enumerate(answers) if j != i]
                    engine.save('answers.json', answers)
                return self.send_json({"ok": True})
            return self.send_json({"error": "Unknown endpoint."}, 404)
        except (ValueError,KeyError,TypeError) as e:
            return self.send_json({'error': str(e)},400)
        except Exception as e:  # show the real error in the UI
            return self.send_json({"error": f"{type(e).__name__}: {e}"}, 500)


def main():
    port = int(os.environ.get("PORT", 8772))
    engine.read_schema()
    print(f"Context engine UI on http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
