# Real-Time Cold-Chain Monitoring on Microsoft Fabric

[![CI](https://github.com/omarahmedyoussef/fabric-realtime-coldchain-monitoring/actions/workflows/ci.yml/badge.svg)](https://github.com/omarahmedyoussef/fabric-realtime-coldchain-monitoring/actions/workflows/ci.yml)

Insulin, vaccines and biologics must stay between **2 °C and 8 °C** from the pharmacy to the patient's door. This project uses **Fabric Real-Time Intelligence** to watch every cold box on every delivery, live:
- it detects real temperature excursions within seconds
- it ignores the harmless door-open spikes that flood naive alerting
- it flags late deliveries and silent devices
- it pushes alerts to the dispatcher through Activator

> **Portfolio project.** The fleet is simulated (`simulator/`), but the KQL database is real. Its schema, update policies, materialized views and functions live in `kql/` and in the Fabric item `workspace/KQL_ColdChain.KQLDatabase`. CI runs them on the official **Kusto emulator** and checks every detection against ground truth.

## Architecture

```mermaid
flowchart LR
    D[Cold boxes + courier app<br/>telemetry every 30 s<br/>order status events] -->|Event Hub protocol| ES[Eventstream<br/>custom endpoint]
    ES --> R[(RawEvents<br/>dynamic, 7-day retention)]
    ES -.-> ACT
    subgraph EH[Eventhouse EH_ColdChain / KQL_ColdChain]
        R -->|update policy<br/>ParseTelemetry| T[(Telemetry)]
        R -->|update policy<br/>ParseOrderEvents| O[(OrderEvents)]
        T --> MV1[[TelemetryDedup<br/>MV: take_any by event_id]]
        T --> MV3[[Telemetry5m<br/>MV: 5-min aggregates]]
        O --> MV2[[OrderLatest<br/>MV: arg_max by order_id]]
        MV1 --> F1{{ColdChainExcursions}}
        MV2 --> F2{{LateOrders · DeviceHealth}}
        F1 & F2 --> F3{{AlertsToRaise}}
    end
    F1 & F2 & MV3 --> RTD[Real-Time Dashboard]
    F3 --> ACT[Activator] --> TEAMS[Teams / email<br/>dispatcher & pharmacist]
    EH -->|OneLake availability| OL[(OneLake Delta<br/>joins with the lakehouse<br/>companion project)]
```

## The detection problem, done properly

A naive rule such as "alert if temp > 8 °C" fires on every delivery, because the box is opened at pickup and at the customer's door. `ColdChainExcursions()` instead finds **sustained** excursions with a gaps-and-islands pattern:

1. It reads de-duplicated telemetry. Devices resend on poor coverage, and the `TelemetryDedup` materialized view removes those resends once, at ingestion.
2. It re-orders readings per device and order, because 3% of messages arrive late.
3. It marks each reading in or out of range, and starts a new "run" whenever the state, device or order changes (`prev()` + `row_cumsum()`).
4. It keeps only out-of-range runs lasting **≥ 10 minutes**. Severity is `critical` when a run lasts 30+ minutes, peaks at 12 °C or more, or falls near freezing.

The thresholds are parameters, so a stricter product class (vaccines, for example) can use its own limits.

## What it demonstrates

| Area | Implementation |
| --- | --- |
| **Streaming ingestion** | Eventstream custom endpoint (Event Hub protocol) into a raw `dynamic` table with a JSON ingestion mapping. |
| **Parse on ingest** | Transactional update policies, so a parse failure fails the ingestion and nothing is lost silently. They write typed `Telemetry` and `OrderEvents` tables. |
| **Exactly-once view** | A materialized view de-duplicates by `event_id`. `arg_max` gives the latest status per order. 5-minute aggregates feed the charts cheaply. |
| **Analytics in KQL** | Gaps-and-islands excursion detection, cold-chain compliance by pharmacy, late orders against the promised slot, device health (silent devices, low battery). |
| **Alerting** | `AlertsToRaise()` returns one row per alert with a stable `alert_id`, for Activator to route to Teams or email ([rules](activator/alert-rules.md)). |
| **Dashboard** | Real-Time Dashboard tiles for live temperatures against limits, active excursions, compliance by pharmacy, couriers on a map, on-time % by city and device health ([queries](kql/05_dashboard_tiles.kql)). |
| **Retention & cost** | 7-day raw retention and 365-day typed retention. Data is available in OneLake for Spark and Power BI. |
| **Infrastructure as code** | Eventhouse and KQL database as Fabric Git items. `DatabaseSchema.kql` is generated from `kql/`, and CI fails if they drift. |
| **Testing** | CI starts the Kusto emulator, applies the database schema from the Fabric item, ingests the simulated feed through the real update policies, then asserts exact agreement with ground truth. |

## Tested against ground truth

The simulator produces 60 trips with every kind of noise a real fleet sends: duplicates, out-of-order messages, sensor drop-outs, door spikes, cooler failures and freezing. It also writes `ground_truth.json`. CI proves that:

- **Parsing is complete.** Every raw event is parsed, and the dedup view removes exactly the duplicated messages.
- **Excursions match exactly.** `ColdChainExcursions()` returns the same excursions as the ground truth: same orders, same durations, same reading counts, same direction.
- **Door spikes do not alert.** No trip with only door-open spikes raises an alert.
- **Late orders match.** `LateOrders()` returns exactly the orders delivered after their promised slot.
- **Alerts are consistent.** Alerts and compliance agree with the detections.

## Repository layout

```
kql/01_tables.kql               raw + typed tables, mapping, retention
kql/02_update_policies.kql      parse functions + transactional update policies
kql/03_materialized_views.kql   dedup, latest status, 5-minute aggregates
kql/04_functions.kql            excursions, compliance, late orders, device health, alerts
kql/05_dashboard_tiles.kql      Real-Time Dashboard tile queries
workspace/EH_ColdChain.Eventhouse, KQL_ColdChain.KQLDatabase   Fabric Git items
simulator/simulate.py           fleet simulator -> JSONL or Eventstream
activator/alert-rules.md        Activator rules and Teams message
docs/setup.md                   step-by-step Fabric setup
tests/                          simulator tests + KQL tests on the Kusto emulator
tools/build_schema.py           builds DatabaseSchema.kql from kql/
```

## Run it in Fabric

See [docs/setup.md](docs/setup.md). In short:
1. Sync `workspace/` to a Fabric workspace, which creates the Eventhouse and database with the full schema.
2. Create an Eventstream with a custom endpoint source and the KQL database as destination (table `RawEvents`, mapping `RawEventsMapping`).
3. Run `python simulator/simulate.py --sink eventstream`.
4. Add the dashboard tiles and the Activator rule.

## Run the tests locally

```bash
docker run -d -e ACCEPT_EULA=Y -p 8080:8080 mcr.microsoft.com/azuredataexplorer/kustainer-linux:latest
pip install -r requirements.txt
KUSTO_URL=http://localhost:8080 pytest -q tests
```

---
Built by **Omar Youssef**, Microsoft Certified: Fabric Data Engineer Associate (DP-700). Companion project: [Medical eCommerce Lakehouse on Fabric](https://github.com/omarahmedyoussef/fabric-medical-commerce-lakehouse).
