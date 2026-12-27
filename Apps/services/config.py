"""
Centralized Runtime Configuration Helper for RaahGo
===================================================
Reads operational settings from MySQL `SystemSetting` (editable in Django Admin)
FIRST, falling back to `.env`, and finally to a safe default value.

NOTE: Secrets & infrastructure credentials (SECRET_KEY, DB_PASSWORD,
EMAIL_HOST_PASSWORD, REDIS_URL) intentionally stay in `.env` for security.
"""

import os
from typing import Any, Callable, List, Tuple


# (key, env_key, default_value, description)
DEFAULT_SYSTEM_SETTINGS: List[Tuple[str, str, str, str]] = [
    ('matching_initial_radius_km', 'MATCHING_INITIAL_RADIUS_KM', '2.0', 'Initial driver search radius in km'),
    ('matching_max_radius_km', 'MATCHING_MAX_RADIUS_KM', '5.0', 'Maximum expanded driver search radius in km'),
    ('matching_offer_window_seconds', 'MATCHING_OFFER_WINDOW_SECONDS', '15', 'Seconds a driver has to accept an offer'),
    ('matching_overall_deadline_seconds', 'MATCHING_OVERALL_DEADLINE_SECONDS', '60', 'Total seconds to search for a driver before auto-cancel'),
    ('matching_concurrent_offers', 'MATCHING_CONCURRENT_OFFERS', '3', 'Max drivers offered a ride simultaneously per batch'),
    ('driver_presence_ttl_seconds', 'DRIVER_PRESENCE_TTL_SECONDS', '60', 'Redis TTL for driver live presence hash (seconds)'),
    ('driver_heartbeat_timeout_seconds', 'DRIVER_HEARTBEAT_TIMEOUT_SECONDS', '30', 'Max seconds since last GPS/heartbeat to count driver as online'),
    ('location_suggestion_radius_km', 'LOCATION_SUGGESTION_RADIUS_KM', '50', 'Max distance in km for location autocomplete suggestions'),
    ('otp_notification_email', 'OTP_NOTIFICATION_EMAIL', '', 'Fallback email to receive OTPs when user registers/logs in with phone only'),
    ('enforce_service_area', 'ENFORCE_SERVICE_AREA', 'true', 'If true, restrict bookings/drivers to active ServiceArea polygons when at least one is active'),
    ('h3_resolution', 'H3_RESOLUTION', '7', 'Uber H3 hex grid resolution (7 ≈ 5.16 km², 8 ≈ 0.73 km²) for O(1) geofencing & future surge zones'),
    ('platform_commission_percent', '', '10', 'Platform commission deducted from driver earnings (%)'),
    ('customer_wait_time', '', '5', 'Minutes before an unassigned Searching ride auto-cancels'),
    ('driver_wait_time', '', '5', 'Free waiting minutes after driver arrives at pickup'),
    ('driver_max_duty_hours', '', '12', 'Maximum daily online duty hours per driver'),
    ('wallet_max', '', '10000', 'Maximum allowed wallet balance (INR)'),
    ('auto_refund', '', 'false', 'Automatically refund paid cancelled bookings to customer wallet'),
    ('maps_provider', '', 'openstreetmap', 'Primary active map provider: openstreetmap | google | cartodb'),
    ('google_maps_enabled', '', 'false', 'Enable/disable Google Maps & Google Places API'),
    ('maps_api_key', 'GOOGLE_MAPS_API_KEY', '', 'Google Maps API key (Places, Geocoding, Directions)'),
    ('osm_maps_enabled', '', 'true', 'Enable/disable OpenStreetMap (Photon / Nominatim)'),
    ('osm_tile_url', '', '', 'Optional custom OSM tile URL template ({z}/{x}/{y}.png)'),
    ('osm_user_agent', '', 'RaahGo-Location-Service/1.0 (India)', 'User-Agent header sent to OpenStreetMap Nominatim/Photon'),
    ('geocoding_enabled', '', 'true', 'Enable/disable location autocomplete search'),
    ('email_enabled', 'EMAIL_ENABLED', 'true', 'Enable/disable sending OTP emails via SMTP'),
]


def get_runtime_setting(
    key: str,
    env_key: str = None,
    default: Any = None,
    cast: Callable[[Any], Any] = str,
) -> Any:
    """
    Resolve a runtime setting in priority order:
      1. Database `SystemSetting` (Admin site)
      2. Environment variable (`.env`)
      3. Provided `default`
    """
    raw = None
    try:
        from users.models import SystemSetting
        db_val = SystemSetting.get_setting(key, None)
        if db_val is not None and str(db_val).strip() != '':
            raw = db_val
    except Exception:
        pass

    if raw is None and env_key:
        env_val = os.getenv(env_key)
        if env_val is not None and str(env_val).strip() != '':
            raw = env_val

    if raw is None:
        return default

    if cast is bool:
        return str(raw).strip().lower() in ('true', '1', 't', 'yes', 'on')
    try:
        return cast(raw)
    except (ValueError, TypeError):
        return default


def seed_default_system_settings() -> int:
    """Create any missing SystemSetting keys without overwriting Admin edits."""
    from users.models import SystemSetting
    created_count = 0
    for key, env_key, default_val, desc in DEFAULT_SYSTEM_SETTINGS:
        if SystemSetting.objects.filter(key=key).exists():
            continue
        initial_val = os.getenv(env_key, default_val) if env_key else default_val
        SystemSetting.objects.create(
            key=key,
            value=str(initial_val),
            description=desc,
        )
        created_count += 1
    return created_count
