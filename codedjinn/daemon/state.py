"""In-memory state for daemon - eliminates per-request overhead.

This class holds all expensive resources that would normally be recreated
on every CLI invocation. By keeping them in memory, we eliminate 99%+ of
startup overhead.

Key caches:
- mistral_client: Mistral SDK client (eliminates ~900ms import)
- context_cache: Context by cwd with TTL (eliminates ~45ms context building)
- sessions: In-memory session storage (eliminates ~1ms disk I/O)
"""

import copy
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, TYPE_CHECKING

from codedjinn.context.contextualiser import ContextualiserResult, contextualise
from codedjinn.context.sources.files import FileContext, get_file_context
from codedjinn.core.session import (
    CommandExchange,
    CommandHistory,
    Session,
    history_for_prompt,
)

if TYPE_CHECKING:
    from mistralai import Mistral


@dataclass
class CachedContext:
    """Cached context with timestamp for TTL expiry."""
    context_result: ContextualiserResult
    timestamp: float


@dataclass
class CachedFileContent:
    """Cached file content with timestamp."""
    content: str
    timestamp: float
    size: int


class DaemonState:
    """
    In-memory state for daemon.

    Holds all expensive resources pre-initialized at daemon startup.
    All access is instant (dict lookup) vs CLI startup (imports + I/O).

    Thread safety: This class is NOT thread-safe. The server only touches it
    from the event loop thread; agent calls running in worker threads get a
    per-request copy of the cached context (see get_context).
    """

    def __init__(self, config: Dict[str, Any]):
        """
        Initialize daemon state with expensive imports.

        This is the ONE-TIME cost (~1 second) that eliminates
        ~900ms per CLI invocation.

        Args:
            config: Raw config dict from load_raw_config() with keys:
                - mistral_api_key: API key
                - llm_model: Model name
                - os: OS name
                - shell: Shell type
        """
        self.start_time = time.time()

        # Context cache: {cwd: CachedContext}
        self.context_cache: Dict[str, CachedContext] = {}
        self.context_ttl: float = 30.0  # seconds

        # Last command per session: {session_name: CommandHistory}
        self.sessions: Dict[str, CommandHistory] = {}

        # Conversation history ring: {session_name: list[CommandExchange]}
        self.conversation_histories: Dict[str, list[CommandExchange]] = {}

        # File content cache: {path: CachedFileContent}
        self.file_content_cache: Dict[str, CachedFileContent] = {}
        self.file_cache_ttl: float = 30.0  # Same as context TTL

        self.apply_config(config)

        # Load existing sessions from disk
        self._load_sessions_from_disk()

    def apply_config(self, config: Dict[str, Any]) -> None:
        """
        Adopt a (re)loaded config: build the Mistral client for the configured
        key and drop context built for the previous os/shell.
        """
        # Import and create Mistral client (the expensive part!)
        from mistralai import Mistral

        self.config = config

        # Get API key based on provider
        provider = config.get("llm_provider", "").lower()
        api_key_map = {
            "mistralai": "mistral_api_key",
            "gemini": "gemini_api_key",
            "deepinfra": "deepinfra_api_token",
        }
        api_key = config.get(api_key_map.get(provider, "mistral_api_key"), "")
        self.mistral_client: "Mistral" = Mistral(api_key=api_key)
        self.context_cache.clear()

    def get_context(
        self,
        cwd: str,
        os_name: str,
        shell: str,
        session_context: Optional[Dict[str, Any]] = None,
        session_name: str = "default",
    ) -> ContextualiserResult:
        """
        Get context with caching.

        Cache key: cwd (working directory)
        TTL: 30 seconds (git status changes infrequently)

        Why cache: Building context requires:
        - git status subprocess (~15ms)
        - shell history file read (~5ms)
        - project detection (~10ms)
        Total: ~30-45ms per request

        With cache: ~0ms (memory lookup)

        The cache holds context without session/file parts (those vary per
        request). Every call returns a copy carrying this request's parts, so
        requests in flight never share a mutable result.

        Args:
            cwd: Current working directory
            os_name: OS name from config
            shell: Shell type from config
            session_context: Previous command context
            session_name: Session name for file context

        Returns:
            ContextualiserResult
        """
        cache_key = str(Path(cwd).resolve())
        now = time.time()

        cached = self.context_cache.get(cache_key)
        if cached is None or (now - cached.timestamp) >= self.context_ttl:
            cached = CachedContext(
                context_result=contextualise(
                    os_name=os_name,
                    shell=shell,
                    cwd=cwd,
                    session_context=None,
                    include_files=False,
                ),
                timestamp=now,
            )
            self.context_cache[cache_key] = cached

        result = copy.copy(cached.context_result)
        result.session_context = session_context
        result._session_xml = None
        result.file_context = self.get_file_context_with_content(session_name)
        result._file_xml = None
        return result

    def get_file_context_with_content(self, session_name: str = "default") -> FileContext:
        """
        Get file context with content loaded from cache.

        This is the DAEMON version - uses in-memory cache for performance.

        Performance:
        - Metadata load: ~5ms (file read)
        - Content load: ~1ms per file (memory lookup)
        - Cache miss: ~10ms per file (disk read)
        - Total: ~5-10ms for typical usage

        Args:
            session_name: Session name for context isolation

        Returns:
            FileContext with content populated
        """
        # Get metadata (fast, ~5ms)
        ctx = get_file_context(session_name)

        if ctx.is_empty():
            return ctx

        # Load content from cache or disk
        now = time.time()
        entries_with_content = []

        for entry in ctx.files:
            path = entry.path

            # Check cache
            if path in self.file_content_cache:
                cached = self.file_content_cache[path]
                if (now - cached.timestamp) < self.file_cache_ttl:
                    # Cache hit! (<1ms)
                    entry.content = cached.content
                    entries_with_content.append(entry)
                    continue

            # Cache miss - load from disk
            try:
                content = Path(path).read_text(encoding='utf-8', errors='ignore')

                # Update cache
                self.file_content_cache[path] = CachedFileContent(
                    content=content,
                    timestamp=now,
                    size=len(content),
                )

                # Update entry
                entry.content = content
                entries_with_content.append(entry)

            except Exception:
                # File deleted/unreadable - skip silently
                continue

        return FileContext(files=entries_with_content)

    def get_session(self, session_name: str) -> Optional[Dict[str, Any]]:
        """
        Get session context from in-memory storage.

        Returns dict compatible with Session.get_context_for_prompt():
            {'command': str, 'output': str, 'exit_code': int}
        """
        previous = self.sessions.get(session_name)
        return previous.as_prompt_context() if previous else None

    def get_conversation_history(self, session_name: str) -> Optional[list[Dict[str, Any]]]:
        """Get conversation history shaped like Session.get_conversation_history()."""
        return history_for_prompt(self.conversation_histories.get(session_name, []))

    def save_session(
        self,
        session_name: str,
        command: str,
        output: str,
        exit_code: int,
    ) -> None:
        """
        Save session to in-memory storage and append to history ring.

        Memory update is instant (~0ms).
        Disk persistence happens on daemon shutdown.
        """
        timestamp = datetime.now().isoformat()
        self.sessions[session_name] = CommandHistory(
            command=command,
            output=output,
            timestamp=timestamp,
            exit_code=exit_code,
        )
        ring = self.conversation_histories.setdefault(session_name, [])
        ring.append(CommandExchange(
            command=command,
            output=output,
            exit_code=exit_code,
            timestamp=timestamp,
        ))
        del ring[:-Session.MAX_HISTORY_EXCHANGES]

    def clear_session(self, session_name: str) -> None:
        """Clear a session and its history from memory and disk, as direct mode does."""
        self.sessions.pop(session_name, None)
        self.conversation_histories.pop(session_name, None)
        Session(session_name).clear()

    def _load_sessions_from_disk(self) -> None:
        """Load existing sessions and conversation histories from disk on daemon startup."""
        for session_file in Session().session_dir.glob("*.json"):
            name = session_file.stem
            if name.endswith("_history"):
                continue
            session = Session(name)
            previous = session.load_previous()
            if previous:
                self.sessions[name] = previous
            history = session.load_history()
            if history:
                self.conversation_histories[name] = history

    def persist_sessions(self) -> None:
        """Persist all sessions and conversation histories to disk (called on shutdown)."""
        for session_name, previous in self.sessions.items():
            Session(session_name).write(
                previous, self.conversation_histories.get(session_name, [])
            )

    def get_stats(self) -> Dict[str, Any]:
        """Get daemon statistics for health check."""
        return {
            "uptime_seconds": time.time() - self.start_time,
            "cached_contexts": len(self.context_cache),
            "active_sessions": len(self.sessions),
            "cached_files": len(self.file_content_cache),
            "context_ttl": self.context_ttl,
        }

    def clear_context_cache(self) -> None:
        """Clear context cache (useful for testing)."""
        self.context_cache.clear()
