"""Where the credentials file lives, and the cache variables that set nothing.

The path follows the contract's rule (`contract/rules/README.md`), so every DFO client
finds the same file. `credentials_path` takes the platform, the home directory and
the environment, defaulting to this process's, so the contract's vectors replay on
any machine. An empty variable counts as unset.
"""

import ntpath
import os
import posixpath
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

from dfo._core.codes import NAME_DEPRECATED
from dfo._core.errors import client_warning, warn_once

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


def warn_of_cache_variables(env: Mapping[str, str] | None = None) -> None:
    """Warn once in a process that sets a directory for the cache of an earlier
    release, since nothing is stored in it."""
    for name in ("DFO_CACHE_DIR", "BBLOCKS_CACHE_DIR"):
        if _set(os.environ if env is None else env, name):
            warn_once(
                "cache_variables",
                client_warning(
                    NAME_DEPRECATED,
                    f"{name} has no effect: this client stores no downloads. Keep a "
                    "dataset with data.save(path) and open it with dfo.load(path)",
                ),
            )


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
