"""Stream Bluesky's public Jetstream firehose and store who interacts with whom, hour by hour.

    python -m bsky.collect --minutes 5          # a quick test
    python -m bsky.collect --hours 24           # the real run (leave the laptop plugged in)

Jetstream needs no account. Interactions become edges from the account that acts to the author it
acts on: a like, a repost or a reply. Likes are by far the most common event, so a random share of
them is kept (--like-sample, default 25%) to keep the database small; every repost and reply is kept.
A sample of posts (--post-sample) keeps their text and hashtags, only to label communities later.
Stop at any time with Ctrl+C; everything collected so far is saved, and a new run continues the file.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import ssl
import time
from collections import Counter

from bsky.store import Accounts, connect, salt

# Bluesky runs four public Jetstream servers; if one stalls, the collector moves to the next.
# Cursors are timestamps, so a reconnect to any of them replays from where the last one stopped.
HOSTS = ["jetstream2.us-east.bsky.network", "jetstream1.us-east.bsky.network",
         "jetstream1.us-west.bsky.network", "jetstream2.us-west.bsky.network"]
QUERY = ("/subscribe?wantedCollections=app.bsky.feed.post&wantedCollections=app.bsky.feed.like"
         "&wantedCollections=app.bsky.feed.repost")
FLUSH_SECONDS = 20
TAG = re.compile(r"(?<!\w)#(\w{2,40})")


def author_of(uri: str | None) -> str | None:
    """at://did:plc:abc/app.bsky.feed.post/xyz -> did:plc:abc"""
    if not uri or not uri.startswith("at://"):
        return None
    did = uri[5:].split("/", 1)[0]
    return did if did.startswith("did:") else None


def parse(event: dict, like_sample: float, post_sample: float, rng: random.Random) -> list[tuple]:
    """Turn one Jetstream event into zero or more records:
         ("count", hour, kind)                     every event, for activity totals
         ("edge", hour, src_did, dst_did, kind)    an interaction between two accounts
         ("post", hour, did, langs, tags, text)    a sampled post, for topic labels"""
    if event.get("kind") != "commit":
        return []
    c = event.get("commit") or {}
    if c.get("operation") != "create":
        return []
    did, rec = event.get("did"), c.get("record") or {}
    hour = int(event.get("time_us", 0) // 3_600_000_000)
    col = c.get("collection")
    out: list[tuple] = []
    if col == "app.bsky.feed.like":
        out.append(("count", hour, "likes"))
        if rng.random() < like_sample:
            dst = author_of((rec.get("subject") or {}).get("uri"))
            if dst and dst != did:
                out += [("count", hour, "likes_kept"), ("edge", hour, did, dst, "like")]
    elif col == "app.bsky.feed.repost":
        out.append(("count", hour, "reposts"))
        dst = author_of((rec.get("subject") or {}).get("uri"))
        if dst and dst != did:
            out.append(("edge", hour, did, dst, "repost"))
    elif col == "app.bsky.feed.post":
        out.append(("count", hour, "posts"))
        parent = author_of(((rec.get("reply") or {}).get("parent") or {}).get("uri"))
        if parent:
            out.append(("count", hour, "replies"))
            if parent != did:
                out.append(("edge", hour, did, parent, "reply"))
        if rng.random() < post_sample:
            text = (rec.get("text") or "")[:500]
            tags = {f["tag"].lower() for facet in rec.get("facets") or [] for f in facet.get("features") or []
                    if f.get("$type") == "app.bsky.richtext.facet#tag" and f.get("tag")}
            tags |= {t.lower() for t in TAG.findall(text)}
            langs = ",".join((rec.get("langs") or [])[:3])
            out.append(("post", hour, did, langs, ",".join(sorted(tags))[:300], text))
    return out


class Writer:
    def __init__(self, con, accounts: Accounts):
        self.con, self.acc = con, accounts
        self.edges: Counter = Counter()
        self.counts: Counter = Counter()
        self.posts: list[tuple] = []
        self.total_edges = 0

    def add(self, records: list[tuple]) -> None:
        for r in records:
            if r[0] == "edge":
                self.edges[(r[1], r[2], r[3], r[4])] += 1
            elif r[0] == "count":
                self.counts[(r[1], r[2])] += 1
            else:
                self.posts.append(r[1:])

    def flush(self) -> None:
        a = self.acc.id
        with self.con:
            self.con.executemany(
                "INSERT INTO edges VALUES (?, ?, ?, ?, ?) ON CONFLICT(hour, src, dst, kind) DO UPDATE SET n = n + excluded.n",
                [(h, a(s), a(d), k, n) for (h, s, d, k), n in self.edges.items()])
            self.con.executemany("INSERT INTO posts VALUES (?, ?, ?, ?, ?)",
                                 [(h, a(did), langs, tags, text) for h, did, langs, tags, text in self.posts])
            for (hour, kind), n in self.counts.items():
                self.con.execute("INSERT OR IGNORE INTO events VALUES (?, 0, 0, 0, 0, 0)", (hour,))
                self.con.execute(f"UPDATE events SET {kind} = {kind} + ? WHERE hour = ?", (n, hour))
        self.total_edges += len(self.edges)
        self.edges.clear(), self.counts.clear(), self.posts.clear()


def save_cursor(con, cursor) -> None:
    if cursor:
        with con:
            con.execute("INSERT OR REPLACE INTO meta VALUES ('cursor', ?)", (str(cursor),))


async def run(seconds: float, like_sample: float, post_sample: float, seed: int | None) -> None:
    import certifi
    import websockets
    # python.org's macOS Python ships without root certificates; certifi supplies them
    tls = ssl.create_default_context(cafile=certifi.where())
    con = connect()
    writer = Writer(con, Accounts(con, salt()))
    rng = random.Random(seed)
    end = time.time() + seconds
    seen, last_flush, last_report = 0, time.time(), time.time()
    host, stalls = 0, 0
    saved = con.execute("SELECT v FROM meta WHERE k = 'cursor'").fetchone()
    # resume a stopped run without a gap (Jetstream keeps roughly a day of history)
    cursor = int(saved[0]) if saved and time.time() * 1e6 - int(saved[0]) < 20 * 3600e6 else None
    if cursor:
        print("Resuming from where the last run stopped.")
    with con:
        con.execute("INSERT OR IGNORE INTO meta VALUES ('like_sample', ?)", (str(like_sample),))
        con.execute("INSERT OR IGNORE INTO meta VALUES ('post_sample', ?)", (str(post_sample),))
    print(f"Collecting until {time.strftime('%H:%M', time.localtime(end))}. Ctrl+C stops and saves.")
    while time.time() < end:
        url = f"wss://{HOSTS[host]}{QUERY}" + (f"&cursor={cursor}" if cursor else "")
        got = 0
        try:
            async with websockets.connect(url, ssl=tls, max_size=2 ** 22, ping_interval=20, open_timeout=30) as ws:
                while time.time() < end:
                    event = json.loads(await asyncio.wait_for(ws.recv(), timeout=60))
                    cursor = event.get("time_us", cursor)
                    writer.add(parse(event, like_sample, post_sample, rng))
                    seen += 1
                    got += 1
                    if got == 1000:
                        stalls = 0
                    now = time.time()
                    if now - last_flush > FLUSH_SECONDS:
                        writer.flush()
                        save_cursor(con, cursor)
                        last_flush = now
                    if now - last_report > 60:
                        mins = (end - now) / 60
                        print(f"  {time.strftime('%H:%M')}  {seen:,} events · {writer.total_edges:,} edge rows · {mins:,.0f} min left")
                        last_report = now
        except (OSError, asyncio.TimeoutError, websockets.exceptions.WebSocketException) as e:
            writer.flush()
            save_cursor(con, cursor)
            stalls = stalls + 1 if got < 1000 else 0
            if stalls >= 2:
                host, stalls = (host + 1) % len(HOSTS), 0
                print(f"  {HOSTS[host - 1 if host else -1]} looks stalled; switching to {HOSTS[host]}")
            print(f"  connection lost ({type(e).__name__}); reconnecting from where it stopped in 5s")
            await asyncio.sleep(5)
    writer.flush()
    save_cursor(con, cursor)
    print(f"Done: {seen:,} events. Next: python -m bsky.analyze")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--hours", type=float, default=0)
    p.add_argument("--minutes", type=float, default=0)
    p.add_argument("--like-sample", type=float, default=0.25)
    p.add_argument("--post-sample", type=float, default=0.2)
    p.add_argument("--seed", type=int, default=None)
    a = p.parse_args()
    seconds = a.hours * 3600 + a.minutes * 60
    if seconds <= 0:
        p.error("say how long to collect, e.g. --minutes 5 or --hours 24")
    try:
        asyncio.run(run(seconds, a.like_sample, a.post_sample, a.seed))
    except KeyboardInterrupt:
        print("\nStopped. Everything up to the last few seconds is saved.")


if __name__ == "__main__":
    main()
