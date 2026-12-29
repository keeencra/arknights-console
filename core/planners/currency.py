"""Estimate a route to one affordable pack. Never credit a predicted drop."""

# Sanity and approximate certificates for ranking. See docs/LOCAL_FEATURES.md.
AP = {"AP-1": (10, 5), "AP-2": (15, 9), "AP-3": (20, 11), "AP-4": (25, 15), "AP-5": (30, 21)}


def choose(candidates, gap, runs, available=999):
    """Return just the next stage, allowing mixed routes within the daily quota.

    Only the first run is submitted. Do not assume future sanity regeneration.
    Subsequent decisions use the new shop balance. Keep the largest
    predicted return at each total sanity cost for this many runs.
    """
    if gap <= 0 or runs <= 0 or not candidates:
        return None
    rows = sorted(candidates, key=lambda r: (-r["gain"], r["cost"]))
    frontier = {0: (0, None)}
    best = None
    for n in range(1, runs + 1):
        following = {}
        for spent, (gain, first) in frontier.items():
            for i, row in enumerate(rows):
                cost = spent + row["cost"]
                if cost > available:
                    continue
                if best and best[0] == 0 and cost > best[1]:
                    continue
                received = gain + row["gain"]
                start = i if first is None else first
                rank = (max(0, gap - received), cost, n, start)
                if best is None or rank < best:
                    best = rank
                if received >= gap:
                    continue
                previous = following.get(cost)
                if not previous or (received, -start) > (previous[0], -previous[1]):
                    following[cost] = (received, start)
        if not following:
            break
        frontier = following
    return rows[best[-1]] if best else None
