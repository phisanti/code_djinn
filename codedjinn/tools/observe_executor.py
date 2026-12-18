"""Safe observation command executor for ask mode.

Allows the ask agent to run read-only observation commands like:
- git: status, log, diff, show, blame, rev-parse, ls-files, ... and listing
  forms of branch, tag and remote
- file inspection: ls, cat, grep, rg, head, tail, find, file, wc, od, tree
- process lookup: pgrep (find PID by name), ps (with flags), pstree
- process detail: lsof (open files/sockets per process), lsof -i (network)
- system info: df, du, free, vm_stat, uname, date, whoami
- network: netstat, ss (Linux socket stats)
- text processing: cut, sort, uniq, diff, sed -n 'N,Mp'

Commands run without a shell. They are split with shlex, may be chained with
`|` only, and each stage is checked against the allowlist below. There is no
redirection, globbing, `$VAR` expansion, or command substitution.

Process investigation workflow:
- pgrep -la hq                     (find PID of process named 'hq')
- ps aux | grep hq                 (alternative PID lookup)
- lsof -p <PID>                    (open files/sockets for a process)
- lsof -i                          (all network connections)
- netstat -an | grep <port>        (connections on a port)
- top -l 1 | head -20              (macOS batch mode)
- top -b -n 1 | head -20           (Linux batch mode)
- free -h                          (Linux memory info)
- vm_stat                          (macOS memory info)
"""

import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

from codedjinn.tools.sensitive_paths import is_sensitive_path

SHELL_OPERATOR_CHARS = ";&|<>"

# Commands skills can unlock beyond SAFE_COMMANDS. Key = name used in a
# SKILL.md extra_commands list; value = flags that make the command write
# files or run other programs. The skills loader rejects unknown names.
EXTRA_COMMANDS_REGISTRY: dict[str, frozenset[str]] = {
    "rg": frozenset({"--pre"}),
    "fd": frozenset({"-x", "--exec", "-X", "--exec-batch"}),
    "bat": frozenset({"--pager"}),
    "jq": frozenset(),
}

GIT_READ_SUBCOMMANDS = frozenset({
    "status", "log", "diff", "show", "blame", "shortlog", "describe",
    "rev-parse", "rev-list", "ls-files", "ls-tree", "cat-file",
})

# Git subcommands that are read-only only in their listing form: every
# argument must be one of these flags.
GIT_LISTING_FLAGS: dict[str, frozenset[str]] = {
    "branch": frozenset({
        "-a", "-r", "-l", "-v", "-vv",
        "--all", "--remotes", "--list", "--verbose", "--show-current",
    }),
    "tag": frozenset({"-l", "--list", "-n"}),
    "remote": frozenset({"-v", "--verbose"}),
}

SEMQUERY_READ_SUBCOMMANDS = frozenset({"search", "find", "overview", "doctor"})

SED_PRINT_SCRIPT = re.compile(r"\d+(,(\d+|\$))?p")


class ObserveExecutor:
    """Execute safe observation commands for ask mode.

    The ask agent needs to inspect the repository and local process state, but
    it must not mutate the user's machine. This executor is the boundary: only
    allowlisted commands, plus skill-approved extras, run; flags that write
    files or spawn programs are rejected; no shell ever interprets the command.
    """

    # Max output size (100KB) to prevent context explosion
    MAX_OUTPUT_SIZE = 100_000

    # Max command execution time (10 seconds)
    MAX_TIMEOUT = 10.0

    # Read-only commands mapped to the flags that would make them write files
    # or run other programs. Two-character flags ("-o") also match inside
    # clustered short options ("-uo"); long flags also match "--flag=value".
    SAFE_COMMANDS: dict[str, frozenset[str]] = {
        "git": frozenset({"--output"}),
        "ls": frozenset(),
        "cat": frozenset(),
        "grep": frozenset(),
        "rg": frozenset({"--pre"}),
        "head": frozenset(),
        "tail": frozenset(),
        "find": frozenset({
            "-delete", "-exec", "-execdir", "-ok", "-okdir",
            "-fls", "-fprint", "-fprint0", "-fprintf",
        }),
        "file": frozenset({"-C", "--compile"}),
        "wc": frozenset(),
        "od": frozenset(),
        "tree": frozenset({"-o"}),
        "pwd": frozenset(),
        "whoami": frozenset(),
        "date": frozenset({"-s", "--set"}),
        "uname": frozenset(),
        "ps": frozenset(),
        "top": frozenset(),
        "pgrep": frozenset(),
        "pstree": frozenset(),
        "lsof": frozenset(),
        "netstat": frozenset(),
        "ss": frozenset({"-K", "--kill"}),
        "pidstat": frozenset(),
        "df": frozenset(),
        "du": frozenset(),
        "free": frozenset(),
        "vm_stat": frozenset(),
        "cut": frozenset(),
        "sort": frozenset({"-o", "--output", "--compress-program"}),
        "uniq": frozenset(),
        "sed": frozenset(),
        "diff": frozenset(),
        "locate": frozenset(),
        "echo": frozenset(),
        "semquery": frozenset(),
    }

    def __init__(self, cwd: Optional[str] = None, extra_commands: Optional[list] = None):
        """Initialise the executor.

        Args:
            cwd: Working directory for command execution. Defaults to Path.cwd().
            extra_commands: Skill-gated command names from EXTRA_COMMANDS_REGISTRY
                to allow beyond SAFE_COMMANDS. Names absent from the registry
                are ignored — the skills loader validates names upstream, and
                this keeps a stale or hand-built SkillConfig harmless.
        """
        self.cwd = cwd or Path.cwd()
        self._commands = dict(self.SAFE_COMMANDS)
        for name in extra_commands or []:
            if name in EXTRA_COMMANDS_REGISTRY:
                self._commands[name] = EXTRA_COMMANDS_REGISTRY[name]

    def execute_observe_command(self, command: str) -> str:
        """Execute a safe observation command.

        Args:
            command: Command to execute (must pass the allowlist)

        Returns:
            Command output as string, or error message

        Examples:
            >>> executor = ObserveExecutor()
            >>> output = executor.execute_observe_command('git log --oneline -5')
            >>> len(output) > 0
            True
        """
        if not command or len(command) > 1000:
            return "Error: Invalid command - command too long or empty"

        try:
            pipeline = self.parse_command(command)
        except ValueError as exc:
            return f"Error: Command not allowed in ask mode - {exc}"

        try:
            stdout, stderr = self._run_pipeline(pipeline)
        except FileNotFoundError as exc:
            return f"Error: Command not found - {exc.filename}"
        except subprocess.TimeoutExpired:
            return f"Error: Command timed out after {self.MAX_TIMEOUT}s"
        except Exception as e:
            return f"Error: Failed to execute command - {str(e)}"

        output = stdout
        if stderr:
            output = output + "\n[stderr]\n" + stderr

        # Keep model context bounded. Full command output can be enormous
        # for `rg`, `find`, or `lsof`, and ask mode only needs enough
        # evidence to answer or decide what to inspect next.
        if len(output) > self.MAX_OUTPUT_SIZE:
            output = output[:self.MAX_OUTPUT_SIZE] + f"\n[... output truncated, showing first {self.MAX_OUTPUT_SIZE} bytes ...]"

        return output if output else "[No output]"

    def is_command_safe(self, command: str) -> bool:
        """Return whether every stage of a command is read-only."""
        try:
            self.parse_command(command)
        except ValueError:
            return False
        return True

    def parse_command(self, command: str) -> list[list[str]]:
        """Split a command into pipeline stages (argv lists) and validate each.

        Raises:
            ValueError: naming the first part that is not read-only.
        """
        if any(marker in command for marker in ("\n", "\r", "`", "$(")):
            raise ValueError("multiple lines and command substitution are not supported")

        lexer = shlex.shlex(command, posix=True, punctuation_chars=SHELL_OPERATOR_CHARS)
        lexer.whitespace_split = True
        pipeline: list[list[str]] = [[]]
        for token in lexer:
            if token == "|":
                pipeline.append([])
            elif set(token) <= set(SHELL_OPERATOR_CHARS):
                raise ValueError(f"shell operator '{token}' is not supported, only '|'")
            else:
                pipeline[-1].append(token)

        for argv in pipeline:
            self._check_stage(argv)
        return pipeline

    def _check_stage(self, argv: list[str]) -> None:
        """Raise ValueError unless one pipeline stage is an allowed read-only call."""
        if not argv:
            raise ValueError("empty pipeline stage")
        name, args = argv[0], argv[1:]
        if name not in self._commands:
            raise ValueError(f"'{name}' is not an allowed read-only command")

        for arg in args:
            flag = _matching_flag(arg, self._commands[name])
            if flag:
                raise ValueError(f"'{name} {flag}' can write files or run programs")
            if is_sensitive_path(self._argument_path(arg)):
                raise ValueError(f"'{arg}' refers to a protected path")

        if name == "git":
            _check_git(args)
        elif name == "sed" and not _is_sed_print(args):
            raise ValueError("sed is limited to printing line ranges: sed -n 'N,Mp' FILE")
        elif name == "uniq" and len([a for a in args if not a.startswith("-")]) > 1:
            raise ValueError("uniq may not write an output file")
        elif name == "semquery" and (not args or args[0] not in SEMQUERY_READ_SUBCOMMANDS):
            raise ValueError(f"semquery is limited to: {', '.join(sorted(SEMQUERY_READ_SUBCOMMANDS))}")

    def _argument_path(self, arg: str) -> Path:
        """Interpret an argument (or a --flag=value value) as a path under cwd."""
        value = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
        return Path(self.cwd) / os.path.expanduser(value)

    def _run_pipeline(self, pipeline: list[list[str]]) -> tuple[str, str]:
        """Run argv stages connected by pipes, without a shell.

        Returns (stdout of the last stage, stderr of all stages).
        """
        processes: list[subprocess.Popen] = []
        with tempfile.TemporaryFile() as stderr:
            try:
                stdin = subprocess.DEVNULL
                for argv in pipeline:
                    argv = [os.path.expanduser(arg) if arg.startswith("~") else arg for arg in argv]
                    process = subprocess.Popen(
                        argv, cwd=str(self.cwd), stdin=stdin,
                        stdout=subprocess.PIPE, stderr=stderr,
                    )
                    if processes:
                        # Only the child reads the previous stage now, so an
                        # early-exiting reader (head) delivers SIGPIPE upstream.
                        processes[-1].stdout.close()
                    processes.append(process)
                    stdin = process.stdout
                stdout, _ = processes[-1].communicate(timeout=self.MAX_TIMEOUT)
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.kill()
                    process.wait()
            stderr.seek(0)
            errors = stderr.read()
        return stdout.decode(errors="replace"), errors.decode(errors="replace")


def _matching_flag(arg: str, flags: frozenset[str]) -> Optional[str]:
    """Return the flag in `flags` that `arg` uses, if any."""
    for flag in flags:
        if arg == flag or arg.startswith(flag + "="):
            return flag
        is_short_cluster = arg.startswith("-") and not arg.startswith("--")
        if len(flag) == 2 and is_short_cluster and flag[1] in arg[1:]:
            return flag
    return None


def _check_git(args: list[str]) -> None:
    """Raise ValueError unless a git invocation only reads repository state.

    The subcommand must come first, which also rules out global options such
    as `-c core.pager=...` that can make git run arbitrary programs.
    """
    subcommand, rest = (args[0], args[1:]) if args else ("", [])
    if subcommand in GIT_READ_SUBCOMMANDS:
        return
    listing_flags = GIT_LISTING_FLAGS.get(subcommand)
    if listing_flags is not None and all(arg in listing_flags for arg in rest):
        return
    raise ValueError(f"'git {subcommand}' is not a read-only git command")


def _is_sed_print(args: list[str]) -> bool:
    """Return whether sed args are `-n 'N,Mp' [FILE...]`."""
    return (
        len(args) >= 2
        and args[0] == "-n"
        and SED_PRINT_SCRIPT.fullmatch(args[1]) is not None
        and not any(arg.startswith("-") for arg in args[2:])
    )
