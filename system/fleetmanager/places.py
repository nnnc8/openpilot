"""Offline lookup of the Taiwanese township for a coordinate.

taiwan_towns.json is made from taiwan-atlas 2021.9.20 (https://github.com/dkaoster/taiwan-atlas, MIT license),
which is derived from open data of the Ministry of the Interior (https://data.gov.tw/dataset/7441).
Each town is [county, town, rings], and a ring is a delta encoded list of lon, lat in 1e-4 degrees.
"""
import json
from functools import cache
from itertools import accumulate
from pathlib import Path

SCALE = 1e4


@cache
def _towns():
  towns = []
  for county, town, rings in json.loads(Path(__file__).with_name("taiwan_towns.json").read_text(encoding="utf-8")):
    decoded = [(list(accumulate(ring[::2])), list(accumulate(ring[1::2]))) for ring in rings]
    bounds = (min(min(x) for x, _ in decoded), max(max(x) for x, _ in decoded),
              min(min(y) for _, y in decoded), max(max(y) for _, y in decoded))
    towns.append((county, town, bounds, decoded))
  return towns


def _inside(x: float, y: float, rings) -> bool:
  inside = False
  for xs, ys in rings:
    for i in range(len(xs)):
      x1, y1, x2, y2 = xs[i - 1], ys[i - 1], xs[i], ys[i]
      if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
        inside = not inside
  return inside


def find_town(lat: float, lon: float) -> tuple[str, str] | None:
  x, y = lon * SCALE, lat * SCALE
  for county, town, (x_min, x_max, y_min, y_max), rings in _towns():
    if x_min <= x <= x_max and y_min <= y <= y_max and _inside(x, y, rings):
      return county, town
  return None
