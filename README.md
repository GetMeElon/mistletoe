# Mistletoe

A matchmaker agent for 1soul. It introduces two people only when it can point to something that just those two share, and it writes a first message nobody else could receive.

Once both people say yes, their agents plan the first meet and repair the plan when it breaks.

Built at the Pre-Christmas Hack, Imperial College London, 16 December 2026. Entered in the General Track (Modal), 1soul Agent Integration and Matchmaker Agent.

**Live demo:** https://getmeelon.github.io/mistletoe/web/ . **Two minute video:** https://getmeelon.github.io/mistletoe/demo.mp4

## What it does

1. **You choose what to share.** Each person has a switch for Spotify, YouTube, e reader and trading. The agent compares only the apps that both people switched on.
2. **It looks for a reason, not an overlap.** Every shared thing is counted across the pool. Five people playing the same big band is a hobby. One person replaying a local band's B side 187 times and another saving a clip of that band playing to twelve people is a reason.
3. **It explains and drafts.** Claude picks at most one person, says why with the detail from each side, and drafts a first message built on that detail.
4. **It is checked.** After the model replies, code drops any introduction that does not rest on evidence only those two share, and any message that mentions an amount.
5. **It can say no.** If the only overlap is common, the answer is "No introduction today", with a line on who was passed over and why.

Trading P&L is matched on the shape of the weekly chart only. Amounts never leave `mistletoe/signals.py`, so neither the model nor the page ever sees them.

## How the three tracks fit together

- **Modal.** `modal_app.py` runs one sealed container per person: no network, one record in, only salted fingerprints and a scaled chart shape out. A broker compares fingerprints and finds the pairs. Modal also hosts the phone page and keeps it in step with the laptop.
- **Matchmaker.** Claude picks at most one person, or nobody. A second agent, the Grinch, tries to reuse the opener on everyone else.
- **Agent integration.** The planner in `web/index.html` gives each agent a private diary. The agents share only free windows and a cap a head, ask mock venues, hold a plan, and book only when both people say yes. When the activity moves to dinnertime they find another table and ask both people again.

## Run it

```bash
python3 server.py
```

Then open http://localhost:8016. Python 3.9 or newer, no packages.

Model replies for the demo states are saved in `cache/`, so the demo replays with no key and no network. A state that is not cached makes one live call through the Claude Code CLI (`claude -p`), so that path needs Claude Code installed and signed in.

## How it works

| File | Job |
|---|---|
| `data/people.json` | Eight synthetic people with items from four apps. |
| `mistletoe/signals.py` | Evidence finder, no model. Applies consent, counts who else shares each thing, compares P&L shape by Pearson correlation. |
| `mistletoe/agent.py` | Builds the prompt from the evidence, calls Claude, then runs the only these two check. |
| `server.py` | Standard library web server and the cache warmer. |
| `web/index.html` | The whole demo in one file. Replays the saved agent replies and runs the planner live. |
| `web/phone.html` | The second phone, opened from the QR code. |
| `modal_app.py` | Sealed containers and the two phone link. Deploy with `modal deploy modal_app.py`. |

## Honest limits

- `web/index.html` replays Claude replies made earlier on the day. The planner is code, not a model.
- Venues, diaries, budgets and bookings are mocks. Nothing real is booked.
- The Modal broker reads the synthetic pool and hands each container one record. A real version would have each container fetch its own person's data.
- The fingerprints are salted hashes, a simple stand in for private set intersection.
- All data is synthetic. No real Spotify, YouTube, Kindle or broker account is connected.
- Items arrive already tagged with a topic. A real version needs an extraction step to tag them.
- "Only these two" is true within the demo pool of eight people.
- Everything here was written on the day.
