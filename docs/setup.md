# Setup in Microsoft Fabric

1. **Workspace.** Create a workspace on a Fabric capacity (trial is fine). Under **Workspace settings → Git integration**, connect this repository with folder `workspace/`, then choose **Update all**. This creates `EH_ColdChain` (Eventhouse) and `KQL_ColdChain` (KQL database). Fabric applies `DatabaseSchema.kql`, so the tables, mapping, update policies, materialized views and functions all exist.
2. **Eventstream.** Create an Eventstream named `ES_ColdChain`:
   - Source: **Custom endpoint**. Copy its *Event Hub* connection string (with the entity path).
   - Destination: **Eventhouse**, database `KQL_ColdChain`, table `RawEvents`, input format JSON, mapping `RawEventsMapping`, direct ingestion.
   - Optional second destination: **Activator**, for a stream-level rule such as `temp_c > 12`.
3. **Send data.**
   ```bash
   pip install -r requirements.txt
   export EVENTSTREAM_CONNECTION="Endpoint=sb://...;EntityPath=..."
   python simulator/simulate.py --sink eventstream --trips 200 --start 2026-12-08T06:00:00
   ```
4. **Check.** Run `RawEvents | count`, then `ColdChainExcursions(ago(2d), now())`.
5. **Dashboard.** Create a Real-Time Dashboard. Add the parameters `_startTime`/`_endTime` (time range) and `_city` (from `Telemetry | distinct city`), then add one tile per query in `kql/05_dashboard_tiles.kql`.
6. **Alerts.** Follow `activator/alert-rules.md`.
7. **OneLake.** Turn on OneLake availability for `Telemetry` and `OrderEvents`. Spark and Power BI can then join them with the lakehouse project's `fact_delivery`.
