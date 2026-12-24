# ADDED: Billing uses straight-line metres, ETA applies a separate road factor.
from math import asin, cos, radians, sin, sqrt

from app.modules.auth.schemas import Point


def distance_m(a: Point, b: Point) -> float:
    lat1, lat2 = radians(a.lat), radians(b.lat)
    arc = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin(radians(a.lng - b.lng) / 2) ** 2
    return 12742000 * asin(sqrt(min(1, arc)))
