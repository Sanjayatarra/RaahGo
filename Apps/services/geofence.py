"""
Polygon Geofencing (Ray-Casting) & Service Area Enforcement for RaahGo
=======================================================================
Supports:
1. Custom polygon zones drawn in Admin (`[[lat, lng], ...]`, `[{"lat":..,"lng":..}]`,
   or GeoJSON `Polygon` / `Feature`).
2. Optional circle fallback (`center_latitude`, `center_longitude`, `radius_km`)
   when no polygon is configured on a ServiceArea.
3. Fail-open behavior when zero active ServiceArea rows exist (so existing
   deployments keep working until the admin enables their first zone).
"""

import math
from typing import Any, List, Optional, Tuple


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2
    )
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return r * c


def normalize_polygon(raw_polygon: Any) -> List[Tuple[float, float]]:
    """
    Convert supported polygon representations into a list of (lat, lng) tuples.
    Supports:
      - [[lat, lng], [lat, lng], ...]
      - [{"lat": 28.4, "lng": 77.0}, ...]
      - GeoJSON {"type": "Polygon", "coordinates": [[[lng, lat], ...]]}
      - GeoJSON {"type": "Feature", "geometry": {"type": "Polygon", ...}}
    """
    if not raw_polygon:
        return []

    if isinstance(raw_polygon, dict):
        if raw_polygon.get('type') == 'Feature':
            return normalize_polygon(raw_polygon.get('geometry'))
        if raw_polygon.get('type') == 'Polygon':
            coords = raw_polygon.get('coordinates') or []
            if coords and isinstance(coords[0], list):
                ring = coords[0]
                return [(float(pt[1]), float(pt[0])) for pt in ring if isinstance(pt, (list, tuple)) and len(pt) >= 2]
        return []

    if isinstance(raw_polygon, list):
        points: List[Tuple[float, float]] = []
        for item in raw_polygon:
            if isinstance(item, dict):
                lat = item.get('lat', item.get('latitude'))
                lng = item.get('lng', item.get('lon', item.get('longitude')))
                if lat is not None and lng is not None:
                    points.append((float(lat), float(lng)))
            elif isinstance(item, (list, tuple)) and len(item) >= 2:
                points.append((float(item[0]), float(item[1])))
        return points

    return []


def point_in_polygon(lat: float, lng: float, polygon: List[Tuple[float, float]]) -> bool:
    """Standard Ray-Casting point-in-polygon algorithm. Returns True if (lat, lng) is inside."""
    n = len(polygon)
    if n < 3:
        return False

    inside = False
    x, y = lng, lat
    j = n - 1
    for i in range(n):
        yi, xi = polygon[i]
        yj, xj = polygon[j]
        intersects = ((yi > y) != (yj > y)) and (
            x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def is_point_inside_area(lat: float, lng: float, area) -> bool:
    """Check whether (lat, lng) lies inside a ServiceArea (polygon first, circle fallback)."""
    polygon = normalize_polygon(area.polygon_geojson)
    if len(polygon) >= 3:
        return point_in_polygon(lat, lng, polygon)

    if area.center_latitude is not None and area.center_longitude is not None and area.radius_km:
        dist = _haversine_km(lat, lng, float(area.center_latitude), float(area.center_longitude))
        return dist <= float(area.radius_km)

    return False


def check_service_area(
    lat: Any,
    lng: Any,
    dropoff_lat: Any = None,
    dropoff_lng: Any = None,
) -> Tuple[bool, Optional[Any], Optional[str]]:
    """
    Validate pickup (and optionally dropoff if `enforce_dropoff` is True on the area)
    against active ServiceArea rows in the database.

    Returns: (allowed, matched_area, error_message)
    """
    from services.config import get_runtime_setting
    from services.models import ServiceArea

    if not get_runtime_setting('enforce_service_area', 'ENFORCE_SERVICE_AREA', True, cast=bool):
        return True, None, None

    try:
        active_areas = list(ServiceArea.objects.filter(is_active=True))
    except Exception:
        # Table may not be migrated yet during initial startup
        return True, None, None

    if not active_areas:
        # No active zones configured yet -> allow everywhere
        return True, None, None

    if lat is None or lng is None:
        return False, None, "Pickup coordinates are required to verify service availability in your area."

    try:
        plat, plng = float(lat), float(lng)
    except (ValueError, TypeError):
        return False, None, "Invalid coordinates provided."

    matched_area = None
    for area in active_areas:
        if is_point_inside_area(plat, plng, area):
            matched_area = area
            break

    if not matched_area:
        active_names = ', '.join(sorted({a.city or a.name for a in active_areas}))
        return (
            False,
            None,
            f"RaahGo is not currently available at your location. Active service areas: {active_names}."
        )

    if matched_area.enforce_dropoff and dropoff_lat is not None and dropoff_lng is not None:
        try:
            dlat, dlng = float(dropoff_lat), float(dropoff_lng)
            if not any(is_point_inside_area(dlat, dlng, a) for a in active_areas):
                return (
                    False,
                    matched_area,
                    f"Dropoff location is outside our active service area ({matched_area.name})."
                )
        except (ValueError, TypeError):
            pass

    return True, matched_area, None
