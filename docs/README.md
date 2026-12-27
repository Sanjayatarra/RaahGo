# RaahGo Documentation Hub

Welcome to the technical documentation repository for **RaahGo** — the real-time ride-hailing, courier logistics, and fleet operations platform.

---

## Primary Documentation Index

The complete, master engineering manuals are located at:
- 👉 **[PROJECT_DOCUMENTATION.md](./PROJECT_DOCUMENTATION.md)** — Master architecture, ERD, and operations manual
- 👉 **[TECHNICAL_REPORT_AND_DEBUG_GUIDE.md](./TECHNICAL_REPORT_AND_DEBUG_GUIDE.md)** — Technical report, fixes applied, H3 + polygon geofencing, Admin runtime settings, and step-by-step debugging playbook

---

## Quick Navigation by Subject

| Topic | Direct Section Link | Summary |
|---|---|---|
| 🚨 **Security Vulnerabilities** | [Section 8: Vulnerability Assessment](./PROJECT_DOCUMENTATION.md#8-comprehensive-security-vulnerability-assessment) | Audit of 10 security findings (OTP leaks, unverified JWT, BOLA/IDOR, mock payments) with code references & remediation roadmap. |
| ⚡ **Core Pipelines** | [Section 6: Core Technical Pipelines](./PROJECT_DOCUMENTATION.md#6-core-technical-pipelines) | In-depth breakdown of Geospatial Redis Telemetry, 4-Stage Matching with Radius Expansion & Locks, and Transactional Outbox Pattern. |
| 🚦 **Traffic & Scalability** | [Section 10: Traffic Management](./PROJECT_DOCUMENTATION.md#10-high-scale-traffic-management--concurrency-blueprint) | Architectural plan for 100k+ concurrent drivers, load balancing, WebSocket stickiness, connection pooling, and Redis geohash clustering. |
| 🔄 **User Processors & Journeys** | [Section 7: System Processors](./PROJECT_DOCUMENTATION.md#7-system-processors--user-journey-lifecycles) | Detailed state machines and flowcharts for Customer (Rider), Driver (Captain), and Admin Operations. |
| 📊 **Completed vs Pending** | [Section 9: Progress Scorecard](./PROJECT_DOCUMENTATION.md#9-project-progress-scorecard-completed-vs-pending) | Granular breakdown of what is 100% completed, in progress, and pending across backend, frontends, and mobile. |
| 🗺️ **Database ERD** | [Section 5: Database Architecture](./PROJECT_DOCUMENTATION.md#5-database-architecture--entity-relationship-model) | Entity-relationship model across users, drivers, vehicles, bookings, wallets, and outbox messages. |
| 🛠️ **Deployment Runbook** | [Section 11: Operations Runbook](./PROJECT_DOCUMENTATION.md#11-operations--deployment-runbook) | Local run commands and systemd production service definitions for ASGI, matching daemons, and outbox processors. |
| 🧭 **H3 Geofencing & Admin Config** | [TECHNICAL_REPORT_AND_DEBUG_GUIDE.md](./TECHNICAL_REPORT_AND_DEBUG_GUIDE.md#6-issues-found--fixes-applied) | Custom `ServiceArea` polygons, Uber H3 (`h3>=4.0.0`) Redis indexing, city-scoped GEO keys, and Admin-managed runtime settings (`seed_system_settings`). |
| 🐞 **Debugging Playbook** | [TECHNICAL_REPORT_AND_DEBUG_GUIDE.md](./TECHNICAL_REPORT_AND_DEBUG_GUIDE.md#8-debugging-playbook-future-error-troubleshooting) | Step-by-step troubleshooting for stuck searches, missing offers, WebSocket `4401`, wallets, outbox, OTP emails, `OUTSIDE_SERVICE_AREA`, and H3 sync. |

---

## Architecture at a Glance

```mermaid
flowchart LR
    A[Clients: Web & Mobile] -->|HTTP / WS| B[Daphne ASGI Gateway]
    B --> C[Django Core Services]
    C <--> D[(MySQL Database)]
    C <--> E[(Redis: Spatial & PubSub)]
    F[Matching Worker] <--> E
    F <--> D
    G[Outbox Worker] <--> D
    G --> E
    G --> H[Firebase FCM]
```

*For complete implementation details, code locations, and technical diagrams, refer to [PROJECT_DOCUMENTATION.md](./PROJECT_DOCUMENTATION.md) and [TECHNICAL_REPORT_AND_DEBUG_GUIDE.md](./TECHNICAL_REPORT_AND_DEBUG_GUIDE.md).*

---

## Quick Server Startup (`start.sh`)

```bash
./start.sh          # Start all 4 tmux sessions (backend: web/matching/outbox, admin, driver, customer)
./start.sh restart  # Restart all sessions after pulling updates
./start.sh migrate  # Run migrations, seed vehicle types & SystemSetting, rebuild H3 Redis indexes, collectstatic
./start.sh stop     # Stop all 4 tmux sessions
```
