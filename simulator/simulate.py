"""Cold-chain delivery simulator for Fabric Real-Time Intelligence.

Each cold-chain order (insulin, vaccines, biologics) travels in a smart cold box
that reports temperature every 30 seconds from dispatch to delivery, alongside
order status events. The simulator reproduces what a real fleet sends:

  * normal trips held at 4-6 C, with short door-open spikes at pickup/drop-off
    (above 8 C for a few minutes, which must NOT raise an alert)
  * cooler failures that warm the box past 8 C for 15-45 minutes
  * freezing events (below 2 C) from ice-pack contact
  * sensor drop-outs, duplicate messages and out-of-order (late) messages
  * late deliveries against the promised slot

It also writes ground_truth.json: every excursion (out of 2-8 C for >= 10
minutes) computed from the readings actually sent, so the KQL detection can be
tested against the right answer.

Sinks:
    --sink jsonl        write events to a file (default, used by tests)
    --sink eventstream  send to a Fabric Eventstream custom endpoint
                        (Event Hub-compatible connection string in EVENTSTREAM_CONNECTION)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import uuid
from datetime import datetime, timedelta

import numpy as np

LOW_C, HIGH_C, MIN_MINUTES = 2.0, 8.0, 10
CITIES = {"Riyadh": (24.7136, 46.6753), "Jeddah": (21.4858, 39.1925), "Dammam": (26.4207, 50.0888),
          "Khobar": (26.2172, 50.1971), "Mecca": (21.3891, 39.8579), "Medina": (24.5247, 39.5692)}
READING_EVERY = timedelta(seconds=30)


def iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class Fleet:
    def __init__(self, start: datetime, trips: int, seed: int, failure_rate: float, freeze_rate: float):
        self.rng = np.random.default_rng(seed)
        self.uid = uuid.UUID(int=int(self.rng.integers(0, 2**63)))
        self.start, self.trips = start, trips
        self.failure_rate, self.freeze_rate = failure_rate, freeze_rate
        self.events: list[dict] = []
        self.truth: list[dict] = []
        self.late_orders: list[str] = []
        self._n = 0

    def event_id(self) -> str:
        self._n += 1
        return str(uuid.uuid5(self.uid, str(self._n)))

    def trip(self, i: int) -> None:
        rng = self.rng
        city = list(CITIES)[int(rng.integers(0, len(CITIES)))]
        lat0, lon0 = CITIES[city]
        order_id, device_id = f"O{900000 + i:08d}", f"CBX-{int(rng.integers(1, 60)):03d}"
        courier_id, vendor_id = f"K{int(rng.integers(1, 120)):04d}", f"V{int(rng.integers(1, 40)):03d}"
        dispatched = self.start + timedelta(minutes=int(rng.integers(0, 12 * 60)), seconds=int(rng.integers(0, 60)))
        duration = timedelta(minutes=int(rng.integers(40, 150)))
        delivered = dispatched + duration
        promised = dispatched + timedelta(minutes=int(rng.choice([90, 120, 180])))
        if delivered > promised:
            self.late_orders.append(order_id)
        base = {"order_id": order_id, "device_id": device_id, "courier_id": courier_id, "vendor_id": vendor_id, "city": city}

        def status(s: str, t: datetime) -> dict:
            return {"event_id": self.event_id(), "event_type": "order_status", **base, "status": s, "ts": iso(t),
                    "promised_ts": iso(promised), "is_cold_chain": True}

        self.events.append(status("dispatched", dispatched))

        # ---- temperature model ----
        n = int(duration / READING_EVERY)
        temp = np.empty(n)
        setpoint = float(rng.uniform(4.2, 5.8))
        x = setpoint
        for k in range(n):
            x = setpoint + 0.85 * (x - setpoint) + float(rng.normal(0, 0.12))
            temp[k] = x
        for at in (0, max(0, n - 8)):  # door opens at pickup and at the customer's door
            spike = float(rng.uniform(2.8, 4.2))
            for k in range(at, min(n, at + 8)):  # ~4 min decay: brief, should not alert
                temp[k] += spike * math.exp(-(k - at) / 2.5)
        scenario = "normal"
        r = rng.random()
        if r < self.failure_rate and n > 60:
            scenario = "cooler_failure"
            s0 = int(rng.integers(10, n - 40))
            length = int(rng.integers(30, 90))  # 15-45 min of readings
            peak = float(rng.uniform(10.5, 14.0))
            for k in range(s0, min(n, s0 + length)):
                ramp = min(1.0, (k - s0) / 12)
                temp[k] = max(temp[k], setpoint + ramp * (peak - setpoint))
        elif r < self.failure_rate + self.freeze_rate and n > 60:
            scenario = "freezing"
            s0 = int(rng.integers(10, n - 40))
            for k in range(s0, min(n, s0 + int(rng.integers(26, 50)))):
                temp[k] = min(temp[k], float(rng.uniform(0.2, 1.6)))

        # ---- readings actually sent (drop-outs) ----
        sent = []
        battery = float(rng.uniform(35, 100))
        for k in range(n):
            if rng.random() < 0.015:
                continue  # sensor drop-out
            t = dispatched + k * READING_EVERY + timedelta(milliseconds=int(rng.integers(0, 900)))
            frac = k / max(1, n - 1)
            sent.append({"event_id": self.event_id(), "event_type": "telemetry", **base, "ts": iso(t),
                         "temp_c": round(float(temp[k]), 2), "humidity": round(float(rng.uniform(55, 70)), 1),
                         "lat": round(lat0 + 0.08 * frac * math.cos(i), 5), "lon": round(lon0 + 0.08 * frac * math.sin(i), 5),
                         "battery_pct": int(battery - 6 * frac), "door_open": bool(k < 3 or k >= n - 5)})
        self.events.extend(sent)
        self.truth.extend(excursions(sent, scenario))
        self.events.append(status("delivered", delivered))

    def run(self) -> None:
        for i in range(self.trips):
            self.trip(i)
        # real-world transport noise: 2% duplicates, 3% arrive out of order
        noisy = list(self.events)
        for e in self.events:
            if self.rng.random() < 0.02:
                noisy.append(dict(e))
        order = np.arange(len(noisy), dtype=float)
        late = self.rng.random(len(noisy)) < 0.03
        order[late] += self.rng.integers(5, 200, late.sum())
        self.events = [noisy[j] for j in np.argsort(order, kind="stable")]


def excursions(readings: list[dict], scenario: str = "") -> list[dict]:
    """Runs of consecutive out-of-range readings lasting >= MIN_MINUTES (same rule as the KQL function)."""
    out, run = [], []
    for r in readings + [None]:
        bad = r is not None and (r["temp_c"] < LOW_C or r["temp_c"] > HIGH_C)
        if bad:
            run.append(r)
            continue
        if run:
            t0 = datetime.strptime(run[0]["ts"], "%Y-%m-%dT%H:%M:%S.%fZ")
            t1 = datetime.strptime(run[-1]["ts"], "%Y-%m-%dT%H:%M:%S.%fZ")
            minutes = (t1 - t0).total_seconds() / 60
            if minutes >= MIN_MINUTES:
                temps = [x["temp_c"] for x in run]
                out.append({"order_id": run[0]["order_id"], "device_id": run[0]["device_id"],
                            "start_ts": run[0]["ts"], "end_ts": run[-1]["ts"], "duration_min": round(minutes, 2),
                            "max_temp_c": max(temps), "min_temp_c": min(temps), "readings": len(run),
                            "direction": "too_warm" if max(temps) > HIGH_C else "too_cold", "scenario": scenario})
            run = []
    return out


def send_to_eventstream(events: list[dict], batch_size: int = 200) -> None:
    from azure.eventhub import EventData, EventHubProducerClient  # pip install azure-eventhub

    producer = EventHubProducerClient.from_connection_string(os.environ["EVENTSTREAM_CONNECTION"])
    with producer:
        for i in range(0, len(events), batch_size):
            batch = producer.create_batch()
            for e in events[i:i + batch_size]:
                batch.add(EventData(json.dumps(e)))
            producer.send_batch(batch)


def main(argv=None) -> dict:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--start", default="2026-10-01T06:00:00")
    ap.add_argument("--trips", type=int, default=200)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--failure-rate", type=float, default=0.08)
    ap.add_argument("--freeze-rate", type=float, default=0.03)
    ap.add_argument("--sink", choices=["jsonl", "eventstream"], default="jsonl")
    ap.add_argument("--out", default="out")
    a = ap.parse_args(argv)
    fleet = Fleet(datetime.fromisoformat(a.start), a.trips, a.seed, a.failure_rate, a.freeze_rate)
    fleet.run()
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "ground_truth.json"), "w") as f:
        json.dump({"excursions": fleet.truth, "late_orders": sorted(fleet.late_orders),
                   "rule": {"low_c": LOW_C, "high_c": HIGH_C, "min_minutes": MIN_MINUTES}}, f, indent=1)
    if a.sink == "eventstream":
        send_to_eventstream(fleet.events)
    else:
        with open(os.path.join(a.out, "events.jsonl"), "w") as f:
            for e in fleet.events:
                f.write(json.dumps(e) + "\n")
    summary = {"events": len(fleet.events), "trips": a.trips, "excursions": len(fleet.truth), "late": len(fleet.late_orders)}
    print(json.dumps(summary))
    return summary


if __name__ == "__main__":
    main()
