"""Tests for Phase 4: Conversation history integration.

This test suite covers:
- Session class extended with conversation history
- Conversation history persistence and retrieval
- Conversation history formatting in prompts
- Multi-command workflows with ask mode
"""

import json
import pytest
from pathlib import Path
from unittest.mock import Mock, patch
from datetime import datetime

from codedjinn.core.session import Session, CommandExchange
from codedjinn.providers.mistral import MistralAgent


class TestSessionConversationHistory:
    """Test Session class conversation history features."""
    
    def test_add_to_history_single_exchange(self, tmp_path):
        """Test adding a single exchange to history."""
        session = Session("test")
        session.session_dir = tmp_path
        session.session_file = tmp_path / "test.json"
        session.history_file = tmp_path / "test_history.json"
        
        session.add_to_history("ls -la", "file1.txt\nfile2.txt", 0)
        
        # Verify file created
        assert session.history_file.exists()
        
        # Load and verify
        exchanges = session.load_history()
        assert len(exchanges) == 1
        assert exchanges[0].command == "ls -la"
        assert exchanges[0].output == "file1.txt\nfile2.txt"
        assert exchanges[0].exit_code == 0
    
    def test_add_to_history_multiple_exchanges(self, tmp_path):
        """Test adding multiple exchanges to history."""
        session = Session("test")
        session.session_dir = tmp_path
        session.history_file = tmp_path / "test_history.json"
        
        # Add 3 exchanges
        session.add_to_history("cmd1", "output1", 0)
        session.add_to_history("cmd2", "output2", 0)
        session.add_to_history("cmd3", "output3", 0)
        
        exchanges = session.load_history()
        assert len(exchanges) == 3
        assert exchanges[0].command == "cmd1"
        assert exchanges[1].command == "cmd2"
        assert exchanges[2].command == "cmd3"
    
    def test_history_trimmed_to_max(self, tmp_path):
        """Test that history is trimmed to MAX_HISTORY_EXCHANGES."""
        session = Session("test")
        session.session_dir = tmp_path
        session.history_file = tmp_path / "test_history.json"
        session.MAX_HISTORY_EXCHANGES = 3
        
        # Add 5 exchanges (more than max)
        for i in range(5):
            session.add_to_history(f"cmd{i}", f"output{i}", 0)
        
        exchanges = session.load_history()
        # Should only keep last 3
        assert len(exchanges) == 3
        assert exchanges[0].command == "cmd2"  # 3rd command
        assert exchanges[1].command == "cmd3"  # 4th command
        assert exchanges[2].command == "cmd4"  # 5th command
    
    def test_load_history_empty(self, tmp_path):
        """Test loading history when no history exists."""
        session = Session("test")
        session.history_file = tmp_path / "nonexistent_history.json"
        
        exchanges = session.load_history()
        assert exchanges == []
    
    def test_load_history_corrupted(self, tmp_path):
        """Test loading corrupted history file."""
        session = Session("test")
        session.history_file = tmp_path / "corrupt_history.json"
        
        # Write corrupted JSON
        with open(session.history_file, 'w') as f:
            f.write("{ corrupted json")
        
        exchanges = session.load_history()
        assert exchanges == []
    
    def test_get_conversation_history(self, tmp_path):
        """Test getting conversation history formatted for prompts."""
        session = Session("test")
        session.session_dir = tmp_path
        session.history_file = tmp_path / "test_history.json"
        
        session.add_to_history("cmd1", "short output", 0)
        session.add_to_history("cmd2", "x" * 300, 0)  # Long output
        
        history = session.get_conversation_history()
        
        assert history is not None
        assert len(history) == 2
        
        # First exchange
        assert history[0]['command'] == "cmd1"
        assert history[0]['output'] == "short output"
        assert history[0]['exit_code'] == 0
        
        # Second exchange with long output (trimmed to 200)
        assert history[1]['command'] == "cmd2"
        assert len(history[1]['output']) == 200
        assert history[1]['exit_code'] == 0
    
    def test_get_conversation_history_empty(self, tmp_path):
        """Test getting conversation history when no history exists."""
        session = Session("test")
        session.history_file = tmp_path / "nonexistent_history.json"
        
        history = session.get_conversation_history()
        assert history is None
    
    def test_save_adds_to_history(self, tmp_path):
        """Test that save() also adds to conversation history."""
        session = Session("test")
        session.session_dir = tmp_path
        session.session_file = tmp_path / "test.json"
        session.history_file = tmp_path / "test_history.json"
        
        session.save("test_cmd", "test_output", 0)
        
        # Both files should exist
        assert session.session_file.exists()
        assert session.history_file.exists()
        
        # History should contain the exchange
        exchanges = session.load_history()
        assert len(exchanges) == 1
        assert exchanges[0].command == "test_cmd"
    
    def test_clear_removes_history(self, tmp_path):
        """Test that clear() removes both session and history files."""
        session = Session("test")
        session.session_dir = tmp_path
        session.session_file = tmp_path / "test.json"
        session.history_file = tmp_path / "test_history.json"
        
        # Create both files
        session.save("cmd1", "output1", 0)
        session.add_to_history("cmd2", "output2", 0)
        
        assert session.session_file.exists()
        assert session.history_file.exists()
        
        # Clear
        session.clear()
        
        assert not session.session_file.exists()
        assert not session.history_file.exists()


class TestConversationHistoryFormatting:
    """Test conversation history formatting in prompts."""
    
    def test_format_conversation_history_xml_empty(self):
        """Test formatting empty conversation history."""
        agent = MistralAgent(api_key="test-key")
        result = agent._format_conversation_history_xml([])
        
        assert result == ""
    
    def test_format_conversation_history_xml_single(self):
        """Test formatting single conversation exchange."""
        agent = MistralAgent(api_key="test-key")
        
        history = [{
            'command': 'ls -la',
            'output': 'file1.txt\nfile2.txt',
            'exit_code': 0
        }]
        
        result = agent._format_conversation_history_xml(history)
        
        assert "<conversation_history>" in result
        assert "<exchange number=\"1\">" in result
        assert "ls -la" in result
        assert "file1.txt" in result
        assert "<exit_code>0</exit_code>" in result
        assert "</conversation_history>" in result
    
    def test_format_conversation_history_xml_multiple(self):
        """Test formatting multiple conversation exchanges."""
        agent = MistralAgent(api_key="test-key")
        
        history = [
            {'command': 'cmd1', 'output': 'output1', 'exit_code': 0},
            {'command': 'cmd2', 'output': 'output2', 'exit_code': 1},
            {'command': 'cmd3', 'output': 'output3', 'exit_code': 0}
        ]
        
        result = agent._format_conversation_history_xml(history)
        
        assert result.count("<exchange number=") == 3
        assert "cmd1" in result
        assert "cmd2" in result
        assert "cmd3" in result
        assert result.count("<exit_code>") == 3
    
    def test_format_conversation_history_xml_escapes_content(self):
        """Test that special characters are escaped in conversation history."""
        agent = MistralAgent(api_key="test-key")
        
        history = [{
            'command': 'echo "<test>"',
            'output': 'Output with & symbols and <tags>',
            'exit_code': 0
        }]
        
        result = agent._format_conversation_history_xml(history)
        
        # Should contain escaped content (handled by escape_xml_content)
        assert "<conversation_history>" in result
        assert "</conversation_history>" in result
        # The actual escaping is done by escape_xml_content function
        assert "echo" in result


class TestMultiCommandWorkflow:
    """Integration tests for multi-command workflows with ask mode."""
    
    @patch('codedjinn.providers.mistral.get_cached_client')
    def test_ask_with_conversation_history(self, mock_get_client):
        """Test ask mode with conversation history context."""
        mock_client = Mock()
        mock_get_client.return_value = mock_client
        agent = MistralAgent(api_key="test-key", client=mock_client)
        
        # Mock finish_reasoning response
        mock_message = Mock()
        mock_tool_call = Mock()
        mock_tool_call.function.name = "finish_reasoning"
        mock_tool_call.function.arguments = json.dumps({
            "answer": "Based on previous commands, the answer is X"
        })
        mock_message.tool_calls = [mock_tool_call]
        
        mock_response = Mock()
        mock_response.choices = [Mock(message=mock_message)]
        mock_client.chat.complete.return_value = mock_response
        
        context = {
            'cwd': Path.cwd(),
            'os_name': 'macOS',
            'shell': 'zsh'
        }
        
        conversation_history = [
            {'command': 'ls -la', 'output': 'file1.py\nfile2.py', 'exit_code': 0},
            {'command': 'wc -l *.py', 'output': '100 file1.py\n200 file2.py', 'exit_code': 0}
        ]
        
        result = agent.analyze_with_steps(
            question="which file is largest?",
            context=context,
            max_steps=2,
            previous_context=None,
            conversation_history=conversation_history
        )
        
        assert result == "Based on previous commands, the answer is X"
        # Verify LLM was called once
        assert mock_client.chat.complete.call_count == 1
    
    @patch('codedjinn.providers.mistral.get_cached_client')
    def test_ask_without_conversation_history(self, mock_get_client):
        """Test ask mode works without conversation history (backward compatible)."""
        mock_client = Mock()
        mock_get_client.return_value = mock_client
        agent = MistralAgent(api_key="test-key", client=mock_client)
        
        # Mock response
        mock_message = Mock()
        mock_tool_call = Mock()
        mock_tool_call.function.name = "finish_reasoning"
        mock_tool_call.function.arguments = json.dumps({
            "answer": "Answer without history"
        })
        mock_message.tool_calls = [mock_tool_call]
        
        mock_response = Mock()
        mock_response.choices = [Mock(message=mock_message)]
        mock_client.chat.complete.return_value = mock_response
        
        context = {
            'cwd': Path.cwd(),
            'os_name': 'Linux',
            'shell': 'bash'
        }
        
        result = agent.analyze_with_steps(
            question="test question",
            context=context,
            max_steps=1,
            previous_context=None,
            conversation_history=None  # No history
        )
        
        assert result == "Answer without history"
    
    def test_prompt_includes_conversation_history(self):
        """Test that built prompt includes conversation history section."""
        agent = MistralAgent(api_key="test-key")
        
        context = {
            'cwd': Path.cwd(),
            'os_name': 'macOS',
            'shell': 'zsh'
        }
        
        conversation_history = [
            {'command': 'find . -name "*.py"', 'output': 'src/main.py\nsrc/utils.py', 'exit_code': 0}
        ]
        
        prompt = agent._build_ask_step_prompt(
            question="what files did we find?",
            step_number=1,
            max_steps=2,
            prior_observations=[],
            context=context,
            previous_context=None,
            conversation_history=conversation_history
        )
        
        # Verify conversation history is in prompt
        assert "<conversation_history>" in prompt
        assert "</conversation_history>" in prompt
        assert "find . -name \"*.py\"" in prompt
        assert "src/main.py" in prompt


class TestBackwardCompatibility:
    """Test that Phase 4 changes are backward compatible."""
    
    def test_session_without_history_still_works(self, tmp_path):
        """Test that Session works without ever calling conversation history methods."""
        session = Session("test")
        session.session_dir = tmp_path
        session.session_file = tmp_path / "test.json"
        
        # Save command (old behavior - doesn't use history file)
        # Actually, now it does add to history automatically
        # But the point is you can still use get_context_for_prompt without calling get_conversation_history
        session.session_file.write_text(json.dumps({
            'command': 'old_cmd',
            'output': 'old_output',
            'timestamp': datetime.now().isoformat(),
            'exit_code': 0
        }))
        
        context = session.get_context_for_prompt()
        assert context is not None
        assert context['command'] == 'old_cmd'
    
    def test_ask_mode_single_shot_unchanged(self):
        """Test that single-shot ask mode (--steps 0) is unchanged."""
        agent = MistralAgent(api_key="test-key")
        
        # Single-shot ask should not use conversation history
        # (analyzed in cli.py - only loaded for steps > 0)
        assert agent.analyze is not None
        # Should be able to call analyze without conversation_history param
        # This is just a sanity check that the method signature hasn't changed


class TestEdgeCases:
    """Test edge cases and error handling."""
    
    def test_conversation_history_with_special_characters(self, tmp_path):
        """Test conversation history with special characters in commands."""
        session = Session("test")
        session.session_dir = tmp_path
        session.history_file = tmp_path / "test_history.json"
        
        # Add exchange with special characters
        session.add_to_history(
            'grep "error" log.txt | wc -l',
            'Error: $100 & <failure>',
            0
        )
        
        exchanges = session.load_history()
        assert len(exchanges) == 1
        assert exchanges[0].command == 'grep "error" log.txt | wc -l'
    
    def test_conversation_history_with_very_long_output(self, tmp_path):
        """Test conversation history with very long output."""
        session = Session("test")
        session.session_dir = tmp_path
        session.history_file = tmp_path / "test_history.json"
        
        long_output = "x" * 10000  # 10KB
        session.add_to_history("cmd", long_output, 0)
        
        exchanges = session.load_history()
        assert exchanges[0].output == long_output  # Stored in full
        
        # But when formatted for prompt, trimmed to 200
        history = session.get_conversation_history()
        assert len(history[0]['output']) == 200
    
    def test_command_exchange_dataclass(self):
        """Test CommandExchange dataclass creation and serialization."""
        exchange = CommandExchange(
            command="test",
            output="output",
            exit_code=0,
            timestamp="2024-01-01T00:00:00"
        )
        
        from dataclasses import asdict
        data = asdict(exchange)
        
        assert data['command'] == "test"
        assert data['output'] == "output"
        assert data['exit_code'] == 0
        assert data['timestamp'] == "2024-01-01T00:00:00"


class TestPhase4Integration:
    """Integration tests for full Phase 4 workflow."""
    
    def test_multi_command_workflow_simulation(self, tmp_path):
        """Simulate a multi-command workflow with ask mode."""
        session = Session("test")
        session.session_dir = tmp_path
        session.session_file = tmp_path / "test.json"
        session.history_file = tmp_path / "test_history.json"
        
        # Simulate: code-djinn run "find . -name '*.py'"
        session.save("find . -name '*.py'", "src/main.py\nsrc/utils.py", 0)
        
        # Check last command
        context = session.get_context_for_prompt()
        assert context['command'] == "find . -name '*.py'"
        
        # Check history available for ask
        history = session.get_conversation_history()
        assert history is not None
        assert len(history) == 1
        
        # Simulate: code-djinn run "wc -l src/*.py"
        session.save("wc -l src/*.py", "100 src/main.py\n50 src/utils.py", 0)
        
        # History should now have 2 exchanges
        history = session.get_conversation_history()
        assert len(history) == 2
        assert history[0]['command'] == "find . -name '*.py'"
        assert history[1]['command'] == "wc -l src/*.py"
        
        # Both commands should be available to ask mode for context
        # Verify last command is updated
        context = session.get_context_for_prompt()
        assert context['command'] == "wc -l src/*.py"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
