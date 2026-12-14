from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
import asyncio
import json
import os

import httpx

import app
from desk import Desk, Problem, slots
import measure
import providers
import qualify


class DeskTest(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "desk.db"
        self.desk = Desk(self.path)
        self.space = uuid4().hex
        self.slot = slots()[0]
        self.person = "Maya"
        self.message = "My AC is leaking."

    def add(self, person="Maya", area="Dubai", consent=True, ai=False):
        self.desk.intake(self.space, person, self.message, area, consent, ai)

    def book(self):
        self.desk.book(self.space, self.person, self.slot)

    def data(self):
        return self.desk.snapshot(self.space)

    def test_duplicate_intake(self):
        self.add()
        self.add()
        self.assertEqual(len(self.data()["mail"]), 1)
        self.assertEqual(self.data()["leads"][0]["stage"], "qualified")
        with self.assertRaises(Problem):
            self.add(area="Sharjah")

    def test_parallel_intake(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: self.add(), range(8)))
        self.assertEqual(len(self.data()["leads"]), 1)
        self.assertEqual(len(self.data()["mail"]), 1)

    @patch("qualify.infer")
    @patch.dict(os.environ, GROQ_API_KEY="unused")
    def test_no_permission(self, infer):
        self.add(consent=False, ai=True)
        infer.assert_not_called()
        with self.assertRaises(Problem):
            self.book()
        self.assertFalse(self.data()["mail"])

    @patch("qualify.infer")
    @patch.dict(os.environ, GROQ_API_KEY="unused")
    def test_stop_takes_priority(self, infer):
        self.message = "Do not contact me about my AC repair"
        self.add(ai=True)
        self.assertEqual(self.data()["leads"][0]["stage"], "paused")
        self.assertFalse(self.data()["mail"])
        infer.assert_not_called()

    def test_fault_not_opt_out(self):
        self.message = "My AC won’t stop dripping"
        self.add()
        self.assertEqual(self.data()["leads"][0]["stage"], "qualified")
        self.book()

    @patch("qualify.infer")
    @patch.dict(os.environ, GROQ_API_KEY="unused")
    def test_explicit_follow_up_refusal(self, infer):
        for message in (
            "Please don’t follow up about the AC repair",
            "Do not follow-up",
            "STOP!",
            "Stop contacting me about AC repair",
            "Stop sending me messages",
            "no more emails",
        ):
            self.space = uuid4().hex
            self.message = message
            self.add(ai=True)
            self.assertEqual(self.data()["leads"][0]["stage"], "paused", message)
            self.assertFalse(self.data()["mail"])
        infer.assert_not_called()

    def test_clarification_without_commitment(self):
        self.message = "How much?"
        self.add()
        self.assertEqual(self.data()["leads"][0]["stage"], "clarify")
        self.assertIn("?", self.data()["mail"][0]["body"])
        with self.assertRaises(Problem):
            self.book()

    def test_cancellations_not_new_repairs(self):
        for form in (
            "cancelling",
            "canceling",
            "canceled",
            "cancelled",
            "cancellation",
        ):
            self.space = uuid4().hex
            self.message = f"AC repair visit: {form}"
            self.add()
            self.assertEqual(self.data()["leads"][0]["stage"], "clarify")
            with self.assertRaises(Problem):
                self.book()

    def test_cancellation_slot_is_a_new_request(self):
        self.message = "Do you have a cancellation slot for an AC repair?"
        self.add()
        self.book()
        self.assertEqual(self.data()["leads"][0]["stage"], "booked")
        self.assertEqual(
            qualify.rules("Cancel my AC repair cancellation slot"), "unclear"
        )

    def test_declined_visit_not_bookable(self):
        for message in (
            "I can't make my AC repair cancellation slot",
            "I can’t attend my AC repair appointment",
            "I don't need a cancellation slot for AC repair",
            "I am unable to keep my AC repair visit",
        ):
            with self.subTest(message=message):
                self.space = uuid4().hex
                self.message = message
                self.add()
                self.assertEqual(self.data()["leads"][0]["stage"], "clarify")
                self.assertNotIn("available time", self.data()["mail"][0]["body"])
                with self.assertRaises(Problem):
                    self.book()

    def test_no_automatic_reply_to_job_request(self):
        self.message = "Are you hiring AC technicians?"
        self.add()
        self.add("Omar", area="Sharjah")
        self.assertEqual(
            [lead["stage"] for lead in self.data()["leads"]], ["review", "review"]
        )
        self.assertFalse(self.data()["mail"])
        with self.assertRaises(Problem):
            self.book()

    def test_area_policy_overrides_service(self):
        self.add(area="Ajman")
        with self.assertRaises(Problem):
            self.book()
        self.assertEqual(self.data()["leads"][0]["stage"], "outside")

    @patch.dict(os.environ, GROQ_API_KEY="unused")
    @patch("qualify.infer", side_effect=httpx.ReadTimeout("timeout"))
    def test_ai_timeout(self, _):
        self.add(ai=True)
        self.assertIn("unavailable", self.data()["leads"][0]["engine"])
        self.assertEqual(self.data()["leads"][0]["service"], "repair")

    @patch.dict(os.environ, GROQ_API_KEY="unused")
    @patch("qualify.httpx.post")
    def test_invalid_ai_responses(self, post):
        for content in (
            "{}",
            '{"service":"unlisted"}',
            '{"service":"repair","time":"10"}',
            "not json",
        ):
            post.return_value.json.return_value = {
                "model": qualify.MODEL,
                "choices": [{"finish_reason": "stop", "message": {"content": content}}],
            }
            service, engine = qualify.classify(self.message, True)
            self.assertEqual(service, "repair")
            self.assertIn("unavailable", engine)

    @patch.dict(os.environ, GROQ_API_KEY="unused")
    @patch("qualify.httpx.post")
    def test_ai_receives_only_message(self, post):
        post.return_value.json.return_value = {
            "model": qualify.MODEL,
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {"content": '{"service":"maintenance"}'},
                }
            ],
        }
        self.message = "Clear the dust from our indoor unit."
        self.add(ai=True)
        self.assertEqual(self.data()["leads"][0]["service"], "maintenance")
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["messages"][1]["content"], self.message)
        self.assertNotIn("Maya", json.dumps(body))
        self.assertFalse(self.data()["bookings"])

    def test_race(self):
        self.assertEqual(measure.race(self.desk, self.space)["conflicts"], 15)

    def test_same_request_race(self):
        self.add()
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda _: self.book(), range(8)))
        self.assertEqual(len(self.data()["bookings"]), 1)
        self.assertEqual(len(self.data()["mail"]), 2)

    def test_restart(self):
        self.add()
        self.book()
        before = self.data()
        self.desk = Desk(self.path)
        self.book()
        self.assertEqual(before, self.data())
        with self.assertRaises(Problem):
            self.desk.book(self.space, self.person, slots()[1])

    def test_bad_slot(self):
        self.add()
        with self.assertRaises(Problem):
            self.desk.book(self.space, self.person, "2000-01-01T09:00:00+04:00")
        self.assertFalse(self.data()["bookings"])

    @patch("providers.publish")
    @patch("providers.httpx.get", side_effect=httpx.ReadTimeout("offline"))
    def test_retry_after_start_does_not_publish_or_confirm(self, get, publish):
        self.add()
        self.desk = Desk(self.path, True)
        self.desk.reserve(self.space, self.person, self.slot)
        with patch("desk.now", return_value=datetime.fromisoformat(self.slot)):
            with self.assertRaisesRegex(Problem, "not verified"):
                self.book()
        get.assert_called_once()
        publish.assert_not_called()
        with patch("providers.occupied", return_value=[]):
            self.assertEqual(self.data()["bookings"][0]["status"], "pending")
            self.assertEqual(len(self.data()["mail"]), 1)

    @patch("providers.occupied", return_value=[])
    @patch("providers.httpx.get")
    @patch("providers.publish")
    def test_started_remote_visit_is_reconciled_without_new_mail(self, publish, get, _):
        self.add()
        self.desk = Desk(self.path, True)
        hold = self.desk.reserve(self.space, self.person, self.slot)
        get.return_value.content = providers.calendar_file(hold)
        with patch("desk.now", return_value=datetime.fromisoformat(self.slot)):
            self.book()
        publish.assert_not_called()
        get.assert_called_once()
        self.assertEqual(self.data()["bookings"][0]["status"], "confirmed")
        self.assertEqual(len(self.data()["mail"]), 1)

    def test_spaces_have_separate_capacity(self):
        self.add()
        self.book()
        first = self.data()["bookings"][0]
        self.space = uuid4().hex
        self.assertFalse(self.data()["leads"])
        self.add()
        self.book()
        second = self.data()["bookings"][0]
        self.assertNotEqual(providers.resource(first), providers.resource(second))

    @patch("providers.occupied", return_value=[])
    @patch("providers.deliver")
    @patch("providers.publish")
    def test_lost_calendar_reply(self, publish, deliver, _):
        self.desk = Desk(self.path, True)
        self.add()
        self.add("Omar")
        publish.side_effect = [providers.Unavailable(), None]
        with self.assertRaises(Problem) as err:
            self.book()
        self.assertEqual(err.exception.status, 503)
        self.assertEqual(len(self.data()["mail"]), 2)
        self.assertEqual(self.data()["bookings"][0]["status"], "pending")
        with self.assertRaises(Problem):
            self.desk.book(self.space, "Omar", self.slot)
        self.desk = Desk(self.path, True)
        self.book()
        self.book()
        self.assertEqual(publish.call_args_list[0], publish.call_args_list[1])
        self.assertEqual(deliver.call_count, 3)
        self.assertEqual(self.data()["bookings"][0]["status"], "confirmed")

    @patch("providers.occupied", return_value=[])
    @patch("providers.deliver", side_effect=OSError)
    @patch("providers.publish")
    def test_mail_failure_after_calendar(self, publish, deliver, _):
        self.desk = Desk(self.path, True)
        self.add()
        self.book()
        self.book()
        self.assertEqual(self.data()["mail"][0]["status"], "check inbox")
        self.assertEqual(deliver.call_count, 2)
        publish.assert_called_once()
        self.assertEqual(self.data()["bookings"][0]["status"], "confirmed")

    @patch("providers.occupied", side_effect=providers.Unavailable)
    def test_calendar_offline(self, _):
        self.desk = Desk(self.path, True)
        self.assertFalse(self.data()["available"])

    @patch("providers.occupied", return_value=["09:00"])
    def test_remote_busy(self, _):
        self.desk = Desk(self.path, True)
        self.assertEqual(self.data()["remote"], ["09:00"])

    def test_calendar_must_match(self):
        self.add()
        self.book()
        event = self.data()["bookings"][0]
        raw = providers.calendar_file(event)
        providers.verify(event, raw)
        with self.assertRaises(providers.Unavailable):
            providers.verify({**event, "uid": "another"}, raw)
        with self.assertRaises(providers.Unavailable):
            providers.verify({**event, "slot": slots()[1]}, raw)
        with self.assertRaises(providers.Unavailable):
            providers.verify(event, b"not an event")

    @patch("providers.httpx.Client")
    @patch("providers.httpx.get")
    def test_if_none_match_prevents_overwrite(self, get, client):
        self.add()
        self.book()
        event = self.data()["bookings"][0]
        cal = client.return_value.__enter__.return_value
        cal.put.return_value.status_code = 412
        get.return_value.content = providers.calendar_file({**event, "uid": "other"})
        with self.assertRaises(providers.Unavailable):
            providers.publish(event)
        self.assertEqual(cal.put.call_args.kwargs["headers"]["If-None-Match"], "*")
        cal.put.assert_called_once()

    def request(self, path="", body=None):
        async def run():
            transport = httpx.ASGITransport(app=app.create(self.desk))
            async with httpx.AsyncClient(
                transport=transport, base_url="http://desk"
            ) as client:
                url = f"/api/{self.space}{path}"
                if body is None:
                    return await client.get(url)
                return await client.post(url, json=body)

        return asyncio.run(run())

    def test_api_conflict_and_download(self):
        for name in ("Maya", "Omar"):
            self.assertEqual(
                self.request(
                    "/inquiries",
                    dict(person=name, message=self.message, area="Dubai", consent=True),
                ).status_code,
                200,
            )
        self.assertEqual(self.request("/calendar/Maya.ics").status_code, 404)
        for name, code in (("Maya", 200), ("Maya", 200), ("Omar", 409)):
            self.assertEqual(
                self.request(
                    "/appointments", dict(person=name, slot=self.slot)
                ).status_code,
                code,
            )
        self.assertEqual(len(self.request().json()["mail"]), 3)
        self.assertIn(b"BEGIN:VEVENT", self.request("/calendar/Maya.ics").content)

    def test_api_rejects_malformed_fields(self):
        for invalid in (
            {"message": "     "},
            {"consent": "yes"},
            {"person": "arbitrary@example.org"},
            {"message": "x" * 401},
            {"area": "Unknown"},
            {"price": 20},
        ):
            body = dict(person="Maya", message=self.message, area="Dubai", consent=True)
            self.assertEqual(
                self.request("/inquiries", body | invalid).status_code, 422
            )
        self.assertFalse(self.data()["leads"])
