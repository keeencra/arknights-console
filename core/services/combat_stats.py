"""Derived CN operator deployment facts and public level paths. No account data."""

import json
from functools import cache
from pathlib import Path


@cache
def _index():
    return json.loads(Path(__file__).with_suffix(".json").read_bytes())


def operators():
    return _index()["operators"]


def levels():
    return _index()["levels"]


@cache
def forecasts():
    return json.loads(Path(__file__).with_name("combat_waves.json").read_bytes())


@cache
def views():
    """Reviewed special-stage sizes, heights and both Tile-Pos camera poses."""
    return json.loads(Path(__file__).with_name("combat_views.json").read_bytes())["views"]
