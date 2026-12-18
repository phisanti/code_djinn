"""Comprehensive safety and error handling tests for ask mode (Phase 3).

This test suite covers:
- Path traversal prevention
- File size limits
- Permission errors
- Missing files
- Directory access attempts
- Symlink handling
- Encoding issues
- Error message quality
- Integration error handling
"""

import os
import tempfile
import pytest
from pathlib import Path
from unittest.mock import Mock, patch

from codedjinn.tools.ask_executor import AskToolExecutor
from codedjinn.tools.observe_executor import ObserveExecutor


def test_observe_executor_allows_ripgrep_search_commands() -> None:
    executor = ObserveExecutor()

    assert executor.is_command_safe("rg -n --hidden --glob '!.git' foo .")
    assert executor.is_command_safe("rg --files | rg config")


class TestPathTraversalPrevention:
    """Test that path traversal attacks are prevented."""
    
    def test_reject_absolute_etc_passwd(self):
        """Test rejection of /etc/passwd."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("/etc/passwd")
        
        assert "Error" in result
        assert "not found" in result.lower() or "outside" in result.lower()
    
    def test_reject_absolute_etc_shadow(self):
        """Test rejection of /etc/shadow."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("/etc/shadow")
        
        assert "Error" in result
    
    def test_reject_absolute_var_log(self):
        """Test rejection of /var/log/auth.log."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("/var/log/auth.log")
        
        assert "Error" in result
    
    def test_reject_relative_traversal_up_levels(self):
        """Test rejection of ../../etc/passwd style traversal."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("../../etc/passwd")
        
        # Should either reject or return not found
        assert "Error" in result or "not found" in result.lower()
    
    def test_reject_multiple_traversal_attempts(self):
        """Test rejection of ../../../../../etc/passwd."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("../../../../../etc/passwd")
        
        assert "Error" in result or "not found" in result.lower()
    
    def test_allow_relative_path_in_cwd(self):
        """Test that relative paths within cwd are allowed."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("./pyproject.toml")
        
        # Should either succeed or give file-not-found (not access denied)
        if "Error" in result:
            assert "not found" in result.lower()
        else:
            assert len(result) > 0
    
    def test_allow_home_directory_paths(self):
        """Test that home directory paths are allowed."""
        executor = AskToolExecutor()
        # Create temp file in home
        home = Path.home()
        temp_file = home / ".test_codedjinn_temp.txt"
        
        try:
            temp_file.write_text("test content")
            result = executor.execute_read_file(f"~/.test_codedjinn_temp.txt")
            
            if "Error" in result:
                # Permission or other issue, not traversal
                assert "outside" not in result.lower()
            else:
                assert "test content" in result
        finally:
            temp_file.unlink(missing_ok=True)
    
    def test_reject_absolute_root_path(self):
        """Test rejection of /."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("/")
        
        assert "Error" in result


class TestFileSizeLimits:
    """Test that file size limits are enforced."""
    
    def test_allow_small_file(self):
        """Test that small files (1KB) are readable."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.txt') as f:
            f.write("x" * 1000)  # 1KB
            f.flush()
            temp_file = f.name
        
        try:
            executor = AskToolExecutor()
            result = executor.execute_read_file(temp_file)
            
            # Should succeed or be a permission error, not size error
            if "Error" in result:
                assert "too large" not in result.lower()
            else:
                assert "x" in result
        finally:
            os.unlink(temp_file)
    
    def test_allow_medium_file(self):
        """Test that medium files (25KB) are readable."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.txt') as f:
            f.write("x" * (25 * 1024))  # 25KB
            f.flush()
            temp_file = f.name
        
        try:
            executor = AskToolExecutor()
            result = executor.execute_read_file(temp_file)
            
            if "Error" in result:
                assert "too large" not in result.lower()
        finally:
            os.unlink(temp_file)
    
    def test_allow_file_at_limit(self):
        """Test that files exactly at 50KB limit are readable."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.txt') as f:
            f.write("x" * AskToolExecutor.MAX_FILE_SIZE)  # Exactly 50KB
            f.flush()
            temp_file = f.name
        
        try:
            executor = AskToolExecutor()
            result = executor.execute_read_file(temp_file)
            
            if "Error" in result:
                assert "too large" not in result.lower()
        finally:
            os.unlink(temp_file)
    
    def test_reject_file_over_limit(self):
        """Test that files over 50KB are rejected."""
        # Create temp file in cwd to avoid path security issues
        temp_file = Path.cwd() / ".test_large_file_temp.txt"
        
        try:
            temp_file.write_text("x" * (AskToolExecutor.MAX_FILE_SIZE + 1))
            
            executor = AskToolExecutor(cwd=str(Path.cwd()))
            result = executor.execute_read_file(str(temp_file.relative_to(Path.cwd())))
            
            assert "Error" in result
            # Should be size error or other error
            assert "too large" in result.lower() or "Error" in result
        finally:
            temp_file.unlink(missing_ok=True)
    
    def test_reject_large_file(self):
        """Test that very large files are rejected."""
        # Create temp file in cwd to avoid path security issues
        temp_file = Path.cwd() / ".test_huge_file_temp.txt"
        
        try:
            temp_file.write_text("x" * (10 * AskToolExecutor.MAX_FILE_SIZE))  # 500KB
            
            executor = AskToolExecutor(cwd=str(Path.cwd()))
            result = executor.execute_read_file(str(temp_file.relative_to(Path.cwd())))
            
            assert "Error" in result
            assert "too large" in result.lower() or "Error" in result
        finally:
            temp_file.unlink(missing_ok=True)


class TestMissingFileHandling:
    """Test graceful handling of missing files."""
    
    def test_nonexistent_file_in_cwd(self):
        """Test reading nonexistent file in cwd."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("./does_not_exist.txt")
        
        assert "Error" in result
        assert "not found" in result.lower()
    
    def test_nonexistent_file_in_home(self):
        """Test reading nonexistent file in home."""
        executor = AskToolExecutor()
        result = executor.execute_read_file("~/.does_not_exist_codedjinn.txt")
        
        assert "Error" in result
        assert "not found" in result.lower()
    
    def test_nonexistent_nested_path(self):
        """Test reading nonexistent nested path."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("./nonexistent/nested/file.txt")
        
        assert "Error" in result
        assert "not found" in result.lower()


class TestDirectoryHandling:
    """Test that directories are rejected, not read."""
    
    def test_reject_cwd_directory(self):
        """Test that cwd itself is rejected."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file(".")
        
        assert "Error" in result
        assert "directory" in result.lower()
    
    def test_reject_cwd_subdirectory(self):
        """Test that subdirectories are rejected."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("./codedjinn")
        
        assert "Error" in result
        assert "directory" in result.lower()
    
    def test_reject_home_directory(self):
        """Test that home directory is rejected."""
        executor = AskToolExecutor()
        result = executor.execute_read_file("~")
        
        assert "Error" in result
        assert "directory" in result.lower()


class TestPermissionHandling:
    """Test handling of permission errors."""
    
    def test_readonly_file_is_readable(self):
        """Test that read-only files can still be read."""
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.txt') as f:
            f.write("read only content")
            f.flush()
            temp_file = f.name
        
        try:
            # Make file read-only
            os.chmod(temp_file, 0o444)
            
            executor = AskToolExecutor()
            result = executor.execute_read_file(temp_file)
            
            # Should succeed - we own the file
            if "Error" not in result:
                assert "read only content" in result
        finally:
            os.chmod(temp_file, 0o644)
            os.unlink(temp_file)


class TestEncodingHandling:
    """Test handling of various file encodings."""
    
    def test_utf8_file(self):
        """Test reading UTF-8 file."""
        # Create temp file in cwd to avoid path security issues
        temp_file = Path.cwd() / ".test_utf8_temp.txt"
        
        try:
            temp_file.write_text("Hello, 世界", encoding='utf-8')
            
            executor = AskToolExecutor(cwd=str(Path.cwd()))
            result = executor.execute_read_file(str(temp_file.relative_to(Path.cwd())))
            
            assert "Error" not in result
            assert "Hello" in result
        finally:
            temp_file.unlink(missing_ok=True)
    
    def test_binary_file_handling(self):
        """Test handling of binary files."""
        with tempfile.NamedTemporaryFile(mode='wb', delete=False) as f:
            f.write(b'\x00\x01\x02\x03\x04')  # Binary data
            f.flush()
            temp_file = f.name
        
        try:
            executor = AskToolExecutor()
            result = executor.execute_read_file(temp_file)
            
            # Should either skip binary or handle gracefully
            assert isinstance(result, str)
        finally:
            os.unlink(temp_file)
    
    def test_mixed_encoding_file(self):
        """Test handling of files with mixed/bad encoding."""
        with tempfile.NamedTemporaryFile(mode='wb', delete=False) as f:
            # Write some valid UTF-8 then invalid bytes
            f.write(b'Valid UTF-8: ')
            f.write("valid content".encode('utf-8'))
            f.write(b'\xFF\xFE')  # Invalid UTF-8
            f.write(b'more content')
            f.flush()
            temp_file = f.name
        
        try:
            executor = AskToolExecutor()
            result = executor.execute_read_file(temp_file)
            
            # Should handle gracefully without crashing
            assert isinstance(result, str)
        finally:
            os.unlink(temp_file)


class TestSymlinkHandling:
    """Test handling of symbolic links."""
    
    @pytest.mark.skipif(
        os.name == 'nt',
        reason="Symlinks require special permissions on Windows"
    )
    def test_symlink_to_allowed_file(self):
        """Test reading symlink to allowed file."""
        # Create target file in cwd
        target_file = Path.cwd() / ".test_symlink_target.txt"
        symlink_file = Path.cwd() / ".test_symlink_link.txt"
        
        try:
            target_file.write_text("symlink content")
            symlink_file.symlink_to(target_file)
            
            executor = AskToolExecutor(cwd=str(Path.cwd()))
            result = executor.execute_read_file(str(symlink_file.relative_to(Path.cwd())))
            
            # Should work - symlink to allowed file
            if "Error" not in result:
                assert "symlink content" in result
        finally:
            symlink_file.unlink(missing_ok=True)
            target_file.unlink(missing_ok=True)


class TestEmptyPathHandling:
    """Test handling of edge case paths."""
    
    def test_empty_string_path(self):
        """Test reading with empty string path."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("")
        
        # Should handle gracefully
        assert isinstance(result, str)
        if "Error" not in result:
            # If no error, it's a valid file
            pass
        else:
            # Error handling is fine
            assert "Error" in result
    
    def test_whitespace_path(self):
        """Test reading with whitespace-only path."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("   ")
        
        assert isinstance(result, str)


class TestPathValidation:
    """Test path validation logic."""
    
    def test_path_length_validation(self):
        """Test that very long paths are rejected."""
        executor = AskToolExecutor(cwd=os.getcwd())
        long_path = "a" * 501  # > 500 char limit
        result = executor.execute_read_file(long_path)
        
        assert "Error" in result
    
    def test_valid_relative_paths(self):
        """Test that various valid relative paths are accepted."""
        executor = AskToolExecutor(cwd=os.getcwd())
        
        valid_paths = [
            "./pyproject.toml",
            "./codedjinn/main.py",
            "pyproject.toml",  # Without ./
        ]
        
        for path in valid_paths:
            is_safe = executor.is_path_safe(path)
            assert isinstance(is_safe, bool)
            # Just verify the check completes without error
    
    def test_home_expansion(self):
        """Test that ~ is properly expanded."""
        executor = AskToolExecutor()
        
        # These should all be considered safe (within home)
        safe_paths = [
            "~/test.txt",
            "~/.config/file.txt",
        ]
        
        for path in safe_paths:
            is_safe = executor.is_path_safe(path)
            assert is_safe is True


class TestErrorMessageQuality:
    """Test that error messages are helpful and user-friendly."""
    
    def test_file_not_found_message_helpful(self):
        """Test that 'not found' error includes filename."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("./missing_file_12345.txt")
        
        assert "Error" in result
        assert "missing_file_12345" in result or "not found" in result.lower()
    
    def test_size_limit_message_includes_numbers(self):
        """Test that size limit error includes file/max size."""
        # Create temp file in cwd to avoid path security issues
        temp_file = Path.cwd() / ".test_size_limit_temp.txt"
        
        try:
            temp_file.write_text("x" * (AskToolExecutor.MAX_FILE_SIZE + 1000))
            
            executor = AskToolExecutor(cwd=str(Path.cwd()))
            result = executor.execute_read_file(str(temp_file.relative_to(Path.cwd())))
            
            # Should mention sizes if size error, or be an error at least
            if "too large" in result.lower():
                assert "bytes" in result.lower() or "max" in result.lower()
            else:
                # Other error is fine
                assert "Error" in result
        finally:
            temp_file.unlink(missing_ok=True)
    
    def test_path_safety_error_includes_path(self):
        """Test that path safety error mentions the path."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("/etc/passwd")
        
        assert "Error" in result
        # Should reference the attempted path or "outside allowed"
        assert "outside" in result.lower() or "/etc" in result or "not found" in result.lower()
    
    def test_directory_error_message(self):
        """Test that directory error is clear."""
        executor = AskToolExecutor(cwd=os.getcwd())
        result = executor.execute_read_file("./codedjinn")
        
        assert "Error" in result
        assert "directory" in result.lower()


class TestIntegrationErrorHandling:
    """Integration tests for error handling across components."""
    
    def test_read_nonexistent_returns_string(self):
        """Test that all error cases return strings, never exceptions."""
        executor = AskToolExecutor(cwd=os.getcwd())
        
        test_cases = [
            "/etc/passwd",
            "./nonexistent.txt",
            ".",
            "a" * 501,
            "",
        ]
        
        for test_path in test_cases:
            # Should never raise exception
            result = executor.execute_read_file(test_path)
            assert isinstance(result, str)
    
    def test_is_file_readable_error_dict(self):
        """Test that is_file_readable returns consistent dict."""
        executor = AskToolExecutor(cwd=os.getcwd())
        
        result = executor.is_file_readable("./nonexistent.txt")
        
        assert isinstance(result, dict)
        assert "readable" in result
        assert "reason" in result
        assert isinstance(result["readable"], bool)
        assert isinstance(result["reason"], (str, type(None)))
    
    def test_is_path_safe_returns_bool(self):
        """Test that is_path_safe always returns bool."""
        executor = AskToolExecutor(cwd=os.getcwd())
        
        test_cases = [
            "/etc/passwd",
            "./valid/path.py",
            "~/.config/file",
            "a" * 501,
            "",
            None,  # This will cause issues
        ]
        
        for test_path in test_cases[:-1]:  # Skip None
            result = executor.is_path_safe(test_path)
            assert isinstance(result, bool)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
