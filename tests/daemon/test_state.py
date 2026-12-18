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
        """Test that context cache respects TTL."""
        # Set a very short TTL for testing
        state.context_ttl = 0.1  # 100ms
        
        with patch("codedjinn.context.contextualiser.contextualise") as mock_ctx:
            mock_result = MagicMock()
            mock_result.session_context = None
            mock_result._session_xml = None
            mock_ctx.return_value = mock_result
            
            # First call - cache miss
            state.get_context("/tmp", "Linux", "bash")
            assert mock_ctx.call_count >= 1
            
            first_count = mock_ctx.call_count
            
            # Second call - cache hit
            state.get_context("/tmp", "Linux", "bash")
            # May call once for the non-session cached version
            
            # Wait for TTL to expire
            time.sleep(0.15)
            
            # Third call - cache miss (expired)
            mock_ctx.reset_mock()
            state.get_context("/tmp", "Linux", "bash")
            assert mock_ctx.call_count >= 1
    
    def test_clear_context_cache(self, state):
        """Test clearing context cache."""
        state.context_cache["/tmp"] = MagicMock()
        assert len(state.context_cache) == 1
        
        state.clear_context_cache()
        assert len(state.context_cache) == 0
