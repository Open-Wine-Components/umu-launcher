#!/usr/bin/env python3

"""Set the DISPLAY environment variable if certain conditions are met.

Set the DISPLAY environment variable if certain conditions are met
and execute the passed command.

"""

import os
import sys
from typing import Union


def _nonzero(value: Union[str, None]) -> bool:
    return bool(value) and value != "0"


def _prepend_to_env_str(env: os._Environ, variable: str, prepend_str: str, separator: str ) -> None:
    if variable not in env:
        env[variable] = prepend_str
    else:
        env[variable] = prepend_str + separator + env[variable]


def _append_to_env_str(env: os._Environ, variable: str, append_str: str, separator: str) -> None:
    if variable not in env:
        env[variable] = append_str
    else:
        env[variable] = env[variable] + separator + append_str


def main() -> int:  # noqa: RET503
    """Do the work.

    :return:
    """
    current_desktop = os.environ.get("XDG_CURRENT_DESKTOP")
    session_desktop = os.environ.get("XDG_SESSION_DESKTOP")
    multiple_xwaylands = os.environ.get("STEAM_MULTIPLE_XWAYLANDS")
    display = os.environ.get("DISPLAY")

    # If we are in gamescope
    # If we are using multiple xwaylands (steamos session usually)
    # If DISPLAY is unset
    if (
        (current_desktop == "gamescope" or session_desktop == "gamescope")
        and _nonzero(multiple_xwaylands)
        and display is None
    ):
        os.environ["DISPLAY"] = ":1"

    # when launching with launcher-service, `GIO_MODULE_DIR` is set to a bogus value on purpose
    # https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/3d11181379157a01ea179791be1602264ab25a12/steam-runtime-tools/utils.c#L774-790
    # Reset it here if the bogus value is found.
    if os.environ.get("GIO_MODULE_DIR") == "/nonexistent":
        gio_module_dirs = [
            "/usr/lib/x86_64-linux-gnu/gio/modules",
            "/usr/lib/i386-linux-gnu/gio/modules",
            "/usr/lib/aarch64-linux-gnu/gio/modules",
        ]
        _prepend_to_env_str(os.environ, "GIO_EXTRA_MODULES", ":".join(gio_module_dirs), ":")

    # Execute the passed command
    minimum_args = 2
    if len(sys.argv) < minimum_args:
        return 1
    os.execvp(sys.argv[1], sys.argv[1:])  # noqa: S606


if __name__ == "__main__":
    sys.exit(main())
