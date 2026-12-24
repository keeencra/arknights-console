"""Separate known inventory from hypothetical ticket and stone conversions."""


def estimate_pulls(lookup: dict[str, int], extra_tickets: int = 0) -> dict[str, int | None]:
    orundum = lookup.get("4003")
    originite = lookup.get("4002")
    single_tickets = lookup.get("7003", 0)
    ten_tickets = lookup.get("7004", 0)

    tickets = single_tickets + ten_tickets * 10
    base = None if orundum is None else orundum // 600 + tickets
    scenario = (
        None
        if orundum is None or originite is None
        else ((orundum + originite * 180) // 600 + tickets + extra_tickets)
    )
    return {
        "orundum": orundum,
        "originite_prime": originite,
        "tickets": tickets + extra_tickets,
        "known_tickets": tickets,
        "available": base,
        "pulls_without_op": None if base is None else base + extra_tickets,
        "pulls_with_op": scenario,
    }
