"""FastAPI entrypoint: web panel + background monitoring worker.

Run with:
    uvicorn main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import delete, select

import checker
import notifier
from database import (
    AlertState,
    CheckLog,
    Server,
    ServerStatus,
    Setting,
    async_session_maker,
    get_session,
    init_db,
    purge_old_logs,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("main")

STATUS_RANK = {"down": 3, "slow": 2, "unknown": 1, "up": 0}
PURGE_INTERVAL_SECONDS = 3600  # Auto-Purge cadence: run hourly, independent of the check interval


async def monitor_loop() -> None:
    """Round-robin background worker (Anti-Block & load protection).

    Servers are treated as a circular queue: every tick, exactly ONE server
    is checked (all of its ports/ping/http checks run concurrently, since
    those all target the same single host), then the pointer advances to
    the next server. All servers are never hit at once — this spreads load
    out over time and avoids tripping remote rate-limits/firewalls.
    """
    await asyncio.sleep(2)  # let the app finish starting up
    index = 0
    while True:
        interval = 180
        try:
            async with async_session_maker() as db:
                result = await db.execute(select(Setting).where(Setting.id == 1))
                settings = result.scalar_one_or_none()
                if settings is None:
                    settings = Setting(id=1)
                    db.add(settings)
                    await db.commit()
                interval = max(5, settings.check_interval_seconds)

                result = await db.execute(select(Server).where(Server.enabled == True).order_by(Server.id))  # noqa: E712
                servers = list(result.scalars().all())

            if servers:
                index %= len(servers)
                server = servers[index]
                logger.info("Round-robin check %d/%d: %s (%s)", index + 1, len(servers), server.name, server.address)
                await _check_and_record(server, settings)
                index += 1
            else:
                index = 0
        except Exception:
            logger.exception("monitor loop iteration failed")

        await asyncio.sleep(interval)


async def _check_and_record(server: Server, settings: Setting) -> None:
    try:
        outcomes = await checker.run_checks_for_server(
            address=server.address,
            ports=server.port_list(),
            do_ping=server.check_ping,
            ping_slow_threshold_ms=settings.ping_slow_threshold_ms,
            packet_loss_threshold=settings.packet_loss_threshold,
            ttfb_threshold_ms=settings.ttfb_threshold_ms,
            hostname=server.hostname or None,
        )
    except Exception:
        logger.exception("check failed for server %s (%s)", server.name, server.address)
        return

    now = dt.datetime.utcnow()
    async with async_session_maker() as db:
        for outcome in outcomes:
            result = await db.execute(
                select(ServerStatus).where(
                    ServerStatus.server_id == server.id,
                    ServerStatus.check_type == outcome.check_type,
                    ServerStatus.port == outcome.port,
                )
            )
            status_row = result.scalar_one_or_none()
            if status_row is None:
                status_row = ServerStatus(server_id=server.id, check_type=outcome.check_type, port=outcome.port)
                db.add(status_row)

            status_row.status = outcome.status
            status_row.latency_ms = outcome.latency_ms
            status_row.packet_loss = outcome.packet_loss
            status_row.http_status = outcome.http_status
            status_row.message = outcome.message
            status_row.updated_at = now

            # Zero-Bloat: successful checks only update ServerStatus above.
            # An event log row is written only for incidents (down/slow) so
            # the database does not grow on every healthy check cycle.
            if outcome.status != "up":
                db.add(
                    CheckLog(
                        server_id=server.id,
                        check_type=outcome.check_type,
                        port=outcome.port,
                        status=outcome.status,
                        latency_ms=outcome.latency_ms,
                        timestamp=now,
                    )
                )

        await db.commit()

        fresh = await db.execute(select(Server).where(Server.id == server.id))
        server_fresh = fresh.scalar_one_or_none()
        if server_fresh is not None:
            await notifier.evaluate_and_notify(db, server_fresh, outcomes, settings)


async def purge_loop() -> None:
    """Auto-Purge: hourly background task that deletes event logs older
    than 7 days and VACUUMs the SQLite file so it never grows unbounded."""
    await asyncio.sleep(30)  # let the app finish starting up
    while True:
        try:
            deleted = await purge_old_logs()
            if deleted:
                logger.info("Auto-purge: removed %d event log rows older than 7 days, ran VACUUM", deleted)
        except Exception:
            logger.exception("purge loop iteration failed")

        await asyncio.sleep(PURGE_INTERVAL_SECONDS)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    monitor_task = asyncio.create_task(monitor_loop())
    purge_task = asyncio.create_task(purge_loop())
    app.state.monitor_task = monitor_task
    app.state.purge_task = purge_task
    logger.info("Monitoring worker and auto-purge worker started")
    yield
    monitor_task.cancel()
    purge_task.cancel()
    for task in (monitor_task, purge_task):
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="Log - Sunucu İzleme Paneli", lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")


def overall_status(statuses: list[str]) -> str:
    if not statuses:
        return "unknown"
    return max(statuses, key=lambda s: STATUS_RANK.get(s, 0))


async def _build_dashboard_data(db) -> list[dict]:
    result = await db.execute(select(Server).order_by(Server.name))
    servers = list(result.scalars().all())

    data = []
    for server in servers:
        result = await db.execute(select(ServerStatus).where(ServerStatus.server_id == server.id))
        statuses = list(result.scalars().all())

        checks = []
        ping_ms = None
        packet_loss = None
        ttfb_values = []
        last_updated: Optional[dt.datetime] = None

        for s in statuses:
            checks.append(
                {
                    "check_type": s.check_type,
                    "port": s.port,
                    "status": s.status,
                    "latency_ms": round(s.latency_ms, 1) if s.latency_ms is not None else None,
                    "packet_loss": s.packet_loss,
                    "http_status": s.http_status,
                    "message": s.message,
                }
            )
            if s.check_type == "ping":
                ping_ms = s.latency_ms
                packet_loss = s.packet_loss
            if s.check_type == "http" and s.latency_ms is not None:
                ttfb_values.append(s.latency_ms)
            if last_updated is None or (s.updated_at and s.updated_at > last_updated):
                last_updated = s.updated_at

        avg_ttfb = sum(ttfb_values) / len(ttfb_values) if ttfb_values else None

        data.append(
            {
                "id": server.id,
                "name": server.name,
                "address": server.address,
                "enabled": server.enabled,
                "overall_status": overall_status([c["status"] for c in checks]) if server.enabled else "disabled",
                "ping_ms": round(ping_ms, 1) if ping_ms is not None else None,
                "packet_loss": packet_loss,
                "avg_ttfb_ms": round(avg_ttfb, 1) if avg_ttfb is not None else None,
                "checks": checks,
                "last_updated": last_updated.isoformat() if last_updated else None,
            }
        )
    return data


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


@app.get("/")
async def root():
    return RedirectResponse(url="/dashboard")


@app.get("/dashboard")
async def dashboard(request: Request):
    async for db in get_session():
        data = await _build_dashboard_data(db)
        result = await db.execute(select(Setting).where(Setting.id == 1))
        settings = result.scalar_one_or_none()
        return templates.TemplateResponse(
            request, "dashboard.html", {"servers": data, "settings": settings, "active": "dashboard"}
        )


@app.get("/api/dashboard-data")
async def api_dashboard_data():
    async for db in get_session():
        data = await _build_dashboard_data(db)
        summary = {
            "up": sum(1 for s in data if s["overall_status"] == "up"),
            "slow": sum(1 for s in data if s["overall_status"] == "slow"),
            "down": sum(1 for s in data if s["overall_status"] == "down"),
            "disabled": sum(1 for s in data if s["overall_status"] == "disabled"),
            "total": len(data),
        }
        return JSONResponse({"servers": data, "summary": summary})


@app.get("/api/chart-data")
async def api_chart_data():
    async for db in get_session():
        cutoff = dt.datetime.utcnow() - dt.timedelta(hours=3)
        result = await db.execute(
            select(CheckLog).where(CheckLog.timestamp >= cutoff, CheckLog.check_type.in_(["ping", "http"]))
        )
        logs = list(result.scalars().all())

        buckets: dict[str, dict[str, list]] = {}
        for log in logs:
            if log.latency_ms is None:
                continue
            bucket_key = log.timestamp.strftime("%H:%M")
            buckets.setdefault(bucket_key, {"ping": [], "http": []})
            buckets[bucket_key][log.check_type].append(log.latency_ms)

        labels = sorted(buckets.keys())
        ping_series = [
            round(sum(buckets[k]["ping"]) / len(buckets[k]["ping"]), 1) if buckets[k]["ping"] else None
            for k in labels
        ]
        ttfb_series = [
            round(sum(buckets[k]["http"]) / len(buckets[k]["http"]), 1) if buckets[k]["http"] else None
            for k in labels
        ]
        return JSONResponse({"labels": labels, "ping": ping_series, "ttfb": ttfb_series})


# ---------------------------------------------------------------------------
# Server CRUD
# ---------------------------------------------------------------------------


@app.get("/servers")
async def servers_list(request: Request):
    async for db in get_session():
        result = await db.execute(select(Server).order_by(Server.name))
        servers = list(result.scalars().all())
        return templates.TemplateResponse(request, "servers.html", {"servers": servers, "active": "servers"})


@app.get("/servers/new")
async def server_new_form(request: Request):
    return templates.TemplateResponse(
        request, "server_form.html", {"server": None, "mode": "new", "active": "servers"}
    )


@app.post("/servers/new")
async def server_new(
    name: str = Form(...),
    address: str = Form(...),
    hostname: str = Form(""),
    ports: str = Form("80,443"),
    check_ping: Optional[str] = Form(None),
):
    async for db in get_session():
        server = Server(
            name=name.strip(),
            address=address.strip(),
            hostname=hostname.strip(),
            ports=_clean_ports(ports),
            check_ping=bool(check_ping),
            enabled=True,
        )
        db.add(server)
        await db.commit()
    return RedirectResponse(url="/servers", status_code=303)


@app.get("/servers/{server_id}/edit")
async def server_edit_form(request: Request, server_id: int):
    async for db in get_session():
        result = await db.execute(select(Server).where(Server.id == server_id))
        server = result.scalar_one_or_none()
        return templates.TemplateResponse(
            request, "server_form.html", {"server": server, "mode": "edit", "active": "servers"}
        )


@app.post("/servers/{server_id}/edit")
async def server_edit(
    server_id: int,
    name: str = Form(...),
    address: str = Form(...),
    hostname: str = Form(""),
    ports: str = Form("80,443"),
    check_ping: Optional[str] = Form(None),
):
    async for db in get_session():
        result = await db.execute(select(Server).where(Server.id == server_id))
        server = result.scalar_one_or_none()
        if server:
            server.name = name.strip()
            server.address = address.strip()
            server.hostname = hostname.strip()
            server.ports = _clean_ports(ports)
            server.check_ping = bool(check_ping)
            await db.commit()
    return RedirectResponse(url="/servers", status_code=303)


@app.post("/servers/{server_id}/toggle")
async def server_toggle(server_id: int):
    async for db in get_session():
        result = await db.execute(select(Server).where(Server.id == server_id))
        server = result.scalar_one_or_none()
        if server:
            server.enabled = not server.enabled
            await db.commit()
    return RedirectResponse(url="/servers", status_code=303)


@app.post("/servers/{server_id}/delete")
async def server_delete(server_id: int):
    async for db in get_session():
        await db.execute(delete(ServerStatus).where(ServerStatus.server_id == server_id))
        await db.execute(delete(CheckLog).where(CheckLog.server_id == server_id))
        await db.execute(delete(AlertState).where(AlertState.server_id == server_id))
        await db.execute(delete(Server).where(Server.id == server_id))
        await db.commit()
    return RedirectResponse(url="/servers", status_code=303)


def _clean_ports(raw: str) -> str:
    ports = []
    for p in raw.split(","):
        p = p.strip()
        if p.isdigit() and 0 < int(p) < 65536:
            ports.append(p)
    return ",".join(ports)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@app.get("/settings")
async def settings_page(request: Request):
    async for db in get_session():
        result = await db.execute(select(Setting).where(Setting.id == 1))
        settings = result.scalar_one_or_none()
        return templates.TemplateResponse(
            request, "settings.html", {"settings": settings, "saved": False, "active": "settings"}
        )


@app.post("/settings")
async def settings_save(
    telegram_bot_token: str = Form(""),
    telegram_chat_id: str = Form(""),
    discord_webhook_url: str = Form(""),
    check_interval_seconds: int = Form(180),
    ttfb_threshold_ms: int = Form(1500),
    ping_slow_threshold_ms: int = Form(200),
    packet_loss_threshold: int = Form(20),
    alert_cooldown_minutes: int = Form(15),
    notifications_enabled: Optional[str] = Form(None),
):
    async for db in get_session():
        result = await db.execute(select(Setting).where(Setting.id == 1))
        settings = result.scalar_one_or_none()
        if settings is None:
            settings = Setting(id=1)
            db.add(settings)

        settings.telegram_bot_token = telegram_bot_token.strip()
        settings.telegram_chat_id = telegram_chat_id.strip()
        settings.discord_webhook_url = discord_webhook_url.strip()
        settings.check_interval_seconds = max(5, check_interval_seconds)
        settings.ttfb_threshold_ms = ttfb_threshold_ms
        settings.ping_slow_threshold_ms = ping_slow_threshold_ms
        settings.packet_loss_threshold = packet_loss_threshold
        settings.alert_cooldown_minutes = alert_cooldown_minutes
        settings.notifications_enabled = bool(notifications_enabled)
        await db.commit()
    return RedirectResponse(url="/settings", status_code=303)


@app.post("/settings/test-telegram")
async def settings_test_telegram():
    async for db in get_session():
        result = await db.execute(select(Setting).where(Setting.id == 1))
        settings = result.scalar_one_or_none()
        if settings is None:
            return JSONResponse({"ok": False, "error": "Ayarlar bulunamadı"}, status_code=400)
        ok = await notifier.send_telegram_message(
            settings.telegram_bot_token,
            settings.telegram_chat_id,
            "✅ Test mesajı: Log İzleme Paneli Telegram bağlantısı çalışıyor.",
        )
        return JSONResponse({"ok": ok})


@app.post("/settings/test-discord")
async def settings_test_discord():
    async for db in get_session():
        result = await db.execute(select(Setting).where(Setting.id == 1))
        settings = result.scalar_one_or_none()
        if settings is None:
            return JSONResponse({"ok": False, "error": "Ayarlar bulunamadı"}, status_code=400)
        ok = await notifier.send_discord_message(
            settings.discord_webhook_url,
            "✅ Test Mesajı",
            "Servis Sağlık ve Gecikme İzleme Paneli Discord Webhook bağlantısı çalışıyor.",
            color=3066993,
        )
        return JSONResponse({"ok": ok})


# ---------------------------------------------------------------------------
# REST API & Export Endpoints
# ---------------------------------------------------------------------------


@app.get("/api/v1/health")
async def api_health():
    """System health check endpoint."""
    return {"status": "ok", "timestamp": dt.datetime.utcnow().isoformat()}


@app.get("/api/v1/servers")
async def api_servers():
    """List all monitored servers."""
    async for db in get_session():
        result = await db.execute(select(Server).order_by(Server.name))
        servers = result.scalars().all()
        return [
            {
                "id": s.id,
                "name": s.name,
                "address": s.address,
                "hostname": s.hostname,
                "ports": s.port_list(),
                "check_ping": s.check_ping,
                "enabled": s.enabled,
            }
            for s in servers
        ]


@app.get("/api/v1/status")
async def api_status():
    """Get current status and performance latency metrics for all services."""
    async for db in get_session():
        result = await db.execute(select(Server))
        servers = {s.id: s for s in result.scalars().all()}

        status_res = await db.execute(select(ServerStatus).order_by(ServerStatus.updated_at.desc()))
        statuses = status_res.scalars().all()

        return [
            {
                "server_id": st.server_id,
                "server_name": servers[st.server_id].name if st.server_id in servers else "Bilinmeyen",
                "address": servers[st.server_id].address if st.server_id in servers else "",
                "check_type": st.check_type,
                "port": st.port,
                "status": st.status,
                "latency_ms": st.latency_ms,
                "packet_loss": st.packet_loss,
                "http_status": st.http_status,
                "message": st.message,
                "updated_at": st.updated_at.isoformat() if st.updated_at else None,
            }
            for st in statuses
        ]


@app.get("/api/v1/export/csv")
async def api_export_csv():
    """Export current service performance & uptime report as CSV."""
    import csv
    import io
    from fastapi.responses import Response

    async for db in get_session():
        result = await db.execute(select(Server))
        servers = {s.id: s for s in result.scalars().all()}

        status_res = await db.execute(select(ServerStatus).order_by(ServerStatus.server_id, ServerStatus.check_type))
        statuses = status_res.scalars().all()

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(
            [
                "Sunucu Adı",
                "Adres",
                "Kontrol Tipi",
                "Port",
                "Durum",
                "Gecikme (ms)",
                "Paket Kaybı (%)",
                "HTTP Kodu",
                "Detay",
                "Son Güncelleme (UTC)",
            ]
        )

        for st in statuses:
            srv = servers.get(st.server_id)
            writer.writerow(
                [
                    srv.name if srv else "",
                    srv.address if srv else "",
                    st.check_type,
                    st.port or "",
                    st.status,
                    f"{st.latency_ms:.1f}" if st.latency_ms is not None else "",
                    f"{st.packet_loss:.0f}" if st.packet_loss is not None else "",
                    st.http_status or "",
                    st.message or "",
                    st.updated_at.strftime("%Y-%m-%d %H:%M:%S") if st.updated_at else "",
                ]
            )

        content = output.getvalue()
        return Response(
            content=content,
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=service_health_report.csv"},
        )

