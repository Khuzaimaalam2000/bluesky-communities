"""Find the communities in the collected interaction graph, label them, and measure how they move.

    python -m bsky.analyze                     # writes docs/data.json for the dashboard

Steps
1. Build one undirected, weighted graph: like = 1, repost = 2, reply = 3 (summed over the window).
2. Drop accounts with only one connection (k-core 2): they can't belong to any group.
3. Leiden community detection, then re-run with other seeds to measure how stable each group is.
4. Label every group by the hashtags and words its members use far more than Bluesky overall.
   A term is shown only if at least --k-anon distinct accounts in that group used it.
5. Hour by hour, measure each group's share of all active accounts. That gives each group's daily
   rhythm (when it is awake). Growth compares each clock hour with the same clock hour a day later,
   so it needs 36+ hours of data; a single day can't tell growth apart from time zones.

Only community-level numbers are written out: no handles, DIDs, hashes, post text or account ids.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import time
from collections import Counter, defaultdict
from pathlib import Path

import igraph as ig
import leidenalg as la
import numpy as np

from bsky.store import RAW

WEIGHT_SQL = "CASE kind WHEN 'like' THEN 1.0 WHEN 'repost' THEN 2.0 ELSE 3.0 END"
URL = re.compile(r"https?://\S+|www\.\S+|\S+\.\S+/\S*")
MENTION = re.compile(r"@[\w.\-:]+")
WORD = re.compile(r"[^\W\d_][\w'’]{2,24}", re.UNICODE)
STOP = set("""the and for that this with you are was have not but just all can what your they
his her she him from out get like about one will has more when there their who been would
its it's i'm don't dont it’s i’m don’t can't cant im youre you're our some them than then
also only into over very even really here how why because being were did does doing done
any could should still much many now new way make made know think see going want well good
time today day people thing things got back first last year years let let's lol yes yeah
said say says too where which while after before every other off may might never always
these those own same such each both again ever down most need right post posts bluesky
http https www com via amp que los las por para una con del como pero esta este más mas
und der die das ist nicht ich ein eine mit von auf für les des est une pas pour dans qui
sur avec plus son mais""".split())


def tokens(text: str) -> set[str]:
    text = MENTION.sub(" ", URL.sub(" ", text.lower()))
    return {w.strip("'’") for w in WORD.findall(text)} - STOP


def load_graph(con: sqlite3.Connection, min_core: int = 2):
    rows = con.execute(f"""SELECT MIN(src, dst) AS a, MAX(src, dst) AS b, SUM(n * {WEIGHT_SQL}) AS w
                           FROM edges WHERE src != dst GROUP BY a, b""").fetchall()
    if not rows:
        raise SystemExit("No interactions collected yet. Run: python -m bsky.collect --minutes 5")
    arr = np.asarray(rows, dtype=np.float64)
    ids, inv = np.unique(arr[:, :2].astype(np.int64).ravel(), return_inverse=True)
    g = ig.Graph(n=len(ids), edges=inv.reshape(-1, 2).tolist())
    g.es["weight"] = arr[:, 2].tolist()
    keep = np.flatnonzero(np.asarray(g.coreness()) >= min_core)
    return g.induced_subgraph(keep.tolist()), ids[keep]


def leiden(g: ig.Graph, seed: int, resolution: float) -> np.ndarray:
    part = la.find_partition(g, la.RBConfigurationVertexPartition, weights="weight",
                             resolution_parameter=resolution, seed=seed, n_iterations=3)
    return np.asarray(part.membership)          # communities numbered largest first


def best_jaccard(ref: np.ndarray, other: np.ndarray, groups: range) -> np.ndarray:
    """For each group in ref, the Jaccard overlap with its closest match in another partition."""
    key = ref.astype(np.int64) * (other.max() + 1) + other
    pairs, counts = np.unique(key, return_counts=True)
    a, b = pairs // (other.max() + 1), pairs % (other.max() + 1)
    size_a, size_b = np.bincount(ref), np.bincount(other)
    jac = counts / (size_a[a] + size_b[b] - counts)
    best = np.zeros(len(groups))
    for i, c in enumerate(groups):
        m = a == c
        best[i] = jac[m].max() if m.any() else 0
    return best


LANG_NAMES = {"en": "English", "ja": "Japanese", "de": "German", "es": "Spanish", "pt": "Portuguese",
              "fr": "French", "ko": "Korean", "nl": "Dutch", "sv": "Swedish", "nb": "Norwegian", "no": "Norwegian",
              "da": "Danish", "fi": "Finnish", "it": "Italian", "pl": "Polish", "tr": "Turkish", "ru": "Russian",
              "uk": "Ukrainian", "zh": "Chinese", "ca": "Catalan", "cs": "Czech", "el": "Greek", "ar": "Arabic",
              "fa": "Persian", "he": "Hebrew", "hi": "Hindi", "id": "Indonesian", "th": "Thai", "vi": "Vietnamese"}

# Explicit terms are never shown. A community whose top terms are mostly explicit is labelled
# "Adult content" with its terms hidden, so the dashboard stays safe to share.
ADULT = set("""nsfw porn porno nude nudes naked boobs tits pussy cock dick cum goon gooning hole horny sexy
bigdick twink gaybear gayporn nsfwsky ass anal fetish kink onlyfans hentai abdl diaper diapers yiff
섹블 섹트 능욕 암캐 변녀 초대남 네토 유부녀 부커만남 섹스 裏垢女子 裏垢 エロ""".split())
GENERIC_SHARE = 0.08
ADULT_PARTS = ("nsfw", "porn", "hentai", "onlyfans", "섹")


# Slurs are never shown either, whatever community uses them.
SLURS = set("""nigga niggas nigger niggers faggot faggots fag fags retard retards tranny trannies chink chinks
spic spics kike kikes""".split())


def is_adult(term: str) -> bool:
    return term in ADULT or any(p in term for p in ADULT_PARTS)


def hidden(term: str) -> bool:
    return is_adult(term) or term in SLURS


def label_terms(con, members: dict[int, int], n_groups: int, k_anon: int):
    """Distinctive hashtags, words and languages per group, counted in distinct accounts.

    Each group is compared with Bluesky in its own main language (a German group against German
    Bluesky), so labels pick out topics instead of that language's everyday words."""
    tag_c = [Counter() for _ in range(n_groups)]
    word_c = [Counter() for _ in range(n_groups)]
    lang_c = [Counter() for _ in range(n_groups)]
    posters = [0] * n_groups
    bg = {"*": [Counter(), Counter(), 0]}                  # language -> [tags, words, posters]

    def flush(author, tags, words, langs):
        lang = langs.most_common(1)[0][0] if langs else None
        for key in ("*", lang) if lang else ("*",):
            b = bg.setdefault(key, [Counter(), Counter(), 0])
            b[0].update(tags), b[1].update(words)
            b[2] += 1
        c = members.get(author)
        if c is not None and 0 <= c < n_groups:
            posters[c] += 1
            tag_c[c].update(tags), word_c[c].update(words)
            if lang:
                lang_c[c][lang] += 1

    current, tags, words, langs = None, set(), set(), Counter()
    for author, lang, tag, text in con.execute("SELECT author, langs, tags, text FROM posts ORDER BY author"):
        if author != current:
            if current is not None:
                flush(current, tags, words, langs)
            current, tags, words, langs = author, set(), set(), Counter()
        tags.update(t for t in (tag or "").split(",") if t)
        words.update(tokens(text or ""))
        langs.update(l.split("-")[0].lower() for l in (lang or "").split(",") if l)
    if current is not None:
        flush(current, tags, words, langs)

    def top(counter, overall, n_bg, n_in, n):
        scored = []
        for term, k in counter.items():
            if k < k_anon:
                continue
            lift = ((k + 0.5) / (n_in + 1)) / ((overall[term] + 0.5) / (n_bg + 1))
            if lift >= 1.5:
                scored.append((k * math.log(lift), term, k, lift))
        scored.sort(reverse=True)
        return [{"term": t, "accounts": k, "lift": round(l, 1)} for _, t, k, l in scored[:n]]

    out = []
    for c in range(n_groups):
        n_lang = sum(lang_c[c].values())
        shares = [(l, k / n_lang) for l, k in lang_c[c].most_common()] if n_lang else []
        main, names = None, []
        if shares and shares[0][1] >= 0.6:
            main, names = shares[0][0], [shares[0][0]]
        else:                                   # a mixed group, e.g. Swedish and Norwegian with some English
            other = [(l, s) for l, s in shares if l != "en"]
            if other and other[0][1] >= 0.3:
                main, names = other[0][0], [l for l, s in other if s >= 0.15][:2]
        # compare with the group's own language, unless the group is most of that language
        key = main if main in bg and posters[c] < 0.7 * bg[main][2] else "*"
        tags_, words_ = top(tag_c[c], bg[key][0], bg[key][2], posters[c], 12), top(word_c[c], bg[key][1], bg[key][2], posters[c], 60)
        # drop everyday words: anything used by 8%+ of all posters writing in that language
        lang_bg = bg.get(main) or bg["*"]
        words_ = [w for w in words_ if lang_bg[1][w["term"]] < GENERIC_SHARE * lang_bg[2]][:14]
        if key == "*" and main is not None and main != "en":
            words_ = []        # the group is most of its language: its "distinctive" words are just that language
        explicit = sum(is_adult(t["term"]) for t in (tags_[:8] + words_[:10]))
        out.append({
            "posters": posters[c],
            "adult": explicit >= 3,
            "main_lang": " & ".join(LANG_NAMES.get(l, l) for l in names) or None,
            "tags": [] if explicit >= 3 else [t for t in tags_ if not hidden(t["term"])][:8],
            "words": [] if explicit >= 3 else [w for w in words_ if not hidden(w["term"])][:10],
            "langs": [{"lang": l, "share": round(k / n_lang, 3)} for l, k in lang_c[c].most_common(3)
                      if k >= k_anon] if n_lang else [],
        })
    return out


def make_label(info: dict) -> str:
    lang = info.get("main_lang")
    prefix = f"{lang}-language" if lang and lang != "English" else ""
    if info.get("adult"):
        return "Adult content" + (f" ({lang})" if lang and lang != "English" else "")
    tags = [t["term"] for t in info["tags"][:2]]
    words = [w["term"] for w in info["words"] if w["term"] not in {t["term"] for t in info["tags"]}][:2]
    parts = ["#" + t for t in tags] + words
    topic = " · ".join(parts[:2 if prefix else 3])
    return (f"{prefix}: {topic}" if prefix and topic else prefix or topic) or "unlabelled"


def clock_profile(series: list[dict]) -> list:
    """Mean share for each UTC hour of the day (None where the window has no full hour)."""
    by = [[] for _ in range(24)]
    for p in series:
        by[p["h"] % 24].append(p["share"])
    return [round(float(np.mean(v)), 6) if v else None for v in by]


def day_over_day(series: list[dict]):
    """Growth that a daily rhythm can't fake: compare each clock hour with the same clock hour a day
    or more later. Needs at least 12 clock hours seen on two different days, i.e. about 36+ hours."""
    by = defaultdict(list)
    for p in series:
        by[p["h"] % 24].append(p)
    ratios = [math.log(v[-1]["share"] / v[0]["share"]) for v in by.values()
              if len(v) >= 2 and v[-1]["h"] - v[0]["h"] >= 24 and v[0]["share"] > 0 and v[-1]["share"] > 0]
    return round(math.exp(float(np.mean(ratios))) - 1, 3) if len(ratios) >= 12 else None


def full_hours(con) -> list[int]:
    rows = con.execute("SELECT hour, posts + likes + reposts FROM events ORDER BY hour").fetchall()
    if not rows:
        return []
    med = float(np.median([n for _, n in rows]))
    return [h for h, n in rows if n >= 0.5 * med]          # drop the partial first/last hour


def analyze(raw: Path = RAW, out: Path = Path("docs/data.json"), resolution: float = 1.0,
            min_size: int = 100, max_groups: int = 20, k_anon: int = 10, seeds: int = 5) -> dict:
    t0 = time.time()
    con = sqlite3.connect(raw / "events.db")
    g, ids = load_graph(con)
    print(f"Graph: {g.vcount():,} accounts, {g.ecount():,} links (after dropping single-link accounts)")

    cache = raw / "partition.npz"
    key = np.array([g.vcount(), g.ecount(), float(ids.sum()), resolution, seeds], dtype=np.float64)
    if cache.exists() and np.array_equal(np.load(cache)["key"], key):
        saved = np.load(cache)
        ref, alts = saved["ref"], list(saved["alts"])
        print("Reusing the saved Leiden runs (same graph and settings)")
    else:
        ref = leiden(g, 0, resolution)
        alts = [leiden(g, s, resolution) for s in range(1, seeds)]
        np.savez_compressed(cache, key=key, ref=ref, alts=np.array(alts) if alts else np.zeros((0, len(ref)), dtype=int))
    sizes = np.bincount(ref)
    n_groups = int(min(max_groups, (sizes >= min_size).sum()))
    if n_groups == 0:
        raise SystemExit(f"No community has {min_size}+ accounts yet; collect longer or lower --min-size.")
    groups = range(n_groups)
    print(f"Leiden: {len(sizes):,} communities, {n_groups} with {min_size}+ accounts ({time.time()-t0:.0f}s)")

    stab, nmis = [], []
    for alt in alts:
        stab.append(best_jaccard(ref, alt, groups))
        nmis.append(ig.compare_communities(ref.tolist(), alt.tolist(), method="nmi"))
    stability = np.mean(stab, axis=0) if stab else np.ones(n_groups)

    # membership table for the hourly queries (reported groups keep their number; the rest are -1)
    member_c = np.where(ref < n_groups, ref, -1)
    members = {int(i): int(c) for i, c in zip(ids, member_c)}
    con.execute("CREATE TEMP TABLE memb (id INTEGER PRIMARY KEY, c INTEGER)")
    con.executemany("INSERT INTO memb VALUES (?, ?)", members.items())

    hours = full_hours(con)
    hour_set = set(hours)
    active_total = dict(con.execute("SELECT hour, COUNT(DISTINCT src) FROM edges GROUP BY hour").fetchall())
    active = {(h, c): n for h, c, n in con.execute(
        """SELECT e.hour, m.c, COUNT(DISTINCT e.src) FROM edges e JOIN memb m ON m.id = e.src
           WHERE m.c >= 0 GROUP BY e.hour, m.c""")}

    # interaction matrix between groups (-1 = small groups, -2 = accounts outside the core graph)
    mix = Counter()
    for a, b, n in con.execute(
            """SELECT COALESCE(m1.c, -2), COALESCE(m2.c, -2), SUM(e.n) FROM edges e
               LEFT JOIN memb m1 ON m1.id = e.src LEFT JOIN memb m2 ON m2.id = e.dst GROUP BY 1, 2"""):
        mix[(a, b)] = n

    labels = label_terms(con, members, n_groups, k_anon)
    communities = []
    for c in groups:
        series = [{"h": h, "active": active.get((h, c), 0),
                   "share": active.get((h, c), 0) / active_total[h] if active_total.get(h) else 0}
                  for h in hours]
        shares = np.array([p["share"] for p in series])
        clock = clock_profile(series)
        seen = [v for v in clock if v]
        peak = int(np.nanargmax([v if v is not None else np.nan for v in clock])) if seen else None
        swing = round(max(seen) / min(seen), 2) if seen and min(seen) > 0 else None
        growth = day_over_day(series)
        inside = mix[(c, c)]
        touching = sum(n for (a, b), n in mix.items() if a == c or b == c)
        communities.append({
            "id": c, "size": int(sizes[c]), "label": make_label(labels[c]), **labels[c],
            "insularity": round(inside / touching, 3) if touching else 0,
            "stability": round(float(stability[c]), 3), "growth": growth, "peak_hour": peak, "swing": swing, "clock": clock,
            "hourly": [{"h": p["h"], "share": round(p["share"], 5), "active": p["active"]} for p in series],
        })

    links = [{"a": a, "b": b, "n": mix[(a, b)] + mix[(b, a)]}
             for a in groups for b in groups if a < b and mix[(a, b)] + mix[(b, a)] > 0]
    totals = con.execute("SELECT SUM(posts), SUM(likes), SUM(reposts), SUM(replies), SUM(likes_kept) FROM events").fetchone()
    meta = dict(con.execute("SELECT k, v FROM meta").fetchall())
    data = {
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "window": {"start": hours[0] if hours else None, "end": hours[-1] if hours else None, "hours": len(hours)},
        "totals": {"posts": totals[0] or 0, "likes": totals[1] or 0, "reposts": totals[2] or 0,
                   "replies": totals[3] or 0, "like_sample": float(meta.get("like_sample", 1)),
                   "accounts_seen": con.execute("SELECT COUNT(*) FROM accounts").fetchone()[0],
                   "graph_accounts": g.vcount(), "graph_links": g.ecount(),
                   "communities_found": int(len(sizes)),
                   "covered": round(float(sizes[:n_groups].sum() / g.vcount()), 3)},
        "method": {"resolution": resolution, "min_size": min_size, "k_anon": k_anon, "seeds": seeds,
                   "nmi_mean": round(float(np.mean(nmis)), 3) if nmis else None,
                   "growth_ready": any(c["growth"] is not None for c in communities)},
        "communities": communities,
        "links": links,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1))
    print(f"Wrote {out} ({time.time()-t0:.0f}s). Open docs/index.html via: python -m http.server -d docs")
    return data


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--resolution", type=float, default=1.0, help="higher = more, smaller communities")
    p.add_argument("--min-size", type=int, default=100)
    p.add_argument("--max-groups", type=int, default=20)
    p.add_argument("--k-anon", type=int, default=10, help="min distinct accounts behind any shown term")
    p.add_argument("--seeds", type=int, default=5)
    a = p.parse_args()
    analyze(resolution=a.resolution, min_size=a.min_size, max_groups=a.max_groups, k_anon=a.k_anon, seeds=a.seeds)


if __name__ == "__main__":
    main()
