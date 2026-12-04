"""A local stand-in for AgentCore Gateway + Policy temporal sessions, as AWS documents them.

Every decision is made by the real ``dogwood replay`` over that session's own trace. What is
emulated is the *session* behavior around it (sources, checked 2026-12-04):

- History is per policy session; the client chooses the session ID
  (``x-amzn-bedrock-agentcore-policy-session-id``). A new ID starts with empty history.
- Creating or updating a temporal policy invalidates every active temporal session; the next
  request on one gets HTTP 409 ConflictException and the client must start a new session
  (CreatePolicy / UpdatePolicy API documentation).
- A session expires after 24 hours of inactivity (developer guide, policy sessions page).
- Under the default event schema, history is also keyed by caller principal.

This is not AgentCore. It reproduces documented semantics so the gap can be measured locally;
the same scenario must still be run against a live gateway.
"""

import datetime as dt
import json
import subprocess
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

NS = "Proc"
SESSION_IDLE_SECONDS = 24 * 3600


class Conflict409(Exception):
    """The session was invalidated by a temporal policy change."""


class SessionExpired(Exception):
    """The session was idle for more than 24 hours."""


def _value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k}: {_value(x)}" for k, x in v.items()) + " }"
    raise TypeError(type(v))


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def event_line(
    ts: int,
    principal: str,
    action: str,
    kind: str,
    request_id: str,
    session_id: str,
    inp: dict,
    out: dict | None = None,
) -> str:
    scope = f'scope(principal: {NS}::OAuthUser::"{principal}", resource: {NS}::Gateway::"gw")'
    fields = [f"input: {_value(inp)}"]
    if out is not None:
        fields.append(f"output: {_value(out)}")
    fields += [
        f'callerPrincipal: {NS}::OAuthUser::"{principal}"',
        f'callerResource: {NS}::Gateway::"gw"',
        f'requestId: "{request_id}"',
        f'sessionId: "{session_id}"',
    ]
    record = f'{NS}::Action::"{action}"::{kind}({", ".join(fields)})'
    if kind == "request":
        ctx = f'request_context(input: {_value(inp)}, system: {{ now: datetime("{_iso(ts)}") }})'
        return f"@{ts} {scope} {ctx} {record}"
    return f"@{ts} {scope} {record}"


@dataclass
class Session:
    session_id: str
    principal: str
    policy_generation: int
    lines: list[str] = field(default_factory=list)
    last_ts: int = 0
    last_active: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock)


@dataclass
class GatewayDecision:
    allowed: bool
    rules: list[int]
    errors: list[str]
    output: dict | None = None
    error: str | None = None


class TemporalGateway:
    def __init__(self, dogwood: str, schema: str | Path, policy_text: str, workdir: str | Path | None = None):
        self.dogwood = dogwood
        self.schema = str(schema)
        self.workdir = Path(workdir or tempfile.mkdtemp(prefix="agentcore-sim-"))
        self.workdir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self.sessions: dict[tuple[str, str], Session] = {}
        self.generation = 0
        self.decisions = 0
        self.conflicts = 0
        self._request_seq = 0
        self.set_policy(policy_text, temporal=True)

    def set_policy(self, policy_text: str, temporal: bool = True) -> None:
        """Install or replace the policy set. A temporal change invalidates every active session."""
        with self._lock:
            self.generation += 1
            path = self.workdir / f"policy-{self.generation}.dw"
            path.write_text(policy_text)
            self.policy_path = path
            if not temporal:
                for s in self.sessions.values():
                    s.policy_generation = self.generation

    def _session(self, principal: str, session_id: str, now: float) -> Session:
        with self._lock:
            key = (principal, session_id)
            s = self.sessions.get(key)
            if s is None:
                s = self.sessions[key] = Session(session_id, principal, self.generation, last_active=now)
            if s.policy_generation != self.generation:
                self.conflicts += 1
                raise Conflict409(f"session {session_id} was invalidated by a policy change")
            if now - s.last_active > SESSION_IDLE_SECONDS:
                raise SessionExpired(session_id)
            return s

    def _next_request_id(self) -> str:
        with self._lock:
            self._request_seq += 1
            return f"r{self._request_seq}"

    def _replay(self, lines: list[str], tag: str) -> dict:
        trace = self.workdir / f"trace-{tag}.log"
        trace.write_text("\n".join(lines) + "\n")
        proc = subprocess.run(
            [
                self.dogwood,
                "replay",
                str(self.policy_path),
                "--policy-schema",
                self.schema,
                "--trace",
                str(trace),
                "--format",
                "json",
            ],
            capture_output=True,
            check=False,
            text=True,
            timeout=120,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"dogwood replay failed: {proc.stderr or proc.stdout}")
        return json.loads(proc.stdout)

    def call(self, principal: str, session_id: str, action: str, inp: dict, now: float, execute) -> GatewayDecision:
        """Authorize one tool call in one session; run ``execute(inp)`` only on ALLOW.

        ``execute`` returns the tool output dict, or raises ``ToolError`` for an error event.
        """
        s = self._session(principal, session_id, now)
        with s.lock:
            ts = max(int(now), s.last_ts + 1)
            rid = self._next_request_id()
            req = event_line(ts, principal, action, "request", rid, session_id, inp)
            result = self._replay(s.lines + [req], f"{principal}-{session_id}-{rid}")
            with self._lock:
                self.decisions += 1
            last = _last_decision(result)
            allowed = last["decision"].upper() == "ALLOW"
            decision = GatewayDecision(allowed, last.get("rules", []), last.get("errors", []))
            s.lines.append(req)
            s.last_ts, s.last_active = ts, now
            if not allowed:
                return decision
            try:
                decision.output = execute(inp)
                s.last_ts += 1
                s.lines.append(
                    event_line(s.last_ts, principal, action, "response", rid, session_id, inp, decision.output)
                )
            except ToolError as e:
                decision.error = str(e)
                s.last_ts += 1
                s.lines.append(event_line(s.last_ts, principal, action, "error", rid, session_id, inp))
            return decision


class ToolError(Exception):
    pass


def _last_decision(result: dict) -> dict:
    """Pull the final verdict out of ``dogwood replay --format json`` output."""
    verdicts = result.get("verdicts") or result.get("decisions") or result
    if isinstance(verdicts, dict):
        verdicts = verdicts.get("verdicts", [])
    if not verdicts:
        raise RuntimeError(f"no verdicts in replay output: {result!r}")
    v = verdicts[-1]
    rules = v.get("rules") or v.get("determining_rules") or []
    errors = v.get("errors") or []
    return {"decision": v.get("decision") or v.get("verdict"), "rules": rules, "errors": errors}
