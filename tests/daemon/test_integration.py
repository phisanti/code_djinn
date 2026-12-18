"""Integration tests for daemon client-server communication."""

import asyncio
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
pytest_plugins = ('pytest_asyncio',)

from codedjinn.daemon.protocol import (
    serialize_request,
    deserialize_response,
)


class TestDaemonClientServer:
    """Integration tests for daemon client-server communication."""
    
    @pytest.fixture
    def temp_socket_path(self):
        """Create a temporary socket path for testing."""
        with tempfile.TemporaryDirectory() as tmpdir:
            socket_path = Path(tmpdir) / "test.sock"
            yield socket_path
    
    @pytest.fixture
    def mock_config(self):
        """Return a mock config dict (same format as load_raw_config)."""
        return {
            "os": "Linux",
            "shell": "bash",
            "llm_provider": "mistralai",
            "llm_model": "mistral-small-latest",
            "mistral_api_key": "test-api-key",
        }
    
    def test_client_detects_no_daemon(self, temp_socket_path):
        """Test that client correctly detects when daemon is not running."""
        from codedjinn.daemon.client import DaemonClient
        
        client = DaemonClient(socket_path=temp_socket_path)
        assert not client.is_daemon_running()
    
    def test_client_health_check_failure(self, temp_socket_path):
        """Test health check returns None when daemon not running."""
        from codedjinn.daemon.client import DaemonClient
        
        client = DaemonClient(socket_path=temp_socket_path)
        assert client.health() is None
    
    @pytest.mark.asyncio
    async def test_server_handles_health_request(self, temp_socket_path, mock_config):
        """Test that server responds to health check."""
        with patch("codedjinn.daemon.server.load_raw_config", return_value=mock_config):
            with patch("mistralai.Mistral"):
                from codedjinn.daemon.server import DaemonServer
                
                server = DaemonServer(
                    socket_path=temp_socket_path,
                    pid_path=temp_socket_path.with_suffix(".pid"),
                    idle_timeout=0,  # Never timeout
                )
                
                # Start server in background
                server_task = asyncio.create_task(server.start())
                
                # Wait for server to be ready
                await asyncio.sleep(0.5)
                
                try:
                    # Connect and send health request
                    reader, writer = await asyncio.open_unix_connection(
                        str(temp_socket_path)
                    )
                    
                    request = serialize_request(command="health")
                    writer.write(request)
                    await writer.drain()
                    
                    response_data = await asyncio.wait_for(
                        reader.read(4096),
                        timeout=5.0,
                    )
                    
                    response = deserialize_response(response_data)
                    assert response["status"] == "ok"
                    assert "uptime_seconds" in response.get("result", {})
                    
                    writer.close()
                    await writer.wait_closed()
                    
                finally:
                    # Shutdown server
                    server._shutdown_event.set()
                    await asyncio.sleep(0.1)
                    server_task.cancel()
                    try:
                        await server_task
                    except asyncio.CancelledError:
                        pass
    
    @pytest.mark.asyncio
    async def test_server_handles_shutdown_request(self, temp_socket_path, mock_config):
        """Test that server responds to shutdown request."""
        with patch("codedjinn.daemon.server.load_raw_config", return_value=mock_config):
            with patch("mistralai.Mistral"):
                from codedjinn.daemon.server import DaemonServer
                
                server = DaemonServer(
                    socket_path=temp_socket_path,
                    pid_path=temp_socket_path.with_suffix(".pid"),
                    idle_timeout=0,
                )
                
                server_task = asyncio.create_task(server.start())
                await asyncio.sleep(0.5)
                
                try:
                    reader, writer = await asyncio.open_unix_connection(
                        str(temp_socket_path)
                    )
                    
                    request = serialize_request(command="shutdown")
                    writer.write(request)
                    await writer.drain()
                    
                    response_data = await asyncio.wait_for(
                        reader.read(4096),
                        timeout=5.0,
                    )
                    
                    response = deserialize_response(response_data)
                    assert response["status"] == "ok"
                    
                    writer.close()
                    await writer.wait_closed()
                    
                    # Wait for shutdown
                    await asyncio.wait_for(server_task, timeout=5.0)
                    
                except asyncio.TimeoutError:
                    server_task.cancel()
                    raise


class TestDaemonEnabled:
    """Tests for daemon enable/disable logic."""
    
    def test_daemon_disabled_by_env(self):
        """Test that CODEDJINN_NO_DAEMON disables daemon."""
        from codedjinn.daemon.client import is_daemon_enabled
        
        with patch.dict(os.environ, {"CODEDJINN_NO_DAEMON": "1"}):
            assert not is_daemon_enabled()
    
    def test_daemon_enabled_by_default(self):
        """Test that daemon is enabled by default on Unix."""
        from codedjinn.daemon.client import is_daemon_enabled
        
        with patch.dict(os.environ, {}, clear=True):
            # Remove the env var if present
            os.environ.pop("CODEDJINN_NO_DAEMON", None)
            
            import sys
            if sys.platform != "win32":
                assert is_daemon_enabled()
