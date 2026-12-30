"""Top-10 queries on one made-up corpus: cells read and processor time. usage: topk_speed.py PACKAGE_PARENT [DOCUMENTS]"""
import json, random, sys, time
sys.path.insert(0, sys.argv[1])
from trawl import AllOf, AnyOf, Index, Phrase, Store, Term
n = int(sys.argv[2]) if len(sys.argv) > 2 else 12000
rng = random.Random(1); vocab = [f"w{i}" for i in range(4000)]; cum, t = [], 0.0
for i in range(4000): t += 1 / (i + 2); cum.append(t)
store = Store(); index = Index.create(store)
for i in range(n):
    index.add(f"k{i}", " ".join(rng.choices(vocab, cum_weights=cum, k=rng.choice((8, 12, 20, 60, 150)))))
    if (i + 1) % (n // 4) == 0: index.commit()
Q = {"any of two common words": AnyOf(Term("w0"), Term("w1")), "any of a common and a rarer word": AnyOf(Term("w0"), Term("w40")),
     "both a rare and a common word": AllOf(Term("w900"), Term("w0")), "phrase of common words": Phrase("w0", "w1"), "one common word": Term("w0")}
out = {}
for name, q in Q.items():
    copy = store.copy(); fresh = Index.open(copy); copy.meter.reset(); best = 1e9
    hits = fresh.search(q, 10); cells = copy.meter.read
    for _ in range(3):
        t0 = time.process_time(); fresh.search(q, 10); best = min(best, time.process_time() - t0)
    out[name] = {"cells": cells, "ms": round(best * 1000, 2), "hits": [list(h) for h in hits]}
print(json.dumps(out))
