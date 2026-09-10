"""Telegram alerting with cooldown / recovery logic."""
from __future__ import annotations

import datetime as dt
import logging
from typing import Optional

import aiohttp
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from database import AlertState, Server, Setting
from checker import CheckOutcome

logger = logging.getLogger("notifier")

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"

CHECK_LABELS = {"ping": "PING", "tcp": "PORT", "http": "HTTP"}


async def send_telegram_message(bot_token: str, chat_id: str, text: str) -> bool:
    if not bot_token or not chat_id:
        logger.warning("Telegram token/chat_id not configured, skipping notification")
        return False
    url = TELEGRAM_API.format(token=bot_token)
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML"}
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(url, json=payload) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    logger.error("Telegram send failed (%s): %s", resp.status, body)
                    return False
                return True
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.error("Telegram send error: %s", exc)
        return False


async def send_discord_message(webhook_url: str, title: str, description: str, color: int = 15158332) -> bool:
    if not webhook_url:
        logger.warning("Discord webhook URL not configured, skipping notification")
        return False
    payload = {
        "embeds": [
            {
                "title": title,
                "description": description,
                "color": color,
                "timestamp": dt.datetime.utcnow().isoformat(),
            }
        ]
    }
    try:
        timeout = aiohttp.ClientTimeout(total=10)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(webhook_url, json=payload) as resp:
                if resp.status not in (200, 204):
                    body = await resp.text()
                    logger.error("Discord send failed (%s): %s", resp.status, body)
                    return False
                return True
    except (aiohttp.ClientError, TimeoutError) as exc:
        logger.error("Discord send error: %s", exc)
        return False


def _format_down_message(server: Server, outcome: CheckOutcome) -> str:
    label = CHECK_LABELS.get(outcome.check_type, outcome.check_type.upper())
    lines = [
        f"\U0001F534 <b>SORUN TESPİT EDİLDİ</b>",
        f"<b>Sunucu:</b> {server.name} ({server.address})",
        f"<b>Kontrol:</b> {label}" + (f" :{outcome.port}" if outcome.port else ""),
    ]
    if outcome.check_type == "ping":
        if outcome.packet_loss is not None:
            lines.append(f"<b>Paket Kaybı:</b> %{outcome.packet_loss:.0f}")
        if outcome.latency_ms is not None:
            lines.append(f"<b>Gecikme:</b> {outcome.latency_ms:.0f}ms")
    elif outcome.check_type == "tcp":
        lines.append(f"<b>Durum:</b> Port yanıt vermiyor")
    elif outcome.check_type == "http":
        if outcome.http_status:
            lines.append(f"<b>HTTP Kodu:</b> {outcome.http_status}")
        if outcome.latency_ms is not None:
            lines.append(f"<b>TTFB:</b> {outcome.latency_ms:.0f}ms")
    if outcome.message:
        lines.append(f"<b>Detay:</b> {outcome.message}")
    lines.append(f"\U0001F551 {dt.datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC")
    return "\n".join(lines)


def _format_slow_message(server: Server, outcome: CheckOutcome) -> str:
    label = CHECK_LABELS.get(outcome.check_type, outcome.check_type.upper())
    lines = [
        f"\U0001F7E1 <b>YAVAŞ YANIT</b>",
        f"<b>Sunucu:</b> {server.name} ({server.address})",
        f"<b>Kontrol:</b> {label}" + (f" :{outcome.port}" if outcome.port else ""),
    ]
    if outcome.latency_ms is not None:
        metric = "TTFB" if outcome.check_type == "http" else "Gecikme"
        lines.append(f"<b>{metric}:</b> {outcome.latency_ms:.0f}ms")
    lines.append(f"\U0001F551 {dt.datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')} UTC")
    return "\n".join(lines)


def _format_recovery_message(server: Server, outcome: CheckOutcome) -> str:
    label = CHECK_LABELS.get(outcome.check_type, outcome.check_type.upper())
    detail = ""
    if outcome.latency_ms is not None:
        metric = "TTFB" if outcome.check_type == "http" else "Gecikme"
        detail = f" ({metric}: {outcome.latency_ms:.0f}ms)"
    port_part = f" :{outcome.port}" if outcome.port else ""
    return (
        f"✅ <b>DÜZELDİ:</b> {server.name}{port_part} ({label}) yeniden normal yanıt veriyor{detail}"
    )


def _clean_html(text: str) -> str:
    """Strip HTML tags for Discord plain text embedding."""
    import re
    return re.sub(r"<[^>]+>", "", text)


async def evaluate_and_notify(
    db: AsyncSession, server: Server, outcomes: list[CheckOutcome], settings: Setting
) -> None:
    """Compare each check outcome against the stored AlertState, apply the
    cooldown window, and fire Telegram & Discord messages for new incidents,
    repeated incidents (after cooldown) and recoveries."""
    now = dt.datetime.utcnow()
    cooldown = dt.timedelta(minutes=settings.alert_cooldown_minutes)

    for outcome in outcomes:
        result = await db.execute(
            select(AlertState).where(
                AlertState.server_id == server.id,
                AlertState.check_type == outcome.check_type,
                AlertState.port == outcome.port,
            )
        )
        state = result.scalar_one_or_none()
        if state is None:
            state = AlertState(server_id=server.id, check_type=outcome.check_type, port=outcome.port, is_down=False)
            db.add(state)
            await db.flush()

        is_problem = outcome.status in ("down", "slow")

        if is_problem:
            if not state.is_down or (state.last_alert_at is None or (now - state.last_alert_at) >= cooldown):
                first_time = not state.is_down
                state.is_down = True
                if first_time:
                    state.first_down_at = now
                state.last_alert_at = now

                if settings.notifications_enabled:
                    msg = (
                        _format_down_message(server, outcome)
                        if outcome.status == "down"
                        else _format_slow_message(server, outcome)
                    )
                    # Telegram
                    if settings.telegram_bot_token and settings.telegram_chat_id:
                        await send_telegram_message(settings.telegram_bot_token, settings.telegram_chat_id, msg)
                    # Discord
                    if settings.discord_webhook_url:
                        title = "🚨 SORUN TESPİT EDİLDİ" if outcome.status == "down" else "⚠️ YAVAŞ YANIT"
                        color = 15158332 if outcome.status == "down" else 16776960  # Red or Yellow
                        await send_discord_message(
                            settings.discord_webhook_url, title, _clean_html(msg), color=color
                        )
        else:
            if state.is_down:
                state.is_down = False
                state.first_down_at = None
                if settings.notifications_enabled:
                    msg = _format_recovery_message(server, outcome)
                    # Telegram
                    if settings.telegram_bot_token and settings.telegram_chat_id:
                        await send_telegram_message(settings.telegram_bot_token, settings.telegram_chat_id, msg)
                    # Discord
                    if settings.discord_webhook_url:
                        await send_discord_message(
                            settings.discord_webhook_url, "✅ DÜZELDİ", _clean_html(msg), color=3066993  # Green
                        )

    await db.commit()
