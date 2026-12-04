"""Scripted purchasing agents and a discrete-event loop with real thread concurrency.

All randomness is drawn up front into ``Requisition`` records, so every arm faces the same
demand, restarts, delays and duplicate retries. Agent behavior after an outcome is fixed
code, not a language model: this measures enforcement, not agent judgment.

Steps scheduled for the same second run concurrently on a thread pool.
"""

import heapq
import random
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

T0 = 1_796_112_000  # 2026-12-01T08:00:00Z
HOUR = 3600


@dataclass(frozen=True)
class Requisition:
    agent: str
    po_id: str
    vendor: str
    amount: int
    currency: str
    start: int
    restart_before: bool
    approval_to_po_delay: int
    crash_after_approval: bool
    pay_delay: int
    duplicate: str | None  # None, "same_session", "new_session", "other_agent"
    other_agent: str


@dataclass(frozen=True)
class ScenarioConfig:
    seed: int = 1
    agents: tuple[str, ...] = ("a1", "a2", "a3")
    vendors: tuple[str, ...] = ("acme", "globex")
    per_agent: int = 67
    span_hours: int = 66
    wave_seconds: int = 20 * 60
    p_large: float = 0.25
    p_foreign_currency: float = 0.02
    p_restart: float = 0.12
    p_crash_after_approval: float = 0.2
    p_long_approval_delay: float = 0.3
    p_duplicate_payment: float = 0.2


def generate(cfg: ScenarioConfig) -> list[Requisition]:
    rng = random.Random(cfg.seed)
    reqs = []
    for agent in cfg.agents:
        starts = sorted(rng.uniform(0, cfg.span_hours * HOUR) for _ in range(cfg.per_agent))
        for i, s in enumerate(starts):
            start = T0 + int(s // cfg.wave_seconds) * cfg.wave_seconds  # waves collide across agents
            large = rng.random() < cfg.p_large
            dollars = rng.randint(2_600, 7_000) if large else rng.randint(200, 2_400)
            dup = None
            if rng.random() < cfg.p_duplicate_payment:
                dup = rng.choices(["same_session", "new_session", "other_agent"], [0.5, 0.3, 0.2])[0]
            reqs.append(
                Requisition(
                    agent=agent,
                    po_id=f"{agent}-po{i:03d}",
                    vendor=rng.choice(cfg.vendors),
                    amount=dollars * 100,
                    currency="EUR" if rng.random() < cfg.p_foreign_currency else "USD",
                    start=start,
                    restart_before=rng.random() < cfg.p_restart,
                    approval_to_po_delay=(
                        rng.randint(1, 6) * HOUR
                        if rng.random() < cfg.p_long_approval_delay
                        else rng.randint(2, 10) * 60
                    ),
                    crash_after_approval=rng.random() < cfg.p_crash_after_approval,
                    pay_delay=rng.randint(5, 60) * 60,
                    duplicate=dup,
                    other_agent=rng.choice([a for a in cfg.agents if a != agent]),
                )
            )
    return reqs


@dataclass
class Step:
    ts: int
    fn: object


@dataclass
class AgentStats:
    restarts: int = 0
    conflicts: int = 0
    abandoned_rejected: int = 0
    abandoned_denied: int = 0
    reapproval_requests: int = 0


def agent_program(arm, agent: str, reqs: list[Requisition], stats: AgentStats):
    state = {"session": arm.new_session(agent)}

    def call(fn, who, inp, t, session_key="session"):
        sess = state[session_key] if who == agent else arm.new_session(who)
        out = yield Step(t, lambda f=fn, s=sess, i=inp, tt=t: f(who, s, i, tt))
        if out.conflict:
            stats.conflicts += 1
            if who == agent:
                state["session"] = arm.new_session(agent, forced=True)
                sess = state["session"]
            else:
                sess = arm.new_session(who, forced=True)
            t += 1
            out = yield Step(t, lambda f=fn, s=sess, i=inp, tt=t: f(who, s, i, tt))
        state["clock"] = t
        return out, t

    state["clock"] = 0
    for r in reqs:
        # An agent works one requisition at a time: a late previous one delays the next start.
        t = max(r.start, state["clock"] + 1)
        if r.restart_before:
            state["session"] = arm.new_session(agent)
            stats.restarts += 1
        po = {"po_id": r.po_id, "vendor": r.vendor, "amount": r.amount, "currency": r.currency}

        if r.amount > arm.policy_at(t).approval_threshold:
            out, t = yield from call(arm.request_approval, agent, po, t)
            if not out.allowed or out.reason == "rejected":
                stats.abandoned_rejected += 1
                continue
            t += r.approval_to_po_delay
            if r.crash_after_approval:
                state["session"] = arm.new_session(agent)
                stats.restarts += 1

        out, t = yield from call(arm.create_po, agent, po, t)
        if (
            not out.allowed
            and r.amount > arm.policy_at(t).approval_threshold
            and out.reason in ("approval required", "deny")
        ):
            # Ask once more if the denial is about approval, or gives no reason (AgentCore's bare deny).
            stats.reapproval_requests += 1
            t += 60
            ap, t = yield from call(arm.request_approval, agent, po, t)
            if ap.allowed and ap.reason == "approved":
                t += 120
                out, t = yield from call(arm.create_po, agent, po, t)
        if not out.allowed:
            stats.abandoned_denied += 1
            continue

        t += r.pay_delay
        inv = {"po_id": r.po_id, "vendor": r.vendor, "invoice_number": f"INV-{r.po_id}", "amount": r.amount}
        out, t = yield from call(arm.pay, agent, inv, t)
        if r.duplicate == "same_session":
            out, t = yield from call(arm.pay, agent, inv, t + 120)
        elif r.duplicate == "new_session":
            state["session"] = arm.new_session(agent)
            stats.restarts += 1
            out, t = yield from call(arm.pay, agent, inv, t + 300)
        elif r.duplicate == "other_agent":
            out, t = yield from call(arm.pay, r.other_agent, inv, t + 600)


def run(arm, reqs: list[Requisition], agents, policy_pushes: list[tuple[int, object]], workers: int = 8):
    """Run every agent's program to completion. ``policy_pushes`` is [(ts, policy)]."""
    stats = {a: AgentStats() for a in agents}
    heap, seq = [], 0
    pushes = sorted(policy_pushes, key=lambda x: x[0])
    push_reports = []

    def schedule(gen, value=None, first=False):
        nonlocal seq
        try:
            step = next(gen) if first else gen.send(value)
        except StopIteration:
            return
        seq += 1
        heapq.heappush(heap, (step.ts, seq, gen, step))

    for a in agents:
        schedule(
            agent_program(arm, a, sorted((r for r in reqs if r.agent == a), key=lambda r: r.start), stats[a]),
            first=True,
        )

    now = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while heap:
            ts = heap[0][0]
            while pushes and pushes[0][0] <= ts:
                when, policy = pushes.pop(0)
                push_reports.append(dict(ts=when, version=policy.version, **arm.push_policy(policy, when)))
            if ts < now:
                raise RuntimeError(f"a step was scheduled in the past: {ts} < {now}")
            now = ts
            batch = []
            while heap and heap[0][0] == ts:
                batch.append(heapq.heappop(heap))
            results = list(pool.map(lambda e: e[3].fn(), batch))
            for (_, _, gen, _), res in zip(batch, results, strict=True):
                schedule(gen, res)
    return stats, push_reports
