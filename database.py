"""SQLite / SQLAlchemy async models and session management."""
from __future__ import annotations

import datetime as dt
from typing import AsyncGenerator, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    delete,
    select,
    text,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

DATABASE_URL = "sqlite+aiosqlite:///./database.db"

# Auto-Purge: event/error logs (CheckLog) older than this are deleted by the
# background purge loop so the SQLite file never grows unbounded.
LOG_RETENTION = dt.timedelta(days=7)

engine = create_async_engine(DATABASE_URL, echo=False)
async_session_maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


class Base(DeclarativeBase):
    pass


def utcnow() -> dt.datetime:
    return dt.datetime.utcnow()


class Server(Base):
    __tablename__ = "servers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    # Optional hostname (e.g. server.hosting.com). When set, HTTP(S) checks
    # send this as the Host header instead of `address` so WHM/cPanel and
    # other name-based vhosts on a shared IP are health-checked correctly.
    hostname: Mapped[str] = mapped_column(String(255), default="")
    ports: Mapped[str] = mapped_column(String(255), default="80,443")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    check_ping: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)

    def port_list(self) -> list[int]:
        result = []
        for p in (self.ports or "").split(","):
            p = p.strip()
            if p.isdigit():
                result.append(int(p))
        return result


class Setting(Base):
    """Singleton settings row (id always 1)."""

    __tablename__ = "settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    telegram_bot_token: Mapped[str] = mapped_column(String(255), default="")
    telegram_chat_id: Mapped[str] = mapped_column(String(120), default="")
    discord_webhook_url: Mapped[str] = mapped_column(String(255), default="")
    # Round-robin step interval: seconds to wait after checking one server
    # before moving on to the next one in the circular queue.
    check_interval_seconds: Mapped[int] = mapped_column(Integer, default=180)
    ttfb_threshold_ms: Mapped[int] = mapped_column(Integer, default=1500)
    ping_slow_threshold_ms: Mapped[int] = mapped_column(Integer, default=200)
    packet_loss_threshold: Mapped[int] = mapped_column(Integer, default=20)  # percent
    alert_cooldown_minutes: Mapped[int] = mapped_column(Integer, default=15)
    notifications_enabled: Mapped[bool] = mapped_column(Boolean, default=True)


class ServerStatus(Base):
    """Latest known status per (server, check_type, port). Upserted every cycle."""

    __tablename__ = "server_status"
    __table_args__ = (UniqueConstraint("server_id", "check_type", "port", name="uq_status_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    server_id: Mapped[int] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"))
    check_type: Mapped[str] = mapped_column(String(20))  # ping | tcp | http
    port: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="unknown")  # up | down | slow | unknown
    latency_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    packet_loss: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    http_status: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    message: Mapped[str] = mapped_column(String(255), default="")
    updated_at: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class CheckLog(Base):
    """Event/error log — a row is only written for "down"/"slow" outcomes
    (Zero-Bloat: successful checks just update ServerStatus in place).
    Rows older than LOG_RETENTION are removed by purge_old_logs()."""

    __tablename__ = "check_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    server_id: Mapped[int] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"))
    check_type: Mapped[str] = mapped_column(String(20))
    port: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20))
    latency_ms: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    timestamp: Mapped[dt.datetime] = mapped_column(DateTime, default=utcnow)


class AlertState(Base):
    """Tracks ongoing incidents to support cooldown + recovery notifications."""

    __tablename__ = "alert_state"
    __table_args__ = (UniqueConstraint("server_id", "check_type", "port", name="uq_alert_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    server_id: Mapped[int] = mapped_column(ForeignKey("servers.id", ondelete="CASCADE"))
    check_type: Mapped[str] = mapped_column(String(20))
    port: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    is_down: Mapped[bool] = mapped_column(Boolean, default=False)
    first_down_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, nullable=True)
    last_alert_at: Mapped[Optional[dt.datetime]] = mapped_column(DateTime, nullable=True)


async def init_db() -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Lightweight migration: add columns introduced after initial release
        result = await conn.execute(text("PRAGMA table_info(servers)"))
        columns = {row[1] for row in result.fetchall()}
        if "hostname" not in columns:
            await conn.execute(text("ALTER TABLE servers ADD COLUMN hostname VARCHAR(255) DEFAULT ''"))

        result_settings = await conn.execute(text("PRAGMA table_info(settings)"))
        settings_columns = {row[1] for row in result_settings.fetchall()}
        if "discord_webhook_url" not in settings_columns:
            await conn.execute(text("ALTER TABLE settings ADD COLUMN discord_webhook_url VARCHAR(255) DEFAULT ''"))
    async with async_session_maker() as session:
        result = await session.execute(select(Setting).where(Setting.id == 1))
        if result.scalar_one_or_none() is None:
            session.add(Setting(id=1))
            await session.commit()


async def get_session() -> AsyncGenerator[AsyncSession, None]:
    async with async_session_maker() as session:
        yield session


async def purge_old_logs() -> int:
    """Auto-Purge: delete CheckLog rows older than LOG_RETENTION (7 days)
    and reclaim the freed space with VACUUM so database.db stays small.
    Returns the number of rows deleted."""
    cutoff = utcnow() - LOG_RETENTION
    async with async_session_maker() as session:
        result = await session.execute(delete(CheckLog).where(CheckLog.timestamp < cutoff))
        await session.commit()
        deleted = result.rowcount or 0

    if deleted:
        # VACUUM cannot run inside a transaction, so use an autocommit connection.
        async with engine.connect() as conn:
            autocommit_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await autocommit_conn.execute(text("VACUUM"))

    return deleted
