"""Fixed speed components for the exact trainee or formula, never projected inventory."""

from core.planners.training import catalog

# The compact catalog records the base component. Conditional effects (branch,
# factions, mastery tier, power plants, etc.) are not part of the estimate.
_TRAIN = {
    "train_spd", "train_spd&profession", "train_spd&profession2",
    "train_spd&profession3", "train_spd_doubleProf", "train_spd_doubleProf2",
    "train_spd_doubleProf3",
}
_PRODUCTS = {
    "Pure Gold": "F_GOLD", "Battle Record": "F_EXP",
    "F_EXP": "F_EXP", "F_GOLD": "F_GOLD", "F_ASC": "F_ASC", "F_DIAMOND": "F_DIAMOND",
}


def _enabled(person, room):
    if person.get("tired") or person.get("mood") == 0:
        return
    seen = set()
    for skill in person.get("skills", ()):
        key = skill["id"]
        if key in seen or skill["room"] != room or skill["status"] != "生效":
            continue
        seen.add(key)
        yield skill


def training(person, trainee):
    """Return (percent, label). A change of class must never grant a class-specific bonus."""
    if person is trainee or person.get("name") and person["name"] == trainee.get("name"):
        return 0, ""
    options = []
    for skill in _enabled(person, "training"):
        key = skill["id"]
        kind = key.split("[")[0]
        if kind not in _TRAIN:
            continue
        name, room, percent, targets = catalog()["buffs"][key]
        if (room == "training" and percent > 0
                and (kind == "train_spd" or trainee.get("role") in targets)):
            options.append((percent, name))
    return max(options, default=(0, ""))


def factory(person, product="F_ASC"):
    """Never transfer a record/gold bonus to a chip or apply a bonus to measured time."""
    target = _PRODUCTS.get(product)
    if not target:
        return 0, ""
    applicable = [s for s in _enabled(person, "manufacture")
                  if s["fixed"] > 0 and target in s["products"]]
    return sum(s["fixed"] for s in applicable), "、".join(s["name"] for s in applicable)
