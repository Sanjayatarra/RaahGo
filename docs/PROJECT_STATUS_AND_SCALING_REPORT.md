# RaahGo — Project Status & Large-Scale Upgrade Report

> **Last Updated:** 2026-12-28  
> **Purpose:** Single source of truth tracking **completed tasks**, **pending tasks**, and **large-scale architecture upgrades** needed as RaahGo grows.

---

## 1. Completed Tasks

### A. Geofencing, City Isolation & Uber H3
- [x] Added `ServiceArea` model (`Apps/services/models.py`) supporting custom polygon GeoJSON (`[[lat, lng], ...]`, `[{"lat","lng"}]`, or GeoJSON `Polygon`/`Feature`) with optional circle fallback and `enforce_dropoff` flag.
- [x] Created & applied migration `Apps/services/migrations/0002_servicearea.py`.
- [x] Implemented Ray-Casting point-in-polygon check (`Apps/services/geofence.py`) with fail-open behavior when zero active areas exist.
- [x] Added Django cache layer (`raahgo:active_service_areas`, 5-min TTL) with automatic `post_save`/`post_delete` signal invalidation.
- [x] Installed **Uber H3 (`h3>=4.0.0`)** and built `Apps/services/h3_service.py` storing `h3:area:<area_id>` and `h3:active_areas` sets in Redis for O(1) `SISMEMBER` pre-rejection before exact ray-casting.
- [x] Added city-scoped Redis GEO indexes (`drivers:geo:area:<area_id>:<vtype>`) in `Apps/tracking/redis_client.py` with automatic removal when drivers move cities, go busy, or go offline.
- [x] Enforced same-city matching in `Apps/bookings/matching_service.py` (pickup check + candidate area filter + `service_area_id` passed to `GEOSEARCH`).
- [x] Enforced active `ServiceArea` checks in `BookingViewSet.perform_create`, `CustomerRidesView.post`, `DriverStatusOnlineView`, and `ServiceViewSet.location_search` (returns `OUTSIDE_SERVICE_AREA` with `"This service is not available on selected cities."`).
- [x] Blocked customer-side Nominatim fallback in `locationService.js` when backend returns `OUTSIDE_SERVICE_AREA`.
- [x] Fixed stubbed `AdminCitiesView` and `AdminZonesView` (`Apps/users/admin_api_views.py`) to persist lists in MySQL via `SystemSetting`, plus added `<str:pk>/` routes in `Apps/users/admin_urls.py`.

### B. Admin Panel & Runtime Configuration
- [x] Added `get_runtime_setting()` helper (`Apps/services/config.py`) with priority: **Admin `SystemSetting` DB → `.env` → default**.
- [x] Registered `SystemSetting` (inline editable) and `ServiceArea` in Django Admin.
- [x] Added `python manage.py seed_system_settings` command (non-destructive seeding of all operational keys including `h3_resolution`, `enforce_service_area`, matching & Redis timeouts, and map settings).
- [x] Wired live Admin settings into `MatchingService`, `RedisPresenceService`, `send_otp_email`, `geofence.py`, and `services/views.py`.
- [x] Built interactive Leaflet **Service Areas Map** tab in `frontend/admin-frontend/src/pages/locations/Locations.jsx` (draw/undo/clear polygons, edit/pause/delete, live coordinate tester, auto `flyTo` on city selection).
- [x] Added external Indian states/cities JSON (`frontend/admin-frontend/src/data/indiaStatesCities.json`) with dropdowns + `Other (type custom city)` option in the Add City modal.
- [x] Added **Matching & Redis**, **Platform Commission**, **Max Daily Duty Hours**, **OTP Fallback Email**, and **Dual Map Provider** controls to `frontend/admin-frontend/src/pages/settings/Settings.jsx`.

### C. Maps, Location Search & Booking Safety
- [x] Fixed `_get_google_maps_key()` priority so Admin `SystemSetting('maps_api_key')` takes priority over `.env`.
- [x] Added dual map provider toggles (`google_maps_enabled`, `osm_maps_enabled`, `osm_tile_url`, `osm_user_agent`) and **Google Places Autocomplete + Text Search** fallback in `Apps/services/views.py`.
- [x] Replaced `@cache_page` on `tile_proxy_view` with per-provider caching (`raahgo_tile:{provider}:{z}:{x}:{y}`) and `?p={provider}` cache-busting URL in `map_config`.
- [x] Removed raw `maps_api_key` from public `GET /api/v1/services/config/` (returns `has_maps_api_key` boolean instead) and masked `maps_api_key` & `fcm_key` as `type="password"` in Admin Settings.
- [x] Added fuzzy relevance scoring (`SequenceMatcher` + token overlap + distance decay) and `< 120m` spatial deduplication/clustering to `location_search`.
- [x] Added bounded Nominatim `viewbox` around `(user_lat, user_lon)` for accurate small-town suggestions.
- [x] Fixed ghost Drop marker & route in `BookRidePage.jsx` and `RealtimeMap.jsx` when Drop input is empty or cleared.
- [x] Blocked booking without valid non-zero destination coordinates on both frontend (`BookRidePage.jsx`) and backend (`bookings/views.py`, `customer_api_views.py`).

### D. Security, Auth & Reliability Fixes
- [x] Removed `verify_signature: False` JWT decoding in `get_driver_from_request()` (`Apps/drivers/driver_api_views.py`); enforced `SimpleJWT` `AccessToken` signature + `is_active` + `snonce` checks.
- [x] Fixed `Creating token for inactive user` warnings by setting `user.is_active = True` in `DriverVerifyOTPView`, `DriverVerifySignupOTPView`, and `CustomerVerifyOTPView` (keeping driver `is_verified = False` until KYC approval).
- [x] Updated `send_otp_email()` to fall back to `otp_notification_email` / `OTP_NOTIFICATION_EMAIL` / `EMAIL_HOST_USER` for phone-only OTP/register requests, returning `email_sent` in API responses.
- [x] Wrapped wallet `topup`, `debit`, `DriverWalletAddMoneyView`, and `DriverWalletWithdrawView` in `transaction.atomic()` with `select_for_update()` and `amount > 0` validation.
- [x] Unified commission calculation via `get_platform_commission_percent()` across `DriverRideCompleteView` and `DriverEarningsView`.
- [x] Added `_is_driver_booking(ride_id)` ownership verification in `DriverSocketConsumer.track_ride`.
- [x] Replaced blocking `r.keys("drivers:geo:*")` with non-blocking `r.scan_iter(...)` in `RedisPresenceService`.
- [x] Added `ALLOWED_TRANSITIONS` state machine and `can_transition_to()` helper on `Booking`.
- [x] Moved `SECRET_KEY`, `DEBUG`, `CORS_ALLOW_ALL_ORIGINS`, and `CORS_ALLOWED_ORIGINS` to environment variables in `project/settings.py`.

### E. Deployment, Tooling & Documentation
- [x] Fixed missing `@vitejs/plugin-basic-ssl` in `frontend/admin-frontend` (`npm install`).
- [x] Added `allowedHosts: true` and `hmr: { protocol: 'wss', clientPort }` to all 3 `vite.config.js` files.
- [x] Upgraded `start.sh` to run `seed_system_settings`, rebuild H3 Redis indexes, use **Daphne** for ASGI WebSockets, serve production builds (`npm run build && npm run preview`) by default (with `FRONTEND_MODE=dev` override), and added `./start.sh restart`.
- [x] Updated `deploy/nginx/raahgo.conf` with `/opt/RaahGo` paths, gzip compression, and 30-day immutable `/assets/` caching.
- [x] Created/updated [TECHNICAL_REPORT_AND_DEBUG_GUIDE.md](./TECHNICAL_REPORT_AND_DEBUG_GUIDE.md) and [README.md](./README.md).

---

## 2. Pending Tasks (Immediate / Near-Term)

### Priority 1 — Security & Financial Integrity
- [ ] **Rotate & restrict Google Maps API key in Google Cloud Console** (IP restriction `15.206.81.248`, API restrictions: Places, Geocoding, Directions, ensure Billing is linked).
- [ ] **Enforce `IsAuthenticated` + `SingleDeviceJWTAuthentication`** on all `AllowAny` endpoints (`driver_api_views.py`, `BookingViewSet`, `customer_api_views.py`, `wallets/views.py`, `payments/views.py`) once all frontends consistently send `Authorization: Bearer <token>`.
- [ ] **Remove `driver_id` / `customer_id` / `phone_number` query-param fallbacks** from `get_driver_from_request()` and `get_customer_from_request()`.
- [ ] **Real Payment Gateway integration (Razorpay/Stripe):** Replace direct recharge in `DriverWalletAddMoneyView` with verified webhook + HMAC signature verification + idempotency key.
- [ ] **Server-side authoritative fare calculation:** Recompute and lock `base_fare`, `tax_amount`, and `total_fare` inside `BookingViewSet.perform_create()` (never trust client-submitted fare).
- [ ] **Idempotency-Key support** on booking creation, ride accept, ride complete, and wallet/payment mutations.
- [ ] **Set production `.env` values:** `DEBUG=False`, strong random `SECRET_KEY`, `CORS_ALLOW_ALL_ORIGINS=False`, explicit `CORS_ALLOWED_ORIGINS` and `ALLOWED_HOSTS`.
- [ ] **Encrypt sensitive Admin secrets at rest** (e.g., `maps_api_key`, `fcm_key`) in `SystemSetting` or move to a secrets manager.

### Priority 2 — Smart Ride Logic & Missing Features
- [ ] **Weighted Best-Captain Scoring Algorithm** in `MatchingService` (distance/ETA `50%` + rating `25%` + reliability/cancel rate `15%` + idle fairness `10%`), with weights editable in Admin Settings.
- [ ] **Waiting fee & cancellation penalty logic:** Add `arrived_at` timestamp on `Booking`, charge per-minute waiting fee after `driver_wait_time`, and enforce configurable cancellation fees after arrival.
- [ ] **Coupon enforcement:** Atomically increment `Coupon.times_used` on booking creation (`F('times_used') + 1`) and add per-user usage limits.
- [ ] **Persist SOS alerts & Support tickets** to real MySQL models with admin/ops notifications instead of stubbed responses.
- [ ] **Enforce `Booking.can_transition_to()`** inside every ride status endpoint (`accept`, `arrived`, `start_trip`, `complete`, `cancel`).
- [ ] **Add Redis caching for `location/reverse` & `location/search`** (e.g., 5–10 min TTL rounded to ~100m grid) to eliminate duplicate external API calls.
- [ ] **Serve production `dist/` directly via Nginx** (`deploy/nginx/raahgo.conf` + SSL via Certbot) instead of `vite preview`.
- [ ] **Use proper `systemd` services** (`deploy/systemd/raahgo-*.service`) instead of manual tmux sessions for auto-restart on reboot.

### Priority 3 — Testing & Code Quality
- [ ] **Automated tests** covering: concurrent double-accept race, offer expiry + Lua reservation release, PIN verification, wallet double-spend, outbox retry worker, and H3/polygon geofence boundaries.
- [ ] **Code-split `admin-frontend` bundle** (currently > 500 kB single JS chunk) using dynamic imports / Vite manual chunks.
- [ ] **Fix deprecation/missing optional warnings** (`PyMuPDF` `fitz` deprecation, optional `PaddleOCR` import).

---

## 3. Large-Scale Upgrades (10k–100k+ Concurrent Users & Drivers)

| Area | Current Setup | Large-Scale Upgrade Needed |
|---|---|---|
| **Background Dispatch & Tasks** | `threading.Thread` inside web process + polling `run_matching_worker` | Move matching, outbox, FCM, and email jobs to **Celery / ARQ / Redis Streams** with dedicated horizontally scaled workers and dead-letter queues (DLQ). |
| **WebSocket / ASGI Scaling** | Single Daphne process | Run **multiple Daphne/Uvicorn workers** behind Nginx/ALB with WebSocket stickiness, `channels_redis` tuned with sharded pub/sub or Redis Cluster. |
| **Redis Architecture** | Single Redis instance | Move to **Redis Sentinel / Redis Cluster** (separate instances for Cache, GEO/Presence, and Channels/Queue), enable persistence (`AOF`) or quick rebuild scripts, and tune `maxmemory` policies. |
| **Database (MySQL)** | Single MySQL server | Add **read replicas** for admin reports/history/analytics, tune composite indexes (`(status, created_at)`, `(driver_id, status)`, `(customer_id, created_at)`), enable **PgBouncer/ProxySQL connection pooling**, and archive old `booking_trackings` & `outbox_messages`. |
| **Spatial & Surge Pricing** | H3 used for geofence pre-rejection (`h3:area:<id>`) | Full **Uber H3 demand/supply engine**: track live `searching` bookings and `available` drivers per H3 hex in Redis to compute capped dynamic **surge multipliers** (`1.0x–2.5x`) and live admin demand heatmaps. |
| **Routing & ETA** | External Google Directions / public OSRM | Self-hosted **OSRM / Valhalla** cluster (zero per-request cost for ETA/routing) with Google Directions reserved as fallback or for address/place discovery. |
| **Address Search** | Google Places + Photon/Nominatim + Python fuzzy clustering | Dedicated **Elasticsearch / Typesense / Meilisearch** cluster (or cached Google Places + local popular-places index) for sub-50ms autocomplete at high QPS. |
| **Payments & Ledger** | Single `Wallet.balance` column + `WalletTransaction` | **Double-entry immutable ledger**, webhook idempotency table, automated reconciliation jobs, and async payout batching. |
| **Observability & SRE** | File log `logs/raahgo.log` | Structured **JSON logging** with `request_id`/`booking_id` correlation, **Sentry** error tracking, **Prometheus + Grafana** dashboards (match latency, offer accept rate, Redis CPU, WS connections), and uptime alerts. |
| **Security & Edge** | Basic DRF + Nginx | **Rate limiting** (per IP/user/OTP endpoint via Redis/Nginx), WAF/Cloudflare in front, **secrets manager** (AWS Secrets Manager / Vault), automated backups, and CI/CD pipeline (lint + tests + build + zero-downtime deploy). |
| **Mobile Apps** | Web apps (React/Vite) | Native/cross-platform mobile apps (React Native / Flutter) with background GPS batching, adaptive ping intervals (faster during trips, slower when idle), and reliable FCM/APNs push handling. |

---

## Related Documents
- [README.md](./README.md) — Documentation hub & quick commands
- [TECHNICAL_REPORT_AND_DEBUG_GUIDE.md](./TECHNICAL_REPORT_AND_DEBUG_GUIDE.md) — Architecture details & debugging playbook
- [PROJECT_DOCUMENTATION.md](./PROJECT_DOCUMENTATION.md) — Master engineering manual
