import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "simulator"))
import simulate  # noqa: E402


def run(tmp, **kw):
    args = ["--out", str(tmp), "--trips", str(kw.get("trips", 40)), "--seed", str(kw.get("seed", 3))]
    simulate.main(args)
    events = [json.loads(l) for l in (tmp / "events.jsonl").read_text().splitlines()]
    return events, json.loads((tmp / "ground_truth.json").read_text())


def test_deterministic(tmp_path):
    a, _ = run(tmp_path / "a")
    b, _ = run(tmp_path / "b")
    assert a == b


def test_feed_contains_the_noise_a_real_fleet_sends(tmp_path):
    events, truth = run(tmp_path, trips=80)
    ids = [e["event_id"] for e in events]
    assert len(ids) > len(set(ids)), "expected duplicate deliveries"
    tele = [e for e in events if e["event_type"] == "telemetry"]
    assert any(a["ts"] > b["ts"] for a, b in zip(tele, tele[1:]) if a["device_id"] == b["device_id"]), "expected out-of-order"
    assert {e["status"] for e in events if e["event_type"] == "order_status"} == {"dispatched", "delivered"}
    assert truth["excursions"] and truth["late_orders"]


def test_door_spikes_are_not_excursions(tmp_path):
    events, truth = run(tmp_path, trips=80)
    spiky = {e["order_id"] for e in events if e["event_type"] == "telemetry" and e["temp_c"] > 8 and e["door_open"]}
    flagged = {x["order_id"] for x in truth["excursions"] if x["scenario"] == "normal"}
    assert spiky, "door-open spikes should exist"
    assert not flagged, "normal trips with only door spikes must not count as excursions"
    assert all(x["duration_min"] >= 10 for x in truth["excursions"])
