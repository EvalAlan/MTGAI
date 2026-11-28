"""Draw odds (hypergeometric) for land drops, opening hands and recommended land counts."""
from __future__ import annotations

from math import comb


def at_least(pop: int, hits: int, draws: int, need: int) -> float:
    """Chance (0-1) of at least `need` hits when drawing `draws` cards from `pop` cards holding `hits` hits."""
    draws = max(0, min(draws, pop))
    if need <= 0:
        return 1.0
    if pop <= 0 or hits <= 0 or need > draws:
        return 0.0
    total = comb(pop, draws)
    miss = sum(comb(hits, k) * comb(pop - hits, draws - k) for k in range(0, min(need, hits + 1)))
    return max(0.0, 1 - miss / total)


def between(pop: int, hits: int, draws: int, lo: int, hi: int) -> float:
    """Chance (0-1) of lo..hi hits in `draws` cards."""
    draws = max(0, min(draws, pop))
    total = comb(pop, draws) if pop else 1
    return sum(comb(hits, k) * comb(pop - hits, draws - k) for k in range(lo, min(hi, hits, draws) + 1)) / total


def recommended_lands(size: int, avg_mv: float) -> int | None:
    """Frank Karsten's land count (60 cards: 19.59 + 1.90 x average mana value), scaled for 40-card decks.
    Cheap card draw and ramp let you play a land or so fewer. None for 100-card singleton decks."""
    if size not in (40, 60) or not avg_mv:
        return None
    n = 19.59 + 1.90 * avg_mv
    return round(n * size / 60)


def land_odds(size: int, lands: int) -> dict:
    """Opening hand and land-drop odds (%) for a deck. Turn N on the play sees 7 + N - 1 cards; on the draw 7 + N."""
    pct = lambda x: round(100 * x)
    return {"open_2_5": pct(between(size, lands, 7, 2, 5)),
            "t3_play": pct(at_least(size, lands, 9, 3)), "t3_draw": pct(at_least(size, lands, 10, 3)),
            "t4_play": pct(at_least(size, lands, 10, 4)), "t4_draw": pct(at_least(size, lands, 11, 4))}


def mana_advice(size: int, lands: int, avg_mv: float) -> dict | None:
    if size < 30 or not lands:
        return None
    target = 60 if 55 <= size <= 65 else 40 if 38 <= size <= 45 else 0  # unfinished decks round to the usual size
    rec = recommended_lands(target, avg_mv)
    return {"lands": lands, "recommended": rec, **land_odds(size, lands)}


def keep_odds(hand_lands: int, lib_size: int, lib_lands: int) -> dict:
    """For a mulligan decision: chance (%) to hit the 3rd and 4th land drop on time, from this hand."""
    pct = lambda x: round(100 * x)
    out = {}
    for t, need in ((3, 3), (4, 4)):
        miss = max(0, need - hand_lands)
        out[f"t{t}_play"] = pct(at_least(lib_size, lib_lands, t - 1, miss))
        out[f"t{t}_draw"] = pct(at_least(lib_size, lib_lands, t, miss))
    return out
