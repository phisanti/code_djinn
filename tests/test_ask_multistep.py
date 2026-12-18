"""Tests for multi-step ask mode with observation accumulation (Phase 2).

This test suite covers:
- Multi-step reasoning loop
- Observation accumulation and formatting
- Step budget tracking
- Early termination via finish_reasoning
- Synthesis from observations
- Integration with existing infrastructure
"""

import json
import pytest
from unittest.mock import Mock, MagicMock, patch
from pathlib import Path

from codedjinn.providers.mistral import MistralAgent
from codedjinn.context.step_budget import (
    init_session_state_for_steps,
    advance_step_budget,
    refresh_step_context,
)


class TestStepBudgetIntegration:
    """Test step budget utilities integration."""
    
    def test_init_session_state_for_steps(self):
        """Test step budget initialization."""
        state = init_session_state_for_steps(3)
        
        assert state["step_budget"]["max_steps"] == 3
        assert state["step_budget"]["tool_calls_used"] == 0
        assert state["step_context"]["current_step"] == 1
        assert state["step_context"]["remaining_steps"] == 2
        assert not state["step_context"]["is_final_step"]
    
    def test_refresh_step_context_non_final(self):
        """Test step context refresh on non-final step."""
        state = init_session_state_for_steps(3)
        state["step_budget"]["tool_calls_used"] = 1
        
        refresh_step_context(state)
        
        step_ctx = state["step_context"]
        assert step_ctx["current_step"] == 2
        assert step_ctx["remaining_steps"] == 1
        assert not step_ctx["is_final_step"]
        assert "Step 2/3" in step_ctx["instruction"]
    
    def test_refresh_step_context_final(self):
        """Test step context refresh on final step."""
        state = init_session_state_for_steps(3)
        state["step_budget"]["tool_calls_used"] = 2
        
        refresh_step_context(state)
        
        step_ctx = state["step_context"]
        assert step_ctx["current_step"] == 3
        assert step_ctx["remaining_steps"] == 0
        assert step_ctx["is_final_step"]
        assert "final" in step_ctx["instruction"].lower()
    
    def test_advance_step_budget(self):
        """Test advancing step budget."""
        state = init_session_state_for_steps(3)
        
        assert state["step_budget"]["tool_calls_used"] == 0
        
        advance_step_budget(state)
        assert state["step_budget"]["tool_calls_used"] == 1
        
        advance_step_budget(state, tool_calls=2)
        assert state["step_budget"]["tool_calls_used"] == 3


class TestObservationFormatting:
    """Test observation formatting for prompts."""
    
    def test_format_observations_xml_empty(self):
        """Test formatting empty observations."""
        agent = MistralAgent(api_key="test-key")
        result = agent._format_observations_xml([])
        
        assert result == ""
    
    def test_format_observations_xml_single_obs(self):
        """Test formatting single observation."""
        agent = MistralAgent(api_key="test-key")
        
        obs = {
            'step': 1,
            'tool': 'read_file',
            'path': './pyproject.toml',
            'context': 'to understand project structure',
            'result': 'name = "code-djinn"\nversion = "0.1.0"'
        }
        
        result = agent._format_observations_xml([obs])
        
        assert "<prior_observations>" in result
        assert "read_file" in result
        assert "./pyproject.toml" in result
        assert "to understand project structure" in result
        assert "code-djinn" in result
        assert "</prior_observations>" in result
    
    def test_format_observations_xml_multiple_obs(self):
        """Test formatting multiple observations."""
        agent = MistralAgent(api_key="test-key")
        
        obs = [
            {
                'step': 1,
                'tool': 'read_file',
                'path': './file1.py',
                'context': 'first read',
                'result': 'content1'
            },
            {
                'step': 2,
                'tool': 'read_file',
                'path': './file2.py',
                'context': 'second read',
                'result': 'content2'
            }
        ]
        
        result = agent._format_observations_xml(obs)
        
        assert result.count("<observation") == 2
        assert "file1.py" in result
        assert "file2.py" in result
        assert "first read" in result
        assert "second read" in result
    
    def test_format_observations_xml_long_content_truncation(self):
        """Test that long content is truncated."""
        agent = MistralAgent(api_key="test-key")
        
        long_result = "x" * 1000
        obs = {
            'step': 1,
            'tool': 'read_file',
            'path': './file.txt',
            'context': '',
            'result': long_result
        }
        
        result = agent._format_observations_xml([obs])
        
        # Should be truncated
        assert "[... file truncated" in result
        assert "x" * 500 in result
        assert "x" * 1000 not in result


class TestObservationSynthesis:
    """Test synthesis from observations."""
    
    def test_format_observations_for_synthesis_empty(self):
        """Test formatting empty observations for synthesis."""
        agent = MistralAgent(api_key="test-key")
        result = agent._format_observations_for_synthesis([])
        
        assert result == ""
    
    def test_format_observations_for_synthesis_single_file(self):
        """Test formatting single file observation."""
        agent = MistralAgent(api_key="test-key")
        
        obs = [{
            'step': 1,
            'tool': 'read_file',
            'path': './config.yaml',
            'context': 'to check settings',
            'result': 'debug: true\nport: 8080'
        }]
        
        result = agent._format_observations_for_synthesis(obs)
        
        assert "[File: ./config.yaml]" in result
        assert "Reason: to check settings" in result
        assert "debug: true" in result
        assert "port: 8080" in result
    
    def test_format_observations_for_synthesis_long_content(self):
        """Test long content truncation in synthesis."""
        agent = MistralAgent(api_key="test-key")
        
        long_result = "line\n" * 200
        obs = [{
            'step': 1,
            'tool': 'read_file',
            'path': './file.txt',
            'context': '',
            'result': long_result
        }]
        
        result = agent._format_observations_for_synthesis(obs)
        
        assert "[... content truncated ...]" in result
        assert len(result) < len(long_result)


class TestBuildAskStepPrompt:
    """Test prompt building for multi-step ask mode."""
    
    def test_build_ask_step_prompt_basic(self):
        """Test basic prompt building for step 1."""
        agent = MistralAgent(api_key="test-key")
        
        context = {
            'cwd': Path.cwd(),
            'os_name': 'macOS',
            'shell': 'zsh'
        }
        
        prompt = agent._build_ask_step_prompt(
            question="what's in the project?",
            step_number=1,
            max_steps=2,
            prior_observations=[],
            context=context
        )
        
        assert "what's in the project?" in prompt
        assert "multi_step_reasoning" in prompt
        assert "Mode: Multi-step reasoning with up to 2 steps" in prompt
        assert "rg" in prompt
        assert "read_file" in prompt
        assert "finish_reasoning" in prompt
    
    def test_build_ask_step_prompt_with_observations(self):
        """Test prompt building with prior observations."""
        agent = MistralAgent(api_key="test-key")
        
        context = {
            'cwd': Path.cwd(),
            'os_name': 'Linux',
            'shell': 'bash'
        }
        
        obs = [{
            'step': 1,
            'tool': 'read_file',
            'path': './file.py',
            'context': 'to understand code',
            'result': 'def main(): pass'
        }]
        
        prompt = agent._build_ask_step_prompt(
            question="what does this file do?",
            step_number=2,
            max_steps=3,
            prior_observations=obs,
            context=context
        )
        
        assert "Mode: Multi-step reasoning with up to 3 steps" in prompt
        assert "prior_observations" in prompt
        assert "./file.py" in prompt
        assert "def main" in prompt
    
    def test_build_ask_step_prompt_final_step_metadata(self):
        """Test that final step has appropriate metadata."""
        agent = MistralAgent(api_key="test-key")
        
        context = {
            'cwd': Path.cwd(),
            'os_name': 'macOS',
            'shell': 'zsh'
        }
        
        prompt = agent._build_ask_step_prompt(
            question="what's the status?",
            step_number=3,
            max_steps=3,
            prior_observations=[],
            context=context
        )
        
        assert "multi_step_reasoning" in prompt
        assert "Mode: Multi-step reasoning with up to 3 steps" in prompt
        assert "finish_reasoning" in prompt
    
    def test_build_ask_step_prompt_non_final_step_metadata(self):
        """Test that non-final steps have appropriate metadata."""
        agent = MistralAgent(api_key="test-key")
        
        context = {
            'cwd': Path.cwd(),
            'os_name': 'macOS',
            'shell': 'zsh'
        }
        
        prompt = agent._build_ask_step_prompt(
            question="what's the status?",
            step_number=1,
            max_steps=3,
            prior_observations=[],
            context=context
        )
        
        assert "multi_step_reasoning" in prompt
        assert "Mode: Multi-step reasoning with up to 3 steps" in prompt
        assert "Use finish_reasoning as soon as you can answer" in prompt


class TestMultiStepReasoning:
    """Integration tests for multi-step reasoning."""
    
    @patch('codedjinn.providers.mistral.get_cached_client')
    def test_analyze_with_steps_single_step_early_termination(self, mock_get_client):
        """Test early termination with finish_reasoning on first step."""
        # Mock Mistral client
        mock_client = Mock()
        mock_get_client.return_value = mock_client
        
        # Create agent with mocked client
        agent = MistralAgent(api_key="test-key", client=mock_client)
        
        # Mock response with finish_reasoning
        mock_message = Mock()
        mock_tool_call = Mock()
        mock_tool_call.function.name = "finish_reasoning"
        mock_tool_call.function.arguments = json.dumps({
            "answer": "The answer is clear from the first file read."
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
        
        result = agent.analyze_with_steps(
            question="what's in the file?",
            context=context,
            max_steps=3
        )
        
        # Should have called LLM once and returned early
        assert mock_client.chat.complete.call_count == 1
        assert result == "The answer is clear from the first file read."
    
    @patch('codedjinn.providers.mistral.get_cached_client')
    @patch('codedjinn.tools.ask_executor.AskToolExecutor.execute_read_file')
    def test_analyze_with_steps_accumulate_observations(
        self, mock_read_file, mock_get_client
    ):
        """Test observation accumulation across steps."""
        mock_client = Mock()
        mock_get_client.return_value = mock_client
        
        agent = MistralAgent(api_key="test-key", client=mock_client)
        
        # Mock two steps: read_file, then finish_reasoning
        # Step 1: read_file
        msg1 = Mock()
        call1 = Mock()
        call1.function.name = "read_file"
        call1.function.arguments = json.dumps({
            "path": "./file1.py",
            "context": "to understand first part"
        })
        msg1.tool_calls = [call1]
        
        # Step 2: finish_reasoning
        msg2 = Mock()
        call2 = Mock()
        call2.function.name = "finish_reasoning"
        call2.function.arguments = json.dumps({
            "answer": "Based on both files, the answer is..."
        })
        msg2.tool_calls = [call2]
        
        mock_client.chat.complete.side_effect = [
            Mock(choices=[Mock(message=msg1)]),
            Mock(choices=[Mock(message=msg2)])
        ]
        
        mock_read_file.return_value = "def foo(): pass"
        
        context = {
            'cwd': Path.cwd(),
            'os_name': 'macOS',
            'shell': 'zsh'
        }
        
        result = agent.analyze_with_steps(
            question="what does the code do?",
            context=context,
            max_steps=3
        )
        
        # Should have called LLM twice
        assert mock_client.chat.complete.call_count == 2
        assert result == "Based on both files, the answer is..."
        
        # Verify file was read
        mock_read_file.assert_called_once_with("./file1.py")


class TestEdgeCases:
    """Test edge cases and error handling."""
    
    def test_init_session_state_invalid_max_steps(self):
        """Test handling of invalid max_steps."""
        state = init_session_state_for_steps(-5)
        # Should normalize to 0
        assert state["step_budget"]["max_steps"] >= 0
    
    def test_format_observations_missing_fields(self):
        """Test observation formatting with missing optional fields."""
        agent = MistralAgent(api_key="test-key")
        
        obs = {
            'step': 1,
            'tool': 'read_file',
            'path': './file.txt',
            # Missing context
            # Missing result
        }
        
        result = agent._format_observations_xml([obs])
        
        # Should handle gracefully
        assert "./file.txt" in result
        assert "N/A" not in result or "read_file" in result


class TestPromptConsistency:
    """Test that prompts use existing infrastructure."""
    
    def test_build_ask_step_prompt_includes_base_context(self):
        """Verify that _build_ask_step_prompt includes base context from infrastructure."""
        agent = MistralAgent(api_key="test-key")
        
        context = {
            'cwd': Path.cwd(),
            'os_name': 'macOS',
            'shell': 'zsh'
        }
        
        prompt = agent._build_ask_step_prompt(
            question="test?",
            step_number=1,
            max_steps=2,
            prior_observations=[],
            context=context
        )
        
        # Verify prompt contains expected sections
        # These should come from build_ask_prompt (base)
        assert "You are Code Djinn" in prompt or "Code Djinn" in prompt
        assert context['cwd'].name in prompt or str(context['cwd']) in prompt
        
        # And multi-step specific sections
        assert "multi_step_reasoning" in prompt or "Step: 1/2" in prompt
        assert "read_file" in prompt
        assert "finish_reasoning" in prompt


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
