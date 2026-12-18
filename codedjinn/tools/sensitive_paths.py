"""Secret locations ask mode must never read or hand to a command.

Ask mode sends whatever it reads to the model provider, so credentials and
keys are denied even when they sit inside an otherwise allowed directory.
"""

import os
from fnmatch import fnmatchcase
from pathlib import Path

# Lowercase glob patterns matched against every component of a path.
SENSITIVE_NAMES = (
    ".ssh",
    ".gnupg",
    ".aws",
    ".netrc",
    ".env*",
    "*id_rsa*",
    "*id_dsa*",
    "*id_ecdsa*",
    "*id_ed25519*",
    "*.pem",
    "*.key",
)

# Code Djinn's own config holds the provider API key.
SENSITIVE_DIRECTORIES = ("/.config/codedjinn/",)


def is_sensitive_path(path: Path) -> bool:
    """Return whether an absolute path names or lies inside a secret location.

    Both the path as written and its symlink-resolved target are checked, so a
    harmless-looking link cannot point at a key and a key cannot hide behind a
    link. Matching is case-insensitive for case-insensitive filesystems. A path
    that cannot be resolved (symlink loop) is treated as sensitive.
    """
    try:
        resolved = path.resolve()
    except (OSError, RuntimeError):
        return True
    for candidate in (Path(os.path.abspath(path)), resolved):
        text = candidate.as_posix().lower()
        if any(directory in text + "/" for directory in SENSITIVE_DIRECTORIES):
            return True
        for part in text.split("/"):
            if any(fnmatchcase(part, pattern) for pattern in SENSITIVE_NAMES):
                return True
    return False


def is_readable_path(cwd: str, path: str) -> bool:
    """Return whether ask mode may read `path` (relative, absolute or ~/...).

    The path must resolve, after following symlinks, inside the cwd tree and
    must not name a secret location. Everything else is denied: absolute paths
    outside cwd, the rest of $HOME, ``..`` traversal, and links that escape.
    """
    candidate = Path(cwd) / Path(path).expanduser()
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError):
        return False
    return resolved.is_relative_to(Path(cwd).resolve()) and not is_sensitive_path(candidate)
