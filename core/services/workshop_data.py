"""Offline workshop formulas and the active operator's effects per operation.

Percentages here are planning estimates. No probability is an inventory credit.
The caller must independently verify the worker, mood and displayed fee.
"""

from core.planners.training import catalog
from core.services.items import ITEMS, MATERIAL_IDS

# CN building_data.json, workshopFormulas / F_EVOLVE, blob
# 74a1985bd6d7f619f3c832d8c7c9716b4cb121f8. All recipes of a tier share the
# same cost, AP cost (360000 per point), 10% base rate and extraOutcomeGroup.
# The weights refer to the output conditional on a successful by-product roll.
_WEIGHTS = {
    2: {
        "30011": 15, "30021": 10, "30031": 10, "30041": 8, "30051": 8, "30061": 6,
    },
    3: {
        "30012": 15, "30022": 10, "30032": 10, "30042": 8, "30052": 8, "30062": 6,
    },
    4: {
        "30013": 50, "30023": 42, "30033": 42, "30043": 36, "30053": 36, "30063": 25,
        "30073": 42, "30083": 36, "30093": 31, "30103": 25, "31013": 31, "31023": 36,
        "31033": 36, "31043": 31, "31053": 31, "31063": 28, "31073": 28, "31083": 25,
        "31093": 31, "31103": 28, "31113": 31,
    },
    5: {
        "30014": 71, "30024": 53, "30034": 53, "30044": 47, "30054": 47, "30064": 35,
        "30074": 61, "30084": 53, "30094": 53, "30104": 47, "31014": 61, "31024": 53,
        "31034": 47, "31044": 53, "31054": 53, "31064": 57, "31074": 53, "31084": 50,
        "31094": 57, "31104": 57, "31114": 53,
    },
}
# The T2-T4 products are exactly the next tier's possible by-products.
_PRODUCTS = {k: tier - 1 for tier in (3, 4, 5) for k in _WEIGHTS[tier]}
_PRODUCTS.update(dict.fromkeys(("30115", "30125", "30135", "30145", "30155", "30165"), 5))

# Skill variants with efficiency=0 in the compact catalog must be resolved
# by their exact skill ID, recipe and original mood cost, never by operator name.
_TARGETS = {
    "000": (90, {"30062", "30063", "30064"}),
    "020": (90, {"30042", "30043", "30044"}),
    "021": (90, {"30043"}),
    "030": (90, {"30032", "30033", "30034"}),
    "050": (90, {"30012", "30013", "30014"}),
    "060": (80, {"30052", "30053", "30054"}),
    "070": (80, {"31034", "30145"}),
    "080": (90, {"31094", "30165"}),
    "111": (100, {"31024"}),
}
# Expected cost, reduction. Other recipes keep their original mood cost.
_REDUCE = {
    "000": (2, 1), "001": (2, 1), "300": (2, 1),
    "100": (2, 1), "101": (2, 1), "102": (2, 1), "500": (2, 1),
    "110": (4, 1), "111": (4, 1), "112": (4, 1), "400": (4, 1),
    "120": (4, 2), "600": (8, 4),
    "200": (2, 1), "220": (4, 2), "221": (4, 2),
}
_FIXED = {"000": 2, "010": 4, "011": 3}
_FORCED = {"020": "30033", "030": "30043", "040": "30013", "050": "30053"}

# F_ASC conversions are bidirectional within one chip tier. Keep these out
# of the ordinary acyclic ingredient graph and out of dualchip manufacture.
_PAIRS = (("321", "327"), ("322", "328"), ("323", "326"), ("324", "325"))
_CHIPS = {
    ITEMS[product + tier][0]: (ITEMS[other + tier][0], tier)
    for a, b in _PAIRS for product, other in ((a, b), (b, a)) for tier in ("1", "2")
}
_BOOKS = {ITEMS[key][0]: (ITEMS[part][0], mood) for key, part, mood in (
    ("3302", "3301", 1), ("3303", "3302", 2),
)}
# F_BUILDING, formulaId 1..11 in the same CN blob. Disassembly has six
# different bills, two even produce the same quantity of furniture parts.
# Key by both names. Never merge these into the material expansion graph.
_BUILDING = {
    (ITEMS[product][0], ITEMS[source][0]): (quantity, output, fee, mood, rate, ITEMS[drop][0])
    for product, source, quantity, output, fee, mood, rate, drop in (
        ("3131", "3112", 2, 1, 800, 1, 10, "3112"),
        ("3132", "3113", 2, 1, 2400, 2, 10, "3113"),
        ("3133", "3114", 2, 1, 7200, 4, 10, "3114"),
        ("3113", "3112", 3, 1, 0, 2, 10, "3113"),
        ("3114", "3113", 3, 1, 0, 4, 10, "3114"),
        ("3401", "3112", 1, 4, 200, 1, 5, "3112"),
        ("3401", "3113", 1, 8, 200, 2, 5, "3113"),
        ("3401", "3114", 1, 12, 200, 4, 5, "3114"),
        ("3401", "3131", 1, 8, 0, 1, 5, "3112"),
        ("3401", "3132", 1, 16, 0, 2, 5, "3113"),
        ("3401", "3133", 1, 24, 0, 4, 5, "3114"),
    )
}
_FORMULAS = {"book": "F_SKILL", "chip": "F_ASC", "building": "F_BUILDING"}
_METERS = {
    "workshop_formula_bonus1[000]": ("因果", 40, (1, 2, 4)),
    "workshop_formula_bonus2[000]": ("业报", 80, (8,)),
}


def extra_recipe(name):
    """One F_ASC or F_SKILL operation; the by-product adds one piece on a hit."""
    if name in _CHIPS:
        source, tier = _CHIPS[name]
        drops = {item: 12.5 for item, (_, level) in _CHIPS.items() if tier == level}
        category, output, mood = "chip", 2, int(tier)
    elif name in _BOOKS:
        source, mood = _BOOKS[name]
        drops = {name: 100.0}
        category, output = "book", 1
    else:
        return None
    return {"category": category, "output": output, "parts": {source: 3},
            "cost": 0, "mood": mood, "rate": 10.0, "drops": drops}


def _building_rule(product, source):
    quantity, output, fee, mood, rate, drop = _BUILDING[product, source]
    return {"category": "building", "output": output, "parts": {source: quantity},
            "cost": fee, "mood": mood, "rate": float(rate), "drops": {drop: 100.0}}


def padding_recipes():
    """Return fresh building bills keyed by (product, input), including disassembly."""
    return {pair: _building_rule(*pair) for pair in _BUILDING}


def padding_recipe(name, parts=None):
    """Resolve only an unambiguous building bill. Disassembly requires exact inputs."""
    if parts is None:
        sources = [source for product, source in _BUILDING if product == name]
        return _building_rule(name, sources[0]) if len(sources) == 1 else None
    if not isinstance(name, str) or not isinstance(parts, dict) or len(parts) != 1:
        return None
    source, quantity = next(iter(parts.items()))
    spec = _BUILDING.get((name, source))
    if not spec or type(quantity) is not int or quantity != spec[0]:
        return None
    return _building_rule(name, source)


def valid_meter(meter):
    """Only a confirmed pre-craft reading authorizes a counter check."""
    return (
        isinstance(meter, dict) and meter.keys() == {"name", "limit", "before", "gain"}
        and all(type(meter[k]) is int for k in ("limit", "before", "gain"))
        and 0 <= meter["before"] < meter["limit"]
        and any(meter["name"] == name and meter["limit"] == limit and meter["gain"] in gains
                for name, limit, gains in _METERS.values())
    )


def valid_transition(meter, dropped: bool, after: int) -> bool:
    """A natural hit preserves progress, even on the operation that could cross the limit."""
    if not valid_meter(meter) or type(after) is not int or type(dropped) is not bool:
        return False
    before, limit = meter["before"], meter["limit"]
    earned = before + meter["gain"]
    if dropped:
        return after == before or (earned >= limit and after == earned - limit)
    return earned < limit and after == earned


def recipe(name):
    """Return a fresh distribution, in percent, for an ordinary elite material."""
    key = MATERIAL_IDS.get(name)
    tier = _PRODUCTS.get(key)
    if not tier:
        return None
    cost = catalog()["recipes"].get(key, {}).get("4001")
    if type(cost) is not int or cost != 100 * (tier - 1):
        return None
    weights = _WEIGHTS[tier]
    total = sum(weights.values())
    return {
        "mood": 2 ** (tier - 2),
        "cost": cost,
        "rate": 10.0,
        "drops": {ITEMS[k][0]: 100 * w / total for k, w in weights.items()},
    }


def _adjust(result, key, skill, base, percent):
    """Apply only recipe-local modifiers. State-dependent extras are left uncredited."""
    kind, _, code = skill.removeprefix("workshop_").rstrip("]").partition("[")
    if kind in ("proc_probability", "formula_probability", "proc_probability&ext", "formula_frost"):
        result["bonus"] += percent
        if kind == "formula_frost" or (kind == "proc_probability&ext" and code == "001"):
            result["conditional"] = True
    elif kind == "formula_device" and code in _TARGETS:
        amount, products = _TARGETS[code]
        if key in products:
            result["bonus"] += amount
    elif kind == "formula_cost" and code == "010":
        result["mood"] += 2
    elif kind == "formula_cost" and code in ("000", "001"):
        if base >= 4:
            result["mood"] -= 2
    elif kind == "formula_cost2" and code in ("000", "110", "111"):
        result["bonus"] += percent
        if base >= (4 if code == "111" else 8):
            result["mood"] -= 4 if code == "000" else 2
    elif kind == "formula_cost3" and code in _REDUCE:
        expected, amount = _REDUCE[code]
        if base == expected:
            result["mood"] -= amount
    elif kind == "formula_cost4" and code in _FIXED:
        result["mood"] = _FIXED[code]
    elif kind == "formula_cost5" and code in ("000", "100"):
        if (code == "000" and key in _TARGETS["070"][1]) or (code == "100" and key == "30043"):
            result["mood"] -= 1
    elif kind == "formula_drop" and code in _FORCED:
        if _PRODUCTS[key] == 4:
            result["drops"] = {ITEMS[_FORCED[code]][0]: 100.0}
    elif skill == "workshop_formula_free[000]":
        result["cost"] = 0
    elif skill == "workshop_formula_lolxh[000]":
        if base >= 4:
            result["mood"] = base // 4
    elif skill == "workshop_proc_cost[000]":
        if base == 8:
            result["bonus"] += 50
    elif skill == "workshop_formula_rub[000]":
        if base == 2:
            result["bonus"] += 40
    else:
        # Counts of dorm occupants, accumulated counters and morale refunds
        # are not inferable from the current recipe and unlocked skills alone.
        result["conditional"] = True


def effect(person, name, *, karma=None, parts=None):
    """Quote one staffed operation. Availability and fatigue are evaluated by the planner."""
    result = recipe(name) or extra_recipe(name) or padding_recipe(name, parts)
    if not result or not person:
        return None
    formula = _FORMULAS.get(result.get("category"), "F_EVOLVE")
    base = result["mood"]
    result.update(bonus=0, conditional=False)
    labels, seen = [], set()
    for entry in person.get("skills", ()):
        skill = entry.get("id")
        if (not isinstance(skill, str) or skill in seen or entry.get("room") != "workshop"
                or entry.get("status") != "生效"):
            continue
        seen.add(skill)
        spec = catalog()["buffs"].get(skill)
        if not spec or spec[1] != "workshop" or formula not in (spec[3] or ()):
            continue
        before = result.copy()
        if skill in _METERS:
            counter, limit, gains = _METERS[skill]
            if base not in gains:
                continue
            value = karma.get(counter) if isinstance(karma, dict) else None
            meter = {"name": counter, "limit": limit, "before": value, "gain": base}
            if not valid_meter(meter):
                meter["before"] = None
                result["conditional"] = True
            result["meter"] = meter
        else:
            _adjust(result, MATERIAL_IDS.get(name), skill, base, spec[2])
        if result != before:
            labels.append(spec[0])
    result["rate"] = result["rate"] * (100 + result["bonus"]) / 100
    meter = result.get("meter")
    if valid_meter(meter) and meter["before"] + meter["gain"] >= meter["limit"]:
        result["rate"] = 100.0
    result["skill"] = "、".join(labels)
    return result
