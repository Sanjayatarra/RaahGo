# RaahGo — Full Technical Report, Fixes Applied & Debugging Guide

> **Last updated:** 2026-12-27  
> **Scope:** Complete end-to-end backend (`project/`, `Apps/`), real-time layer (Redis + Django Channels + FCM), and frontend (`frontend/`) technical architecture, algorithms, security/bug fixes applied, future improvement roadmap, and debugging playbook.

---

## Table of Contents
1. [Project Overview & Architecture](#1-project-overview--architecture)
2. [Directory & Module Map](#2-directory--module-map)
3. [End-to-End Ride Lifecycle (How the Code Works)](#3-end-to-end-ride-lifecycle-how-the-code-works)
4. [Algorithms & Design Patterns Used](#4-algorithms--design-patterns-used)
5. [Redis Keys & WebSocket Events Reference](#5-redis-keys--websocket-events-reference)
6. [Issues Found & Fixes Applied](#6-issues-found--fixes-applied)
7. [Remaining Roadmap (To Make RaahGo Stronger)](#7-remaining-roadmap-to-make-raahgo-stronger)
8. [Debugging Playbook (Future Error Troubleshooting)](#8-debugging-playbook-future-error-troubleshooting)
9. [Quick Verification Commands](#9-quick-verification-commands)

---

## 1. Project Overview & Architecture

RaahGo is a **real-time, multi-service ride-hailing platform** supporting City Rides, Parcel Delivery, and Moving.

| Layer | Technology |
|---|---|
| **Backend API** | Django 5.2 + Django REST Framework (DRF) |
| **Real-Time / WebSockets** | Daphne (ASGI) + Django Channels + `channels_redis` |
| **Primary Database** | MySQL (source of truth for bookings, users, drivers, wallets, outbox) |
| **In-Memory Store / GEO** | Redis (live GPS presence, GEO index, offer reservations, dispatch locks) |
| **Push Notifications** | Firebase Cloud Messaging (`firebase_admin`, with dev simulation fallback) |
| **Auth** | SimpleJWT with custom single-device `session_nonce` (`snonce`) |
| **Frontends** | 3 React 19 + Vite apps: `customer-frontend`, `driver-frontend`, `admin-frontend` |
| **Maps / Routing** | Leaflet / `react-leaflet` (admin), OpenStreetMap Photon API (autocomplete) |

---

## 2. Directory & Module Map

### Backend (`project/` & `Apps/`)
- `project/settings.py` — Django config, MySQL, Redis, Channels, SimpleJWT, logging (`logs/raahgo.log`), CORS, env variables.
- `project/urls.py` — URL routing under `/api/v1/...` and `/api/admin/`.
- `project/asgi.py` — ASGI `ProtocolTypeRouter` wrapping WebSockets in `JWTAuthMiddleware`.
- `Apps/bookings/`
  - `models.py` — `Booking` (with `ALLOWED_TRANSITIONS` state machine), `RideDetail`, `ParcelDetail`, `MovingDetail`, `BookingTracking`, `RideOffer`, `OutboxMessage`.
  - `matching_service.py` — Automated dispatch engine (`MatchingService`).
  - `outbox_service.py` — Transactional outbox dispatcher (`OutboxService`).
  - `views.py` — `BookingViewSet` (`active_ride`, `searching_nearby`, `perform_create`, `calculate_fare`, `accept`, `start_trip`, `complete`, `cancel`, `decline`), `LocationSuggestionView`.
  - `management/commands/run_matching_worker.py` — Background worker cleaning stale GEO members, expiring outdated offers, and triggering matching for `Searching` rides.
  - `management/commands/process_outbox.py` — Polling worker retrying pending/failed `OutboxMessage` rows.
- `Apps/drivers/`
  - `models.py` — `Driver`, `DriverDocument`, `DriverBankAccount`, `DriverEmergencyContact`, `get_max_duty_seconds()`.
  - `driver_api_views.py` — Full driver API (profile, KYC, vehicle, bank, online/offline, location, heartbeat, offers, ride lifecycle, earnings, wallet, ratings, notifications, SOS).
  - `driver_api_urls.py` — Driver API routes under `/api/v1/driver/`.
- `Apps/tracking/`
  - `redis_client.py` — `RedisPresenceService` (presence hashes, GEO indexes, `GEOSEARCH`, atomic Lua reservation release, stale cleanup).
  - `consumers.py` — `DriverSocketConsumer`, `CustomerSocketConsumer`.
  - `channels_middleware.py` — `JWTAuthMiddleware` for WebSocket handshakes.
- `Apps/users/`
  - `authentication.py` — `SingleDeviceJWTAuthentication` + `issue_tokens_for_user()`.
  - `models.py` — `User`, `UserAddress`, `UserDevice`, `SystemSetting`.
- `Apps/wallets/` — `Wallet`, `WalletTransaction`, `WalletViewSet` (`topup`, `debit`).
- `Apps/payments/` — `Payment`, `Refund`, `PaymentViewSet`.
- `Apps/coupons/` — `Coupon`, `CouponViewSet` (`validate_coupon`).
- `Apps/reviews/` — `Rating`, `RatingViewSet` (updates `Driver.rating` average).
- `Apps/notifications/` — `Notification`, `FCMNotificationService`.
- `Apps/vehicles/`, `Apps/services/`, `Apps/common/` — Vehicle types, services, shared utilities.

### Frontends (`frontend/`)
- `frontend/customer-frontend/` — React 19 + Vite + Tailwind v4 (`BookRidePage.jsx`, `RealtimeMap.jsx`, etc.).
- `frontend/driver-frontend/` — React 19 + Vite + Tailwind v4.
- `frontend/admin-frontend/` — React 19 + Vite + `axios` + `leaflet` + `recharts`.

---

## 3. End-to-End Ride Lifecycle (How the Code Works)

```
Customer creates Booking (MySQL: status='Searching', 4-digit ride_pin)
        │
        ▼  transaction.on_commit(...)
MatchingService.start_matching_for_booking(booking_id)
        │  acquires Redis lock: dispatch:lock:<booking_id> (NX EX 90s)
        ▼
run_dispatch_loop()  [overall deadline: 60s, offer window: 15s]
        │
        ├─ 1. Notify customer group `customer_<id>` -> event `ride_searching`
        ├─ 2. Redis GEOSEARCH on `drivers:geo:<vtype>` (2 km → expand to 5 km)
        ├─ 3. Filter: online, available, heartbeat <= 30s, no active ride, not reserved, not rejected
        ├─ 4. For top 3 candidates:
        │       - Redis SET driver:offer_reservation:<driver_id> <token> NX EX 18
        │       - Create RideOffer row in MySQL (status='Pending')
        │       - Send WebSocket `ride_offer` to `driver_<id>`
        │       - Send FCM push notification (TTL = offer window)
        ├─ 5. Poll DB every 500ms until accepted / cancelled / all rejected / window expired
        └─ 6. If 60s deadline exceeded → mark CANCELLED + emit Outbox `no_driver_available`
        │
        ▼  Driver accepts (POST /api/v1/driver/rides/<id>/accept/ or /offers/<id>/accept/)
DriverRideAcceptView
        │  transaction.atomic() with fixed lock order: Booking → Driver → RideOffer
        ├─ Mark RideOffer = Accepted, expire competing Pending offers
        ├─ Booking.driver = driver, Booking.status = Accepted
        ├─ Driver.is_available = False, Driver.active_ride = booking, status = In Trip
        └─ OutboxService.create_message('ride_assigned', payload)
        │
        ▼  on_commit() + process_outbox worker retry
OutboxService.process_single_message()
        ├─ Redis: set_driver_busy(driver_id, ride_id) + release reservation token (Lua)
        ├─ Release competing drivers' reservations & send `offer_closed`
        ├─ WebSocket `ride_assigned` to `customer_<id>` and `ride_<id>`
        └─ FCM push `send_customer_ride_assigned`
        │
        ▼  During trip
DriverSocketConsumer / DriverLocationView
        ├─ Writes GPS to Redis immediately (bypasses MySQL on every tick)
        ├─ Streams `driver_location_update` to `ride_<booking_id>`
        └─ REST endpoint throttles MySQL `Driver` + `DriverLocation` writes to every 30s
        │
        ▼  Pickup & Start
DriverRideArrivedView → status = Arrived
DriverRideStartView   → verifies 4-digit ride_pin → status = In Trip
        │
        ▼  Completion
DriverRideCompleteView (atomic)
        ├─ Booking.status = Completed (if COD → payment_status = Paid)
        ├─ Driver freed (is_available=True, active_ride=None, total_trips += 1)
        ├─ Platform commission deducted (from SystemSetting `platform_commission_percent`)
        ├─ Driver Wallet credited inside transaction.atomic() with select_for_update()
        └─ Outbox `ride_completed` → Redis set_driver_available + WebSocket notification
```

---

## 4. Algorithms & Design Patterns Used

| Area | Algorithm / Pattern | Where |
|---|---|---|
| **Spatial Driver Search** | Redis `GEOSEARCH` (geohash sorted set, `ASC` distance order) | `Apps/tracking/redis_client.py` |
| **Distance Calculation** | **Haversine Formula** ($R = 6371$ km great-circle distance) | `Apps/bookings/views.py` (`calculate_haversine_distance`) |
| **Ride Matching / Dispatch** | **Concurrent Top-3 Batch Broadcast** with **Radius Expansion** (2 km → 5 km) and 60s deadline | `Apps/bookings/matching_service.py` |
| **Atomic Driver Reservation** | Redis `SET ... NX EX` + **Lua compare-and-delete** script (prevents stale cleanup from deleting a newer lock) | `Apps/tracking/redis_client.py` (`RELEASE_RESERVATION_LUA`) |
| **Race Condition Prevention** | MySQL `select_for_update()` inside `transaction.atomic()` with fixed lock hierarchy (`Booking` → `Driver` → `RideOffer`) | `Apps/drivers/driver_api_views.py` |
| **Reliable Event Delivery** | **Transactional Outbox Pattern** (`OutboxMessage` + `transaction.on_commit` + polling retry worker) | `Apps/bookings/outbox_service.py`, `process_outbox.py` |
| **Single-Device Auth** | Rotating 64-hex cryptographic `session_nonce` stored on `User` and verified via JWT `snonce` claim | `Apps/users/authentication.py`, `channels_middleware.py` |
| **Fare Calculation** | Linear: `base_fare + (distance_km * per_km_rate) + (duration_mins * per_min_rate)` + 5% tax | `Apps/bookings/views.py` (`calculate_fare`) |
| **Coupon Discount** | Flat or percentage with `min_booking_amount` and `max_discount_amount` cap | `Apps/coupons/views.py` |
| **Driver Rating** | Simple arithmetic mean (`Avg('rating')`) | `Apps/reviews/views.py` |
| **Location Autocomplete** | OpenStreetMap **Photon API** proxy + Haversine max-radius filter | `Apps/bookings/views.py` (`LocationSuggestionView`) |
| **State Machine Rules** | Explicit `ALLOWED_TRANSITIONS` dictionary + `can_transition_to()` on `Booking` | `Apps/bookings/models.py` |

### Haversine Formula Reference
$$a = \sin^2\left(\frac{\Delta\phi}{2}\right) + \cos(\phi_1)\cos(\phi_2)\sin^2\left(\frac{\Delta\lambda}{2}\right)$$
$$c = 2 \cdot \operatorname{atan2}(\sqrt{a}, \sqrt{1-a}), \qquad d = R \cdot c \quad (R = 6371\text{ km})$$

### Normalized Vehicle-Type Mapping (`RedisPresenceService._normalize_vtype`)
- `bike` / `two` / `moto` → `bike`
- `auto` / `rick` → `auto`
- `truck` / `tempo` / `freight` → `freight`
- `comfort` / `sedan` / `premium` → `comfort`
- Everything else → `cab`

---

## 5. Redis Keys & WebSocket Events Reference

### Redis Keys
| Key Pattern | Type | Purpose / TTL |
|---|---|---|
| `driver:presence:<driver_id>` | Hash | Live lat/lng, vehicle_type, online/available flags, `active_ride_id`, `last_heartbeat` (TTL: `DRIVER_PRESENCE_TTL_SECONDS`, default 60s) |
| `drivers:geo` | Sorted Set (GEO) | All online & available drivers |
| `drivers:geo:<norm_vtype>` | Sorted Set (GEO) | Online & available drivers segmented by vehicle type |
| `drivers:geo:area:<area_id>:<norm_vtype>` | Sorted Set (GEO) | City-scoped online & available drivers (prevents cross-city matching) |
| `h3:area:<area_id>` | Set | Uber H3 hexagonal cell IDs covering an active `ServiceArea` polygon/circle |
| `h3:active_areas` | Set | IDs of all active `ServiceArea` records indexed in H3 |
| `raahgo:active_service_areas` | Django Cache | Cached pre-normalized active `ServiceArea` polygons (auto-invalidated on save/delete) |
| `driver:offer_reservation:<driver_id>` | String (UUID token) | Exclusive pending offer lock (`SET NX EX`, default 18s) |
| `dispatch:lock:<booking_id>` | String (`"1"`) | Prevents duplicate matching loops for the same booking (`SET NX EX`, 90s) |
| `customer:location:<customer_id>` | Hash | Customer live coordinates (TTL: 60s) |

### WebSocket Endpoints & Groups
- Driver group: `driver_<driver_id>` → events: `connection_ack`, `location_ack`, `heartbeat_ack`, `track_ride_ack`, `ride_offer`, `offer_closed`, `ride_assigned`, `ride_cancelled`, `ride_completed`
- Customer group: `customer_<customer_id>` → events: `connection_ack`, `location_ack`, `track_ride_ack`, `ride_searching`, `ride_assigned`, `driver_location_update`, `no_driver_available`, `ride_completed`, `ride_cancelled`
- Active ride telemetry group: `ride_<booking_id>` → receives `driver_location_update`, `ride_assigned`, `ride_cancelled`, `ride_completed`

---

## 6. Issues Found & Fixes Applied

The following fixes were implemented directly in the codebase during this review:

| # | Severity | File | Issue Found | Fix Applied |
|---|---|---|---|---|
| 1 | **Critical** | `Apps/drivers/driver_api_views.py` | `get_driver_from_request()` decoded JWTs with `verify_signature: False`, allowing forged tokens. | Replaced with proper `rest_framework_simplejwt.tokens.AccessToken` verification + `is_active` check + `snonce` single-device session nonce check. Invalid tokens immediately return `None`. |
| 2 | **Critical** | `Apps/wallets/views.py` | `WalletViewSet.topup` and `debit` updated `wallet.balance` without `transaction.atomic()` or `select_for_update()` (double-spend race condition). | Wrapped both in `transaction.atomic()` with `Wallet.objects.select_for_update()`, quantized decimals to `0.01`, and validated `amount` parsing. |
| 3 | **Critical** | `Apps/drivers/driver_api_views.py` | `DriverWalletAddMoneyView` and `DriverWalletWithdrawView` had no row locking and did not reject negative/zero amounts. | Wrapped both in `transaction.atomic()` with `Wallet.objects.select_for_update()`, added `Decimal` validation, and rejected `amount <= 0`. |
| 4 | **High** | `Apps/tracking/consumers.py` | `DriverSocketConsumer.track_ride` joined any `ride_<id>` without checking if the driver was assigned to that ride, and didn't discard the previous group. | Added `_is_driver_booking(ride_id)` check and `group_discard` for the previous `active_ride_group`. |
| 5 | **High** | `Apps/tracking/redis_client.py` | `find_nearby_eligible_drivers` fell back to `drivers:geo` when `drivers:geo:<vtype>` didn't exist, mixing all vehicle types and wasting candidate slots. | Removed the fallback so it cleanly returns `[]` when no drivers of the requested vehicle type are indexed. |
| 6 | **High** | `Apps/tracking/redis_client.py` | `clean_stale_geo_members` used `r.keys("drivers:geo:*")`, which blocks Redis under load. | Replaced with non-blocking `r.scan_iter(match="drivers:geo:*", count=100)`. |
| 7 | **Medium** | `project/settings.py` | `SECRET_KEY`, `DEBUG = True`, and `CORS_ALLOW_ALL_ORIGINS = True` were hardcoded. | Loaded `SECRET_KEY`, `DEBUG`, `CORS_ALLOW_ALL_ORIGINS`, and `CORS_ALLOWED_ORIGINS` from environment variables (with local dev defaults preserved). |
| 8 | **Medium** | `Apps/drivers/driver_api_views.py` | `DriverEarningsView` hardcoded `0.10` (10%) commission while `DriverRideCompleteView` read `platform_commission_percent` from `SystemSetting`. | Added a shared `get_platform_commission_percent()` helper used in both views. |
| 9 | **Medium** | `Apps/bookings/models.py` | No centralized definition of valid `Booking` status transitions. | Added `ALLOWED_TRANSITIONS` dictionary and `can_transition_to(new_status)` method on `Booking`. |
| 10 | **High** | `Apps/users/driver_auth_views.py`, `Apps/users/customer_views.py` | `User.is_active` defaults to `False`, so verifying OTP logged `Creating token for inactive user` and caused JWT/WebSocket auth checks (`is_active=True`) to reject new drivers/customers. | Explicitly set `user.is_active = True` in `DriverVerifyOTPView`, `DriverVerifySignupOTPView`, and `CustomerVerifyOTPView` before `issue_tokens_for_user()` (keeping `is_verified = False` for pending Driver KYC). |
| 11 | **Medium** | `Apps/users/views.py`, `Apps/users/driver_auth_views.py`, `Apps/users/customer_views.py` | `send_otp_email()` was only called when `email` was provided; phone-only OTP/register requests sent no email. | Upgraded `send_otp_email(email, otp_code, target=None, role=None, purpose=None)` to fall back to `OTP_NOTIFICATION_EMAIL` or `EMAIL_HOST_USER` when no email is supplied, and wired it into `DriverSendOTPView`, `DriverSignupView`, `DriverResendOTPView`, `CustomerSendOTPView`, and `CustomerSignupView` with `'email_sent'` in the response. |
| 12 | **Feature** | `Apps/services/models.py`, `Apps/services/geofence.py`, `Apps/services/views.py`, `Apps/services/admin.py` | No city/polygon geofencing to restrict bookings and drivers to active operating areas. | Added `ServiceArea` model (custom **polygon GeoJSON** with Ray-Casting check + optional circle fallback), Django Admin editor, `/api/v1/services/areas/` CRUD + `/check/` endpoint, and enforced it in `BookingViewSet.perform_create`, `CustomerRidesView.post`, and `DriverStatusOnlineView` (fail-open when zero active zones exist). |
| 13 | **Feature** | `Apps/services/config.py`, `Apps/users/admin.py`, `Apps/bookings/matching_service.py`, `Apps/tracking/redis_client.py` | Operational configs (matching radius, offer window, deadline, heartbeat timeout, presence TTL, OTP fallback email, etc.) required editing `.env` and restarting the server. | Added `get_runtime_setting()` (priority: **Admin `SystemSetting` → `.env` → default**), registered `SystemSetting` in Django Admin with inline editing, added `seed_system_settings` command, and wired matching, Redis presence/heartbeat, and OTP email fallback to read live from Admin settings. *(Secrets like `SECRET_KEY`, `DB_PASSWORD`, and `EMAIL_HOST_PASSWORD` stay in `.env`.)* |
| 14 | **Scale** | `Apps/services/geofence.py`, `Apps/services/models.py`, `Apps/tracking/redis_client.py`, `Apps/bookings/matching_service.py` | Active `ServiceArea` polygons were queried from MySQL on every request, and `GEOSEARCH` queried a single global vehicle index across all cities. | Added `raahgo:active_service_areas` cache (invalidated by `post_save`/`post_delete` signals) and city-scoped Redis GEO keys (`drivers:geo:area:<area_id>:<vtype>`) so Lucknow rides only search Lucknow captains. |
| 15 | **Scale** | `Apps/services/h3_service.py`, `Apps/services/geofence.py`, `Apps/services/config.py` | Pure ray-casting runs on every coordinate even when far outside an enabled city. | Added **Uber H3 (`h3` 4.5.1)** hexagonal indexing on top of existing `ServiceArea` polygons + Redis (`h3:area:<area_id>`). Provides O(1) Redis `SISMEMBER` pre-rejection before exact ray-casting on border cells, plus `latlng_to_h3()` ready for future surge pricing & heatmaps. |

---

## 7. Remaining Roadmap (To Make RaahGo Stronger)

These items are **not yet changed** and are recommended for your next iterations:

1. **Enforce DRF Auth on all endpoints (breaking change — coordinate with frontends):**
   - Many views in `driver_api_views.py` and `BookingViewSet` still have `authentication_classes = []` / `permission_classes = [AllowAny]` and accept `driver_id`/`customer_id` query parameters. Once your React apps consistently send `Authorization: Bearer <token>`, switch all protected endpoints to `SingleDeviceJWTAuthentication` + `IsAuthenticated`.
2. **Server-side authoritative fare calculation:**
   - Recompute `base_fare`, `tax_amount`, and `total_fare` inside `BookingViewSet.perform_create()` instead of trusting frontend values (`BookRidePage.jsx` currently keeps fallback `VEHICLE_RATES`).
3. **Replace background threads with Celery / ARQ / Redis Streams:**
   - `MatchingService.start_matching_for_booking()` spawns a `threading.Thread` inside the web process, which can be lost on server restart. Move dispatch tasks to a durable task queue.
4. **Weighted Driver Scoring Algorithm:**
   - Upgrade from pure nearest-distance to:
     $$\text{Score} = w_1 \cdot \text{ETA}_{\text{norm}} + w_2 \cdot (1 - \text{rating}_{\text{norm}}) + w_3 \cdot \text{idle\_bonus} + w_4 \cdot \text{cancel\_penalty}$$
5. **Real Road Routing & ETA (OSRM / Google Directions / Mapbox):**
   - Use actual road distance and ETA instead of Haversine straight-line distance (keep Haversine as fallback).
6. **Dynamic Surge Pricing (Uber H3 Hexagons):**
   - Track `demand` (searching bookings) and `supply` (online drivers) per H3 cell in Redis; apply a capped multiplier (`1.0x`–`2.5x`) and lock it on the `Booking`.
7. **Payment Gateway Verification & Idempotency:**
   - Replace direct wallet recharge in `DriverWalletAddMoneyView` with Razorpay/Stripe webhook verification (HMAC signature + idempotency key).
8. **Waiting Fee, Cancellation Penalty & Coupon Usage Enforcement:**
   - Add `arrived_at` to `Booking` to calculate waiting fees after `driver_wait_time`. Atomically increment `Coupon.times_used` on booking creation.
9. **Persist SOS & Support Tickets:**
   - Replace stubbed responses in `DriverSosView` and `DriverSupportTicketsView` with real DB models and ops alerts.
10. **Automated Test Suite:**
    - Add integration tests for concurrent double-accept, offer expiry, PIN validation, wallet double-spend, and outbox retries.

---

## 8. Debugging Playbook (Future Error Troubleshooting)

### Logs Location
All Django app logs (`bookings`, `drivers`, `users`, `tracking`, `notifications`, `services`) write to both console and:
```
logs/raahgo.log
```
Format: `[YYYY-MM-DD HH:MM:SS] LEVEL logger: message`

### Problem 1: Customer stuck on "Searching for Driver"
1. **Check matching lock & booking status**
   - In MySQL: verify `bookings.status = 'Searching'` and check `booking_trackings` rows for that booking.
   - In Redis: check if `dispatch:lock:<booking_id>` exists. If it's stuck from a crashed worker, it auto-expires after 90s (or delete manually: `DEL dispatch:lock:<booking_id>`).
2. **Check if any driver is in the GEO index for that vehicle type**
   - Check `RedisPresenceService._normalize_vtype(vehicle_type)`.
   - In Redis:
     ```
     EXISTS drivers:geo:bike
     ZRANGE drivers:geo:bike 0 -1 WITHSCORES
     HGETALL driver:presence:<driver_id>
     ```
   - Verify `is_online == "1"`, `is_available == "1"`, `active_ride_id == ""`, and `now - last_heartbeat <= 30`.
3. **Check active offer reservation**
   - `GET driver:offer_reservation:<driver_id>` — if present, the driver is locked to another offer and will be skipped.
4. **Check logs** for `[MatchingEngine]` lines in `logs/raahgo.log`.

### Problem 2: Driver doesn't receive Ride Offer popup
1. Verify driver is **connected via WebSocket** (look for `[DriverSocket] Driver <id> connected to driver_<id>` in logs).
2. Verify `run_matching_worker` and `process_outbox` management commands are running if you rely on retries/cleanup.
3. Check `ride_offers` table in MySQL: was a `RideOffer` row created with `status='Pending'` and `expires_at > NOW()`?
4. If the driver app is in the background, check FCM logs (`[FCM]` or `[FCM Dev Simulation]`). If `firebase-credentials.json` is missing, FCM runs in mock mode.

### Problem 3: WebSocket closes immediately with code `4401`
1. `JWTAuthMiddleware` rejected the handshake. Check:
   - Was `?token=<access_token>` (or `Authorization: Bearer ...` / `Sec-WebSocket-Protocol: token.<jwt>`) sent?
   - Is the access token expired?
   - Did the user log in on another device? (Single-device `snonce` mismatch rejects older tokens.)
   - Is `user.is_active == True`?

### Problem 4: Double-accept or `409 Conflict` on Accept
- Expected codes from `DriverRideAcceptView`:
  - `RIDE_CANCELLED` — customer cancelled before driver tapped accept.
  - `ALREADY_ACCEPTED` — another driver won the `select_for_update()` lock first.
  - `DRIVER_BUSY` — `driver.active_ride_id` is already set to another booking.
  - `OFFER_EXPIRED` — `timezone.now() > offer.expires_at`.
  - `OFFER_REJECTED` — driver already rejected this offer.
- If a driver appears permanently stuck as busy, check `drivers.active_ride_id` in MySQL and `HGETALL driver:presence:<driver_id>` in Redis.

### Problem 5: Wallet balance mismatch or earnings difference
1. Commission is now read from `SystemSetting('platform_commission_percent', '10')` via `get_platform_commission_percent()`. Check the value in Django Admin → `SystemSetting`.
2. Check `wallet_transactions` ordered by `created_at DESC` for duplicate `reference_id` entries.
3. Verify `DriverRideCompleteView` ran inside `transaction.atomic()` and logged `Driver completed ride | ... net_fare=... commission_pct=...`.

### Problem 6: Customer gets `outbox` / missing real-time update after ride accept/cancel/complete
1. Query `outbox_messages` in MySQL:
   ```sql
   SELECT id, event_type, status, retry_count, last_error, created_at
   FROM outbox_messages
   WHERE status != 'Processed'
   ORDER BY created_at DESC LIMIT 20;
   ```
2. Ensure the outbox worker is running:
   ```bash
   python manage.py process_outbox --interval 1.0 --batch-size 50
   ```
3. Check Redis Channels layer health (DB `1` by default via `REDIS_CHANNEL_URL`).

### Problem 7: OTP Email Not Sent or `Creating token for inactive user` Warning
1. **Inactive user warning** — Verify `user.is_active == True` in MySQL (`users` table). Newly verified drivers/customers are now activated automatically inside `DriverVerifyOTPView`, `DriverVerifySignupOTPView`, and `CustomerVerifyOTPView`. Note: `is_verified` remains `False` for drivers until KYC approval.
2. **Phone-only OTP email fallback** — `send_otp_email()` resolves recipient in this order:
   - Explicit `email` passed in request
   - Existing user's `email` on the account
   - `SystemSetting('otp_notification_email')` (editable in Django Admin)
   - `OTP_NOTIFICATION_EMAIL` env var
   - `EMAIL_HOST_USER` env var (from `.env`)
3. Check the API response field `"email_sent": true/false`. If `false`, check `logs/raahgo.log` for SMTP errors (`EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`).

### Problem 8: Booking / Driver Rejected with `OUTSIDE_SERVICE_AREA`
1. Open **Django Admin → Service Areas (Geofences)** (`/admin/services/servicearea/`) or query `GET /api/v1/services/areas/?all=true`.
2. Check if at least one `ServiceArea` has `is_active = True`. (When zero areas are active, all locations are allowed.)
3. Verify `polygon_geojson` contains at least 3 `[lat, lng]` points (or a valid GeoJSON `Polygon`). If empty, `center_latitude`, `center_longitude`, and `radius_km` are used as fallback.
4. Test any point directly:
   ```
   POST /api/v1/services/areas/check/
   { "lat": 28.4595, "lng": 77.0266 }
   ```
5. To temporarily disable geofencing without deleting zones, set `SystemSetting` key `enforce_service_area` to `false` in Django Admin.

### Problem 9: Uber H3 Index / City-Scoped GEO Out of Sync
1. Inspect Redis H3 sets:
   ```
   SMEMBERS h3:active_areas
   SCARD h3:area:<area_id>
   ZRANGE drivers:geo:area:<area_id>:bike 0 -1 WITHSCORES
   ```
2. Force a full rebuild from Python shell:
   ```python
   from services.geofence import invalidate_service_areas_cache
   invalidate_service_areas_cache()  # clears cache & rebuilds all Redis H3 sets
   ```
3. `h3_resolution` defaults to `7` (~5.16 km² per hexagon). Smaller numbers = bigger cells, larger numbers (e.g. `8`) = finer cells. Changing it rebuilds on next save/invalidation.
4. If Redis is temporarily down or `h3` is missing, `is_cell_in_area_h3()` returns `None` and `geofence.py` automatically falls back to exact ray-casting.

---

## 9. Quick Verification Commands

Run from `d:\Sanjay\my_dir\testing\RaahGo`:

```powershell
# 1. Check Python syntax of modified files
.\venv\Scripts\python.exe -m py_compile Apps\tracking\redis_client.py Apps\tracking\consumers.py Apps\wallets\views.py Apps\drivers\driver_api_views.py Apps\bookings\models.py Apps\users\views.py Apps\users\driver_auth_views.py Apps\users\customer_views.py project\settings.py

# 2. Django system check
.\venv\Scripts\python.exe manage.py check

# 3. Start background workers (separate terminals in production / dev)
.\venv\Scripts\python.exe manage.py run_matching_worker --interval 2.0
.\venv\Scripts\python.exe manage.py process_outbox --interval 1.0 --batch-size 50

# 4. Run ASGI server (required for WebSockets)
daphne -b 0.0.0.0 -p 8000 project.asgi:application
```

### Linux Server (`start.sh` — 4 tmux sessions)
```bash
# Start all 4 sessions (backend: web/matching/outbox, admin, driver, customer)
./start.sh

# Restart everything after pulling new code / migrations
./start.sh restart

# Stop all sessions
./start.sh stop

# Run only migrations + seed_vehicle_types + seed_system_settings + H3 rebuild + collectstatic
./start.sh migrate

# Attach to logs / terminal sessions
tmux attach -t backend     # windows: web (Daphne), matching, outbox
tmux attach -t admin
tmux attach -t driver
tmux attach -t customer
```
