"""Evidence finder. Deterministic, no model call.

Three rules do the privacy work:
1. Only sources that BOTH people chose to share are compared.
2. Blind handshake: each person's agent sends salted fingerprints of its items,
   not the items. Only fingerprints both sides hold are ever turned back into text.
3. Trading P&L is compared by shape only. Amounts never leave this file.

The handshake is a salted hash exchange, a simplified stand in for private set
intersection. It hides what the other side does not also hold. It would not
stop a dictionary attack on guessable topics, real PSI would.
"""
import hashlib
import hmac
import json
import math
import os

ITEM_SOURCES = ("spotify", "youtube", "kindle")
SOURCES = ITEM_SOURCES + ("trading",)
PNL_MATCH = 0.9  # Pearson correlation of weekly P&L shapes

DATA = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "people.json")


def load_people(path=DATA):
    with open(path) as f:
        return json.load(f)


def effective_share(person, overrides):
    share = dict(person.get("share", {}))
    share.update((overrides or {}).get(person["name"], {}))
    return share


def topics(person, share):
    """topic -> list of items, from shared item sources only."""
    out = {}
    for src in ITEM_SOURCES:
        if not share.get(src):
            continue
        for item in person.get(src, []):
            out.setdefault(item["topic"], []).append(
                {"source": src, "title": item["title"], "detail": item["detail"], "label": item["label"]}
            )
    return out


def pnl(person, share):
    series = person.get("trading", {}).get("weekly_pnl", [])
    return series if share.get("trading") and len(series) >= 8 else None


def pearson(x, y):
    n = min(len(x), len(y))
    x, y = x[:n], y[:n]
    mx, my = sum(x) / n, sum(y) / n
    sx = math.sqrt(sum((v - mx) ** 2 for v in x))
    sy = math.sqrt(sum((v - my) ** 2 for v in y))
    if not sx or not sy:
        return 0.0
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / (sx * sy)


def pair_salt(a, b):
    """Session salt for one pair of agents. A real system would negotiate it."""
    return hashlib.sha256(("|".join(sorted([a["name"], b["name"]])) + "|mistletoe").encode()).hexdigest()


def fingerprint(salt, topic):
    return hmac.new(salt.encode(), topic.encode(), hashlib.sha256).hexdigest()[:10]


def pair_evidence(a, b, people, overrides):
    """What a and b both hold, found by comparing fingerprints. Returns (evidence, handshake)."""
    sa, sb = effective_share(a, overrides), effective_share(b, overrides)
    ta, tb = topics(a, sa), topics(b, sb)
    salt = pair_salt(a, b)
    fa = {fingerprint(salt, t): t for t in ta}
    fb = {fingerprint(salt, t): t for t in tb}
    rest = [p for p in people if p["name"] not in (a["name"], b["name"])]
    # the other agents answer one question under the same salt: do you hold this print?
    rest_prints = [{fingerprint(salt, t) for t in topics(p, effective_share(p, overrides))} for p in rest]
    matched = sorted(set(fa) & set(fb))
    evidence = []

    for fp in matched:
        topic = fa[fp]
        others = sum(1 for prints in rest_prints if fp in prints)
        evidence.append({
            "kind": "shared_interest",
            "what": ta[topic][0]["label"],
            a["name"]: [{k: i[k] for k in ("source", "title", "detail")} for i in ta[topic]],
            b["name"]: [{k: i[k] for k in ("source", "title", "detail")} for i in tb[topic]],
            "cross_app": {i["source"] for i in ta[topic]} != {i["source"] for i in tb[topic]},
            "others_who_share_it": others,
            "only_these_two": others == 0,
        })

    prints = [{"fp": fp, "from": "a", "matched": fp in fb} for fp in sorted(fa)]
    prints += [{"fp": fp, "from": "b", "matched": fp in fa} for fp in sorted(fb)]
    pa, pb = pnl(a, sa), pnl(b, sb)
    shape_match = False
    if pa and pb:
        r = pearson(pa, pb)
        if r >= PNL_MATCH:
            shape_match = True
            others = 0
            for p in rest:
                pp = pnl(p, effective_share(p, overrides))
                if pp and max(pearson(pp, pa), pearson(pp, pb)) >= PNL_MATCH:
                    others += 1
            n = min(len(pa), len(pb))
            worst_a, worst_b = pa.index(min(pa[:n])), pb.index(min(pb[:n]))
            best_a, best_b = pa.index(max(pa[:n])), pb.index(max(pb[:n]))
            fact = {
                "kind": "pnl_shape",
                "what": "Weekly trading P&L charts with the same shape",
                "weeks_compared": n,
                "shape_correlation": round(r, 2),
                "amounts": "withheld, never shown to the agent or to either person",
                "others_who_share_it": others,
                "only_these_two": others == 0,
            }
            if worst_a == worst_b:
                fact["same_worst_week"] = worst_a + 1
            if best_a == best_b:
                fact["same_best_week"] = best_a + 1
            if worst_a == worst_b and best_b == worst_b + 1 == best_a:
                fact["note"] = "both had their worst week and their best week back to back"
            evidence.append(fact)
    for side, series in (("a", pa), ("b", pb)):
        if series:
            prints.append({"fp": "chart shape", "from": side, "matched": shape_match})

    sent_a = sum(1 for p in prints if p["from"] == "a")
    sent_b = len(prints) - sent_a
    hits = len(matched) + (1 if shape_match else 0)
    handshake = {
        "a": a["name"], "b": b["name"], "a_sent": sent_a, "b_sent": sent_b,
        "matched": hits, "never_revealed": sent_a + sent_b - 2 * hits, "prints": prints,
    }
    return evidence, handshake


def score(evidence):
    total = 0.0
    for e in evidence:
        weight = 3.0 if e["only_these_two"] else 1.0 / (1 + e["others_who_share_it"])
        if e.get("cross_app"):
            weight += 1.0
        total += weight
    return round(total, 2)


def candidates(name, people, overrides=None, top=3):
    me = next(p for p in people if p["name"] == name)
    out = []
    for other in people:
        if other["name"] == name:
            continue
        ev, shake = pair_evidence(me, other, people, overrides)
        if ev:
            out.append({
                "name": other["name"],
                "bio": other["bio"],
                "score": score(ev),
                "has_exclusive": any(e["only_these_two"] for e in ev),
                "evidence": ev,
                "handshake": shake,
            })
    out.sort(key=lambda c: (-c["score"], c["name"]))
    return me, out[:top]


def graph(people, overrides=None):
    """Every pair with something in common, for the constellation view."""
    edges = []
    for i, a in enumerate(people):
        for b in people[i + 1:]:
            ev, _ = pair_evidence(a, b, people, overrides)
            if ev:
                edges.append({
                    "a": a["name"], "b": b["name"],
                    "exclusive": any(e["only_these_two"] for e in ev),
                    "labels": [e["what"] for e in ev],
                })
    return edges


def shared_profile(person, overrides=None):
    """What one person shares, as text, for the Grinch test. Chart shape only, no amounts."""
    share = effective_share(person, overrides)
    items = [{"source": i["source"], "title": i["title"], "detail": i["detail"]}
             for group in topics(person, share).values() for i in group]
    out = {"name": person["name"], "bio": person["bio"], "shares": items}
    series = pnl(person, share)
    if series:
        out["trading_chart"] = {"worst_week": series.index(min(series)) + 1, "best_week": series.index(max(series)) + 1}
    return out
