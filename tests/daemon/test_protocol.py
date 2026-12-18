"""Tests for daemon protocol (JSON serialization)."""

import pytest
from codedjinn.daemon.protocol import (
    serialize_request,
    deserialize_request,
    serialize_response,
    deserialize_response,
)


class TestRequestSerialization:
    """Tests for request serialization/deserialization."""
    
    def test_serialize_minimal_request(self):
        """Test serializing a minimal request."""
        data = serialize_request(command="health")
        assert isinstance(data, bytes)
        
        result = deserialize_request(data)
        assert result["command"] == "health"
        assert result["query"] == ""
        assert result["cwd"] == ""
        assert result["session_name"] == "default"
        assert result["options"] == {}
    
    def test_serialize_run_request(self):
        """Test serializing a run request."""
        data = serialize_request(
            command="run",
            query="list all files",
            cwd="/home/user",
            session_name="test",
            options={"no_context": True, "verbose": False},
        )
        
        result = deserialize_request(data)
        assert result["command"] == "run"
        assert result["query"] == "list all files"
        assert result["cwd"] == "/home/user"
        assert result["session_name"] == "test"
        assert result["options"]["no_context"] is True
        assert result["options"]["verbose"] is False
    
    def test_serialize_ask_request(self):
        """Test serializing an ask request."""
        data = serialize_request(
            command="ask",
            query="what files were modified?",
            cwd="/tmp",
        )
        
        result = deserialize_request(data)
        assert result["command"] == "ask"
        assert result["query"] == "what files were modified?"
    
    def test_deserialize_invalid_json(self):
        """Test that invalid JSON raises JSONDecodeError."""
        with pytest.raises(Exception):  # json.JSONDecodeError
            deserialize_request(b"not valid json")
    
    def test_roundtrip_preserves_unicode(self):
        """Test that Unicode is preserved through serialization."""
        data = serialize_request(
            command="run",
            query="afficher les fichiers 日本語",
        )
        result = deserialize_request(data)
        assert result["query"] == "afficher les fichiers 日本語"


class TestResponseSerialization:
    """Tests for response serialization/deserialization."""
    
    def test_serialize_success_response(self):
        """Test serializing a success response."""
        data = serialize_response(
            status="ok",
            result={"command": "ls -la"},
        )
        
        result = deserialize_response(data)
        assert result["status"] == "ok"
        assert result["result"]["command"] == "ls -la"
        assert result["error"] is None
    
    def test_serialize_error_response(self):
        """Test serializing an error response."""
        data = serialize_response(
            status="error",
            error="Something went wrong",
        )
        
        result = deserialize_response(data)
        assert result["status"] == "error"
        assert result["error"] == "Something went wrong"
        assert result["result"] is None
    
    def test_serialize_complex_result(self):
        """Test serializing a complex result object."""
        data = serialize_response(
            status="ok",
            result={
                "uptime_seconds": 3600.5,
                "cached_contexts": 5,
                "active_sessions": 2,
            },
        )
        
        result = deserialize_response(data)
        assert result["status"] == "ok"
        assert result["result"]["uptime_seconds"] == 3600.5
        assert result["result"]["cached_contexts"] == 5
    
    def test_roundtrip(self):
        """Test full request/response roundtrip."""
        request = serialize_request(
            command="run",
            query="test",
        )
        request_obj = deserialize_request(request)
        
        response = serialize_response(
            status="ok",
            result={"command": "echo test"},
        )
        response_obj = deserialize_response(response)
        
        assert request_obj["command"] == "run"
        assert response_obj["status"] == "ok"


class TestFraming:
    """Each message is exactly one newline-terminated line."""

    def test_messages_are_single_lines(self):
        request = serialize_request(command="run", query="line one\nline two\n")
        response = serialize_response("ok", result={"output": "a\nb\n"})

        for message in (request, response):
            assert message.endswith(b"\n")
            assert message.count(b"\n") == 1

    def test_framed_request_roundtrips(self):
        data = serialize_request(command="ask", query="why\nnot?")
        assert deserialize_request(data)["query"] == "why\nnot?"
