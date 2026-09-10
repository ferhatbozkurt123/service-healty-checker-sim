import pytest
from unittest.mock import AsyncMock, patch
import checker

@pytest.mark.asyncio
async def test_check_tcp_port_success():
    """Test TCP port check when connection succeeds."""
    mock_writer = AsyncMock()
    mock_writer.close = AsyncMock()
    mock_writer.wait_closed = AsyncMock()
    
    with patch("asyncio.open_connection", return_value=(AsyncMock(), mock_writer)):
        res = await checker.check_tcp_port("127.0.0.1", 80)
        assert res.status == "up"
        assert res.latency_ms is not None
        assert res.latency_ms >= 0


@pytest.mark.asyncio
async def test_check_tcp_port_failure():
    """Test TCP port check when connection times out / refuses."""
    with patch("asyncio.open_connection", side_effect=TimeoutError("Connection timeout")):
        res = await checker.check_tcp_port("127.0.0.1", 9999)
        assert res.status == "down"
        assert res.latency_ms is None


@pytest.mark.asyncio
async def test_run_checks_for_server():
    """Test full checker suite for a host."""
    with patch("checker.check_ping", return_value=checker.PingResult(status="up", latency_ms=15.0, packet_loss=0.0)), \
         patch("checker.check_tcp_port", return_value=checker.PortResult(status="up", latency_ms=10.0)), \
         patch("checker.check_http", return_value=checker.HttpResult(status="up", ttfb_ms=120.0, http_status=200)):
        
        outcomes = await checker.run_checks_for_server(
            address="127.0.0.1",
            ports=[80, 443],
            do_ping=True,
            ping_slow_threshold_ms=200,
            packet_loss_threshold=20,
            ttfb_threshold_ms=1500,
        )
        assert len(outcomes) >= 2
        for outcome in outcomes:
            assert outcome.status == "up"
