"""Async network / port / HTTP performance checking engine.

Everything here is strictly black-box / outside-in: ICMP ping, raw TCP
connect checks and HTTP(S) requests. No SSH, no credentials, no login of
any kind is ever performed against the monitored hosts.
"""
from __future__ import annotations

import asyncio
import platform
import re
import time
from dataclasses import dataclass
from typing import Optional

import aiohttp

# Ports that are commonly served over TLS. Used only to pick a URL scheme
# for the optional HTTP(S) response-time check.
HTTPS_PORTS = {443, 2083, 2087, 2096, 8443}
# Ports we additionally probe with a real HTTP(S) request (TTFB measurement)
# on top of the plain TCP connect check.
HTTP_CHECK_PORTS = {80, 443, 2082, 2083, 2086, 2087, 2096, 8080, 8443}

PING_TIMEOUT_S = 3
TCP_TIMEOUT_S = 5
HTTP_TIMEOUT_S = 10

# Identify ourselves on every HTTP(S) check so target-side logs/WAFs can
# distinguish this monitor from real user traffic.
HTTP_HEADERS = {"User-Agent": "HealthCheckMonitor/1.0"}

_IS_WINDOWS = platform.system().lower() == "windows"


@dataclass
class PingResult:
    status: str  # up | down | slow
    latency_ms: Optional[float]
    packet_loss: Optional[float]
    message: str = ""


@dataclass
class PortResult:
    status: str  # up | down
    latency_ms: Optional[float]
    message: str = ""


@dataclass
class HttpResult:
    status: str  # up | down | slow
    ttfb_ms: Optional[float]
    http_status: Optional[int]
    message: str = ""


async def check_ping(address: str, slow_threshold_ms: int, loss_threshold_pct: int) -> PingResult:
    """Send a single ICMP echo via the system `ping` binary (no raw sockets,
    so no root/admin privileges are required)."""
    if _IS_WINDOWS:
        cmd = ["ping", "-n", "1", "-w", str(PING_TIMEOUT_S * 1000), address]
    else:
        cmd = ["ping", "-c", "1", "-W", str(PING_TIMEOUT_S), address]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=PING_TIMEOUT_S + 2)
    except (asyncio.TimeoutError, FileNotFoundError, OSError) as exc:
        return PingResult(status="down", latency_ms=None, packet_loss=100.0, message=str(exc))

    output = stdout.decode(errors="ignore")

    if proc.returncode != 0:
        return PingResult(status="down", latency_ms=None, packet_loss=100.0, message="Host unreachable")

    latency_ms = None
    match = re.search(r"time[=<]([\d.]+)\s*ms", output, re.IGNORECASE)
    if match:
        latency_ms = float(match.group(1))
    else:
        # Fallback: some platforms (e.g. macOS) omit the per-packet "time="
        # line and only print the summary round-trip stats line.
        summary_match = re.search(
            r"(?:round-trip|rtt)\s+min/avg/max\S*\s*=\s*([\d.]+)/([\d.]+)/([\d.]+)", output, re.IGNORECASE
        )
        if summary_match:
            latency_ms = float(summary_match.group(2))

    packet_loss = 0.0
    loss_match = re.search(r"([\d.]+)%\s*(packet\s*)?loss", output, re.IGNORECASE)
    if loss_match:
        packet_loss = float(loss_match.group(1))

    if packet_loss >= loss_threshold_pct:
        return PingResult(status="down", latency_ms=latency_ms, packet_loss=packet_loss, message="Packet loss")
    if latency_ms is not None and latency_ms > slow_threshold_ms:
        return PingResult(status="slow", latency_ms=latency_ms, packet_loss=packet_loss, message="High latency")
    return PingResult(status="up", latency_ms=latency_ms, packet_loss=packet_loss)


async def check_tcp_port(address: str, port: int, timeout: float = TCP_TIMEOUT_S) -> PortResult:
    start = time.monotonic()
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(address, port), timeout=timeout)
        latency_ms = (time.monotonic() - start) * 1000
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        return PortResult(status="up", latency_ms=latency_ms)
    except (asyncio.TimeoutError, OSError) as exc:
        return PortResult(status="down", latency_ms=None, message=str(exc))


async def check_http(
    address: str,
    port: int,
    ttfb_threshold_ms: int,
    hostname: Optional[str] = None,
    timeout: float = HTTP_TIMEOUT_S,
) -> HttpResult:
    """Connects to `address:port` (the monitored IP) but, when `hostname`
    is set, sends it as the Host header. This lets WHM/cPanel and other
    name-based vhosts on a shared IP be health-checked correctly while
    still testing connectivity against the exact IP being monitored."""
    scheme = "https" if port in HTTPS_PORTS else "http"
    url = f"{scheme}://{address}:{port}/"
    headers = dict(HTTP_HEADERS)
    if hostname:
        headers["Host"] = hostname
    start = time.monotonic()
    try:
        timeout_cfg = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=timeout_cfg, headers=headers) as session:
            async with session.get(url, ssl=False, allow_redirects=True) as resp:
                ttfb_ms = (time.monotonic() - start) * 1000
                http_status = resp.status
    except (asyncio.TimeoutError, aiohttp.ClientError, OSError) as exc:
        return HttpResult(status="down", ttfb_ms=None, http_status=None, message=str(exc))

    if http_status >= 500:
        return HttpResult(status="down", ttfb_ms=ttfb_ms, http_status=http_status, message="Server error")
    if ttfb_ms > ttfb_threshold_ms:
        return HttpResult(status="slow", ttfb_ms=ttfb_ms, http_status=http_status, message="High TTFB")
    return HttpResult(status="up", ttfb_ms=ttfb_ms, http_status=http_status)


@dataclass
class CheckOutcome:
    check_type: str  # ping | tcp | http
    port: Optional[int]
    status: str
    latency_ms: Optional[float]
    packet_loss: Optional[float] = None
    http_status: Optional[int] = None
    message: str = ""


async def run_checks_for_server(
    address: str,
    ports: list[int],
    do_ping: bool,
    ping_slow_threshold_ms: int,
    packet_loss_threshold: int,
    ttfb_threshold_ms: int,
    hostname: Optional[str] = None,
) -> list[CheckOutcome]:
    """Run every configured check for a single server concurrently."""
    tasks: list[asyncio.Task] = []
    meta: list[tuple[str, Optional[int]]] = []

    if do_ping:
        tasks.append(asyncio.create_task(check_ping(address, ping_slow_threshold_ms, packet_loss_threshold)))
        meta.append(("ping", None))

    for port in ports:
        tasks.append(asyncio.create_task(check_tcp_port(address, port)))
        meta.append(("tcp", port))
        if port in HTTP_CHECK_PORTS:
            tasks.append(asyncio.create_task(check_http(address, port, ttfb_threshold_ms, hostname=hostname)))
            meta.append(("http", port))

    if not tasks:
        return []

    results = await asyncio.gather(*tasks, return_exceptions=True)

    outcomes: list[CheckOutcome] = []
    for (check_type, port), result in zip(meta, results):
        if isinstance(result, Exception):
            outcomes.append(CheckOutcome(check_type=check_type, port=port, status="down", latency_ms=None, message=str(result)))
            continue
        if isinstance(result, PingResult):
            outcomes.append(
                CheckOutcome(
                    check_type="ping",
                    port=None,
                    status=result.status,
                    latency_ms=result.latency_ms,
                    packet_loss=result.packet_loss,
                    message=result.message,
                )
            )
        elif isinstance(result, PortResult):
            outcomes.append(
                CheckOutcome(check_type="tcp", port=port, status=result.status, latency_ms=result.latency_ms, message=result.message)
            )
        elif isinstance(result, HttpResult):
            outcomes.append(
                CheckOutcome(
                    check_type="http",
                    port=port,
                    status=result.status,
                    latency_ms=result.ttfb_ms,
                    http_status=result.http_status,
                    message=result.message,
                )
            )
    return outcomes
