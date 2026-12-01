"""Measure the quantities the conditional theorem depends on, for every unstated decision:
  S      total evidence weight
  n_eff  effective number of observations, S^2 / sum(w^2)
  eps    weighted fraction of evidence whose (translated) value differs from the truth,
         split into own-kind evidence (weight 1: exact key match) and other-kind evidence (weight < 1)
  gamma  the wrong-settle margin, and the theorem's bound exp(-2 n_eff gamma^2)
Uses the final fitted weights in context/heads_params.json. This is descriptive, not a held-out
evaluation: the weights were fitted on the same library."""
import json, math, os, random, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine, heads

HERE = os.path.dirname(os.path.abspath(__file__))
schema = engine.read_schema()
params = json.load(open(os.path.join(engine.CTX, "heads_params.json")))
clean = json.load(open(os.path.join(HERE, "library_eval.json")))


def corrupt(lib, rate, seed):
    values = {}
    for r in lib:
        for d in heads.INTERP[r["form"]["rule_type"]]:
            values.setdefault(d, set()).add(heads.canon(r["form"].get(d)))
    rnd = random.Random(seed)
    lib = json.loads(json.dumps(lib))
    for inst in heads.instances(clean, schema):
        if rnd.random() < rate:
            r = next(x for x in lib if x["id"] == inst["rule"])
            alts = [heads.translate(inst["decision"], json.loads(v), r["form"], schema) for v in values[inst["decision"]]]
            alts = [a for a in alts if heads.canon(a) != heads.canon(inst["truth"])]
            if alts:
                r["form"][inst["decision"]] = rnd.choice(alts)
    return lib


def measure(lib):
    by_id = {r["id"]: r for r in lib}
    feats, _ = heads.pair_features(lib, schema)
    w_of = heads.head_weight(feats, params["beta"])
    rho, A_alpha = params["rho"], params["alpha"]
    rows = []
    for inst in heads.instances(lib, schema):
        q = {**by_id[inst["rule"]], "_cue": inst["cue"]}
        truth = heads.canon(heads.translate(inst["decision"], inst["truth"], q["form"], schema))
        ws, wrong, own_w, own_wrong, oth_w, oth_wrong = [], 0.0, 0.0, 0.0, 0.0, 0.0
        for it in lib:
            if it["id"] == q["id"] or inst["decision"] not in it["form"]:
                continue
            w = w_of(q, it, inst["decision"])
            if w < 1e-6:
                continue
            bad = heads.canon(heads.translate(inst["decision"], it["form"][inst["decision"]], q["form"], schema)) != truth
            ws.append(w)
            wrong += w * bad
            if w > 0.999:
                own_w += w; own_wrong += w * bad
            else:
                oth_w += w; oth_wrong += w * bad
        if not ws:
            continue
        S = sum(ws)
        n_eff = S * S / sum(w * w for w in ws)
        K = len(heads.candidates(inst["decision"], q["form"], schema,
                                 {d: sorted({heads.canon(r["form"].get(d)) for r in lib if d in r["form"]} |
                                            ({heads.canon(heads.DEFAULTS[d])} if d in heads.DEFAULTS else set()))
                                  for d in {inst["decision"]}}))
        A = K * A_alpha
        eps = wrong / S
        gamma = rho * (1 + A / S) - eps - A_alpha / S
        rows.append({"S": S, "n_eff": n_eff, "eps": eps, "gamma": gamma,
                     "bound": math.exp(-2 * n_eff * gamma ** 2) if gamma > 0 else 1.0,
                     "own_w": own_w, "own_wrong": own_wrong, "oth_w": oth_w, "oth_wrong": oth_wrong})
    return rows


def summarize(name, rows):
    tot = lambda k: sum(r[k] for r in rows)
    eps0 = tot("own_wrong") / tot("own_w") if tot("own_w") else float("nan")
    eps1 = tot("oth_wrong") / tot("oth_w") if tot("oth_w") else float("nan")
    ne = sorted(r["n_eff"] for r in rows)
    med = ne[len(ne) // 2]
    small = sum(1 for r in rows if r["n_eff"] < 3) / len(rows)
    weak = sum(1 for r in rows if r["bound"] > 0.05) / len(rows)
    print(f"{name:10} cases={len(rows):3}  own-kind eps0={eps0:.3f}  other-kind eps1={eps1:.3f}  "
          f"median n_eff={med:.2f}  n_eff<3: {small:.0%}  bound>0.05: {weak:.0%}")
    return {"eps0": eps0, "eps1": eps1, "median_n_eff": med, "frac_neff_lt3": small, "frac_bound_gt_005": weak}


out = {"clean": summarize("clean", measure(clean))}
for rate in (0.1, 0.2):
    agg = []
    for seed in (1, 2, 3):
        agg.append(summarize(f"{int(rate * 100)}% s{seed}", measure(corrupt(clean, rate, seed))))
    out[f"noise_{rate}"] = {k: sum(a[k] for a in agg) / 3 for k in agg[0]}
    print(f"   mean over seeds: " + ", ".join(f"{k}={v:.3f}" for k, v in out[f'noise_{rate}'].items()))
heads.save_cache()
json.dump(out, open(os.path.join(HERE, "results_eps.json"), "w"), indent=1)
