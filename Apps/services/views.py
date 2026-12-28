import logging
import os
import time
import requests
import math
import random

logger = logging.getLogger(__name__)
_photon_down_until = 0.0
_PHOTON_COOLDOWN_SECONDS = 60.0
from django.http import HttpResponse, Http404
from django.core.cache import cache
from rest_framework import viewsets, status
from rest_framework.decorators import action, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from .models import Service, ServiceArea
from .serializers import ServiceSerializer, ServiceAreaSerializer
from .config import get_runtime_setting
from .geofence import check_service_area
from users.models import SystemSetting

INDIA_BBOX = '68.1,6.5,97.4,35.5'


def _get_google_maps_key():
    # Admin SystemSetting takes priority; .env is only an optional fallback.
    return get_runtime_setting('maps_api_key', 'GOOGLE_MAPS_API_KEY', '', cast=str).strip()


def _is_google_maps_active():
    provider = get_runtime_setting('maps_provider', None, 'openstreetmap', cast=str).lower()
    google_enabled = get_runtime_setting('google_maps_enabled', None, True, cast=bool)
    return google_enabled and ('google' in provider) and bool(_get_google_maps_key())


def _is_osm_active():
    return get_runtime_setting('osm_maps_enabled', None, True, cast=bool)


def _decode_google_polyline(polyline_str):
    """Decode Google encoded polyline string into GeoJSON [lng, lat] pairs."""
    coords = []
    index = 0
    lat = 0
    lng = 0
    length = len(polyline_str)
    while index < length:
        shift = 0
        result = 0
        while True:
            b = ord(polyline_str[index]) - 63
            index += 1
            result |= (b & 0x1F) << shift
            shift += 5
            if b < 0x20:
                break
        lat += ~(result >> 1) if (result & 1) else (result >> 1)

        shift = 0
        result = 0
        while True:
            b = ord(polyline_str[index]) - 63
            index += 1
            result |= (b & 0x1F) << shift
            shift += 5
            if b < 0x20:
                break
        lng += ~(result >> 1) if (result & 1) else (result >> 1)
        coords.append([lng / 1e5, lat / 1e5])
    return coords


def tile_proxy_view(request, z, x, y):
    """
    Backend Dynamic Map Tile Proxy API
    Fetches map tiles dynamically based on SystemSetting ('maps_provider': 'google' vs 'openstreetmap' vs 'cartodb').
    Caches per provider so switching maps_provider in Admin takes effect immediately.
    URL: /api/v1/services/tiles/<z>/<x>/<y>.png
    """
    provider = (request.GET.get('p') or SystemSetting.get_setting('maps_provider') or 'openstreetmap').lower()
    cache_key = f"raahgo_tile:{provider}:{z}:{x}:{y}"
    cached = cache.get(cache_key)
    if cached:
        content, content_type = cached
        response = HttpResponse(content, content_type=content_type)
        response['Cache-Control'] = 'public, max-age=86400'
        return response

    if 'google' in provider:
        tile_url = f"https://mt1.google.com/vt/lyrs=m&x={x}&y={y}&z={z}"
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Referer': 'https://maps.google.com/'
        }
    elif 'carto' in provider:
        tile_url = f"https://basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}.png"
        headers = {
            'User-Agent': 'RaahGo-Map-Service/1.0 (https://raahgo.com; contact@raahgo.com)'
        }
    else:
        # Default OpenStreetMap (supports optional custom tile URL from Admin)
        custom_osm = get_runtime_setting('osm_tile_url', None, '', cast=str).strip()
        if custom_osm:
            tile_url = custom_osm.replace('{z}', str(z)).replace('{x}', str(x)).replace('{y}', str(y))
        else:
            subdomain = random.choice(['a', 'b', 'c'])
            tile_url = f"https://{subdomain}.tile.openstreetmap.org/{z}/{x}/{y}.png"
        headers = {
            'User-Agent': get_runtime_setting('osm_user_agent', None, 'RaahGo-Map-Service/1.0 (https://raahgo.com; contact@raahgo.com)', cast=str)
        }

    try:
        resp = requests.get(tile_url, headers=headers, timeout=5)
        if resp.status_code == 200:
            content_type = resp.headers.get('Content-Type', 'image/png')
            cache.set(cache_key, (resp.content, content_type), 60 * 60 * 24)
            response = HttpResponse(resp.content, content_type=content_type)
            response['Cache-Control'] = 'public, max-age=86400'
            return response
        else:
            # Fallback to OpenStreetMap
            subdomain = random.choice(['a', 'b', 'c'])
            fallback_url = f"https://{subdomain}.tile.openstreetmap.org/{z}/{x}/{y}.png"
            fallback_resp = requests.get(fallback_url, headers={'User-Agent': 'RaahGo-Map-Fallback/1.0'}, timeout=5)
            if fallback_resp.status_code == 200:
                response = HttpResponse(fallback_resp.content, content_type='image/png')
                response['Cache-Control'] = 'public, max-age=3600'
                return response
            return HttpResponse(status=resp.status_code)
    except Exception as e:
        print(f"[Tile Proxy Error]: {e}")
        return HttpResponse(status=502)


def calculate_distance(lat1, lon1, lat2, lon2):
    R = 6371
    dLat = math.radians(lat2 - lat1)
    dLon = math.radians(lon2 - lon1)
    a = (math.sin(dLat / 2) ** 2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dLon / 2) ** 2)
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


class ServiceAreaViewSet(viewsets.ModelViewSet):
    """
    CRUD endpoint for custom polygon/circle Service Areas (geofences).
    - GET /api/v1/services/areas/          -> list active areas (or ?all=true for admin)
    - POST /api/v1/services/areas/check/   -> check if {"lat": ..., "lng": ...} is serviceable
    """
    serializer_class = ServiceAreaSerializer
    permission_classes = [AllowAny]

    def get_queryset(self):
        qs = ServiceArea.objects.all()
        if str(self.request.query_params.get('all', '')).lower() != 'true':
            qs = qs.filter(is_active=True)
        return qs

    @action(detail=False, methods=['post'], url_path='check', permission_classes=[AllowAny])
    def check_location(self, request):
        lat = request.data.get('lat') or request.data.get('latitude')
        lng = request.data.get('lng') or request.data.get('longitude')
        dlat = request.data.get('dropoff_lat') or request.data.get('dropoff_latitude')
        dlng = request.data.get('dropoff_lng') or request.data.get('dropoff_longitude')
        allowed, area, msg = check_service_area(lat, lng, dropoff_lat=dlat, dropoff_lng=dlng)
        return Response({
            'allowed': allowed,
            'service_area': area.name if area else None,
            'city': area.city if area else None,
            'message': msg or 'Location is inside an active service area.',
        }, status=status.HTTP_200_OK)


class ServiceViewSet(viewsets.ModelViewSet):
    queryset = Service.objects.filter(is_active=True)
    serializer_class = ServiceSerializer
    permission_classes = [AllowAny]

    # Map & Global App Configuration Endpoint
    @action(detail=False, methods=['get'], url_path='config', permission_classes=[AllowAny])
    def map_config(self, request):
        provider = (SystemSetting.get_setting('maps_provider') or 'openstreetmap').lower()
        api_key = SystemSetting.get_setting('maps_api_key') or ''
        radius = float(SystemSetting.get_setting('location_suggestion_radius_km') or 50)
        app_name = SystemSetting.get_setting('app_name') or 'RaahGo'
        support_email = SystemSetting.get_setting('support_email') or 'support@raahgo.in'
        support_phone = SystemSetting.get_setting('support_phone') or '+91 1800-XXX-XXXX'
        track_interval = int(SystemSetting.get_setting('track_interval') or 10)
        cashback_enabled = str(SystemSetting.get_setting('cashback_enabled', 'true')).lower() == 'true'
        customer_wait_time = get_runtime_setting('customer_wait_time', None, 5, cast=int)
        driver_wait_time = get_runtime_setting('driver_wait_time', None, 5, cast=int)
        enforce_service_area = get_runtime_setting('enforce_service_area', 'ENFORCE_SERVICE_AREA', True, cast=bool)
        active_areas = ServiceArea.objects.filter(is_active=True).values('id', 'name', 'city', 'radius_km', 'enforce_dropoff')

        return Response({
            'app_name': app_name,
            'support_email': support_email,
            'support_phone': support_phone,
            'maps_provider': provider,
            'has_maps_api_key': bool(api_key),
            'location_suggestion_radius_km': radius,
            'track_interval': track_interval,
            'cashback_enabled': cashback_enabled,
            'customer_wait_time': customer_wait_time,
            'driver_wait_time': driver_wait_time,
            'enforce_service_area': enforce_service_area,
            'active_service_areas': list(active_areas),
            'tile_url': f'/api/v1/services/tiles/{{z}}/{{x}}/{{y}}.png?p={provider}',
        }, status=status.HTTP_200_OK)

    # 1. Backend Autocomplete Location Search API Endpoint (India Only, Proximity Biased)
    @action(detail=False, methods=['get'], url_path='location/search', permission_classes=[AllowAny])
    def location_search(self, request):
        query = request.query_params.get('q', '').strip()
        if not query or len(query) < 1:
            return Response([], status=status.HTTP_200_OK)

        # Check geocoding_enabled setting from Admin Settings
        geocoding_enabled = str(SystemSetting.get_setting('geocoding_enabled', 'true')).lower() == 'true'
        if not geocoding_enabled:
            return Response([], status=status.HTTP_200_OK)

        user_lat = request.query_params.get('lat')
        user_lon = request.query_params.get('lon')

        # Enforce active ServiceArea geofence on user's current location when supplied
        if user_lat and user_lon:
            allowed_here, _, area_err = check_service_area(user_lat, user_lon)
            if not allowed_here:
                return Response({
                    'service_available': False,
                    'code': 'OUTSIDE_SERVICE_AREA',
                    'message': area_err or 'This service is not available on selected cities.',
                    'results': []
                }, status=status.HTTP_200_OK)

        headers = {'User-Agent': 'RaahGo-Location-Service/1.0 (India)'}
        results = []

        # 0. Primary when Google Maps is active with API key: Places API (New), then legacy fallbacks
        if _is_google_maps_active():
            g_key = _get_google_maps_key()
            search_radius_m = min(
                50000.0,
                max(
                    1000.0,
                    float(get_runtime_setting('location_suggestion_radius_km', 'LOCATION_SUGGESTION_RADIUS_KM', 50, cast=float)) * 1000.0,
                ),
            )

            # 0a. Google Places API (New) — places:searchText (single call with name + address + lat/lng)
            try:
                body = {
                    'textQuery': query,
                    'languageCode': 'en',
                    'regionCode': 'IN',
                    'maxResultCount': 8,
                }
                if user_lat and user_lon:
                    try:
                        body['locationBias'] = {
                            'circle': {
                                'center': {'latitude': float(user_lat), 'longitude': float(user_lon)},
                                'radius': search_radius_m,
                            }
                        }
                    except (ValueError, TypeError):
                        pass

                new_resp = requests.post(
                    'https://places.googleapis.com/v1/places:searchText',
                    headers={
                        'Content-Type': 'application/json',
                        'X-Goog-Api-Key': g_key,
                        'X-Goog-FieldMask': 'places.id,places.displayName,places.formattedAddress,places.location,places.types',
                    },
                    json=body,
                    timeout=5,
                )
                if new_resp.status_code == 200:
                    for place in new_resp.json().get('places', []):
                        loc = place.get('location') or {}
                        plat, plng = loc.get('latitude'), loc.get('longitude')
                        if plat is None or plng is None:
                            continue
                        dist_km = 99999
                        if user_lat and user_lon:
                            try:
                                dist_km = calculate_distance(float(user_lat), float(user_lon), float(plat), float(plng))
                            except Exception:
                                pass
                        title = (place.get('displayName') or {}).get('text') or ''
                        subtitle = place.get('formattedAddress') or 'India'
                        results.append({
                            'title': title,
                            'subtitle': subtitle,
                            'icon': '📍',
                            'tag': (place.get('types') or ['Location'])[0].replace('_', ' ').title(),
                            'city': subtitle.split(',')[-2].strip() if ',' in subtitle else '',
                            'distanceKm': dist_km,
                            'coordinates': [float(plng), float(plat)],
                        })
                else:
                    logger.warning(
                        "Google Places API (New) status=%s body=%s",
                        new_resp.status_code, new_resp.text[:250]
                    )
            except Exception as e:
                logger.warning("Google Places API (New) error: %s", e)

            # 0b. Legacy Places Autocomplete fallback (only if Places API (New) returned nothing)
            if not results:
              try:
                ac_params = {
                    'input': query,
                    'key': g_key,
                    'components': 'country:in',
                    'language': 'en',
                }
                if user_lat and user_lon:
                    ac_params['location'] = f"{user_lat},{user_lon}"
                    ac_params['radius'] = int(search_radius_m)
                ac_resp = requests.get(
                    'https://maps.googleapis.com/maps/api/place/autocomplete/json',
                    params=ac_params,
                    timeout=5,
                )
                if ac_resp.status_code == 200:
                    ac_json = ac_resp.json()
                    ac_status = ac_json.get('status')
                    if ac_status not in ('OK', 'ZERO_RESULTS'):
                        logger.warning(
                            "Google Places Autocomplete status=%s error=%s",
                            ac_status, ac_json.get('error_message', '')
                        )
                    preds = ac_json.get('predictions', [])[:6]
                    for pred in preds:
                        place_id = pred.get('place_id')
                        if not place_id:
                            continue
                        det_resp = requests.get(
                            'https://maps.googleapis.com/maps/api/place/details/json',
                            params={'place_id': place_id, 'fields': 'name,formatted_address,geometry,types', 'key': g_key},
                            timeout=4,
                        )
                        if det_resp.status_code != 200:
                            continue
                        det = det_resp.json().get('result', {})
                        loc = det.get('geometry', {}).get('location', {})
                        plat, plng = loc.get('lat'), loc.get('lng')
                        if plat is None or plng is None:
                            continue
                        dist_km = 99999
                        if user_lat and user_lon:
                            try:
                                dist_km = calculate_distance(float(user_lat), float(user_lon), float(plat), float(plng))
                            except Exception:
                                pass
                        formatting = pred.get('structured_formatting') or {}
                        title = formatting.get('main_text') or det.get('name') or ''
                        subtitle = formatting.get('secondary_text') or det.get('formatted_address') or 'India'
                        results.append({
                            'title': title,
                            'subtitle': subtitle,
                            'icon': '📍',
                            'tag': (det.get('types') or ['Location'])[0].replace('_', ' ').title(),
                            'city': subtitle.split(',')[-2].strip() if ',' in subtitle else '',
                            'distanceKm': dist_km,
                            'coordinates': [float(plng), float(plat)],
                        })
              except Exception as e:
                logger.warning("Google Places Autocomplete failed (%s). Falling back to Text Search.", e)

            # 0c. Fallback: Google Places Text Search (only if still empty)
            if not results:
              try:
                g_params = {'query': query, 'key': g_key, 'region': 'in', 'language': 'en'}
                if user_lat and user_lon:
                    g_params['location'] = f"{user_lat},{user_lon}"
                    g_params['radius'] = int(search_radius_m)
                g_resp = requests.get(
                    'https://maps.googleapis.com/maps/api/place/textsearch/json',
                    params=g_params,
                    timeout=5,
                )
                if g_resp.status_code == 200:
                    g_data = g_resp.json()
                    g_status = g_data.get('status')
                    if g_status not in ('OK', 'ZERO_RESULTS'):
                        logger.warning(
                            "Google Places Text Search status=%s error=%s",
                            g_status, g_data.get('error_message', '')
                        )
                    for place in g_data.get('results', [])[:10]:
                        loc = place.get('geometry', {}).get('location', {})
                        plat, plng = loc.get('lat'), loc.get('lng')
                        if plat is None or plng is None:
                            continue
                        dist_km = 99999
                        if user_lat and user_lon:
                            try:
                                dist_km = calculate_distance(float(user_lat), float(user_lon), float(plat), float(plng))
                            except Exception:
                                pass
                        title = place.get('name') or ''
                        subtitle = place.get('formatted_address') or 'India'
                        results.append({
                            'title': title,
                            'subtitle': subtitle,
                            'icon': '📍',
                            'tag': (place.get('types') or ['Location'])[0].replace('_', ' ').title(),
                            'city': subtitle.split(',')[-2].strip() if ',' in subtitle else '',
                            'distanceKm': dist_km,
                            'coordinates': [float(plng), float(plat)],
                        })
              except Exception as e:
                logger.warning("Google Places search failed (%s). Falling back to Photon/Nominatim.", e)

        if not results and not _is_osm_active():
            if not _is_google_maps_active():
                logger.warning("Location search skipped: both Google Maps and OpenStreetMap are inactive in Admin Settings.")
            return Response([], status=status.HTTP_200_OK)

        global _photon_down_until
        try:
            if results:
                raise ConnectionError("Google returned results")
            if time.time() < _photon_down_until:
                raise ConnectionError("Photon cooldown active")
            url = f"https://photon.komoot.io/api/?q={query}&limit=12&bbox={INDIA_BBOX}&lang=en"
            if user_lat and user_lon:
                url += f"&lat={user_lat}&lon={user_lon}"

            resp = requests.get(url, headers=headers, timeout=2)
            if resp.status_code == 200:
                data = resp.json()
                features = data.get('features', [])
                indian_features = [
                    f for f in features
                    if f.get('properties', {}).get('countrycode', '').upper() == 'IN' or
                       'india' in f.get('properties', {}).get('country', '').lower()
                ]

                list_to_map = indian_features

                for f in list_to_map:
                    props = f.get('properties', {})
                    title = props.get('name') or props.get('street') or props.get('district') or props.get('city') or query
                    city = props.get('city') or props.get('county') or props.get('district') or props.get('state') or ''

                    parts = [
                        props.get('street'),
                        props.get('district') or props.get('suburb') or props.get('locality'),
                        props.get('city') or props.get('county') or props.get('state'),
                        'India'
                    ]
                    filtered_parts = [p for p in parts if p and p.lower() != title.lower()]
                    subtitle = ', '.join(filtered_parts) or 'India'

                    coords = f.get('geometry', {}).get('coordinates', [])
                    dist_km = 99999

                    if user_lat and user_lon and len(coords) == 2:
                        try:
                            dist_km = calculate_distance(float(user_lat), float(user_lon), coords[1], coords[0])
                        except Exception:
                            pass

                    # max_radius km restriction from Database SystemSetting
                    radius_str = SystemSetting.get_setting('location_suggestion_radius_km') or SystemSetting.get_setting('LOCATION_SUGGESTION_RADIUS_KM') or os.getenv('LOCATION_SUGGESTION_RADIUS_KM', '50')
                    try:
                        max_radius = float(radius_str)
                    except (ValueError, TypeError):
                        max_radius = 50.0

                    if user_lat and user_lon and dist_km > max_radius:
                        continue

                    # Determine icon & tag
                    osm_val = str(props.get('osm_value', '')).lower()
                    osm_key = str(props.get('osm_key', '')).lower()
                    icon = '📍'
                    tag = props.get('osm_value') or props.get('osm_key') or 'Location'

                    if 'airport' in osm_val or 'airport' in title.lower():
                        icon = '✈️'
                        tag = 'Airport'
                    elif 'station' in osm_val or 'railway' in osm_val or 'station' in title.lower():
                        icon = '🚆'
                        tag = 'Transit'
                    elif 'bus' in osm_val or 'terminal' in osm_val:
                        icon = '🚌'
                        tag = 'Bus Stand'
                    elif 'university' in osm_val or 'school' in osm_val or 'college' in osm_val:
                        icon = '🎓'
                        tag = 'Education'
                    elif 'mall' in osm_val or 'supermarket' in osm_val or 'shop' in osm_val:
                        icon = '🛍️'
                        tag = 'Shopping'
                    elif 'hospital' in osm_val or 'clinic' in osm_val:
                        icon = '🏥'
                        tag = 'Medical'
                    elif 'restaurant' in osm_val or 'cafe' in osm_val or 'food' in osm_val:
                        icon = '🍽️'
                        tag = 'Food'
                    elif 'building' in osm_key or 'office' in osm_val:
                        icon = '🏢'
                        tag = 'Commercial'
                    elif props.get('city') or props.get('town'):
                        icon = '🏙️'
                        tag = 'City'

                    results.append({
                        'title': title,
                        'subtitle': subtitle,
                        'icon': icon,
                        'tag': tag,
                        'city': city,
                        'distanceKm': dist_km,
                        'coordinates': coords
                    })
        except ConnectionError:
            pass
        except Exception as e:
            _photon_down_until = time.time() + _PHOTON_COOLDOWN_SECONDS
            logger.warning("Photon search unavailable (%s). Falling back to Nominatim for %.0fs.", e, _PHOTON_COOLDOWN_SECONDS)

        # Fallback / supplement with OpenStreetMap Nominatim (bounded near user_lat/user_lon when available)
        if len(results) < 4:
            try:
                radius_str = (
                    SystemSetting.get_setting('location_suggestion_radius_km')
                    or SystemSetting.get_setting('LOCATION_SUGGESTION_RADIUS_KM')
                    or os.getenv('LOCATION_SUGGESTION_RADIUS_KM', '50')
                )
                try:
                    max_radius = float(radius_str)
                except (ValueError, TypeError):
                    max_radius = 50.0

                nom_url = f"https://nominatim.openstreetmap.org/search?q={requests.utils.quote(query)}&format=json&addressdetails=1&limit=15&countrycodes=in"
                if user_lat and user_lon:
                    try:
                        u_lat = float(user_lat)
                        u_lon = float(user_lon)
                        d_lat = max_radius / 111.0
                        d_lon = max_radius / max(111.0 * abs(math.cos(math.radians(u_lat))), 10.0)
                        # Nominatim viewbox format: left,top,right,bottom (minLon,maxLat,maxLon,minLat)
                        nom_url += f"&viewbox={u_lon - d_lon},{u_lat + d_lat},{u_lon + d_lon},{u_lat - d_lat}&bounded=1"
                    except (ValueError, TypeError):
                        pass

                nom_resp = requests.get(nom_url, headers=headers, timeout=5)
                if nom_resp.status_code != 200:
                    logger.warning(
                        "Nominatim search failed | status=%s query=%s body=%s",
                        nom_resp.status_code, query, nom_resp.text[:200]
                    )
                if nom_resp.status_code == 200:
                    nom_data = nom_resp.json()
                    for item in nom_data:
                        display = item.get('display_name', '')
                        parts = display.split(',')
                        title = parts[0].strip() if parts else display
                        subtitle = ', '.join([p.strip() for p in parts[1:4]]) if len(parts) > 1 else 'India'

                        item_lat = float(item.get('lat', 0))
                        item_lon = float(item.get('lon', 0))
                        dist_km = 99999

                        if user_lat and user_lon:
                            try:
                                dist_km = calculate_distance(float(user_lat), float(user_lon), item_lat, item_lon)
                            except Exception:
                                pass

                        if user_lat and user_lon and dist_km > max_radius:
                            continue

                        icon = '✈️' if item.get('type') == 'aeroway' else '🚆' if item.get('type') == 'railway' else '📍'

                        results.append({
                            'title': title,
                            'subtitle': subtitle,
                            'icon': icon,
                            'tag': item.get('type', 'Location'),
                            'city': 'India',
                            'distanceKm': dist_km,
                            'coordinates': [item_lon, item_lat]
                        })
            except Exception as e:
                print(f"[Backend Location Nominatim Search Error]: {e}")

        # Enforce max_radius km restriction across ALL providers (Google + OSM)
        if user_lat and user_lon and results:
            max_radius = get_runtime_setting('location_suggestion_radius_km', 'LOCATION_SUGGESTION_RADIUS_KM', 50, cast=float)
            results = [r for r in results if float(r.get('distanceKm') or 99999) <= max_radius]

        # Filter search results to active ServiceArea polygons/circles if any are enabled
        active_areas_exist = ServiceArea.objects.filter(is_active=True).exists()
        enforce_area = get_runtime_setting('enforce_service_area', 'ENFORCE_SERVICE_AREA', True, cast=bool)
        if enforce_area and active_areas_exist and results:
            in_area_results = []
            for r in results:
                coords = r.get('coordinates') or []
                if len(coords) == 2:
                    ok, _, _ = check_service_area(coords[1], coords[0])
                    if ok:
                        in_area_results.append(r)
            if not in_area_results:
                active_names = ', '.join(sorted({
                    a.city or a.name for a in ServiceArea.objects.filter(is_active=True)
                }))
                return Response({
                    'service_available': False,
                    'code': 'OUTSIDE_SERVICE_AREA',
                    'message': f'This service is not available on selected cities. Active service areas: {active_names}.',
                    'results': []
                }, status=status.HTTP_200_OK)
            results = in_area_results

        # Fuzzy match scoring + spatial clustering / deduplication for related addresses
        if results:
            from difflib import SequenceMatcher
            q_low = query.lower()
            q_tokens = [t for t in q_low.replace(',', ' ').split() if t]

            def _score_result(item):
                t = str(item.get('title') or '').lower()
                sub = str(item.get('subtitle') or '').lower()
                combined = f"{t} {sub}".strip()
                if t.startswith(q_low):
                    match = 1.0
                elif q_low in t:
                    match = 0.88
                elif q_low in combined:
                    match = 0.72
                else:
                    token_hits = sum(1 for tok in q_tokens if tok in combined) / max(len(q_tokens), 1)
                    seq = SequenceMatcher(None, q_low, t[:max(len(q_low) + 8, 12)]).ratio()
                    match = max(token_hits * 0.7, seq * 0.85)
                dist = float(item.get('distanceKm') or 99999)
                dist_score = 1.0 / (1.0 + (dist / 10.0)) if dist < 9999 else 0.1
                return (match * 0.65) + (dist_score * 0.35)

            results.sort(key=_score_result, reverse=True)

            # Cluster & deduplicate identical/nearby addresses (< 120m with same title)
            clustered = []
            for item in results:
                t_norm = ' '.join(str(item.get('title') or '').lower().split())
                coords = item.get('coordinates') or []
                is_dup = False
                for kept in clustered:
                    k_norm = ' '.join(str(kept.get('title') or '').lower().split())
                    if t_norm == k_norm:
                        k_coords = kept.get('coordinates') or []
                        if len(coords) == 2 and len(k_coords) == 2:
                            if calculate_distance(coords[1], coords[0], k_coords[1], k_coords[0]) < 0.12:
                                is_dup = True
                                break
                        else:
                            is_dup = True
                            break
                if not is_dup:
                    clustered.append(item)
            results = clustered

        return Response(results[:6], status=status.HTTP_200_OK)

    # 2. Backend Reverse Geocoding API Endpoint
    @action(detail=False, methods=['get'], url_path='location/reverse', permission_classes=[AllowAny])
    def location_reverse(self, request):
        lat = request.query_params.get('lat')
        lon = request.query_params.get('lon')

        if not lat or not lon:
            return Response({'error': 'lat and lon are required'}, status=status.HTTP_400_BAD_REQUEST)

        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 RaahGo/2.0'
        }
        formatted_address = None

        # 0. Primary when Google Maps is active with API key: Google Geocoding API
        if _is_google_maps_active():
            try:
                g_resp = requests.get(
                    'https://maps.googleapis.com/maps/api/geocode/json',
                    params={'latlng': f'{lat},{lon}', 'key': _get_google_maps_key(), 'language': 'en'},
                    timeout=5,
                )
                if g_resp.status_code == 200:
                    g_results = g_resp.json().get('results', [])
                    if g_results:
                        formatted_address = g_results[0].get('formatted_address')
            except Exception as e:
                logger.warning("Google Reverse Geocode failed (%s). Falling back to Nominatim.", e)

        # 1. Primary: Nominatim Reverse Geocoding
        if not formatted_address:
            try:
                url = f"https://nominatim.openstreetmap.org/reverse?lat={lat}&lon={lon}&format=json&addressdetails=1&zoom=18"
                resp = requests.get(url, headers=headers, timeout=5)

                if resp.status_code == 200:
                    data = resp.json()
                    addr = data.get('address', {})
                    road = (addr.get('road') or addr.get('suburb') or addr.get('neighbourhood') or
                            addr.get('residential') or addr.get('commercial') or addr.get('amenity') or '')
                    city = (addr.get('city') or addr.get('town') or addr.get('suburb') or
                            addr.get('district') or addr.get('state_district') or addr.get('county') or '')
                    state = addr.get('state') or ''

                    parts = [p for p in [road, city, state] if p]
                    if parts:
                        # Remove consecutive duplicates
                        clean_parts = []
                        for p in parts:
                            if not clean_parts or p.lower() != clean_parts[-1].lower():
                                clean_parts.append(p)
                        formatted_address = ', '.join(clean_parts)
                    elif data.get('display_name'):
                        display_parts = [p.strip() for p in data.get('display_name', '').split(',')]
                        formatted_address = ', '.join(display_parts[:3])
            except Exception as e:
                logger.warning("Nominatim Reverse Geocode error: %s", e)

        # 2. Fallback: BigDataCloud Client Reverse Geocode
        if not formatted_address:
            try:
                url = f"https://api.bigdatacloud.net/data/reverse-geocode-client?latitude={lat}&longitude={lon}&localityLanguage=en"
                resp = requests.get(url, headers=headers, timeout=5)
                if resp.status_code == 200:
                    data = resp.json()
                    locality = data.get('locality') or data.get('principalSubdivision') or ''
                    city = data.get('city') or ''
                    state = data.get('principalSubdivision') or ''
                    parts = [locality, city, state]
                    clean_parts = []
                    for p in parts:
                        if p and (not clean_parts or p.lower() != clean_parts[-1].lower()):
                            clean_parts.append(p)
                    if clean_parts:
                        formatted_address = ', '.join(clean_parts)
            except Exception as e:
                print(f"[Backend Reverse Geocode BigDataCloud Error]: {e}")

        # 3. Fallback: Photon Reverse API
        if not formatted_address:
            try:
                url = f"https://photon.komoot.io/reverse?lon={lon}&lat={lat}"
                resp = requests.get(url, headers=headers, timeout=5)
                if resp.status_code == 200:
                    data = resp.json()
                    features = data.get('features', [])
                    if features:
                        props = features[0].get('properties', {})
                        road = props.get('name') or props.get('street') or props.get('district') or ''
                        city = props.get('city') or props.get('state') or props.get('county') or ''
                        parts = [p for p in [road, city, 'India'] if p]
                        formatted_address = ', '.join(parts)
            except Exception as e:
                print(f"[Backend Reverse Geocode Photon Error]: {e}")

        if formatted_address:
            return Response({
                'address': formatted_address,
                'lat': lat,
                'lon': lon
            }, status=status.HTTP_200_OK)

        return Response({'address': f"Location ({float(lat):.4f}, {float(lon):.4f})", 'lat': lat, 'lon': lon}, status=status.HTTP_200_OK)

    # 3. Backend Multi-Route OSRM Proxy API Endpoint
    @action(detail=False, methods=['get'], url_path='location/route', permission_classes=[AllowAny])
    def location_route(self, request):
        pLat = request.query_params.get('pLat')
        pLng = request.query_params.get('pLng')
        dLat = request.query_params.get('dLat')
        dLng = request.query_params.get('dLng')

        if not all([pLat, pLng, dLat, dLng]):
            return Response({'error': 'pLat, pLng, dLat, dLng required'}, status=status.HTTP_400_BAD_REQUEST)

        # 0. Primary when Google Maps is active with API key: Google Directions API (returned in OSRM format)
        if _is_google_maps_active():
            try:
                g_resp = requests.get(
                    'https://maps.googleapis.com/maps/api/directions/json',
                    params={
                        'origin': f'{pLat},{pLng}',
                        'destination': f'{dLat},{dLng}',
                        'mode': 'driving',
                        'alternatives': 'true',
                        'key': _get_google_maps_key(),
                    },
                    timeout=8,
                )
                if g_resp.status_code == 200:
                    g_data = g_resp.json()
                    osrm_routes = []
                    for route in g_data.get('routes', []):
                        leg = (route.get('legs') or [{}])[0]
                        poly = route.get('overview_polyline', {}).get('points', '')
                        osrm_routes.append({
                            'distance': leg.get('distance', {}).get('value', 0),
                            'duration': leg.get('duration', {}).get('value', 0),
                            'geometry': {
                                'type': 'LineString',
                                'coordinates': _decode_google_polyline(poly) if poly else [],
                            },
                            'legs': route.get('legs', []),
                        })
                    if osrm_routes:
                        return Response({'routes': osrm_routes}, status=status.HTTP_200_OK)
            except Exception as e:
                logger.warning("Google Directions failed (%s). Falling back to OSRM.", e)

        try:
            url = f"https://router.project-osrm.org/route/v1/driving/{pLng},{pLat};{dLng},{dLat}?overview=full&geometries=geojson&alternatives=true&steps=true"
            headers = {'User-Agent': 'RaahGo-Routing-Service/1.0'}
            resp = requests.get(url, headers=headers, timeout=8)

            if resp.status_code == 200:
                return Response(resp.json(), status=status.HTTP_200_OK)
        except Exception as e:
            logger.warning("OSRM route engine error: %s", e)

        return Response({'routes': []}, status=status.HTTP_200_OK)
