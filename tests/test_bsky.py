import json
import random

from bsky.analyze import analyze, tokens
from bsky.collect import Writer, author_of, parse
from bsky.store import Accounts, connect, salt

HOUR_US = 3_600_000_000


def like(did, target, hour=0):
    return {"kind": "commit", "did": did, "time_us": hour * HOUR_US,
            "commit": {"operation": "create", "collection": "app.bsky.feed.like",
                       "record": {"subject": {"uri": f"at://{target}/app.bsky.feed.post/1"}}}}


def post(did, text, hour=0, reply_to=None, tags=()):
    rec = {"text": text, "langs": ["en"],
           "facets": [{"features": [{"$type": "app.bsky.richtext.facet#tag", "tag": t}]} for t in tags]}
    if reply_to:
        rec["reply"] = {"parent": {"uri": f"at://{reply_to}/app.bsky.feed.post/9"}}
    return {"kind": "commit", "did": did, "time_us": hour * HOUR_US,
            "commit": {"operation": "create", "collection": "app.bsky.feed.post", "record": rec}}


def test_author_of():
    assert author_of("at://did:plc:abc/app.bsky.feed.post/xyz") == "did:plc:abc"
    assert author_of("https://example.com") is None and author_of(None) is None


def test_parse_like_reply_and_ignores():
    rng = random.Random(0)
    recs = parse(like("did:plc:a", "did:plc:b", 5), 1.0, 0.0, rng)
    assert ("edge", 5, "did:plc:a", "did:plc:b", "like") in recs
    assert not [r for r in parse(like("did:plc:a", "did:plc:a"), 1.0, 0, rng) if r[0] == "edge"]  # self-like
    recs = parse(post("did:plc:a", "hi #Rust", reply_to="did:plc:c", tags=["Rust"]), 1.0, 1.0, rng)
    assert ("edge", 0, "did:plc:a", "did:plc:c", "reply") in recs
    assert [r for r in recs if r[0] == "post"][0][4] == "rust"
    delete = like("did:plc:a", "did:plc:b"); delete["commit"]["operation"] = "delete"
    assert parse(delete, 1.0, 1.0, rng) == []
    assert parse({"kind": "identity", "did": "did:plc:a"}, 1.0, 1.0, rng) == []


def test_accounts_are_salted_and_stable(tmp_path):
    con = connect(tmp_path)
    acc = Accounts(con, salt(tmp_path))
    assert acc.id("did:plc:a") == acc.id("did:plc:a") != acc.id("did:plc:b")
    stored = [h for (h,) in con.execute("SELECT h FROM accounts")]
    assert all("did" not in h for h in stored)
    other = Accounts(connect(tmp_path / "x"), salt(tmp_path / "x"))
    other.id("did:plc:a")


def test_tokens_drop_urls_mentions_stopwords():
    assert tokens("Check https://x.com/a and @bob.bsky.social the Sourdough!") == {"check", "sourdough"}


def build_synthetic(tmp_path, groups=4, size=60, hours=48, seed=1):
    """Planted communities: dense inside, sparse across. Group 0 gets busier over time."""
    rng = random.Random(seed)
    con = connect(tmp_path)
    w = Writer(con, Accounts(con, salt(tmp_path)))
    topics = ["sourdough", "rustlang", "birding", "formula1"]
    for h in range(hours):
        for gi in range(groups):
            members = [f"did:plc:g{gi}u{i}" for i in range(size)]
            active = members if gi != 0 else members[: max(10, int(size * (0.3 + 0.7 * h / hours)))]
            for u in active:
                for _ in range(4):
                    w.add(parse(like(u, rng.choice(members), h), 1.0, 0, rng))
                if rng.random() < 0.05:
                    other = f"did:plc:g{(gi + 1) % groups}u{rng.randrange(size)}"
                    w.add(parse(like(u, other, h), 1.0, 0, rng))
                if h == 0:
                    w.add(parse(post(u, f"love {topics[gi]} talk", h, tags=[topics[gi]]), 1.0, 1.0, rng))
        # a filler of unrelated accounts so every hour has the same event volume
        for i in range(40):
            w.add(parse(like(f"did:plc:x{i}", f"did:plc:y{i}", h), 1.0, 0, rng))
    # a hashtag used by only two accounts must never be shown
    for u in ("did:plc:g1u1", "did:plc:g1u2"):
        w.add(parse(post(u, "secret", 0, tags=["mysecretclub"]), 1.0, 1.0, rng))
    w.flush()
    return con


def test_end_to_end_finds_groups_labels_growth_and_stays_private(tmp_path):
    build_synthetic(tmp_path)
    out = tmp_path / "data.json"
    data = analyze(raw=tmp_path, out=out, min_size=20, k_anon=10, seeds=3)
    comms = data["communities"]
    assert len(comms) == 4
    assert all(abs(c["size"] - 60) <= 6 for c in comms)
    tags = {c["tags"][0]["term"] for c in comms}
    assert tags == {"sourdough", "rustlang", "birding", "formula1"}
    grower = next(c for c in comms if c["tags"][0]["term"] == "sourdough")
    assert grower["growth"] == max(c["growth"] for c in comms) and grower["growth"] > 0.3
    assert all(len(c["clock"]) == 24 for c in comms)
    assert all(c["stability"] > 0.9 for c in comms)
    text = out.read_text()
    assert "mysecretclub" not in text and "did:" not in text and "secret" not in text
    raw_hashes = [h for (h,) in connect(tmp_path).execute("SELECT h FROM accounts")]
    assert not any(h in text for h in raw_hashes)
    json.loads(text)


def test_one_day_gives_rhythm_but_no_growth(tmp_path):
    build_synthetic(tmp_path, hours=20)
    data = analyze(raw=tmp_path, out=tmp_path / "d.json", min_size=20, seeds=1)
    assert all(c["growth"] is None for c in data["communities"]) and not data["method"]["growth_ready"]
    assert all(c["peak_hour"] is not None for c in data["communities"])


def test_cache_reused(tmp_path, capsys):
    build_synthetic(tmp_path, hours=8)
    analyze(raw=tmp_path, out=tmp_path / "d.json", min_size=20, seeds=2)
    analyze(raw=tmp_path, out=tmp_path / "d.json", min_size=20, seeds=2)
    assert "Reusing the saved Leiden runs" in capsys.readouterr().out


def test_adult_terms_hidden_and_small_groups_not_counted():
    from bsky.analyze import is_adult, make_label
    from bsky.analyze import hidden
    assert hidden("nigga") and not hidden("birthday")
    assert is_adult("ffxivnsfw") and is_adult("porn") and not is_adult("gay") and not is_adult("art")
    assert make_label({"adult": True, "main_lang": "Korean", "tags": [], "words": []}) == "Adult content (Korean)"
    assert make_label({"main_lang": "German", "tags": [{"term": "merz"}], "words": [{"term": "afd"}]}) == "German-language: #merz · afd"


def test_labels_use_language_background_and_skip_small_groups(tmp_path):
    from bsky.analyze import label_terms
    con = connect(tmp_path)
    rows = []
    for i in range(40):        # group 0: German speakers talking about Merz; the rest of German Bluesky doesn't
        rows.append((0, i, "de", "", "aber auch merz heute"))
    for i in range(40, 1040):  # other German accounts: everyday words only
        rows.append((0, i, "de", "", "aber auch heute"))
    for i in range(1040, 1100):  # accounts in small groups (-1) must not land in any reported group
        rows.append((0, i, "en", "smallgrouptag", "hello"))
    for i in range(1100, 1500):
        rows.append((0, i, "en", "", "hello world"))
    con.executemany("INSERT INTO posts VALUES (?, ?, ?, ?, ?)", rows)
    members = {i: 0 for i in range(40)} | {i: -1 for i in range(1040, 1100)}
    info = label_terms(con, members, 1, k_anon=10)[0]
    assert info["posters"] == 40 and info["main_lang"] == "German"
    assert [w["term"] for w in info["words"]] == ["merz"] and info["tags"] == []
