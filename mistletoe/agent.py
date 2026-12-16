"""Two agents and one hard check.

Soul, the matchmaker, sees only the evidence built by signals.py. It decides who
to introduce, or that nobody is worth introducing today, says why, writes a clue
both people see before any name, and drafts a first message.

The Grinch is a second agent with the opposite job. It tries to reuse that
message on everyone else in the pool. If it works on anyone, the introduction
is dropped.

Between them a deterministic check throws out any introduction that does not
rest on something only those two people share.
"""
import hashlib
import json
import os
import re
import subprocess

from . import signals

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "cache")

PROMPT = """You are Soul, a matchmaker agent for 1soul. You make very few introductions and each one has a reason.

You are deciding who to introduce {name} ({bio}) to. Below is everything {name} and each candidate have in common, built only from apps that BOTH of them chose to share. "others_who_share_it" counts how many other people in the pool share the same thing.

CANDIDATES
{candidates}

Rules
1. Introduce at most one person. Only introduce on evidence where "only_these_two" is true. Something three or more people share is a hobby, not a reason. If no candidate has such evidence, introduce nobody.
2. "why": two sentences for {name}, plain and warm, naming the exact detail from each side.
3. "why_other": the same reason written for the candidate, two sentences, about {name}.
4. "clue": under 12 words. Both people see it BEFORE either knows who the other is. It should make them curious. No names, no place names, and do not give the whole detail away.
5. "first_message": what {name} could send first. Under 30 words. It must only make sense between these two people, so build it on the exclusive detail. A second agent will try to reuse it on everyone else in the pool, and if it works on anyone the introduction is thrown away. A light question or a small plan works best.
6. Never mention money amounts. For trading evidence you only know the shape of the chart.
7. If their notes on the same thing differ, use the difference. It is a better opener than agreement.
8. UK English. No dashes as punctuation. No emoji. No compliments about looks.
9. "passed_over": one short honest line for each candidate you did not pick.

Reply with one JSON object and nothing else:
{{"introduce": "<candidate name or null>", "anchor": "<the exclusive detail, a few words, or null>", "clue": "<text or null>", "why": "<text or a short line on why nobody today>", "why_other": "<text or null>", "first_message": "<text or null>", "passed_over": [{{"name": "<name>", "reason": "<one line>"}}]}}"""

GRINCH = """You are the Grinch. A matchmaker agent wrote an opening message from {sender} to {receiver} and claims it could only be sent to {receiver}. Your job is to prove it is generic.

MESSAGE
{message}

WHAT {sender} SHARES
{sender_profile}

EVERYONE ELSE IN THE POOL, with what each of them chose to share
{others}

For each person in that list, decide: could {sender} send this exact message to them and have it make sense? Say true only if the specific details the message relies on are actually true of that person from what they share. A vague thematic link is not enough, and neither is a detail they do not have.

Reply with one JSON object and nothing else:
{{"verdicts": [{{"name": "<name>", "lands": true or false, "why": "<at most 8 words>"}}]}}"""


def build_prompt(me, cands):
    return PROMPT.format(name=me["name"], bio=me["bio"], candidates=json.dumps(slim(cands), indent=1))


def slim(cands):
    return [{"name": c["name"], "bio": c["bio"], "evidence": c["evidence"]} for c in cands]


def ask_claude(prompt):
    """One headless Claude Code call. Cached on disk so the demo replays offline."""
    os.makedirs(CACHE, exist_ok=True)
    key = hashlib.sha256(prompt.encode()).hexdigest()[:16]
    path = os.path.join(CACHE, key + ".json")
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f), True
    run = subprocess.run(
        ["claude", "-p", prompt, "--output-format", "json"],
        capture_output=True, text=True, timeout=180, cwd=ROOT,
    )
    if run.returncode != 0:
        raise RuntimeError("claude -p failed: " + (run.stderr or run.stdout)[-300:])
    text = json.loads(run.stdout)["result"]
    found = re.search(r"\{.*\}", text, re.S)
    if not found:
        raise RuntimeError("no JSON in model reply: " + text[:200])
    reply = json.loads(found.group(0))
    with open(path, "w") as f:
        json.dump(reply, f, indent=1)
    return reply, False


def check(reply, cands):
    """The agent proposes, this disposes. Returns (reply, list of guard notes)."""
    notes = []
    pick = reply.get("introduce")
    if pick in (None, "", "null"):
        reply["introduce"] = None
        reply["first_message"] = None
        return reply, notes
    cand = next((c for c in cands if c["name"] == pick), None)
    if cand is None:
        notes.append("Agent named someone outside the candidate list. Introduction dropped.")
    elif not cand["has_exclusive"]:
        notes.append("Nothing only these two share. Introduction dropped.")
    elif re.search(r"[£$€]\s?\d", reply.get("first_message") or ""):
        notes.append("Message mentioned an amount. Introduction dropped.")
    if notes:
        reply["introduce"] = None
        reply["first_message"] = None
    return reply, notes


def grinch(me, pick, message, people, overrides):
    """Second agent. Tries to reuse the opener on everyone except the pick."""
    rest = [signals.shared_profile(p, overrides) for p in people if p["name"] not in (me["name"], pick)]
    prompt = GRINCH.format(
        sender=me["name"], receiver=pick, message=message,
        sender_profile=json.dumps(signals.shared_profile(me, overrides), indent=1),
        others=json.dumps(rest, indent=1),
    )
    reply, cached = ask_claude(prompt)
    names = {p["name"] for p in rest}
    verdicts = [v for v in reply.get("verdicts", []) if v.get("name") in names]
    return verdicts, cached


def match(name, overrides=None, people=None):
    people = people or signals.load_people()
    me, cands = signals.candidates(name, people, overrides)
    base = {
        "person": name, "share": signals.effective_share(me, overrides), "agent_saw": slim(cands),
        "compared_with": len(people) - 1, "handshake": None, "grinch": [],
    }
    if not cands:
        base.update({
            "introduce": None, "anchor": None, "clue": None, "first_message": None, "passed_over": [],
            "why": "Nothing you and anyone else both chose to share overlaps yet. No introduction today.",
            "guard": [], "cached": True, "model_called": False,
        })
        return base
    reply, cached = ask_claude(build_prompt(me, cands))
    reply, notes = check(reply, cands)
    if reply["introduce"]:
        pick = next(c for c in cands if c["name"] == reply["introduce"])
        base["handshake"] = pick["handshake"]
        base["pick_bio"] = pick["bio"]
        verdicts, grinch_cached = grinch(me, pick["name"], reply["first_message"], people, overrides)
        base["grinch"] = verdicts
        cached = cached and grinch_cached
        landed = [v["name"] for v in verdicts if v.get("lands")]
        if landed:
            notes.append("Grinch test failed. The opener would also work on %s. Introduction dropped." % ", ".join(landed))
            reply["introduce"] = None
            reply["first_message"] = None
    base.update(reply)
    base.update({"guard": notes, "cached": cached, "model_called": True})
    return base
