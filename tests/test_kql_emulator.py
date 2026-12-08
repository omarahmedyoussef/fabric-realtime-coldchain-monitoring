"""Runs the KQL database schema on the Kusto emulator, ingests the simulated feed
through the real update policies, and checks detections against ground truth.

Set KUSTO_URL (CI starts mcr.microsoft.com/azuredataexplorer/kustainer-linux).
"""
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "simulator"))
sys.path.insert(0, str(ROOT / "tools"))
import build_schema  # noqa: E402
import simulate  # noqa: E402
from kusto import Kusto  # noqa: E402

URL = os.getenv("KUSTO_URL")
pytestmark = pytest.mark.skipif(not URL, reason="KUSTO_URL not set (Kusto emulator not running)")
DB = "ColdChain"
WINDOW = "datetime(2026-10-01), datetime(2026-10-03)"


@pytest.fixture(scope="module")
def kql(tmp_path_factory):
    k = Kusto(URL)
    k.wait_ready()
    if any(r["DatabaseName"] == DB for r in k.mgmt("NetDefaultDB", ".show databases")):
        k.mgmt("NetDefaultDB", f".drop database {DB}")
    k.mgmt("NetDefaultDB", f".create database {DB} volatile")
    schema = (ROOT / "workspace" / "KQL_ColdChain.KQLDatabase" / "DatabaseSchema.kql").read_text()
    for cmd in build_schema.commands(schema):
        k.mgmt(DB, cmd)

    out = tmp_path_factory.mktemp("sim")
    simulate.main(["--out", str(out), "--trips", "60", "--seed", "21"])
    lines = (out / "events.jsonl").read_text().splitlines()
    for i in range(0, len(lines), 250):
        k.mgmt(DB, ".ingest inline into table RawEvents with (format='multijson', "
                   "ingestionMappingReference='RawEventsMapping') <|\n" + "\n".join(lines[i:i + 250]))
    truth = json.loads((out / "ground_truth.json").read_text())
    events = [json.loads(l) for l in lines]
    return k, truth, events


def test_schema_applied_from_the_fabric_item(kql):
    k, _, _ = kql
    tables = {r["TableName"] for r in k.mgmt(DB, ".show tables")}
    assert {"RawEvents", "Telemetry", "OrderEvents"} <= tables
    views = {r["Name"] for r in k.mgmt(DB, ".show materialized-views")}
    assert {"TelemetryDedup", "OrderLatest", "Telemetry5m"} <= views
    funcs = {r["Name"] for r in k.mgmt(DB, ".show functions")}
    assert {"ColdChainExcursions", "ColdChainCompliance", "LateOrders", "DeviceHealth", "AlertsToRaise"} <= funcs


def test_update_policies_parse_every_event_and_dedup_removes_retries(kql):
    k, _, events = kql
    tele = [e for e in events if e["event_type"] == "telemetry"]
    raw = k.query(DB, "RawEvents | count")[0]["Count"]
    parsed = k.query(DB, "Telemetry | count")[0]["Count"]
    dedup = k.query(DB, "TelemetryDedup | count")[0]["Count"]
    assert raw == len(events)
    assert parsed == len(tele)
    assert dedup == len({e["event_id"] for e in tele}) < parsed


def test_excursions_match_ground_truth_exactly(kql):
    k, truth, _ = kql
    got = k.query(DB, f"ColdChainExcursions({WINDOW}) | project order_id, duration_min, readings, max_temp_c, min_temp_c, direction")
    key = lambda r: (r["order_id"], round(r["duration_min"], 2), r["readings"], r["direction"])
    expected = sorted(key(x) for x in truth["excursions"])
    assert sorted(key(r) for r in got) == expected
    assert len(expected) >= 3


def test_short_door_spikes_do_not_alert(kql):
    k, truth, events = kql
    spiky = {e["order_id"] for e in events if e["event_type"] == "telemetry" and e["temp_c"] > 8 and e["door_open"]}
    flagged = {r["order_id"] for r in k.query(DB, f"ColdChainExcursions({WINDOW}) | distinct order_id")}
    real = {x["order_id"] for x in truth["excursions"]}
    assert spiky - real and not ((spiky - real) & flagged)


def test_late_orders_match_ground_truth(kql):
    k, truth, _ = kql
    got = {r["order_id"] for r in k.query(DB, "LateOrders(datetime(2026-10-03)) | where state == 'delivered_late'")}
    assert got == set(truth["late_orders"])


def test_alerts_and_compliance_are_consistent(kql):
    k, truth, _ = kql
    alerts = k.query(DB, f"AlertsToRaise({WINDOW}) | where alert_type == 'cold_chain_excursion'")
    assert len(alerts) == len(truth["excursions"])
    assert len({a["alert_id"] for a in alerts}) == len(alerts)
    comp = k.query(DB, f"ColdChainCompliance({WINDOW}) | summarize trips = sum(trips), bad = sum(trips_with_excursion)")[0]
    assert comp["trips"] == 60
    assert comp["bad"] == len({x["order_id"] for x in truth["excursions"]})
