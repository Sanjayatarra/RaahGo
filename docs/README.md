# RaahGo Documentation Hub

Welcome to the technical documentation repository for **RaahGo** — the real-time ride-hailing, courier logistics, and fleet operations platform.

---

## Primary Documentation Index

- 👉 **[PROJECT_STATUS_AND_SCALING_REPORT.md](./PROJECT_STATUS_AND_SCALING_REPORT.md)** — Completed tasks, pending tasks, and large-scale upgrade roadmap
- 👉 **[PROJECT_DOCUMENTATION.md](./PROJECT_DOCUMENTATION.md)** — Master architecture, ERD, and operations manual
- 👉 **[TECHNICAL_REPORT_AND_DEBUG_GUIDE.md](./TECHNICAL_REPORT_AND_DEBUG_GUIDE.md)** — Full technical report, all fixes applied, H3 + polygon geofencing, Admin runtime settings, and step-by-step debugging playbook

---

## Quick Navigation by Subject

| Topic | Direct Section Link | Summary |
|---|---|---|
| 🚨 **Security Vulnerabilities** | [Section 8: Vulnerability Assessment](./PROJECT_DOCUMENTATION.md#8-comprehensive-security-vulnerability-assessment) | Audit of security findings & remediation roadmap (JWT signature checks, wallet locks, API key masking). |
| ⚡ **Core Pipelines** | [Section 6: Core Technical Pipelines](./PROJECT_DOCUMENTATION.md#6-core-technical-pipelines) | Geospatial Redis telemetry, matching with radius expansion & locks, and Transactional Outbox Pattern. |
| 🧭 **H3 Geofencing & Admin Config** | [TECHNICAL_REPORT_AND_DEBUG_GUIDE.md](./TECHNICAL_REPORT_AND_DEBUG_GUIDE.md#6-issues-found--fixes-applied) | Custom `ServiceArea` polygons, Uber H3 (`h3>=4.0.0`) Redis indexing, city-scoped GEO keys, and Admin-managed runtime settings. |
| 🐞 **Debugging Playbook** | [TECHNICAL_REPORT_AND_DEBUG_GUIDE.md](./TECHNICAL_REPORT_AND_DEBUG_GUIDE.md#8-debugging-playbook-future-error-troubleshooting) | Step-by-step troubleshooting for stuck searches, missing offers, WebSocket `4401`, wallets, outbox, OTP emails, `OUTSIDE_SERVICE_AREA`, and H3 sync. |
| 🔄 **User Processors & Journeys** | [Section 7: System Processors](./PROJECT_DOCUMENTATION.md#7-system-processors--user-journey-lifecycles) | State machines and flowcharts for Customer (Rider), Driver (Captain), and Admin Operations. |
| 🗺️ **Database ERD** | [Section 5: Database Architecture](./PROJECT_DOCUMENTATION.md#5-database-architecture--entity-relationship-model) | Entity-relationship model across users, drivers, vehicles, bookings, wallets, and outbox messages. |
| 🚦 **Traffic & Scalability** | [Section 10: Traffic Management](./PROJECT_DOCUMENTATION.md#10-high-scale-traffic-management--concurrency-blueprint) | Plan for scaling concurrent drivers, load balancing, WebSocket stickiness, and connection pooling. |
| 🛠️ **Deployment Runbook** | [Section 11: Operations Runbook](./PROJECT_DOCUMENTATION.md#11-operations--deployment-runbook) | Local & production run commands, Nginx (`deploy/nginx/raahgo.conf`), and systemd service definitions. |

---

## Architecture at a Glance

```mermaid
flowchart LR
    A[Clients: Customer / Driver / Admin] -->|HTTP / WS| B[Daphne ASGI Gateway]
    B --> C[Django REST Core]
    C <--> D[(MySQL Database)]
    C <--> E[(Redis: GEO, H3, Presence, PubSub)]
    F[Matching Worker] <--> E
    F <--> D
    G[Outbox Worker] <--> D
    G --> E
    G --> H[Firebase FCM]
```

---

## How RaahGo Picks a Captain (Ride Dispatch)

### Current Flow (`Apps/bookings/matching_service.py`)
1. **City / Geofence Check:** Confirms pickup coordinates are inside an active `ServiceArea` using **Uber H3** (`h3:area:<area_id>` O(1) Redis `SISMEMBER`) + exact **Ray-Casting**.
2. **City-Scoped Nearest Search:** Queries `drivers:geo:area:<area_id>:<vtype>` in Redis via `GEOSEARCH` (`ASC` straight-line distance). Starts at **2 km** and expands to **5 km** if fewer than 3 candidates are found.
3. **Eligibility Filters:** Excludes captains who are offline, busy on another ride, stale heartbeat (> 30s), already holding a pending offer (`SET NX EX`), or already rejected the booking.
4. **Top-3 Concurrent Offers:** Sends offers simultaneously over WebSocket + FCM (15s window, 60s overall deadline). First captain to accept wins atomically via MySQL `select_for_update()` (`Booking` → `Driver` → `RideOffer` lock order).

### Planned Upgrade: Weighted Best-Captain Scoring
To rank captains by overall quality instead of straight-line distance alone:

$$\text{Score} = (0.50 \times \text{Distance}_{\text{score}}) + (0.25 \times \text{Rating}_{\text{score}}) + (0.15 \times \text{Reliability}_{\text{score}}) + (0.10 \times \text{Fairness}_{\text{score}})$$

- **Distance / Road ETA (`50%`):** Closer captain or shorter Google/OSRM road ETA.
- **Captain Rating (`25%`):** `driver.rating / 5.0`.
- **Reliability (`15%`):** Higher acceptance/completion rate, fewer recent cancellations.
- **Fairness / Idle Time (`10%`):** Slight boost for captains waiting longer between trips.

---

## Key Features Implemented

### 1. Custom City & Polygon Geofencing (`ServiceArea` + Uber H3)
- **Admin Panel → Locations → Service Areas Map:** Draw custom polygon boundaries directly on the Leaflet map (minimum 3 points), toggle **Active** and **Enforce dropoff**, and test any coordinate live.
- **State & City Dropdowns:** Managed via `frontend/admin-frontend/src/data/indiaStatesCities.json` and persisted in MySQL (`admin_cities_list` / `admin_zones_list`).
- **Map auto-centering:** Selecting a city smoothly flies the map to that city's coordinates.
- **City Isolation:** When a city (e.g., *Lucknow*, *Atarra*) is active, bookings, location search, driver online status, and captain matching are restricted to that city. Outside locations return: `"This service is not available on selected cities."` (with Nominatim fallback blocked).
- **Performance:** Active polygons are cached in Django cache (`raahgo:active_service_areas`), auto-invalidated on save/delete, indexed in Redis **Uber H3** sets (`h3:area:<area_id>`), and captains are indexed in city-scoped Redis GEO keys (`drivers:geo:area:<area_id>:<vtype>`).

### 2. Admin-Managed Runtime Settings (`SystemSetting`)
No need to edit `.env` for operational settings — manage them live in **Admin Panel → Settings** (priority: **Admin DB → `.env` → default**):
- **Matching & Redis:** `enforce_service_area`, `matching_initial_radius_km`, `matching_max_radius_km`, `matching_offer_window_seconds`, `matching_overall_deadline_seconds`, `matching_concurrent_offers`, `driver_presence_ttl_seconds`, `driver_heartbeat_timeout_seconds`, `h3_resolution`.
- **Driver & Payments:** `platform_commission_percent`, `driver_max_duty_hours`, `customer_wait_time`, `driver_wait_time`, `wallet_max`, `auto_refund`.
- **Notifications:** `email_enabled`, `otp_notification_email` (fallback email when a driver/customer requests OTP with phone number only), masked `fcm_key`.
- **Maps (Dual Provider):** `maps_provider` (`openstreetmap` | `google` | `cartodb`), `google_maps_enabled`, masked `maps_api_key` (never exposed by public `/api/v1/services/config/`), `osm_maps_enabled`, `osm_tile_url`, `osm_user_agent`.
  - When Google Maps is active with a valid key (Places, Geocoding, Directions APIs enabled + Billing linked), autocomplete uses **Google Places Autocomplete** first (finds small-town shops like local medical stores).
  - Tile proxy caches per provider (`raahgo_tile:{provider}:{z}:{x}:{y}`) with `?p={provider}` cache-busting.
- *(Infrastructure secrets such as `SECRET_KEY`, `DB_PASSWORD`, `REDIS_URL`, and `EMAIL_HOST_PASSWORD` stay in `.env`.)*

### 3. Location Search & Booking Safety
- Fuzzy + token relevance scoring (`SequenceMatcher` + distance decay) with spatial deduplication/clustering (`< 120m`).
- Bounded Nominatim `viewbox` around the user's coordinates for small-town accuracy.
- Customer frontend & backend both **block booking** without valid non-zero destination coordinates (`INVALID_DESTINATION`) and prevent stale cached drop pins from showing when the Drop input is empty.

### 4. Security & Reliability Fixes
- Cryptographic JWT signature + single-device `snonce` verification in `get_driver_from_request()` (removed `verify_signature: False`).
- `transaction.atomic()` + `select_for_update()` on wallet top-up, debit, recharge, and withdrawal endpoints with `amount > 0` validation.
- Unified `get_platform_commission_percent()` across ride completion and earnings endpoints.
- Driver booking ownership verification in `DriverSocketConsumer.track_ride`.
- Non-blocking `r.scan_iter(...)` replacing `r.keys(...)` in Redis stale GEO cleanup.
- Auto-activation (`user.is_active = True`) on OTP verification (eliminating `Creating token for inactive user` warnings while keeping driver `is_verified = False` until KYC approval).
- Environment-based `SECRET_KEY`, `DEBUG`, and `CORS_ALLOW_ALL_ORIGINS`.

---

## Quick Server Startup (`start.sh`)

```bash
./start.sh                    # Start all 4 tmux sessions (backend: web/matching/outbox, admin, driver, customer)
./start.sh restart            # Restart all sessions after pulling updates
./start.sh migrate            # Run migrations, seed vehicle types & SystemSetting, rebuild H3 Redis indexes, collectstatic
./start.sh stop               # Stop all 4 tmux sessions
FRONTEND_MODE=dev ./start.sh  # Optional: run frontends in Vite dev mode instead of production build & preview
```

### Production Nginx (`deploy/nginx/raahgo.conf`)
- Serves built `dist/` bundles from `/opt/RaahGo/frontend/*/dist` with **gzip compression** and **30-day immutable caching** on `/assets/`.
- Proxies `/api/` and `/ws/` to **Daphne** (`127.0.0.1:8000`).

### Checking Active Map Provider
Open `http://<server-ip>:8000/api/v1/services/config/` and inspect `"maps_provider"`, `"has_maps_api_key"`, and `"tile_url"`.
