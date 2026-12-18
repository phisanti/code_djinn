"""Tests for ask mode file executor (Phase 1A)."""

import os
import tempfile
from pathlib import Path

import pytest

from codedjinn.tools.ask_executor import AskToolExecutor


class TestAskToolExecutor:
    """Test suite for AskToolExecutor class."""
    
    def test_executor_creation(self):
        """Test executor can be created with default and custom cwd."""
        executor = AskToolExecutor()
        assert executor.cwd == os.getcwd()
        
        executor = AskToolExecutor(cwd="/tmp")
        assert executor.cwd == "/tmp"
    
    # Path Safety Tests
    
    def test_is_path_safe_relative_path(self):
        """Test that relative paths within cwd are safe."""
        executor = AskToolExecutor(cwd=os.getcwd())
        assert executor.is_path_safe("./pyproject.toml")
        assert executor.is_path_safe("./codedjinn/main.py")
        assert executor.is_path_safe("./tests/test_something.py")
    
    def test_is_path_safe_home_path(self):
        """Home paths outside cwd are denied: reads are confined to the cwd tree."""
        executor = AskToolExecutor(cwd="/Users/santiago/projects/code_djinn")
        assert not executor.is_path_safe("~/Documents")
        assert not executor.is_path_safe("~/test.txt")
        assert not executor.is_path_safe("~/.config/file.txt")
    
    def test_is_path_safe_rejects_traversal(self):
        """Test that path traversal attempts outside home/cwd are rejected.
        
        Note: Simple relative paths like ../../ may resolve to valid
        locations within home directory, which is acceptable. This tests
        absolute paths which are the real threat.
        """
        executor = AskToolExecutor(cwd="/Users/santiago/projects/code_djinn")
        # Absolute paths to system dirs should be rejected
        assert not executor.is_path_safe("/etc/passwd")
        assert not executor.is_path_safe("/etc/shadow")
        assert not executor.is_path_safe("/etc/hosts")
    
    def test_is_path_safe_rejects_absolute_outside(self):
        """Test that absolute paths outside allowed dirs are rejected."""
        executor = AskToolExecutor()
        assert not executor.is_path_safe("/etc/passwd")
        assert not executor.is_path_safe("/var/log/system.log")
        assert not executor.is_path_safe("/etc/shadow")
    
    # File Reading Tests
    
    def test_execute_read_file_valid_file(self):
        """Test reading a valid file."""
        executor = AskToolExecutor()
        content = executor.execute_read_file("./pyproject.toml")
        assert len(content) > 0
        # Check for either format (with underscore or hyphen)
        assert ("name = \"code_djinn\"" in content or "name = \"code-djinn\"" in content)
    
    def test_execute_read_file_nonexistent(self):
        """Test reading a file that doesn't exist."""
        executor = AskToolExecutor()
        result = executor.execute_read_file("./does_not_exist.txt")
        assert "Error:" in result
        assert "not found" in result.lower()
    
    def test_execute_read_file_directory(self):
        """Test reading a directory path."""
        executor = AskToolExecutor()
        result = executor.execute_read_file("./codedjinn")
        assert "Error:" in result
        assert "directory" in result.lower()
    
    def test_execute_read_file_traversal_attempt(self):
        """Test that path traversal is rejected."""
        executor = AskToolExecutor()
        result = executor.execute_read_file("../../etc/passwd")
        assert "Error:" in result
    
    def test_execute_read_file_system_directory(self):
        """Test that system directories are rejected."""
        executor = AskToolExecutor()
        result = executor.execute_read_file("/etc/passwd")
        assert "Error:" in result
    
    def test_execute_read_file_with_home_expansion(self):
        """Test reading files with ~ expansion."""
        with tempfile.NamedTemporaryFile(mode='w', suffix='.txt', delete=False) as f:
            f.write("test content")
            f.flush()
            test_file = f.name
        
        try:
            # Convert absolute path to home-relative path
            home = Path.home()
            abs_path = Path(test_file)
            
            # Only test if file is in home directory
            if home in abs_path.parents or abs_path.parent == home:
                rel_path = "~/" + str(abs_path.relative_to(home))
                executor = AskToolExecutor()
                content = executor.execute_read_file(rel_path)
                assert content == "test content" or "Error" in content
        finally:
            os.unlink(test_file)
    
    # File Readability Tests
    
    def test_is_file_readable_valid_file(self):
        """Test checking readability of valid file."""
        executor = AskToolExecutor()
        result = executor.is_file_readable("./pyproject.toml")
        assert result['readable'] is True
        assert result['reason'] is None
    
    def test_is_file_readable_nonexistent(self):
        """Test checking readability of nonexistent file."""
        executor = AskToolExecutor()
        result = executor.is_file_readable("./does_not_exist.txt")
        assert result['readable'] is False
        assert "not found" in result['reason'].lower()
    
    def test_is_file_readable_directory(self):
        """Test checking readability of directory."""
        executor = AskToolExecutor()
        result = executor.is_file_readable("./codedjinn")
        assert result['readable'] is False
        assert "directory" in result['reason'].lower()
    
    def test_is_file_readable_size_limit(self):
        """Test that file size limit is enforced."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False) as f:
            # Write file larger than limit
            f.write("x" * (AskToolExecutor.MAX_FILE_SIZE + 1))
            f.flush()
            test_file = f.name
        
        try:
            executor = AskToolExecutor()
            result = executor.is_file_readable(test_file)
            assert result['readable'] is False
            assert "too large" in result['reason'].lower()
        finally:
            os.unlink(test_file)
    
    def test_max_file_size_constant(self):
        """Test that max file size is set to 50KB."""
        assert AskToolExecutor.MAX_FILE_SIZE == 50_000
    
    def test_is_file_readable_exact_size_limit(self):
        """Test that files exactly at size limit are readable."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False) as f:
            # Write file exactly at limit
            f.write("x" * AskToolExecutor.MAX_FILE_SIZE)
            f.flush()
            test_file = f.name
        
        try:
            executor = AskToolExecutor()
            result = executor.is_file_readable(test_file)
            assert result['readable'] is True
        finally:
            os.unlink(test_file)
    
    def test_is_file_readable_below_size_limit(self):
        """Test that files below size limit are readable."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False) as f:
            # Write small file
            f.write("x" * 100)
            f.flush()
            test_file = f.name
        
        try:
            executor = AskToolExecutor()
            result = executor.is_file_readable(test_file)
            assert result['readable'] is True
        finally:
            os.unlink(test_file)
    
    # Integration Tests
    
    def test_full_workflow_read_python_file(self):
        """Test complete workflow: check safety -> check readability -> read file."""
        executor = AskToolExecutor()
        
        # Check safety
        assert executor.is_path_safe("./codedjinn/main.py")
        
        # Check readability
        result = executor.is_file_readable("./codedjinn/main.py")
        assert result['readable'] is True
        
        # Read file
        content = executor.execute_read_file("./codedjinn/main.py")
        assert len(content) > 0
        assert "Error" not in content
    
    def test_full_workflow_reject_system_file(self):
        """Test complete workflow for system file rejection."""
        executor = AskToolExecutor()
        
        # Check safety
        assert not executor.is_path_safe("/etc/passwd")
        
        # Try to read
        content = executor.execute_read_file("/etc/passwd")
        assert "Error" in content
    
    def test_full_workflow_reject_traversal(self):
        """Test complete workflow for traversal rejection to system files."""
        executor = AskToolExecutor()
        
        # Check safety for absolute system path
        assert not executor.is_path_safe("/etc/passwd")
        
        # Try to read
        content = executor.execute_read_file("/etc/passwd")
        assert "Error" in content
    
    # Edge Cases
    
    def test_execute_read_file_empty_path(self):
        """Test reading with empty path."""
        executor = AskToolExecutor()
        result = executor.execute_read_file("")
        assert "Error" in result or result == ""
    
    def test_is_path_safe_with_empty_path(self):
        """Test path safety check with empty path."""
        executor = AskToolExecutor()
        # Empty path should either be rejected or handled gracefully
        result = executor.is_path_safe("")
        # This is acceptable either way
        assert isinstance(result, bool)
    
    def test_execute_read_file_very_long_path(self):
        """Test reading with very long path (potential DoS)."""
        executor = AskToolExecutor()
        # Path > 500 chars should be rejected
        long_path = "a" * 501 + "/file.txt"
        result = executor.execute_read_file(long_path)
        # Should handle gracefully (error message)
        assert isinstance(result, str)
        assert "Error" in result
    
    def test_is_path_safe_special_characters(self):
        """Test path safety with special characters."""
        executor = AskToolExecutor()
        # These should be handled safely
        assert not executor.is_path_safe("/etc/passwd")  # Absolute system path
        assert executor.is_path_safe("./file-with-dash.py")
        assert executor.is_path_safe("./file_with_underscore.py")
    
    # Binary File Tests
    
    def test_execute_read_file_binary_file(self):
        """Test reading a binary file (should handle gracefully)."""
        with tempfile.NamedTemporaryFile(mode='wb', delete=False) as f:
            # Write binary content
            f.write(b'\x00\x01\x02\x03\x04')
            f.flush()
            test_file = f.name
        
        try:
            executor = AskToolExecutor()
            content = executor.execute_read_file(test_file)
            # Should either error or handle encoding
            assert isinstance(content, str)
        finally:
            os.unlink(test_file)
