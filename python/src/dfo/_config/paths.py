"""Where the credentials file and the cache live.

Both follow the contract's rules (`contract/rules/README.md`), so every DFO client
finds the same file. Each function takes the platform, the home directory and the
environment, defaulting to this process's, so the contract's vectors replay on any
machine. An empty variable counts as unset.
"""

import ntpath
import os
import posixpath
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

type Platform = Literal["linux", "macos", "windows"]


def current_platform() -> Platform:
    """Return this process's platform in the contract's terms."""
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def _context(
    env: Mapping[str, str] | None, platform: Platform | None, home: str | None
) -> tuple[Mapping[str, str], Platform, str]:
    return (
        os.environ if env is None else env,
        current_platform() if platform is None else platform,
        str(Path.home()) if home is None else home,
    )


def _set(env: Mapping[str, str], name: str) -> str | None:
    return env.get(name) or None


def credentials_path(
    *,
    env: Mapping[str, str] | None = None,
    platform: Platform | None = None,
    home: str | None = None,
) -> str:
    """Return the path of the credentials file, whether or not it exists."""
    env, platform, home = _context(env, platform, home)
    if explicit := _set(env, "DFO_CREDENTIALS_FILE"):
        return explicit
    if platform == "windows":
        appdata = _set(env, "APPDATA") or ntpath.join(home, "AppData", "Roaming")
        return ntpath.join(appdata, "dfo", "credentials.toml")
    config = _set(env, "XDG_CONFIG_HOME") or posixpath.join(home, ".config")
    return posixpath.join(config, "dfo", "credentials.toml")


def cache_root(
    *,
    env: Mapping[str, str] | None = None,
    platform: Platform | None = None,
    home: str | None = None,
) -> str:
    """Return the directory the cache sits under: `DFO_CACHE_DIR`, else
    `BBLOCKS_CACHE_DIR`, else the platform's cache directory for `dfo`. A leading
    `~` is the home directory."""
    env, platform, home = _context(env, platform, home)
    if chosen := _set(env, "DFO_CACHE_DIR") or _set(env, "BBLOCKS_CACHE_DIR"):
        in_home = chosen == "~" or chosen.startswith(("~/", "~\\"))
        return home + chosen[1:] if in_home else chosen
    if platform == "windows":
        local = _set(env, "LOCALAPPDATA") or ntpath.join(home, "AppData", "Local")
        return ntpath.join(local, "dfo", "Cache")
    if platform == "macos":
        return posixpath.join(home, "Library", "Caches", "dfo")
    caches = _set(env, "XDG_CACHE_HOME") or posixpath.join(home, ".cache")
    return posixpath.join(caches, "dfo")
