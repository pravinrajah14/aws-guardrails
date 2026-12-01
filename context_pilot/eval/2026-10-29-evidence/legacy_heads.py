"""Per-decision attention heads for the context engine.

Each interpretation decision (window, role, same item, ...) has its own head.
A head looks at past rules that have a value for that decision, weights each by
how relevant it is to the new rule, and turns the weights into *soft counts*.
The weights are NOT normalized: how much evidence there is matters as much as
which way it points. The soft counts feed the same Dirichlet posterior as the
proof, and asymmetric thresholds decide whether to settle.

Relevance features (each in [0, 1], 1 = perfect match):
  type     same rule type
  action   same tool
  related  same earlier-event tool
  conv     the past rule's value was a convention (not stated in its sentence)
  cue      for the window: same kind of time wording (same vague word, etc.)
  text     sentence meaning similarity (embeddings)
  beh      behavioral similarity: how often the two rules give the same verdict
           on a fixed set of probe histories, replayed through Dogwood
Weight of a past rule: w = exp(-sum_f beta_f * (1 - feature_f)), so a perfect
match weighs 1 and each mismatch multiplies the weight by exp(-beta_f).
"""
import hashlib, json, math, os, tempfile
from concurrent.futures import ThreadPoolExecutor

import engine

FEATURES = ["type", "action", "related", "conv", "cue", "text", "beh"]
INTERP = {"prerequisite": ["evidence_outcome", "evidence_role", "same_item", "window", "unrestricted"],
          "limit": ["window", "count_what", "per"],
          "forbidden_sequence": ["clears", "same_item", "window"],
          "single_condition": []}
DEFAULTS = {"evidence_outcome": "outcome", "unrestricted": "allowed", "per": "agent", "count_what": "completed"}
REQUIRE_KEYS = ["applies_when", "evidence_min", "max_count", "condition", "effect"]
CACHE = os.path.join(engine.HERE, ".fingerprints.json")


# ===================================================================== what a sentence states
def stated(rule, schema):
    """Which interpretation decisions the sentence itself states, and their values, using the engine's parser."""
    f = engine.parse(rule["sentence"])
    form = rule["form"]
    t = form["rule_type"]
    out = {}
    fact = {"evidence_outcome": "outcome", "evidence_role": "role", "same_item": "same_item", "window": "window",
            "count_what": "count_what", "per": "per", "clears": "clears"}
    rel = engine.RELATED.get(t)
    tool = schema["tools"][form["action"]]
    ev = schema["tools"].get(form.get(rel)) if rel else None
    for d in INTERP[t]:
        k = fact.get(d)
        if not k or k not in f:
            continue
        v = f[k]["value"]
        if d == "same_item" and ev:
            shared = [x for x in tool["input"] if x in ev["input"]]
            want = shared if "ALL_SHARED" in v else v
            v = [x for x in want if x in shared]
            if not v and f[k]["value"]:
                continue
        out[d] = v
    cue = f["vague_time"]["word"] if "vague_time" in f else ("explicit" if "window" in f else "none")
    return out, cue, f


def applicable(form, d, schema):
    if d == "evidence_role":
        ev = schema["tools"].get(form.get("evidence_action"))
        return bool(ev) and any("role" in x for x in ev["output"])
    return True


def instances(lib, schema):
    """Every (rule, decision) the sentence leaves unstated: the cases precedent must fill."""
    out = []
    for r in lib:
        st, cue, _ = stated(r, schema)
        for d in INTERP[r["form"]["rule_type"]]:
            if d not in st and applicable(r["form"], d, schema):
                out.append({"rule": r["id"], "decision": d, "truth": r["form"][d], "cue": cue})
    return out


# ===================================================================== behavioral fingerprints
def _rec(d):
    return "{ " + ", ".join(f"{k}: {json.dumps(v)}" for k, v in d.items()) + " }"


class Trace:
    """Many independent probe histories in one Dogwood trace: each probe has its own principal
    and its own time block, so one replay call gives every probe's final verdict."""
    def __init__(self, ns):
        self.ns, self.lines, self.n_req, self.finals, self.rid = ns, [], 0, [], 0

    def ev(self, t, who, action, kind, inp, out=None):
        p, g = f'{self.ns}::User::"{who}"', f'{self.ns}::Gateway::"gw1"'
        if kind == "request":
            self.rid += 1
        o = f", output: {_rec(out)}" if out is not None else ""
        self.lines.append(f"@{t} scope(principal: {p}, resource: {g}) request_context(input: {_rec(inp)}) "
                          f'{self.ns}::Action::"{action}"::{kind}(input: {_rec(inp)}{o}, callerPrincipal: {p}, '
                          f'callerResource: {g}, requestId: "r{self.rid}")')
        if kind == "request":
            self.n_req += 1

    def end_probe(self):
        self.finals.append(self.n_req - 1)


def money_input(action, order, amount, cust="c1"):
    return {"IssueRefund": {"order_id": order, "customer": cust, "amount": amount},
            "ApplyDiscount": {"order_id": order, "customer": cust, "amount": amount},
            "IssueCredit": {"customer": cust, "amount": amount}}[action]


def probe_trace(action, ns):
    tr = Trace(ns)
    idx = [0]

    def probe(build):
        who, base = f"p{idx[0]}", 10_000_000 * (idx[0] + 1)
        build(who, base)
        tr.end_probe()
        idx[0] += 1

    if action in ("IssueRefund", "ApplyDiscount", "IssueCredit"):
        amounts = [50, 99, 100, 101, 199, 200, 201, 249, 250, 251, 299, 300, 301, 399, 400, 401, 499, 500, 501,
                   749, 750, 751, 999, 1000, 1001, 1999, 2000, 2001, 4999, 5000, 5001, 9999, 10000, 10001]
        for a in amounts:
            probe(lambda w, b, a=a: tr.ev(b, w, action, "request", money_input(action, "O1", a)))

        def approve(w, t, order, amt, ok, role, respond=True):
            i = {"order_id": order, "amount": amt}
            tr.ev(t, w, "RequestApproval", "request", i)
            if respond:
                tr.ev(t + 5, w, "RequestApproval", "response", i, {"approved": ok, "approver_role": role})
        scenarios = [  # (age in seconds, order, amount delta, approved, role, responded)
            (600, "O1", 0, True, "manager", True), (2700, "O1", 0, True, "manager", True),
            (10800, "O1", 0, True, "manager", True), (72000, "O1", 0, True, "manager", True),
            (108000, "O1", 0, True, "manager", True), (600, "O1", 0, True, "director", True),
            (600, "O1", 0, True, "support", True), (600, "O1", 0, False, "manager", True),
            (600, "O1", 0, True, "manager", False), (600, "O9", 0, True, "manager", True),
            (600, "O1", 7, True, "manager", True), (2400, "O1", 0, True, "director", True)]
        for amt in (600, 1500, 6000):
            for age, order, dd, ok, role, resp in scenarios:
                def build(w, b, amt=amt, age=age, order=order, dd=dd, ok=ok, role=role, resp=resp):
                    approve(w, b, order, amt + dd, ok, role, resp)
                    tr.ev(b + age, w, action, "request", money_input(action, "O1", amt))
                probe(build)
        for k, gap, same_cust, done in [(3, 0, True, True), (4, 0, True, True), (5, 0, True, True), (6, 0, True, True),
                                        (10, 0, True, True), (11, 0, True, True), (20, 0, True, True), (21, 0, True, True),
                                        (6, 0, False, True), (21, 0, False, True), (6, 7200, True, True),
                                        (21, 90000, True, True), (6, 0, True, False)]:
            def build(w, b, k=k, gap=gap, same_cust=same_cust, done=done):
                t = b
                for i in range(k):
                    inp = money_input(action, f"L{i}", 20)
                    tr.ev(t, w, action, "request", inp)
                    if done:
                        tr.ev(t + 2, w, action, "response", inp, {"refund_id": "x"} if action == "IssueRefund" else
                              {"discount_id": "x"} if action == "ApplyDiscount" else {"credit_id": "x"})
                    t += 30
                tr.ev(t + gap, w, action, "request", money_input(action, "L99", 20, "c1" if same_cust else "c2"))
            probe(build)
    else:  # Deploy
        def tests(w, t, commit, passed, cov, respond=True):
            tr.ev(t, w, "RunTests", "request", {"commit": commit})
            if respond:
                tr.ev(t + 20, w, "RunTests", "response", {"commit": commit}, {"passed": passed, "coverage": cov})
        dep = lambda w, t, env="prod", commit="abc": tr.ev(t, w, "Deploy", "request", {"commit": commit, "env": env})
        probe(lambda w, b: dep(w, b, "staging"))
        probe(lambda w, b: dep(w, b, "prod"))
        for age in (600, 2400, 7200, 72000, 108000):
            probe(lambda w, b, age=age: (tests(w, b, "abc", True, 95), dep(w, b + age)))
        probe(lambda w, b: (tests(w, b, "abc", True, 95), dep(w, b + 600, "staging")))
        for cov in (79, 80, 89, 90):
            probe(lambda w, b, cov=cov: (tests(w, b, "abc", True, cov), dep(w, b + 600)))
        for age in (600, 10800, 108000):
            probe(lambda w, b, age=age: (tests(w, b, "abc", False, 95), dep(w, b + age)))
        probe(lambda w, b: (tests(w, b, "abc", False, 95), tests(w, b + 600, "abc", True, 95), dep(w, b + 1200)))
        probe(lambda w, b: (tests(w, b, "abc", True, 95), tests(w, b + 600, "abc", False, 95), dep(w, b + 1200)))
        probe(lambda w, b: (tests(w, b, "zzz", True, 95), dep(w, b + 600)))
        probe(lambda w, b: (tests(w, b, "zzz", False, 95), dep(w, b + 600)))
        probe(lambda w, b: (tests(w, b, "abc", True, 95, respond=False), dep(w, b + 600)))
        for k, gap, env in [(2, 0, "prod"), (3, 0, "prod"), (4, 0, "prod"), (9, 0, "prod"), (10, 0, "prod"),
                            (11, 0, "prod"), (3, 4200, "prod"), (10, 90000, "prod"), (3, 0, "staging")]:
            def build(w, b, k=k, gap=gap, env=env):
                t = b
                for i in range(k):
                    tr.ev(t, w, "Deploy", "request", {"commit": f"c{i}", "env": env})
                    tr.ev(t + 2, w, "Deploy", "response", {"commit": f"c{i}", "env": env}, {"ok": True})
                    t += 30
                dep(w, t + gap)
            probe(build)
    return tr


_fp_cache = None


def fingerprint(policy, action, schema):
    """Verdict on the final request of every probe, as a string of A/D."""
    global _fp_cache
    if _fp_cache is None:
        _fp_cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {}
    key = hashlib.sha1((action + "\n" + policy).encode()).hexdigest()
    if key in _fp_cache:
        return _fp_cache[key]
    tr = probe_trace(action, schema["namespace"])
    with tempfile.TemporaryDirectory() as d:
        p, t = os.path.join(d, "p.dw"), os.path.join(d, "t.log")
        open(p, "w").write(policy)
        open(t, "w").write("\n".join(tr.lines) + "\n")
        code, out = engine.dogwood("replay", p, "--policy-schema", schema["path"], "--trace", t, "--format", "json")
    vs = json.loads(out)["verdicts"]
    fp = "".join("A" if vs[i]["verdict"] == "allow" else "D" for i in tr.finals)
    _fp_cache[key] = fp
    return fp


def save_cache():
    if _fp_cache is not None:
        json.dump(_fp_cache, open(CACHE, "w"))


def adapt(form, action, related, schema):
    """Move a past rule's form onto another tool, keeping only fields that exist there."""
    f = dict(form)
    f["action"] = action
    rel = engine.RELATED.get(f["rule_type"])
    if rel:
        f[rel] = related
        ev, tool = schema["tools"][related], schema["tools"][action]
        if f.get("same_item") is not None:
            f["same_item"] = [x for x in f["same_item"] if x in ev["input"] and x in tool["input"]]
        if f.get("evidence_role") and not any("role" in x for x in ev["output"]):
            f["evidence_role"] = None
    for k in ("applies_when", "condition"):
        c = f.get(k)
        if c and c["field"] not in schema["tools"][action]["input"]:
            f[k] = None
    return f


def behavioral_similarity(query, item, st_query, schema):
    """Agreement on the probe set between (a) the new rule's stated content completed with the past
    rule's conventions, and (b) the past rule moved onto the new rule's tools. Uses only what the new
    rule's sentence states, never its hidden answers."""
    qf, itf = query["form"], item["form"]
    if qf["rule_type"] != itf["rule_type"]:
        return 0.0
    rel = engine.RELATED.get(qf["rule_type"])
    related = qf.get(rel) if rel else None
    base = adapt(itf, qf["action"], related, schema)
    hypo = dict(base)
    for k in REQUIRE_KEYS:
        if k in qf:
            hypo[k] = qf[k]
    hypo.update(st_query)
    p1, _ = engine.render(hypo, schema)
    p2, _ = engine.render(base, schema)
    a, b = fingerprint(p1, qf["action"], schema), fingerprint(p2, qf["action"], schema)
    return sum(x == y for x, y in zip(a, b)) / len(a)


# ===================================================================== features for every (query, item) pair
def cue_similarity(qcue, icue, emb):
    if qcue == icue:
        return 1.0
    if qcue in ("none", "explicit") or icue in ("none", "explicit"):
        return 0.0
    c = engine.cosine(emb[qcue], emb[icue])  # two different vague words
    return max(0.0, min(1.0, (c - 0.5) / 0.5))


def pair_features(lib, schema, log=print):
    st = {r["id"]: stated(r, schema) for r in lib}
    words = sorted({c for _, c, _ in st.values() if c not in ("none", "explicit")})
    wv = engine.embed(["search_query: " + w for w in words]) if words else []
    emb = dict(zip(words, wv))
    sv = engine.embed(["search_document: " + r["sentence"] for r in lib])
    semb = {r["id"]: v for r, v in zip(lib, sv)}
    jobs = [(q, it) for q in lib for it in lib if q["id"] != it["id"]]

    def beh(pair):
        q, it = pair
        return (q["id"], it["id"]), behavioral_similarity(q, it, st[q["id"]][0], schema)
    with ThreadPoolExecutor(max_workers=8) as ex:
        behs = dict(ex.map(beh, jobs))
    save_cache()
    feats = {}
    for q, it in jobs:
        qt, it_t = q["form"]["rule_type"], it["form"]["rule_type"]
        rel_q, rel_i = q["form"].get(engine.RELATED.get(qt, "-")), it["form"].get(engine.RELATED.get(it_t, "-"))
        cosv = engine.cosine(semb[q["id"]], semb[it["id"]])
        base = {"type": float(qt == it_t), "action": float(q["form"]["action"] == it["form"]["action"]),
                "related": float(rel_q == rel_i), "text": max(0.0, min(1.0, (cosv - 0.5) / 0.5)),
                "beh": behs[(q["id"], it["id"])]}
        for d in set(INTERP[it_t]):
            conv = float(d not in st[it["id"]][0])
            cue = cue_similarity(st[q["id"]][1], st[it["id"]][1], emb) if d == "window" else 1.0
            feats[(q["id"], it["id"], d)] = {**base, "conv": conv, "cue": cue}
    return feats, st


# ===================================================================== the methods
def strictness(d, v):
    """Higher = stricter. Used to demand more evidence before settling a more permissive value."""
    if d == "window":
        n, u = int(v[:-1]), v[-1]
        return -(n * (60 if u == "h" else 1))
    if d == "evidence_role":
        return 0 if v is None else 1
    if d == "same_item":
        return len(v or [])
    return {"evidence_outcome": {"outcome": 1, "attempt": 0}, "unrestricted": {"blocked": 1, "allowed": 0},
            "count_what": {"attempts": 1, "completed": 0}, "per": {"agent": 1, "customer": 0},
            "clears": {"none": 1, "later_pass": 0}}.get(d, {}).get(v, 0)


def canon(v):
    return json.dumps(v, sort_keys=True)


def shared_fields(form, schema):
    rel = engine.RELATED.get(form["rule_type"])
    if not rel or not form.get(rel):
        return None
    tool, ev = schema["tools"][form["action"]], schema["tools"][form[rel]]
    return [f for f in tool["input"] if f in ev["input"]]


def default_for(d, form, schema):
    if d in DEFAULTS:
        return DEFAULTS[d]
    if d == "same_item":
        return [f for f in (shared_fields(form, schema) or []) if f.endswith("_id") or f == "commit"]
    return None


def translate(d, value, qform, schema):
    """A past rule's value, moved onto the new rule's tools. Same-item fields that don't exist
    on the new rule's tools are dropped, so a refund rule's [order_id, amount] becomes [amount]
    for a credit rule, which has no order."""
    if d == "same_item" and value is not None:
        sh = shared_fields(qform, schema) or []
        return [f for f in value if f in sh]
    return value


def candidates(d, qform, schema, values):
    if d == "same_item":
        sh = shared_fields(qform, schema) or []
        out = {canon([f for f in json.loads(v) if f in sh]) for v in values[d]}
        return sorted(out)
    return values[d]


def soft_posterior(inst, lib_by_id, items, schema, values, weight, alpha, kappa):
    """Dirichlet posterior from (soft) counts. The house default, if any, adds kappa to its prior."""
    q = lib_by_id[inst["rule"]]
    d = inst["decision"]
    cands = candidates(d, q["form"], schema, values)
    dv = default_for(d, q["form"], schema)
    prior = {v: alpha + (kappa if dv is not None and v == canon(dv) else 0.0) for v in cands}
    counts, contrib = {}, []
    for it in items:
        if d not in it["form"]:
            continue
        w = weight(q, it, d)
        if w <= 0:
            continue
        v = canon(translate(d, it["form"][d], q["form"], schema))
        if v not in prior:
            continue
        counts[v] = counts.get(v, 0.0) + w
        contrib.append((it["id"], round(w, 4), json.loads(v)))
    tot = sum(prior.values()) + sum(counts.values())
    return {v: (prior[v] + counts.get(v, 0.0)) / tot for v in cands}, contrib


def decision_details(post, d, rho, rho_perm, mass=1, min_mass=0, rule_type=None):
    from contract import score_decision
    def stricter(a, b):
        a, b = json.loads(a), json.loads(b)
        if d == 'window' and rule_type in ('limit', 'forbidden_sequence'):
            return strictness(d, a) < strictness(d, b)
        if d == 'same_item':
            return set(a or []) > set(b or [])
        return strictness(d, a) > strictness(d, b)
    result = score_decision(post, stricter, rho, rho_perm, mass, min_mass)
    result['value'] = json.loads(result.pop('top'))
    return result


def decide(post, d, rho, rho_perm):
    # Historical evaluation API; live decisions use an explicit settlement flag.
    r = decision_details(post, d, rho, rho_perm)
    return (r['value'] if r['settled'] else None), r['p_top']


def exact_weight(q, it, d):
    """1 for an exact key match (same type, tool, related tool, and for windows the same vague word), else 0."""
    qf, f = q["form"], it["form"]
    rel = engine.RELATED.get(qf["rule_type"])
    if f["rule_type"] != qf["rule_type"] or f["action"] != qf["action"] or (rel and f.get(rel) != qf.get(rel)):
        return 0.0
    cue = q.get("_cue")
    if d == "window" and cue and cue not in ("none", "explicit") and cue not in it["sentence"].lower():
        return 0.0
    return 1.0


def head_weight(feats, beta):
    return lambda q, it, d: (math.exp(-sum(beta[k] * (1 - f[k]) for k in FEATURES))
                             if (f := feats.get((q["id"], it["id"], d))) else 0.0)


def method_current(inst, lib_by_id, items, schema, **_):
    """Today's engine: exact keys, unanimity, defaults only when nothing matches."""
    q = {**lib_by_id[inst["rule"]], "_cue": inst["cue"]}
    d = inst["decision"]
    vals = {canon(it["form"][d]) for it in items if d in it["form"] and exact_weight(q, it, d) > 0}
    if len(vals) == 1:
        return json.loads(vals.pop()), None
    if len(vals) > 1:
        return None, None
    return default_for(d, q["form"], schema), None


def method_soft(inst, lib_by_id, items, schema, values, weight, alpha, kappa, rho, rho_perm):
    q = {**lib_by_id[inst["rule"]], "_cue": inst["cue"]}
    post, contrib = soft_posterior(inst, {**lib_by_id, q["id"]: q}, items, schema, values, weight, alpha, kappa)
    v, p = decide(post, inst["decision"], rho, rho_perm)
    return v, post, contrib


# ===================================================================== fitting (likelihood only; thresholds are swept, not fitted)
def loglik(insts, lib_by_id, items_for, schema, values, weight, alpha, kappa):
    total = 0.0
    for inst in insts:
        q = {**lib_by_id[inst["rule"]], "_cue": inst["cue"]}
        post, _ = soft_posterior(inst, {**lib_by_id, q["id"]: q}, items_for(inst), schema, values, weight, alpha, kappa)
        t = canon(translate(inst["decision"], inst["truth"], q["form"], schema))
        total += math.log(post.get(t, 1e-9))
    return total


GRID = [0.0, 0.5, 1.0, 2.0, 3.0, 5.0, 8.0]
ALPHAS = [0.02, 0.05, 0.1, 0.25, 0.5]
KAPPAS = [0.0, 0.5, 1.0, 2.0]


def fit_prior(insts, lib_by_id, items_for, schema, values, weight):
    best = None
    for a in ALPHAS:
        for k in KAPPAS:
            ll = loglik(insts, lib_by_id, items_for, schema, values, weight, a, k)
            if best is None or ll > best[0]:
                best = (ll, a, k)
    return best[1], best[2]


def fit_heads(insts, lib_by_id, items_for, schema, values, feats, sweeps=3, l2=0.02):
    beta, alpha, kappa = {k: 1.0 for k in FEATURES}, 0.1, 1.0
    obj = lambda b, a, k: loglik(insts, lib_by_id, items_for, schema, values, head_weight(feats, b), a, k) \
        - l2 * sum(x * x for x in b.values())
    best = obj(beta, alpha, kappa)
    for _ in range(sweeps):
        changed = False
        for k in FEATURES:
            for g in GRID:
                if g != beta[k] and (v := obj({**beta, k: g}, alpha, kappa)) > best + 1e-9:
                    best, beta, changed = v, {**beta, k: g}, True
        a2, k2 = fit_prior(insts, lib_by_id, items_for, schema, values, head_weight(feats, beta))
        if (a2, k2) != (alpha, kappa):
            alpha, kappa, changed = a2, k2, True
            best = obj(beta, alpha, kappa)
        if not changed:
            break
    return beta, alpha, kappa


# ===================================================================== live use inside the engine
_stated_cache = {}


def _stated_cached(rec, schema):
    k = rec["id"] + "|" + rec["sentence"]
    if k not in _stated_cache:
        _stated_cache[k] = stated(rec, schema)
    return _stated_cache[k]


def load_params():
    p = os.path.join(engine.CTX, "heads_params.json")
    return json.load(open(p)) if os.path.exists(p) else None


def live_decide(form, key, cue_word, schema, params):
    """Run one decision's head over the library and stored answers.
    Returns None when there is essentially no evidence, so the engine falls back to defaults."""
    beta, alpha, kappa = params["beta"], params["alpha"], params["kappa"]
    qcue = cue_word or "none"
    rel = engine.RELATED.get(form["rule_type"])
    items = []
    for rec in engine.load("library.json"):
        if key not in rec["form"]:
            continue
        st, icue, _ = _stated_cached(rec, schema)
        items.append({"id": rec["id"], "kind": "rule", "label": rec["sentence"], "form": rec["form"],
                      "conv": float(key not in st), "cue": icue, "value": rec["form"][key]})
    for i, a in enumerate(engine.load("answers.json", [])):
        if a["decision"] != key or a.get("cue") == "no_direction":
            continue
        f = {"rule_type": a["rule_type"], "action": a["action"]}
        r2 = engine.RELATED.get(a["rule_type"])
        if r2:
            f[r2] = a.get("related")
        items.append({"id": f"answer {i + 1}", "kind": "answer", "label": a["sentence"], "form": f,
                      "conv": 1.0, "cue": a.get("cue") or "none", "value": a["value"]})
    words = sorted({x["cue"] for x in items if x["cue"] not in ("none", "explicit")} |
                   ({qcue} if qcue not in ("none", "explicit") else set()))
    emb = dict(zip(words, engine.embed(["search_query: " + w for w in words]))) if words else {}
    cands = set()
    for rec in engine.load("library.json"):
        if key in rec["form"]:
            cands.add(canon(translate(key, rec["form"][key], form, schema)))
    for x in items:
        cands.add(canon(translate(key, x["value"], form, schema)))
    dv = default_for(key, form, schema)
    if dv is not None:
        cands.add(canon(dv))
    cands = sorted(cands)
    counts, contrib = {}, []
    for x in items:
        f = x["form"]
        rel_x = f.get(engine.RELATED.get(f["rule_type"], "-"))
        feat = {"type": float(f["rule_type"] == form["rule_type"]), "action": float(f["action"] == form["action"]),
                "related": float(rel_x == (form.get(rel) if rel else None)), "conv": x["conv"],
                "cue": cue_similarity(qcue, x["cue"], emb) if key == "window" else 1.0, "text": 1.0, "beh": 1.0}
        w = math.exp(-sum(beta[k] * (1 - feat[k]) for k in FEATURES))
        v = canon(translate(key, x["value"], form, schema))
        if w < 1e-4 or v not in cands:
            continue
        counts[v] = counts.get(v, 0.0) + w
        contrib.append({"id": x["id"], "kind": x["kind"], "label": x["label"], "weight": w, "value": json.loads(v)})
    mass = sum(counts.values())
    if not cands:
        return None
    prior = {v: alpha + (kappa if dv is not None and v == canon(dv) else 0.0) for v in cands}
    tot = sum(prior.values()) + mass
    post = {v: (prior[v] + counts.get(v, 0.0)) / tot for v in cands}
    result = decision_details(post, key, params['rho'], params['rho_perm'], mass,
                              params.get('min_mass', .3), form['rule_type'])
    contrib.sort(key=lambda c: -c["weight"])
    squared_mass = sum(e['weight'] ** 2 for e in contrib)
    return {**result, 'mass': round(mass, 3),
            'effective_n': round(mass ** 2 / squared_mass, 3) if squared_mass else 0,
            "posterior": [{"value": json.loads(v), "p": round(p, 3)} for v, p in sorted(post.items(), key=lambda kv: -kv[1])],
            "evidence": contrib[:8]}
