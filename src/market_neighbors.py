"""Read-only market search across scanner candidates.

The source is chosen by the investigator. A high rank suggests which account
to inspect next and says nothing about who controls it. Never chain ranks.
"""

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime

from src.not_wallets import ADDRESS

MAX_MARKETS = 8
NEIGHBORS = 20
MIN_SHARED = 3


@dataclass(frozen=True)
class Profile:
    wallet: str
    markets: frozenset[str]
    scanned: datetime
    client: str | None
    client_ms: int | None


def profile(row, client, cutoff):
    """Recover the candidate set independently of the original target."""
    wallet = str(row.get("wallet", "")).lower()
    history = row.get("score_history")
    if not ADDRESS.fullmatch(wallet) or not isinstance(history, list) or not history:
        return None
    try:
        scanned = datetime.fromisoformat(history[-1]["scan_time"])
        last = datetime.fromisoformat(row.get("last_scored") or row.get("last_seen"))
        if scanned != last or scanned.tzinfo is None or scanned > cutoff:
            return None
    except (KeyError, ValueError, TypeError):
        return None
    overlap = (row.get("latest_evidence") or {}).get("asset_overlap") or {}
    shared, extra = overlap.get("overlap"), overlap.get("candidate_only")
    if not isinstance(shared, list) or not isinstance(extra, list):
        return None
    symbols = shared + extra
    if not symbols or not all(isinstance(c, str) and c.strip() for c in symbols):
        return None
    label, stamp = client.get("lab"), client.get("t")
    if (
        not isinstance(label, str) or label in ("", "unmeasured")
        or type(stamp) is not int or not 0 < stamp <= cutoff.timestamp() * 1000
    ):
        label, stamp = None, None
    return Profile(wallet, frozenset(symbols), scanned, label, stamp)


def _popular(counts, held):
    return sorted((c for c in counts if c not in held), key=lambda c: (-counts[c], c))[:MAX_MARKETS]


class MarketIndex:
    """Binary market vectors weighted by square root of inverse document frequency."""

    def __init__(self, rows):
        self.profiles = {}
        self.postings = defaultdict(list)
        for row in rows:
            if row.wallet in self.profiles:
                raise ValueError("duplicate profile")
            self.profiles[row.wallet] = row
            for coin in row.markets:
                self.postings[coin].append(row.wallet)
        n = len(self.profiles)
        self.counts = {c: len(ids) for c, ids in self.postings.items()}
        self.weights = {c: math.log((n + 1) / (df + 1)) for c, df in self.counts.items()}
        self.mass = {w: math.fsum(self.weights[c] for c in row.markets)
                     for w, row in self.profiles.items()}

    def _scores(self, seed):
        own = self.profiles[seed].markets
        counts = Counter(w for c in own for w in self.postings[c] if w != seed)
        scores = {}
        for w, count in counts.items():
            other = self.profiles[w].markets
            norm = math.sqrt(self.mass[seed] * self.mass[w])
            # One shared market must never determine a review slot on its own.
            if count < MIN_SHARED or not norm:
                continue
            value = math.fsum(self.weights[c] for c in own & other) / norm
            if value > 0:
                scores[w] = round(value, 12)
        return scores

    def _matched(self, seed, size):
        label = self.profiles[seed].client
        if not label:
            return []
        return [w for w, p in self.profiles.items() if w != seed and p.client == label
                and size <= 2 * len(p.markets) and len(p.markets) <= 2 * size]

    def nominate(self, seeds, eligible):
        """One unique best peer per source, with equal gates for both metrics.

        No expansion through the result set. A tied first place abstains.
        """
        result = {"weighted": {}, "jaccard": {}}
        available = set(eligible) - set(seeds)
        for seed in seeds:
            if seed not in self.profiles:
                continue
            own = self.profiles[seed].markets
            weighted = {w: s for w, s in self._scores(seed).items() if w in available}
            if not weighted:
                continue
            plain = {w: len(own & self.profiles[w].markets) / len(own | self.profiles[w].markets)
                     for w in weighted}
            for name, scores in (("weighted", weighted), ("jaccard", plain)):
                best = max(scores.values())
                winners = [w for w, score in scores.items() if score == best]
                if len(winners) == 1:
                    result[name][seed] = winners[0]
        return result

    def comparison(self, seed, probe):
        """Place the nominated pair against broad and matched populations, counting all ties."""
        if seed == probe or seed not in self.profiles or probe not in self.profiles:
            return {"status": "missing_or_identical_profile"}
        a, b = self.profiles[seed], self.profiles[probe]
        scores = self._scores(seed)

        def ranks(peers):
            overlap = len(a.markets & b.markets) / len(a.markets | b.markets)
            return {
                "peers": len(peers),
                "rank": (sum(scores.get(w, 0) >= scores[probe] for w in peers)
                         if probe in scores else None),
                "jaccard_rank": sum(
                    len(a.markets & self.profiles[w].markets) / len(a.markets | self.profiles[w].markets)
                    >= overlap for w in peers
                ),
            }

        all_peers = [w for w in self.profiles if w != seed]
        matched = self._matched(seed, len(b.markets))
        return {
            "seed": seed, "probe": probe,
            "scanned": [p.scanned.isoformat() for p in (a, b)],
            "client": [p.client for p in (a, b)],
            "client_ms": [p.client_ms for p in (a, b)],
            "breadth": [len(p.markets) for p in (a, b)],
            "shared": {c: self.counts[c] for c in sorted(a.markets & b.markets)},
            "all": ranks(all_peers),
            "matched": ranks(matched) if probe in matched else None,
        }

    def search(self, seed, *, limit=10):
        """Rank a single source wallet and nominate markets outside its observed set."""
        source = self.profiles[seed]
        scores = self._scores(seed)
        ranked = sorted(scores, key=lambda w: (-scores[w], w))
        probes = Counter()
        # Split a neighbor's contribution across its unseen markets to avoid
        # letting one account active in hundreds of markets decide the list.
        for w in ranked[:NEIGHBORS]:
            extra = self.profiles[w].markets - source.markets
            for c in extra:
                probes[c] += scores[w] / len(extra)
        matched = self._matched(seed, len(source.markets))
        controls = Counter(c for w in matched for c in self.profiles[w].markets)
        leads = []
        for w in ranked[:limit]:
            p = self.profiles[w]
            leads.append({
                "wallet": w, "scanned": p.scanned.isoformat(), "client": p.client,
                "client_ms": p.client_ms, "breadth": len(p.markets),
                "shared": {c: self.counts[c] for c in sorted(source.markets & p.markets)},
                "rank": sum(s >= scores[w] for s in scores.values()),
                "cosine": round(scores[w], 5),
            })
        return {
            "seed": seed, "scanned": source.scanned.isoformat(), "client": source.client,
            "breadth": len(source.markets), "eligible": len(ranked), "neighbors": leads,
            "markets": {
                "weighted": _popular(probes, source.markets),
                "popular": _popular(self.counts, source.markets),
                "matched": _popular(controls, source.markets),
            },
        }
