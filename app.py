import os
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import FastAPI, Response, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from desk import Desk, Problem
from providers import calendar_file

WEB = Path(__file__).parent / "web"
Person = Literal["Maya", "Omar", "Leila", "Ravi", "Sara", "Noor"]


class Inquiry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    person: Person
    message: str = Field(min_length=4, max_length=400)
    area: Literal["Dubai", "Sharjah", "Ajman"]
    consent: bool = Field(strict=True)
    ai: bool = Field(default=False, strict=True)


class Appointment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    person: Person
    slot: str = Field(min_length=1, max_length=40)


def create(desk):
    app = FastAPI(title="Coolline · AC booking sandbox")
    app.mount("/assets", StaticFiles(directory=WEB), name="assets")

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=exc.status)

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(WEB / "index.html")

    @app.get("/health")
    def health():
        return {
            "calendar": "CalDAV" if desk.connected else "local",
            "mail": "Mailpit" if desk.connected else "preview",
            "ai": bool(os.getenv("GROQ_API_KEY")),
        }

    @app.get("/api/{space}")
    def snapshot(space: UUID, response: Response):
        response.headers["Cache-Control"] = "no-store"
        return {**desk.snapshot(space.hex), "ai": health()["ai"]}

    @app.post("/api/{space}/inquiries")
    def inquire(space: UUID, data: Inquiry):
        desk.intake(space.hex, **data.model_dump())
        return desk.snapshot(space.hex)

    @app.post("/api/{space}/appointments")
    def book(space: UUID, data: Appointment):
        desk.book(space.hex, **data.model_dump())
        return desk.snapshot(space.hex)

    @app.get("/api/{space}/calendar/{person}.ics")
    def event(space: UUID, person: Person):
        for booking in desk.snapshot(space.hex)["bookings"]:
            if booking["person"] == person and booking["status"] == "confirmed":
                return Response(
                    calendar_file(booking),
                    media_type="text/calendar",
                    headers={"Content-Disposition": 'attachment; filename="visit.ics"'},
                )
        raise HTTPException(404, "No confirmed booking")

    return app


def factory():
    return create(Desk(os.getenv("DESK_DB", "desk.db"), os.getenv("CONNECTED") == "1"))
