# Bluesky communities: what they are, and when each one is awake

Bluesky publishes every public action as an open stream. This project listens to that stream
([Jetstream](https://github.com/bluesky-social/jetstream), no account needed) for 24 hours, turns every
like, repost and reply into one interaction graph, finds the communities in it with Leiden, works out
what each one is about, and measures when each one is active over the day.

**Dashboard:** https://khuzaimaalam2000.github.io/bluesky-communities/

Only community-level results are published. No handles, account IDs or posts leave the collecting machine.

## Results

One full day of the live stream: Tue 22 Dec 2026, 10 AM to Wed 23 Dec, 10 AM (Chicago time).

| | |
|---|---|
| Interactions streamed | 27 million: 20.4M likes, 3.4M posts (1.5M of them replies), 3.2M reposts |
| Accounts seen | 994,166 |
| Interaction graph | 649,576 accounts, 5.9M links (after dropping one-link accounts) |
| Communities found | 744; the largest 20 hold 96.6% of the graph |
| Stability | 0.92 NMI across 5 Leiden runs; 17 of the 20 largest communities have stability ≥ 0.8 |

**1. Three English-language blocs are most of Bluesky.** An art and furry community (172k accounts),
a general pop-culture, film and sports community (114k: #totp, #tcmparty, AEW, PWHL) and a US-politics
community (99k: Trump, Ukraine, the Epstein files) hold 59% of the graph.

**2. The general community is the bridge.** Most traffic between communities runs through it:
313k interactions with politics and 256k with art, while art and politics exchange only 46k directly.

**3. Language communities are islands.** Japanese (35k), German (18k), Spanish/Catalan (17k), Portuguese
(13k), French (10k), Dutch (5k) and Swedish/Norwegian (4k) Bluesky each form their own community, with
68–86% of their interactions staying inside, against 59% for the general community. The Spanish-tagged
community's distinctive words are Catalan (amb, però, els): Catalan speakers cluster together even though
their posts are tagged Spanish.

**4. Each community lives on its own clock.** The big English communities' share of activity changes less
than 2× over the day. Language communities swing 5–24×, peaking in their own local morning or evening:
Dutch 24×, German 15×, Japanese 13× (busiest around 7 PM in Japan).

**5. About 14% of the graph is adult content.** Four communities (89k accounts). The dashboard shows their
size and rhythm but hides their terms.

## How it works

| Step | What happens |
|---|---|
| Collect (`bsky/collect.py`) | Streams posts, likes and reposts from Jetstream. Each interaction becomes an edge from the account that acts to the author it acts on. Every repost and reply is kept; a random 25% of likes (the bulk of traffic) keeps the database small. Reconnects from its last position if the connection drops. |
| Store (`bsky/store.py`) | SQLite in `data/raw/` (gitignored). Account IDs are hashed with a random salt that never leaves the machine. A sample of post text is kept only to count terms. |
| Graph | One undirected link per pair of accounts, weighted like = 1, repost = 2, reply = 3. Accounts with one connection are dropped (2-core). |
| Communities | Leiden (modularity / RB configuration). Re-run with other seeds: overall agreement is reported as NMI, and each community gets a stability score, its Jaccard overlap with its closest match in the other runs. |
| Labels | Hashtags and words each community uses far more than Bluesky in the same language (lift ≥ 1.5, ranked by accounts × log lift), counted in distinct accounts so one spammer can't dominate. Words used by 8%+ of a language's posters are dropped as everyday words. Explicit terms are never shown. |
| Rhythm and growth | Each hour, the share of all active accounts that were active in the community; a share, not a count, removes the platform's own day-night cycle. Growth compares each clock hour with the same clock hour a day later, so it needs 36+ hours of data. |

### Privacy rules built into the code
- Account IDs are salted hashes; the salt stays in `data/raw/`.
- Communities under 100 accounts are not reported.
- A hashtag or word is shown only if at least 10 accounts in that community used it (`--k-anon`).
- Links, URLs and @mentions are stripped before words are counted. Post text is never exported.
- A test checks that the exported JSON contains no DIDs, hashes or rare terms.

### Limits
- One day can't separate growth from time zones. In a first version, comparing the start and end of the day
  made Japanese Bluesky look like it grew 302%: it had simply woken up. Growth is now measured day over day at
  the same clock hour, and is left out until a second day of data is collected.
- Likes are sampled, so small communities' hourly numbers are noisy.
- Leiden finds structure in who interacts with whom; the labels are a summary of what members post, not a
  definition of the group.

## Run it

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
pytest -q                                   # 9 tests, synthetic data
python -m bsky.collect --minutes 5          # quick check
caffeinate -i python -m bsky.collect --hours 24   # macOS: keeps the laptop awake
python -m bsky.analyze                      # writes docs/data.json
python -m http.server -d docs 8000          # open http://localhost:8000
```

`python -m bsky.analyze --help` lists the options (resolution, minimum community size, k-anonymity, seeds).
