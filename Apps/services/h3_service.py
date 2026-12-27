"""
Uber H3 Hexagonal Indexing Service for RaahGo
==============================================
Sits on top of existing `ServiceArea` polygons + Redis (zero DB migration):
- Converts each active `ServiceArea` polygon (or circle fallback) into a set of
  H3 cell IDs stored in Redis:
      h3:area:<area_id>     (Redis SET of H3 cell strings)
      h3:active_areas       (Redis SET of active area IDs)
- Provides O(1) Redis `SISMEMBER` geofence pre-filtering while keeping exact
  ray-casting accuracy on polygon border cells.
- Also provides `latlng_to_h3()` to power future per-hexagon surge pricing and
  demand/supply heatmaps.
"""

import logging
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

try:
    import h3
    H3_AVAILABLE = True
except ImportError:
    h3 = None
    H3_AVAILABLE = False

H3_ACTIVE_AREAS_KEY = 'h3:active_areas'


def get_h3_resolution() -> int:
    """Default resolution 7 (~5.16 km² per hex, ~1.2 km edge)."""
    try:
        from services.config import get_runtime_setting
        res = get_runtime_setting('h3_resolution', 'H3_RESOLUTION', 7, cast=int)
        return max(4, min(10, int(res)))
    except Exception:
        return 7


def _get_redis():
    from tracking.redis_client import get_redis_client
    return get_redis_client()


def latlng_to_h3(lat: float, lng: float, resolution: Optional[int] = None) -> Optional[str]:
    """Convert (lat, lng) to an H3 cell index string (h3 v4 API)."""
    if not H3_AVAILABLE:
        return None
    res = resolution if resolution is not None else get_h3_resolution()
    try:
        return h3.latlng_to_cell(float(lat), float(lng), res)
    except Exception as e:
        logger.warning("[H3] latlng_to_cell error: %s", e)
        return None


def polygon_to_h3_cells(
    polygon: List[Tuple[float, float]],
    resolution: Optional[int] = None,
) -> Set[str]:
    """
    Convert a list of (lat, lng) vertices into H3 cells covering the polygon.
    Includes vertex cells and their immediate neighbors (k=1) so border points
    inside the polygon are never falsely rejected by hex quantization.
    """
    if not H3_AVAILABLE or len(polygon) < 3:
        return set()

    res = resolution if resolution is not None else get_h3_resolution()
    cells: Set[str] = set()
    try:
        outer = [(float(lat), float(lng)) for lat, lng in polygon]
        poly = h3.LatLngPoly(outer)
        cells.update(h3.polygon_to_cells(poly, res))
    except Exception as e:
        logger.warning("[H3] polygon_to_cells error: %s", e)

    # Guarantee coverage along polygon edges/vertices
    try:
        for lat, lng in polygon:
            c = h3.latlng_to_cell(float(lat), float(lng), res)
            cells.update(h3.grid_disk(c, 1))
    except Exception as e:
        logger.warning("[H3] boundary disk expansion error: %s", e)

    return cells


def circle_to_h3_cells(
    center_lat: float,
    center_lng: float,
    radius_km: float,
    resolution: Optional[int] = None,
) -> Set[str]:
    """Approximate a circle (center + radius_km) as an H3 grid disk."""
    if not H3_AVAILABLE:
        return set()
    res = resolution if resolution is not None else get_h3_resolution()
    try:
        edge_km = h3.average_hexagon_edge_length(res, unit='km')
        # Add +1 ring buffer for edge coverage
        k = max(1, int((float(radius_km) / max(edge_km, 0.1)) / 1.5) + 1)
        k = min(k, 40)
        center_cell = h3.latlng_to_cell(float(center_lat), float(center_lng), res)
        return set(h3.grid_disk(center_cell, k))
    except Exception as e:
        logger.warning("[H3] circle_to_h3_cells error: %s", e)
        return set()


def sync_area_h3_to_redis(area: Dict[str, Any], resolution: Optional[int] = None) -> int:
    """Compute and store H3 cell SET for a single ServiceArea dict in Redis."""
    if not H3_AVAILABLE:
        return 0

    area_id = str(area.get('id', ''))
    if not area_id:
        return 0

    polygon = area.get('polygon') or []
    if len(polygon) >= 3:
        cells = polygon_to_h3_cells(polygon, resolution)
    elif area.get('center_latitude') is not None and area.get('center_longitude') is not None and area.get('radius_km'):
        cells = circle_to_h3_cells(area['center_latitude'], area['center_longitude'], area['radius_km'], resolution)
    else:
        cells = set()

    key = f"h3:area:{area_id}"
    try:
        r = _get_redis()
        pipe = r.pipeline()
        pipe.delete(key)
        if cells:
            pipe.sadd(key, *cells)
            pipe.sadd(H3_ACTIVE_AREAS_KEY, area_id)
        else:
            pipe.srem(H3_ACTIVE_AREAS_KEY, area_id)
        pipe.execute()
        return len(cells)
    except Exception as e:
        logger.warning("[H3] Redis sync failed for area %s: %s", area_id, e)
        return 0


def remove_area_h3_from_redis(area_id: str) -> None:
    """Remove H3 cell SET for a paused/deleted ServiceArea."""
    try:
        r = _get_redis()
        pipe = r.pipeline()
        pipe.delete(f"h3:area:{area_id}")
        pipe.srem(H3_ACTIVE_AREAS_KEY, str(area_id))
        pipe.execute()
    except Exception:
        pass


def rebuild_all_h3_indexes(areas: Optional[List[Dict[str, Any]]] = None) -> int:
    """Rebuild all active ServiceArea H3 sets in Redis."""
    if not H3_AVAILABLE:
        return 0

    if areas is None:
        from services.geofence import get_active_service_areas
        areas = get_active_service_areas()

    total_cells = 0
    active_ids = {str(a['id']) for a in areas if a.get('id')}

    # Clean up stale area keys that are no longer active
    try:
        r = _get_redis()
        existing_ids = r.smembers(H3_ACTIVE_AREAS_KEY) or set()
        for old_id in existing_ids - active_ids:
            remove_area_h3_from_redis(old_id)
    except Exception:
        pass

    for area in areas:
        total_cells += sync_area_h3_to_redis(area)
    return total_cells


def is_cell_in_area_h3(lat: float, lng: float, area_id: str) -> Optional[bool]:
    """
    O(1) Redis SISMEMBER check against `h3:area:<area_id>`.
    Returns:
      - True: point's H3 cell is inside the indexed set
      - False: point's H3 cell is definitely outside
      - None: H3 or Redis index unavailable (caller should fall back to ray-casting)
    """
    if not H3_AVAILABLE or not area_id:
        return None

    cell = latlng_to_h3(lat, lng)
    if not cell:
        return None

    key = f"h3:area:{area_id}"
    try:
        r = _get_redis()
        if not r.exists(key):
            return None
        return bool(r.sismember(key, cell))
    except Exception:
        return None
