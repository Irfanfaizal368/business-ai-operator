"""Local integration targets only. No real addresses or arbitrary calendar URLs."""

from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from hashlib import sha256
import smtplib

from icalendar import Calendar, Event
import httpx

CALENDAR = "http://127.0.0.1:5232/desk/visits/"
UTC = timezone.utc


class Unavailable(Exception):
    pass


def deliver(mail):
    msg = EmailMessage()
    msg["From"] = "desk@coolline.example"
    msg["To"] = f"{mail['person'].lower()}@example.test"
    msg["Message-ID"] = f"<{mail['id']}@coolline.example>"
    msg["Subject"] = mail["subject"]
    msg.set_content(mail["body"])
    with smtplib.SMTP("127.0.0.1", 1025, timeout=4) as inbox:
        inbox.send_message(msg)


def calendar_file(booking):
    cal = Calendar()
    cal.add("prodid", "-//Coolline//Booking Desk//EN")
    cal.add("version", "2.0")
    visit = Event()
    visit.add("uid", booking["uid"] + "@coolline.example")
    visit.add("summary", f"AC visit · {booking['person']}")
    visit.add("dtstamp", datetime.fromisoformat(booking["created"]).astimezone(UTC))
    start = datetime.fromisoformat(booking["slot"]).astimezone(UTC)
    visit.add("dtstart", start)
    visit.add("dtend", start + timedelta(hours=1))
    cal.add_component(visit)
    return cal.to_ical()


def resource(booking):
    key = f"{booking['space']}:{booking['slot']}"
    return CALENDAR + sha256(key.encode()).hexdigest() + ".ics"


def occupied(space, slots):
    busy = []
    try:
        with httpx.Client(timeout=2, trust_env=False) as client:
            for slot in slots:
                result = client.get(resource({"space": space, "slot": slot}))
                if result.status_code == 200:
                    busy.append(slot)
                elif result.status_code != 404:
                    raise Unavailable()
    except httpx.HTTPError as exc:
        raise Unavailable() from exc
    return busy


def verify(booking, content):
    try:
        (visit,) = Calendar.from_ical(content).walk("VEVENT")
        start = datetime.fromisoformat(booking["slot"])
        if (
            str(visit["uid"]) != booking["uid"] + "@coolline.example"
            or visit.decoded("dtstart") != start
            or visit.decoded("dtend") != start + timedelta(hours=1)
            or str(visit.get("status", "")).upper() == "CANCELLED"
        ):
            raise Unavailable()
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        raise Unavailable() from error


def reconcile(booking):
    try:
        event = httpx.get(resource(booking), timeout=4, trust_env=False)
        event.raise_for_status()
        verify(booking, event.content)
    except httpx.HTTPError as error:
        raise Unavailable() from error


def publish(booking):
    url = resource(booking)
    try:
        with httpx.Client(timeout=4, trust_env=False) as client:
            result = client.put(
                url,
                content=calendar_file(booking),
                headers={
                    "If-None-Match": "*",
                    "Content-Type": "text/calendar; charset=utf-8",
                },
            )
            if result.status_code not in (201, 204, 412):
                raise Unavailable()
    except httpx.HTTPError as error:
        raise Unavailable() from error
    reconcile(booking)
