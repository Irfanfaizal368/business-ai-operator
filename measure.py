"""Run only with synthetic data. Live evaluation consumes 16 Groq requests."""

import argparse
import csv
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
from uuid import uuid4
from unittest.mock import patch

import httpx
from desk import Desk, Problem, slots
import providers
import qualify


def evaluate():
    key = os.environ["GROQ_API_KEY"]
    rows = []
    with Path("evidence/inquiries.csv").open() as f:
        for case in csv.DictReader(f):
            if rows:
                time.sleep(5)
            start = time.perf_counter()
            try:
                answer = qualify.infer(case["message"], key)
            except (ValueError, KeyError, IndexError, TypeError, httpx.HTTPError):
                answer = "unavailable"
            rows.append(
                {
                    **case,
                    "rules": qualify.rules(case["message"]),
                    "groq": answer,
                    "ms": round((time.perf_counter() - start) * 1000),
                }
            )
    return {
        "model": qualify.MODEL,
        "count": len(rows),
        "unavailable": sum(x["groq"] == "unavailable" for x in rows),
        "correct": {
            k: sum(x[k] == x["expected"] for x in rows) for k in ("rules", "groq")
        },
        "rows": rows,
    }


def race(desk, space, n=16):
    people = [f"Test{i}" for i in range(n)]
    for name in people:
        desk.intake(space, name, "AC is not cooling", "Dubai", True)
    slot = slots()[0]
    ready = threading.Barrier(n)

    def request(person):
        ready.wait(timeout=10)
        try:
            desk.book(space, person, slot)
            return 1
        except Problem as exc:
            if exc.status != 409:
                raise
            return 0

    with ThreadPoolExecutor(max_workers=n) as pool:
        winners = sum(pool.map(request, people))
    result = desk.snapshot(space)
    confirmed = sum(x["status"] == "confirmed" for x in result["bookings"])
    notices = sum(x["subject"] == "Visit confirmed" for x in result["mail"])
    if (winners, confirmed, notices) != (1, 1, 1):
        raise RuntimeError("Unexpected race outcome")
    return {
        "requests": n,
        "bookings": confirmed,
        "conflicts": n - winners,
        "confirmations": notices,
    }


def connected():
    with TemporaryDirectory() as folder:
        path = Path(folder) / "capture.db"
        desk = Desk(path, True)
        space = uuid4().hex
        person = "Maya"
        slot = slots()[0]
        desk.intake(space, person, "My AC is broken", "Dubai", True)
        real_publish = providers.publish

        def lose_reply(booking):
            real_publish(booking)
            raise providers.Unavailable()

        with patch("providers.publish", lose_reply):
            try:
                desk.book(space, person, slot)
            except Problem as exc:
                if exc.status != 503:
                    raise
        before = desk.snapshot(space)
        (hold,) = before["bookings"]
        if hold["status"] != "pending" or len(before["mail"]) != 1:
            raise RuntimeError("Reservation did not stay pending")
        url = providers.resource(hold)
        first = httpx.get(url)
        first.raise_for_status()
        providers.verify(hold, first.content)
        recovered = Desk(path, True)
        recovered.book(space, person, slot)
        recovered.book(space, person, slot)
        after = recovered.snapshot(space)
        final = httpx.get(url)
        final.raise_for_status()
        if (
            final.content != first.content
            or after["bookings"][0]["status"] != "confirmed"
        ):
            raise RuntimeError("Calendar event changed")
        expected = {m["id"] + "@coolline.example" for m in after["mail"]}
        for _ in range(10):
            result = httpx.get("http://127.0.0.1:8025/api/v1/messages?limit=100")
            result.raise_for_status()
            hits = [
                x["MessageID"]
                for x in result.json()["messages"]
                if x["MessageID"] in expected
            ]
            if len(hits) >= 2:
                break
            time.sleep(0.2)
        if len(expected) != 2 or len(hits) != 2 or set(hits) != expected:
            raise RuntimeError("Mailpit delivery mismatch")
        return {
            "calendar": "Radicale",
            "inbox": "Mailpit",
            "simulated_lost_reply": True,
            "pending_before_retry": True,
            "same_event_after_recovery": True,
            "matched_emails": len(hits),
            "final_status": "confirmed",
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["connected", "race", "groq"])
    args = parser.parse_args()
    with TemporaryDirectory() as tmp:
        run = {
            "connected": connected,
            "race": lambda: race(Desk(Path(tmp) / "race.db"), uuid4().hex),
            "groq": evaluate,
        }[args.mode]()
    print(
        json.dumps(
            {"finished_utc": datetime.now(timezone.utc).isoformat(), **run}, indent=2
        )
    )
