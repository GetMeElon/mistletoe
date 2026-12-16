"""Mistletoe on Modal. Two jobs.

1. box(): one sealed container per person. It is handed that person's record and
   nobody else's, has no network, is thrown away after one run, and returns only
   salted fingerprints and a trading chart shape with the amounts scaled out.
2. web(): serves the phone page and keeps it in step with the laptop, so the
   second "yes" can come from a real phone that scanned the QR code.

    modal deploy modal_app.py

In this demo the broker reads the synthetic pool and hands each box one record.
A real version would have each box fetch its own person's data.
"""
import hashlib
import hmac
import json
import math
import os
import re
import time
from urllib.parse import parse_qs

import modal

app = modal.App("mistletoe")
image = modal.Image.debian_slim(python_version="3.12").pip_install("segno==1.6.1")
if modal.is_local():
    here = os.path.dirname(os.path.abspath(__file__))
    for f in ("web/phone.html", "web/index.html", "data/people.json"):
        if os.path.exists(os.path.join(here, f)):
            image = image.add_local_file(os.path.join(here, f), "/site/" + os.path.basename(f))
rooms = modal.Dict.from_name("mistletoe-rooms", create_if_missing=True)

ITEM_SOURCES = ("spotify", "youtube", "kindle")
PNL_MATCH = 0.9


def pair_salt(a, b):  # same salt as mistletoe/signals.py, so the prints agree
    return hashlib.sha256(("|".join(sorted([a, b])) + "|mistletoe").encode()).hexdigest()


@app.function(single_use_containers=True, block_network=True, restrict_modal_access=True, timeout=30, max_containers=16)
def box(person, others):
    """Runs alone with one person's data. Only what is returned ever leaves."""
    t0 = time.time()
    topics = {i["topic"] for s in ITEM_SOURCES if person["share"].get(s) for i in person[s]}
    prints = {o: sorted(hmac.new(pair_salt(person["name"], o).encode(), t.encode(), hashlib.sha256).hexdigest()[:10] for t in topics)
              for o in others}
    # under a pair's salt, can this person also vouch for a print the pair holds?
    names = sorted(others)
    vouch = {"|".join((a, b)): sorted(hmac.new(pair_salt(a, b).encode(), t.encode(), hashlib.sha256).hexdigest()[:10] for t in topics)
             for i, a in enumerate(names) for b in names[i + 1:]}
    shape, weekly = None, person["trading"].get("weekly_pnl") or []
    if person["share"].get("trading") and len(weekly) >= 8:
        mean = sum(weekly) / len(weekly)
        sd = math.sqrt(sum((v - mean) ** 2 for v in weekly) / len(weekly)) or 1
        shape = [round((v - mean) / sd, 3) for v in weekly]
    return {"name": person["name"], "container": os.environ.get("MODAL_TASK_ID", ""), "region": os.environ.get("MODAL_REGION", ""),
            "items": len(topics) + (1 if shape else 0), "prints": prints, "vouch": vouch, "shape": shape,
            "ms": round((time.time() - t0) * 1000, 1)}


def broker(people):
    """Sees fingerprints only. Finds pairs who hold something nobody else holds."""
    t0, names = time.time(), [p["name"] for p in people]
    got = {r["name"]: r for r in box.starmap([(p, [n for n in names if n != p["name"]]) for p in people])}
    pairs = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            hits = set(got[a]["prints"][b]) & set(got[b]["prints"][a])
            rest = [n for n in names if n not in (a, b)]
            only = [h for h in hits if not any(h in got[n]["vouch"]["|".join(sorted((a, b)))] for n in rest)]
            sa, sb = got[a]["shape"], got[b]["shape"]
            if sa and sb and sum(x * y for x, y in zip(sa, sb)) / len(sa) >= PNL_MATCH:
                hits.add("chart shape")
                only.append("chart shape")
            if hits:
                pairs.append({"a": a, "b": b, "matched": len(hits), "only_two": len(only)})
    return {"ran_at": time.strftime("%H:%M:%S", time.gmtime()), "seconds": round(time.time() - t0, 1),
            "boxes": [{"name": n, "container": got[n]["container"], "region": got[n]["region"], "items": got[n]["items"],
                       "sample": got[n]["prints"][names[0] if n != names[0] else names[1]][:1], "shape": bool(got[n]["shape"])} for n in names],
            "containers": len({r["container"] for r in got.values()}), "pairs": pairs,
            "gold": [[p["a"], p["b"]] for p in pairs if p["only_two"]]}


CODE = re.compile(r"^[A-Z0-9]{6}$")


@app.function(image=image, max_containers=3, scaledown_window=300, timeout=120)
@modal.concurrent(max_inputs=60)
@modal.wsgi_app(label="mistletoe")
def web():
    import io

    import segno

    def reply(start, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        start(code, [("Content-Type", kind), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                     ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"),
                     ("Access-Control-Allow-Origin", "*")])
        return [data]

    def handle(env, start):
        path, method = env.get("PATH_INFO", "/"), env["REQUEST_METHOD"]
        query = {k: v[0] for k, v in parse_qs(env.get("QUERY_STRING", "")).items()}
        code = query.get("c", "")
        page = "index.html" if path == "/" else "phone.html" if re.match(r"^/r/[A-Z0-9]{6}$", path) else ""
        if method == "GET" and page and os.path.exists("/site/" + page):
            with open("/site/" + page, "rb") as f:
                return reply(start, "200 OK", f.read(), "text/html; charset=utf-8")
        if method == "GET" and path == "/qr.svg" and CODE.match(code):
            out = io.BytesIO()
            segno.make("https://" + env["HTTP_HOST"] + "/r/" + code, error="m").save(out, kind="svg", scale=8, border=2, dark="#4B0A26", light="#ffffff")
            return reply(start, "200 OK", out.getvalue(), "image/svg+xml")
        if path == "/api/room" and CODE.match(code):
            if method == "GET":
                return reply(start, "200 OK", {"host": rooms.get(code + ":host"), "guest": rooms.get(code + ":guest")})
            size = int(env.get("CONTENT_LENGTH") or 0)
            if query.get("side") in ("host", "guest") and 0 < size <= 6000:
                body = json.loads(env["wsgi.input"].read(size))
                if isinstance(body, dict):
                    rooms[code + ":" + query["side"]] = body
                    return reply(start, "200 OK", {"ok": True})
            return reply(start, "400 Bad Request", {"error": "bad room update"})
        if path == "/api/boxes" and method == "POST":
            last = rooms.get("boxes:last")
            if last and time.time() - last["t"] < 15:  # a public button, so do not let it run up a bill
                return reply(start, "200 OK", last["run"])
            with open("/site/people.json") as f:
                run = broker(json.load(f))
            rooms["boxes:last"] = {"t": time.time(), "run": run}
            return reply(start, "200 OK", run)
        return reply(start, "404 Not Found", {"error": "not found"})

    def wsgi(env, start):
        try:
            return handle(env, start)
        except Exception as err:
            print("error", repr(err))
            return reply(start, "500 Internal Server Error", {"error": "the Modal app hit an error"})

    return wsgi
