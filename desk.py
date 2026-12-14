from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import sqlite3
from uuid import uuid4

from qualify import assess, classify
import providers

DUBAI = timezone(timedelta(hours=4))


def now():
    return datetime.now(DUBAI).replace(microsecond=0)


def slots():
    tomorrow = now() + timedelta(days=1)
    return [
        tomorrow.replace(hour=h, minute=0, second=0).isoformat() for h in (9, 12, 15)
    ]


class Problem(Exception):
    def __init__(self, message, status=409):
        super().__init__(message)
        self.status = status


class Desk:
    def __init__(self, path, connected=False):
        self.path = path
        self.connected = connected
        with self.database() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS leads(
              space TEXT, person TEXT, message TEXT, area TEXT, consent INTEGER,
              service TEXT, engine TEXT, stage TEXT, reason TEXT, created TEXT,
              PRIMARY KEY(space,person));
            CREATE TABLE IF NOT EXISTS mail(
              id TEXT PRIMARY KEY, space TEXT, person TEXT, subject TEXT, body TEXT,
              status TEXT, created TEXT, UNIQUE(space,person,subject));
            CREATE TABLE IF NOT EXISTS bookings(
              space TEXT, person TEXT, slot TEXT, uid TEXT UNIQUE, created TEXT, status TEXT,
              connected INTEGER, PRIMARY KEY(space,slot), UNIQUE(space,person));
            """)

    @contextmanager
    def database(self, write=False):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    def snapshot(self, space):
        with self.database() as db:
            db.execute("BEGIN")
            data = {
                table: [
                    dict(row)
                    for row in db.execute(
                        f"SELECT * FROM {table} WHERE space=? ORDER BY rowid DESC",
                        (space,),
                    )
                ]
                for table in ("leads", "mail", "bookings")
            }
        times = slots()
        taken = {b["slot"] for b in data["bookings"]}
        remote = []
        available = True
        if self.connected:
            try:
                remote = providers.occupied(space, [s for s in times if s not in taken])
            except providers.Unavailable:
                available = False
        return {
            **data,
            "slots": times,
            "connected": self.connected,
            "remote": remote,
            "available": available,
        }

    def enqueue(self, db, space, person, subject, body):
        mid = uuid4().hex
        db.execute(
            "INSERT INTO mail VALUES (?,?,?,?,?,?,?)",
            (
                mid,
                space,
                person,
                subject,
                f"Hi {person},\n\n{body}\n\nCoolline · Service desk",
                "queued" if self.connected else "preview",
                now().isoformat(),
            ),
        )
        return mid

    def send(self, mid):
        if not self.connected:
            return
        with self.database(True) as db:
            claimed = db.execute(
                "UPDATE mail SET status='sending' WHERE id=? AND status='queued'",
                (mid,),
            ).rowcount
            if not claimed:
                return
            mail = dict(db.execute("SELECT * FROM mail WHERE id=?", (mid,)).fetchone())
        try:
            providers.deliver(mail)
            status = "captured"
        except OSError:
            status = "check inbox"
        with self.database(True) as db:
            db.execute("UPDATE mail SET status=? WHERE id=?", (status, mid))

    def intake(self, space, person, message, area, consent, ai=False):
        def existing(db):
            row = db.execute(
                "SELECT * FROM leads WHERE space=? AND person=?", (space, person)
            ).fetchone()
            if row and (row["message"], row["area"], row["consent"]) != (
                message,
                area,
                consent,
            ):
                raise Problem(
                    "This prospect already has an inquiry. Choose another customer or start a new desk."
                )
            return row

        with self.database() as db:
            if existing(db):
                return
        service, engine = (
            classify(message, ai) if consent else ("unclear", "Not processed")
        )
        stage, reason, body = assess(service, area, consent)
        with self.database(True) as db:
            if existing(db):
                return
            db.execute(
                "INSERT INTO leads VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    space,
                    person,
                    message,
                    area,
                    consent,
                    service,
                    engine,
                    stage,
                    reason,
                    now().isoformat(),
                ),
            )
            if body:
                mid = self.enqueue(db, space, person, "Your AC service inquiry", body)
        if body:
            self.send(mid)

    def reserve(self, space, person, slot):
        with self.database(True) as db:
            lead = db.execute(
                "SELECT * FROM leads WHERE space=? AND person=?", (space, person)
            ).fetchone()
            if not lead:
                raise Problem("Inquiry not found.", 404)
            booking = db.execute(
                "SELECT * FROM bookings WHERE space=? AND person=?", (space, person)
            ).fetchone()
            if booking:
                if booking["slot"] != slot:
                    raise Problem("This prospect already has a reservation.")
                return dict(booking)
            if lead["stage"] != "qualified":
                raise Problem("Only qualified prospects can book.")
            if slot not in slots():
                raise Problem("This time is no longer offered. Refresh the schedule.")
            if db.execute(
                "SELECT 1 FROM bookings WHERE space=? AND slot=?", (space, slot)
            ).fetchone():
                raise Problem("That slot was taken. Choose another time.")
            booking = dict(
                space=space,
                person=person,
                slot=slot,
                uid=uuid4().hex,
                created=now().isoformat(),
                status="pending",
                connected=int(self.connected),
            )
            db.execute(
                "INSERT INTO bookings VALUES (:space,:person,:slot,:uid,:created,:status,:connected)",
                booking,
            )
            return booking

    def book(self, space, person, slot):
        booking = self.reserve(space, person, slot)
        if booking["status"] == "confirmed":
            return
        start = datetime.fromisoformat(booking["slot"])
        if booking["connected"] != self.connected:
            raise Problem("Restore the original calendar mode to reconcile.", 503)
        if self.connected:
            try:
                if start <= now():
                    providers.reconcile(booking)
                else:
                    providers.publish(booking)
            except providers.Unavailable:
                raise Problem(
                    "Calendar not verified. Slot held; retry the same booking.", 503
                ) from None
        with self.database(True) as db:
            started = start <= now()
            if started and not self.connected:
                raise Problem("Held appointment has already started. Review manually.")
            if not db.execute(
                "UPDATE bookings SET status='confirmed' WHERE uid=? AND status='pending'",
                (booking["uid"],),
            ).rowcount:
                return
            db.execute(
                "UPDATE leads SET stage='booked' WHERE space=? AND person=?",
                (space, person),
            )
            if started:
                return
            when = start.strftime("%d %b %Y at %H:%M")
            mid = self.enqueue(
                db,
                space,
                person,
                "Visit confirmed",
                f"Your one-hour AC visit is confirmed for {when} Dubai time.",
            )
        self.send(mid)
