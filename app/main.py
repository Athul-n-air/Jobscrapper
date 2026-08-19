from __future__ import annotations

import asyncio
import logging
import time

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app import ai, config, db, pipeline

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

app = FastAPI(title="Acdyon Job Scraper")
app.mount("/static", StaticFiles(directory=str(config.BASE_DIR / "app" / "static")), name="static")
templates = Jinja2Templates(directory=str(config.BASE_DIR / "app" / "templates"))

scheduler = AsyncIOScheduler()
_last_manual_trigger = 0.0
MANUAL_TRIGGER_COOLDOWN = 30.0


@app.on_event("startup")
async def startup() -> None:
    db.init_db()
    scheduler.add_job(pipeline.run_ingestion, "interval", minutes=config.INGEST_INTERVAL_MINUTES, id="ingest")
    scheduler.start()
    # Kick off one run immediately so the dashboard isn't empty on first load.
    asyncio.create_task(pipeline.run_ingestion())


@app.on_event("shutdown")
async def shutdown() -> None:
    scheduler.shutdown(wait=False)


@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request) -> HTMLResponse:
    jobs = db.list_jobs(limit=100)
    report = db.latest_run_report()
    statuses = pipeline.source_status()
    ai_available = await ai.is_available()
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {
            "jobs": jobs,
            "report": report,
            "statuses": statuses,
            "job_count": db.job_count(),
            "ai_available": ai_available,
            "ai_model": ai.OLLAMA_MODEL,
            "ingest_interval": config.INGEST_INTERVAL_MINUTES,
        },
    )


@app.get("/api/jobs")
async def api_jobs(source: str | None = None, q: str | None = None, limit: int = 200) -> JSONResponse:
    return JSONResponse(db.list_jobs(source=source, q=q, limit=min(limit, 500)))


@app.get("/api/status")
async def api_status() -> JSONResponse:
    return JSONResponse(
        {
            "job_count": db.job_count(),
            "sources": pipeline.source_status(),
            "latest_run": db.latest_run_report(),
            "ai_available": await ai.is_available(),
            "ai_model": ai.OLLAMA_MODEL,
        }
    )


@app.post("/api/ingest")
async def api_ingest() -> JSONResponse:
    global _last_manual_trigger
    now = time.monotonic()
    if now - _last_manual_trigger < MANUAL_TRIGGER_COOLDOWN:
        return JSONResponse(
            {"error": f"manual trigger is rate-limited; wait {MANUAL_TRIGGER_COOLDOWN - (now - _last_manual_trigger):.0f}s"},
            status_code=429,
        )
    _last_manual_trigger = now
    report = await pipeline.run_ingestion()
    return JSONResponse(report.to_dict())


@app.post("/api/match")
async def api_match(request: Request) -> JSONResponse:
    body = await request.json()
    profile = (body.get("profile") or "").strip()
    if not profile:
        return JSONResponse({"error": "profile text is required"}, status_code=400)
    jobs = db.list_jobs(limit=100)
    result = await ai.match_jobs(profile, jobs)
    return JSONResponse(result)
