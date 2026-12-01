"""Robustness: corrupt a fraction of the library's *conventional* (unstated) values at random,
then rerun the nested comparison. A corrupted rule's recorded value is also its truth when it is
the hidden rule: the organization was simply inconsistent there."""
import json, os, random, subprocess, sys, shutil
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import engine, heads
HERE = os.path.dirname(os.path.abspath(__file__))
schema = engine.read_schema()
clean = json.load(open(os.path.join(HERE, "library_eval.json")))
values = {}
for r in clean:
    for d in heads.INTERP[r["form"]["rule_type"]]:
        values.setdefault(d, set()).add(heads.canon(r["form"].get(d)))
shutil.copy(os.path.join(HERE, "library_eval.json"), os.path.join(HERE, "library_eval.clean.json"))
out = {}
try:
    for rate in (0.1, 0.2):
        for seed in (1, 2, 3):
            rnd = random.Random(seed)
            lib = json.loads(json.dumps(clean))
            for inst in heads.instances(clean, schema):
                if rnd.random() < rate:
                    r = next(x for x in lib if x["id"] == inst["rule"])
                    alts = [json.loads(v) for v in values[inst["decision"]] if v != heads.canon(inst["truth"])]
                    alts = [heads.translate(inst["decision"], a, r["form"], schema) for a in alts]
                    alts = [a for a in alts if heads.canon(a) != heads.canon(inst["truth"])]
                    if alts:
                        r["form"][inst["decision"]] = rnd.choice(alts)
            json.dump(lib, open(os.path.join(HERE, "library_eval.json"), "w"))
            subprocess.run([sys.executable, os.path.join(HERE, "run_eval.py")], capture_output=True, text=True)
            res = json.load(open(os.path.join(HERE, "results.json")))
            out[f"{rate}-{seed}"] = {m: res["curves"][m] for m in ("current", "threshold", "heads")}
            print(rate, seed, {m: (out[f'{rate}-{seed}'][m]['0.7']['correct'], out[f'{rate}-{seed}'][m]['0.7']['wrong'],
                                   out[f'{rate}-{seed}'][m]['0.7']['open']) for m in ("current", "threshold", "heads")}, flush=True)
finally:
    shutil.copy(os.path.join(HERE, "library_eval.clean.json"), os.path.join(HERE, "library_eval.json"))
    subprocess.run([sys.executable, os.path.join(HERE, "run_eval.py")], capture_output=True, text=True)
json.dump(out, open(os.path.join(HERE, "results_noise.json"), "w"), indent=1)
for rate in (0.1, 0.2):
    for rho in ("0.5", "0.7", "0.9"):
        row = []
        for m in ("current", "threshold", "heads"):
            c = sum(out[f"{rate}-{s}"][m][rho]["correct"] for s in (1, 2, 3)) / 3
            w = sum(out[f"{rate}-{s}"][m][rho]["wrong"] for s in (1, 2, 3)) / 3
            o = sum(out[f"{rate}-{s}"][m][rho]["open"] for s in (1, 2, 3)) / 3
            row.append(f"{m}: {c:.1f}/{w:.1f}/{o:.1f}")
        print(f"noise {int(rate*100)}%  rho={rho}  (correct/wrong/open, mean of 3 seeds)  " + "   ".join(row))
