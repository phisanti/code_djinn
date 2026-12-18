"""Tests for DaemonState (in-memory caching)."""

import time
import pytest
from unittest.mock import MagicMock, patch


class TestDaemonState:
    """Tests for DaemonState class."""
    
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
    
    @pytest.fixture
    def state(self, mock_config):
        """Create a DaemonState with mocked Mistral client."""
        with patch("mistralai.Mistral") as MockMistral:
            MockMistral.return_value = MagicMock()
            from codedjinn.daemon.state import DaemonState
            return DaemonState(mock_config)
    
    def test_init_creates_mistral_client(self, mock_config):
        """Test that init creates Mistral client."""
        with patch("mistralai.Mistral") as MockMistral:
            mock_client = MagicMock()
            MockMistral.return_value = mock_client
            
            from codedjinn.daemon.state import DaemonState
            state = DaemonState(mock_config)
            
            MockMistral.assert_called_once_with(api_key="test-api-key")
            assert state.mistral_client is mock_client
    
    def test_get_session_returns_none_for_missing(self, state):
        """Test that get_session returns None for missing session."""
        result = state.get_session("nonexistent")
        assert result is None
    
    def test_save_and_get_session(self, state):
        """Test saving and retrieving a session."""
        state.save_session(
            session_name="test",
            command="ls -la",
            output="file1\nfile2",
            exit_code=0,
        )
        
        result = state.get_session("test")
        assert result is not None
        assert result["command"] == "ls -la"
        assert result["output"] == "file1\nfile2"
        assert result["exit_code"] == 0
    
    def test_clear_session(self, state):
        """Test clearing a session."""
        state.save_session(
            session_name="test",
            command="ls",
            output="",
            exit_code=0,
        )
        
        state.clear_session("test")
        assert state.get_session("test") is None
    
    def test_get_stats(self, state):
        """Test getting daemon stats."""
        stats = state.get_stats()
        
        assert "uptime_seconds" in stats
        assert "cached_contexts" in stats
        assert "active_sessions" in stats
        assert stats["uptime_seconds"] >= 0
    
    def test_context_cache_ttl(self, state):
        """Context is built once per cache miss and reused until the TTL expires."""
        state.context_ttl = 0.1  # 100ms
        
        with patch("codedjinn.daemon.state.contextualise") as mock_ctx:
            mock_ctx.return_value = MagicMock()
            
            state.get_context("/tmp", "Linux", "bash")
            assert mock_ctx.call_count == 1
            
            state.get_context("/tmp", "Linux", "bash")
            assert mock_ctx.call_count == 1
            
            time.sleep(0.15)
            state.get_context("/tmp", "Linux", "bash")
            assert mock_ctx.call_count == 2
    
    def test_context_hits_are_per_request_copies(self, state):
        """Session context of one request never leaks into another's result."""
        with patch("codedjinn.daemon.state.contextualise") as mock_ctx:
            mock_ctx.return_value = MagicMock(session_context=None)
            
            first = state.get_context("/tmp", "Linux", "bash", session_context={"command": "a"})
            second = state.get_context("/tmp", "Linux", "bash", session_context={"command": "b"})
            
            assert first is not second
            assert first.session_context == {"command": "a"}
            assert second.session_context == {"command": "b"}
    
    def test_clear_context_cache(self, state):
        """Test clearing context cache."""
        state.context_cache["/tmp"] = MagicMock()
        assert len(state.context_cache) == 1
        
        state.clear_context_cache()
        assert len(state.context_cache) == 0


class TestSessionPersistence:
    """Daemon and direct mode share one on-disk session format."""

    @pytest.fixture
    def make_state(self):
        def make():
            with patch("mistralai.Mistral"):
                from codedjinn.daemon.state import DaemonState
                return DaemonState({"llm_provider": "mistralai", "mistral_api_key": "test-api-key"})
        return make

    def test_daemon_history_loads_in_direct_mode(self, make_state):
        from codedjinn.core.session import Session

        state = make_state()
        long_output = "y" * 1500
        state.save_session("default", "ls", long_output, 0)
        state.save_session("default", "pwd", "/tmp", 1)
        state.persist_sessions()

        session = Session("default")
        history = session.load_history()
        assert [ex.command for ex in history] == ["ls", "pwd"]
        assert history[0].output == long_output
        assert all(ex.timestamp for ex in history)
        assert session.load_previous().exit_code == 1

    def test_daemon_loads_direct_mode_history(self, make_state):
        from codedjinn.core.session import Session

        Session("default").save("ls", "a\nb", 0)

        state = make_state()

        assert state.get_session("default") == {"command": "ls", "output": "a\nb", "exit_code": 0}
        assert state.get_conversation_history("default") == [
            {"command": "ls", "output": "a\nb", "exit_code": 0}
        ]

    def test_clear_session_removes_disk_files(self, make_state):
        from codedjinn.core.session import Session

        Session("default").save("ls", "a", 0)
        state = make_state()

        state.clear_session("default")

        assert Session("default").load_previous() is None
        assert Session("default").load_history() == []
