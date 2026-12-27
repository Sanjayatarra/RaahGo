"""
Polygon Geofencing (Ray-Casting) & Cached Service Area Enforcement for RaahGo
==============================================================================
Supports:
1. Custom polygon zones drawn in Admin (`[[lat, lng], ...]`, `[{"lat":..,"lng":..}]`,
   or GeoJSON `Polygon` / `Feature`).
2. Optional circle fallback (`center_latitude`, `center_longitude`, `radius_km`)
   when no polygon is configured on a ServiceArea.
3. In-memory/Redis caching (`raahgo:active_service_areas`) invalidated automatically
   on ServiceArea save/delete so hot paths avoid hitting MySQL.
4. Fail-open behavior when zero active ServiceArea rows exist.
"""

import math
from typing import Any, Dict, List, Optional, Tuple
from django.core.cache import cache

ACTIVE_AREAS_CACHE_KEY = 'raahgo:active_service_areas'
ACTIVE_AREAS_CACHE_TTL = 300  # 5 minutes (also invalidated immediately on save/delete)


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


def _area_field(area: Any, field: str, default: Any = None) -> Any:
    if isinstance(area, dict):
        return area.get(field, default)
    return getattr(area, field, default)


def invalidate_service_areas_cache() -> None:
    """Clear cached active ServiceArea list and rebuild H3 Redis sets (called on save/delete signals)."""
    try:
        cache.delete(ACTIVE_AREAS_CACHE_KEY)
    except Exception:
        pass
    try:
        from services.h3_service import rebuild_all_h3_indexes
        rebuild_all_h3_indexes()
    except Exception:
        pass


def get_active_service_areas() -> List[Dict[str, Any]]:
    """
    Return cached list of active ServiceArea dicts with pre-normalized polygons.
    Avoids hitting MySQL on every location search, GPS update, and matching tick.
    """
    try:
        cached = cache.get(ACTIVE_AREAS_CACHE_KEY)
        if cached is not None:
            return cached
    except Exception:
        pass

    from services.models import ServiceArea
    try:
        rows = list(ServiceArea.objects.filter(is_active=True))
    except Exception:
        return []

    serialized: List[Dict[str, Any]] = []
    for row in rows:
        serialized.append({
            'id': str(row.id),
            'name': row.name,
            'city': row.city or '',
            'polygon': normalize_polygon(row.polygon_geojson),
            'center_latitude': float(row.center_latitude) if row.center_latitude is not None else None,
            'center_longitude': float(row.center_longitude) if row.center_longitude is not None else None,
            'radius_km': float(row.radius_km) if row.radius_km is not None else 0.0,
            'enforce_dropoff': bool(row.enforce_dropoff),
        })

    try:
        cache.set(ACTIVE_AREAS_CACHE_KEY, serialized, ACTIVE_AREAS_CACHE_TTL)
    except Exception:
        pass
    try:
        from services.h3_service import rebuild_all_h3_indexes
        rebuild_all_h3_indexes(serialized)
    except Exception:
        pass
    return serialized


def is_point_inside_area(lat: float, lng: float, area: Any) -> bool:
    """
    Check whether (lat, lng) lies inside a ServiceArea model OR cached area dict.
    Uses Uber H3 O(1) Redis SISMEMBER as a fast rejection filter when indexed,
    then exact Ray-Casting (or circle fallback) for border accuracy.
    """
    area_id = str(_area_field(area, 'id', '') or '')
    if area_id:
        try:
            from services.h3_service import is_cell_in_area_h3
            h3_hit = is_cell_in_area_h3(lat, lng, area_id)
            if h3_hit is False:
                return False
        except Exception:
            pass

    polygon = _area_field(area, 'polygon')
    if polygon is None:
        polygon = normalize_polygon(_area_field(area, 'polygon_geojson'))

    if polygon and len(polygon) >= 3:
        return point_in_polygon(lat, lng, polygon)

    c_lat = _area_field(area, 'center_latitude')
    c_lng = _area_field(area, 'center_longitude')
    radius_km = _area_field(area, 'radius_km')
    if c_lat is not None and c_lng is not None and radius_km:
        dist = _haversine_km(lat, lng, float(c_lat), float(c_lng))
        return dist <= float(radius_km)

    return False


def find_service_area_for_point(lat: Any, lng: Any) -> Optional[Dict[str, Any]]:
    """Return the first active cached ServiceArea dict containing (lat, lng), or None."""
    if lat is None or lng is None:
        return None
    try:
        plat, plng = float(lat), float(lng)
    except (ValueError, TypeError):
        return None

    for area in get_active_service_areas():
        if is_point_inside_area(plat, plng, area):
            return area
    return None


def check_service_area(
    lat: Any,
    lng: Any,
    dropoff_lat: Any = None,
    dropoff_lng: Any = None,
) -> Tuple[bool, Optional[Dict[str, Any]], Optional[str]]:
    """
    Validate pickup (and optionally dropoff if `enforce_dropoff` is True on the area)
    against cached active ServiceArea rows.

    Returns: (allowed, matched_area_dict, error_message)
    """
    from services.config import get_runtime_setting

    if not get_runtime_setting('enforce_service_area', 'ENFORCE_SERVICE_AREA', True, cast=bool):
        return True, None, None

    active_areas = get_active_service_areas()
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
        active_names = ', '.join(sorted({a['city'] or a['name'] for a in active_areas}))
        return (
            False,
            None,
            f"This service is not available on selected cities. Active service areas: {active_names}."
        )

    if matched_area.get('enforce_dropoff') and dropoff_lat is not None and dropoff_lng is not None:
        try:
            dlat, dlng = float(dropoff_lat), float(dropoff_lng)
            if not any(is_point_inside_area(dlat, dlng, a) for a in active_areas):
                return (
                    False,
                    matched_area,
                    f"Dropoff location is outside our active service area ({matched_area['name']})."
                )
        except (ValueError, TypeError):
            pass

    return True, matched_area, None
