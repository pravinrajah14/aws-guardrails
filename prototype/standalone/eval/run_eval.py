"""Nested leave-one-out comparison of how each method fills decisions a sentence leaves unstated.

For each rule r: hide r entirely. Methods use only the other 33 rules. Every fitted setting
(attention weights beta, prior strength alpha, default strength kappa) is fitted by likelihood
on the other rules' own leave-one-out cases, never on r. The settle threshold rho is not
fitted: it is swept, giving a risk-coverage curve (right vs. wrong settles at each rho).
Classification is taken as known, so this isolates the precedent term of the error bound.
Requirements come from the real parser.

v1 of this evaluation (results_v1.json) had a value-translation bug and a prior that swamped
soft counts; see the README for what changed.
"""
import json, math, os, sys, time
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine, heads

HERE = os.path.dirname(os.path.abspath(__file__))
RHOS = [0.5, 0.6, 0.7, 0.8, 0.9, 0.95]


def main():
    t0 = time.time()
    schema = engine.read_schema()
    lib = json.load(open(os.path.join(HERE, "library_eval.json")))
    by_id = {r["id"]: r for r in lib}
    insts = heads.instances(lib, schema)
    values = {}
    for r in lib:
        for d in heads.INTERP[r["form"]["rule_type"]]:
            values.setdefault(d, set()).add(heads.canon(r["form"].get(d)))
    for d, v in heads.DEFAULTS.items():
        values.setdefault(d, set()).add(heads.canon(v))
    values = {d: sorted(v) for d, v in values.items()}
    feats, _ = heads.pair_features(lib, schema)
    drop = lambda names: {k: {**v, **{n: 1.0 for n in names}} for k, v in feats.items()}
    feat_sets = {"heads": feats, "heads_structural_only": drop(["text", "beh"]), "heads_no_beh": drop(["beh"])}
    print(f"{len(lib)} rules, {len(insts)} unstated decisions. Features in {time.time() - t0:.0f}s", flush=True)

    rows = {m: [] for m in ["current", "threshold", *feat_sets]}
    fitted_log = []
    for r in lib:
        mine = [i for i in insts if i["rule"] == r["id"]]
        if not mine:
            continue
        items = [x for x in lib if x["id"] != r["id"]]
        inner = [i for i in insts if i["rule"] != r["id"]]
        items_for = lambda inst, rid=r["id"]: [x for x in lib if x["id"] not in (rid, inst["rule"])]
        fits = {"threshold": (heads.exact_weight, *heads.fit_prior(inner, by_id, items_for, schema, values, heads.exact_weight))}
        for name, fs in feat_sets.items():
            b, a, k = heads.fit_heads(inner, by_id, items_for, schema, values, fs)
            fits[name] = (heads.head_weight(fs, b), a, k)
            if name == "heads":
                fitted_log.append({"rule": r["id"], "beta": b, "alpha": a, "kappa": k})
        for inst in mine:
            v, _ = heads.method_current(inst, by_id, items, schema)
            rows["current"].append({**inst, "by_rho": {str(rho): v for rho in RHOS}, "loglik": None})
            for name, (w, a, k) in fits.items():
                by_rho, post = {}, None
                for rho in RHOS:
                    val, post, contrib = heads.method_soft(inst, by_id, items, schema, values, w, a, k, rho, min(0.99, rho + 0.1))
                    by_rho[str(rho)] = val
                t = heads.canon(heads.translate(inst["decision"], inst["truth"], r["form"], schema))
                rows[name].append({**inst, "by_rho": by_rho, "loglik": math.log(post.get(t, 1e-9)),
                                   "posterior": post, "evidence": contrib})
        print(f"  {r['id']}: {len(mine)} cases", flush=True)

    def score(rs, rho):
        c = w = fo = o = 0
        for x in rs:
            v = x["by_rho"][str(rho)]
            if v is None:
                o += 1
            elif heads.canon(v) == heads.canon(x["truth"]):
                c += 1
            else:
                w += 1
                fo += heads.strictness(x["decision"], v) < heads.strictness(x["decision"], x["truth"])
        return {"correct": c, "wrong": w, "wrong_fail_open": fo, "open": o}

    report = {"n_rules": len(lib), "n_cases": len(insts), "curves": {}, "loglik": {}, "fits": fitted_log}
    for name, rs in rows.items():
        report["curves"][name] = {str(rho): score(rs, rho) for rho in RHOS}
        lls = [x["loglik"] for x in rs if x["loglik"] is not None]
        report["loglik"][name] = round(sum(lls) / len(lls), 3) if lls else None
    report["cases"] = rows
    json.dump(report, open(os.path.join(HERE, "results.json"), "w"), indent=1, default=str)

    print(f"\nDone in {time.time() - t0:.0f}s. Each cell: correct / wrong (of which fail-open) / open")
    print(f"{'method':24}" + "".join(f"rho={rho:<14}" for rho in RHOS) + "  avg loglik")
    for name in rows:
        cells = []
        for rho in RHOS:
            s = report["curves"][name][str(rho)]
            cells.append(f"{s['correct']:>2}/{s['wrong']}({s['wrong_fail_open']})/{s['open']:<2}".ljust(18))
        print(f"{name:24}" + "".join(cells) + f"  {report['loglik'][name]}")
    mb = {k: round(sum(f["beta"][k] for f in fitted_log) / len(fitted_log), 2) for k in heads.FEATURES}
    print("\nmean fitted beta:", mb, " alpha:", sorted({f["alpha"] for f in fitted_log}), " kappa:", sorted({f["kappa"] for f in fitted_log}))


if __name__ == "__main__":
    main()
