import hashlib
import os
import platform
import signal
import sys
import threading
import time
from _ctypes import CFuncPtr
from argparse import Namespace
from array import array
from collections.abc import Generator, MutableMapping
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import suppress
from ctypes import CDLL, c_int, c_ulong
from errno import ENETUNREACH
from pathlib import Path
from pwd import getpwuid
from re import match
from secrets import token_hex
from shutil import which
from socket import AF_INET, SOCK_DGRAM, socket
from subprocess import PIPE, Popen, TimeoutExpired  # nosec B404
from tempfile import gettempdir
from types import FrameType
from typing import Any

from urllib3 import PoolManager, ProxyManager, Retry
from urllib3.exceptions import HTTPError
from urllib3.util import Timeout
from Xlib import X, Xatom, display
from Xlib.error import DisplayConnectionError
from Xlib.protocol.request import GetProperty
from Xlib.xobject.drawable import Window

from umu import __version__
from umu.umu_consts import (
    PR_SET_CHILD_SUBREAPER,
    PROTON_VERBS,
    STEAM_COMPAT,
    UMU_LOCAL,
    FileLock,
    GamescopeAtom,
)
from umu.umu_log import log
from umu.umu_plugins import set_env_toml
from umu.umu_proton import ProtonVersion, get_umu_proton
from umu.umu_runtime import (
    RUNTIME_NAMES,
    RUNTIME_VERSIONS,
    CompatLayer,
    UmuRuntime,
    check_runtime,
    create_shim,
    setup_umu,
)
from umu.umu_util import (
    apply_umu_aliases,
    umu_alias_name,
    get_libc,
    get_library_paths,
    has_runtime_installed,
    has_umu_setup,
    is_installed_verb,
    unix_flock,
    write_install_marker,
    xdisplay,
)

NET_TIMEOUT = 5.0

NET_RETRIES = 3

RuntimeVersion = tuple[str, str, str]

is_gamescope_session: bool = (
    os.environ.get("XDG_CURRENT_DESKTOP") == "gamescope"
    or os.environ.get("XDG_SESSION_DESKTOP") == "gamescope"
)


def setup_pfx(path: Path) -> None:
    """Prepare a Proton compatible WINE prefix.

    `path` needs to be fully resolved before setup_pfx
    """
    if not path.is_absolute():
        path = path.expanduser().resolve(strict=False)

    if not path.is_dir():
        path.mkdir(parents=True, exist_ok=True)
    path = path.resolve(strict=True)

    pfx: Path = path.joinpath("pfx")

    path.joinpath("shadercache").mkdir(parents=True, exist_ok=True)
    path.joinpath("gstreamer-1.0").mkdir(parents=True, exist_ok=True)

    if pfx.is_symlink():
        pfx.unlink()

    if not pfx.is_dir():
        # this is a round-trip way to say "."
        pfx.symlink_to(path.relative_to(path))

    path.joinpath("tracked_files").touch()

    steamuser: Path = pfx.joinpath("drive_c", "users", "steamuser")
    # Login name of the user as determined by the password database (pwd)
    unixuser: str = getpwuid(os.getuid()).pw_name
    wineuser: Path = pfx.joinpath("drive_c", "users", unixuser)

    # Create a symlink of the current user to the steamuser dir or vice versa
    # Default for a new prefix is: unixuser -> steamuser
    if not wineuser.exists() and not steamuser.exists():
        # For new prefixes with our Proton: user -> steamuser
        steamuser.mkdir(parents=True)
        wineuser.symlink_to("steamuser")
    elif wineuser.is_dir() and not steamuser.exists():
        # When there's a user dir: steamuser -> user
        steamuser.symlink_to(unixuser)
    elif not wineuser.exists() and steamuser.is_dir():
        wineuser.symlink_to("steamuser")


def check_env(env: dict[str, str]) -> tuple[dict[str, str] | dict[str, Any], bool]:
    """Before executing a game, check for environment variables and set them."""
    """FIXME: We need to clear LD_PRELOAD in order for umu to work properly inside gamescope session """
    """https://github.com/Open-Wine-Components/umu-launcher/pull/497"""
    """https://github.com/Open-Wine-Components/umu-launcher/pull/497#issuecomment-3969442101"""
    """https://github.com/Open-Wine-Components/umu-launcher/pull/579"""
    if os.environ.get("LD_PRELOAD") and is_gamescope_session:
        os.environ["LD_PRELOAD"] = ""

    """
    GAMEID is strictly required and the client is responsible for setting this.
    When the client only sets the GAMEID, the WINE prefix directory will be
    created as $HOME/Games/umu/$GAMEID.
    """
    if not os.environ.get("GAMEID"):
        log.info("No GAMEID set, using umu-default")
        os.environ["GAMEID"] = "umu-default"

    env["GAMEID"] = os.environ["GAMEID"]

    if os.environ.get("WINEPREFIX") == "":
        err: str = "Environment variable is empty: WINEPREFIX"
        raise ValueError(err)

    env["STORE"] = os.environ.get("STORE", "")
    if "WINEPREFIX" not in os.environ:
        if "STORE" in os.environ and bool(env["STORE"]):
            pfx: Path = Path.home().joinpath("Games", env["STORE"])
        else:
            pfx: Path = Path.home().joinpath("Games", "umu", env["GAMEID"])
        pfx = pfx.resolve(strict=False)
    else:
        pfx: Path = Path(os.environ["WINEPREFIX"]).expanduser().resolve(strict=False)

    if not pfx.is_absolute():
        err: str = f"WINEPREFIX is set but not an absolute path: {pfx}."
        raise RuntimeError(err)

    os.environ["WINEPREFIX"] = str(pfx)
    env["WINEPREFIX"] = str(pfx)

    do_download = False

    # Proton Version
    path: Path = STEAM_COMPAT.joinpath(os.environ.get("PROTONPATH", ""))
    if os.environ.get("PROTONPATH") and path.is_dir():
        os.environ["PROTONPATH"] = str(STEAM_COMPAT.joinpath(os.environ["PROTONPATH"]))

    # Proton
    tool_tokens = {pver.value for pver in ProtonVersion}
    if os.environ.get("PROTONPATH") in tool_tokens:
        do_download = True

    if "PROTONPATH" not in os.environ:
        os.environ["PROTONPATH"] = ""
        do_download = True

    env["PROTONPATH"] = os.environ["PROTONPATH"]

    return env, do_download


def download_proton(
    env: dict[str, str],
    session_pools: tuple[ThreadPoolExecutor, PoolManager],
    *,
    download: bool,
) -> None:
    """Check if umu should download proton and check if PROTONPATH is set.

    I am not gonna lie about it, this only exists to satisfy the tests, because downloading
    was previously nested in `check_env()`
    """
    if download:
        get_umu_proton(env, session_pools)

    # If download fails/doesn't exist in the system, raise an error
    if os.environ.get("UMU_NO_PROTON") != "1" and not os.environ["PROTONPATH"]:
        err: str = (
            "Environment variable not set or is empty: PROTONPATH\n"
            f"Possible reason: GE-Proton or UMU-Proton not found in '{STEAM_COMPAT}'"
            " or network error"
        )
        raise FileNotFoundError(err)


def set_env(
    env: dict[str, str], args: Namespace | tuple[str, list[str]]
) -> dict[str, str]:
    """Set various environment variables for the Steam Runtime."""
    pfx: Path = Path(env["WINEPREFIX"]).expanduser().resolve(strict=False)
    protonpath: Path = Path(env["PROTONPATH"]).expanduser().resolve(strict=True)
    # Command execution usage
    cmd: str = ""
    cmd_argv: list[str] = []
    is_cmd = False

    if isinstance(args, tuple):
        is_cmd = True
        cmd, cmd_argv = args

    # Command execution usage, but client wants to create a prefix. When an
    # empty string is the executable, Proton is expected to create the prefix
    # but will fail because the executable is not found
    is_createpfx: bool = is_cmd and (not cmd or cmd == "createprefix")
    # Command execution usage, but client wants to run winetricks verbs
    is_winetricks: bool = is_cmd and cmd == "winetricks"

    # PROTON_VERB
    # For invalid Proton verbs, just assign the waitforexitandrun
    if os.environ.get("PROTON_VERB") in PROTON_VERBS:
        env["PROTON_VERB"] = os.environ["PROTON_VERB"]
    else:
        env["PROTON_VERB"] = "waitforexitandrun"

    env["STEAM_COMPAT_INSTALL_PATH"] = os.environ.get("STEAM_COMPAT_INSTALL_PATH", "")

    # EXE
    if is_createpfx:
        env["EXE"] = ""
        env["STEAM_COMPAT_INSTALL_PATH"] = ""
    elif is_winetricks:
        # Make an absolute path to winetricks within GE-Proton or UMU-Proton.
        # The launcher will change to the winetricks parent directory before
        # creating the subprocess
        exe: Path = Path(protonpath, "protonfixes", "winetricks")
        # Handle older protons before winetricks was added to the PATH
        env["EXE"] = str(exe.resolve(strict=True)) if exe.is_file() else "winetricks"
        args = (env["EXE"], cmd_argv)
    elif is_cmd:
        try:
            # Ensure executable path is absolute, otherwise Proton will fail
            # when creating the subprocess.
            # e.g., Games/umu/umu-0 -> $HOME/Games/umu/umu-0
            exe: Path = Path(cmd).expanduser().absolute()
            _ = exe.resolve(strict=True)
            env["EXE"] = str(exe)
            if not env["STEAM_COMPAT_INSTALL_PATH"]:
                env["STEAM_COMPAT_INSTALL_PATH"] = str(exe.parent)
        except FileNotFoundError:
            # Assume that the executable will be inside prefix or container
            env["EXE"] = cmd
            log.warning("Executable not found: %s", env["EXE"])
        env["STORE"] = os.environ.get("STORE", "")
    else:  # Configuration file usage
        exe: Path = Path(env["EXE"]).expanduser()
        env["EXE"] = str(exe)
        env["STEAM_COMPAT_INSTALL_PATH"] = str(exe.parent)
        env["STORE"] = env.get("STORE", "")

    # UMU_ID
    env["UMU_ID"] = env["GAMEID"]
    env["STEAM_COMPAT_APP_ID"] = "0"
    env["UMU_STEAM_GAME_ID"] = os.environ.get("SteamGameId", "")  # noqa: SIM112

    # Steam Application ID
    if match(r"^umu-[\d\w]+$", env["UMU_ID"]):
        env["STEAM_COMPAT_APP_ID"] = env["UMU_ID"][env["UMU_ID"].find("-") + 1 :]
    env["SteamAppId"] = env["STEAM_COMPAT_APP_ID"]
    env["SteamGameId"] = env["SteamAppId"]
    env["UMU_INVOCATION_ID"] = token_hex(16)

    runtime_path = (
        f"{UMU_LOCAL}/{os.environ['RUNTIMEPATH']}" if os.environ["RUNTIMEPATH"] else ""
    )

    # PATHS
    env["WINEPREFIX"] = str(pfx)
    env["STEAM_COMPAT_DATA_PATH"] = str(pfx)
    env["STEAM_COMPAT_SHADER_PATH"] = str(pfx.joinpath("shadercache"))
    env["PROTONPATH"] = str(protonpath)
    env["STEAM_COMPAT_TOOL_PATHS"] = (
        ":".join([f"{str(protonpath)}", runtime_path])
        if runtime_path
        else f"{str(protonpath)}"
    )
    env["STEAM_COMPAT_MOUNTS"] = env["STEAM_COMPAT_TOOL_PATHS"]

    # Launcher service
    prefix_md5 = hashlib.md5(str(pfx).encode("utf-8")).hexdigest()
    # proton_md5 = hashlib.md5(str(protonpath).encode("utf-8")).hexdigest()  # noqa: RUF100,S324
    # env["STEAM_COMPAT_APP_ID"] = f"{prefix_md5}_{proton_md5}"
    env["STEAM_COMPAT_APP_ID"] = f"{prefix_md5}"
    env["UMU_CONTAINER_NSENTER"] = os.environ.get("UMU_CONTAINER_NSENTER") or ""

    # Game drive
    enable_steam_game_drive(env)

    # Winetricks
    if env.get("EXE", "").endswith("winetricks"):
        env["WINETRICKS_SUPER_QUIET"] = (
            "" if os.environ.get("UMU_LOG") in {"debug", "1"} else "1"
        )

    # Runtime
    env["UMU_NO_RUNTIME"] = os.environ.get("UMU_NO_RUNTIME") or ""
    env["UMU_RUNTIME_UPDATE"] = os.environ.get("UMU_RUNTIME_UPDATE") or ""
    env["UMU_NO_PROTON"] = os.environ.get("UMU_NO_PROTON") or ""
    env["RUNTIMEPATH"] = runtime_path

    return env


def enable_steam_game_drive(env: dict[str, str]) -> dict[str, str]:
    """Enable Steam Game Drive functionality."""
    paths: set[str] = set()
    root: Path = Path("/")

    # Check for mount points going up toward the root
    # NOTE: Subvolumes can be mount points
    for path in Path(env["STEAM_COMPAT_INSTALL_PATH"]).parents:
        if path.is_mount() and path != root:
            if os.environ.get("STEAM_COMPAT_LIBRARY_PATHS"):
                env["STEAM_COMPAT_LIBRARY_PATHS"] = (
                    f"{os.environ['STEAM_COMPAT_LIBRARY_PATHS']}:{path}"
                )
            else:
                env["STEAM_COMPAT_LIBRARY_PATHS"] = str(path)
            break

    if os.environ.get("LD_LIBRARY_PATH"):
        paths = set(os.environ["LD_LIBRARY_PATH"].split(":"))

    if env["STEAM_COMPAT_INSTALL_PATH"]:
        paths.add(env["STEAM_COMPAT_INSTALL_PATH"])

    # Set the shared library paths of the system
    paths |= get_library_paths()

    env["STEAM_RUNTIME_LIBRARY_PATH"] = ":".join(paths)

    return env


BUS_PREFIXES: tuple[str, ...] = ("com.owc.umu.App", "com.steampowered.App")


def container_prefix(launch_client: str, bus: str) -> str | None:
    """Return the STEAM_COMPAT_DATA_PATH of the container behind a bus name.

    Runs printenv in that container: launch-client gives the command the
    launcher service's environment, not ours.
    """
    try:
        with Popen(  # nosec B603
            [launch_client, f"--bus-name={bus}", "--", "printenv", "STEAM_COMPAT_DATA_PATH"],
            stdout=PIPE,
            stderr=PIPE,
        ) as proc:
            try:
                out, _ = proc.communicate(timeout=10)
            except TimeoutExpired:
                proc.kill()
                proc.communicate()
                log.debug("Timed out asking %s for its prefix", bus)
                return None
    except OSError as e:
        log.debug("Could not ask %s for its prefix: %s", bus, e)
        return None
    if proc.returncode != 0:
        return None
    return out.decode("utf-8").strip() or None


def find_container_bus(
    launch_client: str, env: dict[str, str], listed: list[str]
) -> str | None:
    """Find the running container that uses our prefix, by its bus name.

    The launcher service names itself <prefix>App<STEAM_COMPAT_APP_ID>.
    umu-launcher sets that id to a hash of the prefix, so that name is ours
    if it is running. But protonfixes replaces the id with the number of a
    numeric GAMEID before Proton starts the service, and a second program
    for the same game (a mod tool, a launcher) may have a different GAMEID.
    So otherwise ask each running service for its prefix and take the one
    that matches.
    """
    running = [
        line.removeprefix("--bus-name=")
        for line in listed
        if line.startswith("--bus-name=")
    ]
    running = [
        bus
        for bus in running
        if bus.startswith(BUS_PREFIXES) and ".Instance" not in bus
    ]

    app_id = env["STEAM_COMPAT_APP_ID"]
    for prefix in BUS_PREFIXES:
        if prefix + app_id in running:
            return prefix + app_id

    # Ask the most likely one first: the number of a numeric GAMEID
    game_id = env.get("UMU_ID", "")
    number = game_id.removeprefix("umu-") if match(r"^umu-\d+$", game_id) else None
    def app_id_of(bus: str) -> str:
        for prefix in BUS_PREFIXES:
            bus = bus.removeprefix(prefix)
        return bus

    running.sort(key=lambda bus: app_id_of(bus) != number)

    ours = os.path.realpath(env["STEAM_COMPAT_DATA_PATH"])
    for bus in running:
        theirs = container_prefix(launch_client, bus)
        log.debug("Container %s uses prefix %s", bus, theirs)
        if theirs and os.path.realpath(theirs) == ours:
            return bus
    return None


def build_command(
    env: dict[str, str],
    layer: CompatLayer,
    opts: list[str] | None = None,
) -> tuple[str, ...]:
    """Build the command to be executed."""
    if opts is None:
        opts = []

    # Winetricks
    if layer.is_proton and env.get("EXE", "").endswith("winetricks") and opts:
        # The position of arguments matter for winetricks
        # Usage: ./winetricks [options] [command|verb|path-to-verb] ...
        return (
            *layer.command(env["PROTON_VERB"], unwrapped=False),
            env["EXE"],
            "-q",
            *opts,
        )

    nsenter: tuple[str, ...] = ()
    if (launch_client := layer.launch_client) and env.get("UMU_CONTAINER_NSENTER") == "1":
        # launch_client is provided by the runtime layer (not arbitrary user input).
        # Resolve via PATH when needed so we execute a concrete binary.
        exe_path: str
        if Path(launch_client).is_absolute():
            exe_path = str(Path(launch_client).expanduser().resolve(strict=True))
        else:
            resolved = which(launch_client)
            if resolved is None:
                msg = f"Command not found: {launch_client}"
                raise FileNotFoundError(msg)
            exe_path = resolved

        attempts: int = 5
        for trial in range(attempts):
            with Popen(
                [exe_path, "--list"], stdout=PIPE, stderr=PIPE
            ) as proc:  # nosec B603
                out, err = proc.communicate()
            bus = find_container_bus(exe_path, env, out.decode("utf-8").splitlines())
            if bus:
                nsenter = (exe_path, f"--bus-name={bus}", "--")
                env["PROTON_VERB"] = "runinprefix"
                # run_in_steammode() reads os.environ: the program runs in
                # another umu-run's container, so there is no pv-adverb of
                # ours whose windows to track (the other umu-run tags them)
                os.environ["PROTON_VERB"] = "runinprefix"
                log.info("Re-entering container through bus '%s'", bus)
                break
            log.info(
                "No running container for prefix %s (retry %s)",
                env["STEAM_COMPAT_DATA_PATH"],
                trial + 1,
            )
            time.sleep(1)

    is_nsenter: bool = bool(nsenter)
    return (
        *nsenter,
        *layer.command(env["PROTON_VERB"], unwrapped=is_nsenter),
        env["EXE"],
        *opts,
    )


def _get_pids() -> Generator[int, Any, None]:
    yield from (int(pid.name) for pid in Path("/proc").glob("*") if pid.name.isdigit())


def get_pstree_from_pid(root_pid: int) -> set[int]:
    """Get descendent PIDs of a PID."""
    descendants: set[int] = set()
    pid_to_ppid: dict[int, int] = {}

    for pid in _get_pids():
        try:
            path = Path(f"/proc/{pid}/status")
            with path.open(mode="r", encoding="utf-8") as file:
                st_ppid = next(line for line in file if line.startswith("PPid:"))
                st_ppid = st_ppid.removeprefix("PPid:").strip()
                pid_to_ppid[pid] = int(st_ppid)
        except (FileNotFoundError, ProcessLookupError, ValueError):
            continue

    current_pid: list[int] = [root_pid]
    while current_pid:
        current = current_pid.pop()
        # Ignore. mypy flags [arg-type] due to the reuse of pid variable
        for pid, ppid in pid_to_ppid.items():  # type: ignore
            if ppid == current and pid not in descendants:
                descendants.add(pid)  # type: ignore
                current_pid.append(pid)  # type: ignore

    log.debug("PID %s descendents: %s", root_pid, descendants)
    return descendants


def get_window_ids(d: display.Display, tracked_window_ids: set[int] | None = None) -> set[int] | None:
    """Get the list of window ids under the root window for a display."""
    try:
        event = d.next_event()
        if event.type == X.CreateNotify:
            return {child.id for child in d.screen().root.query_tree().children}
        if event.type == X.DestroyNotify and tracked_window_ids is not None:
            tracked_window_ids.discard(event.window.id)
            log.debug("Removed destroyed window ID from tracked IDs: %s", event.window.id)
    except Exception as e:
        log.exception(e)

    return None


def get_pstree_window_ids(
    d: display.Display, pstree: set[int], window_ids: set[int] | None
) -> set[int] | None:
    """Get a subset of window ids associated with a set of pids."""
    game_window_ids: set[int] = set()
    atom = d.get_atom("_NET_WM_PID", only_if_exists=True)

    if not window_ids:
        return None

    # Return if _NET_WM_PID does not exist. Its atom existing will be a hard
    # requirement as, unfortunately, we cannot fallback to X-Res because the
    # PIDs returned would not map to the ones in the Flatpak's namespace
    if atom == X.NONE:
        log.warning("_NET_WM_PID does not exist, skipping window IDs")
        return None

    # Ensure only the game's windows are returned via _NET_WM_PID
    # https://specifications.freedesktop.org/wm-spec/1.3/ar01s05.html#id-1.6.14
    for window_id in window_ids:
        try:
            window: Window = d.create_resource_object("window", window_id)
            prop = window.get_full_property(atom, Xatom.CARDINAL)
            if not prop or not prop.value:
                continue
            pid = prop.value.tolist()[0]
            if pid not in pstree:
                log.debug(
                    "PID %s is unrelated to app or not a descendent, skipping window ID: %s",
                    pid,
                    window_id,
                )
                continue
            log.debug("Window ID %s has PID: %s", window_id, pid)
            game_window_ids.add(window_id)
        except Exception as e:
            log.exception(e)

    return game_window_ids


def set_steam_game_property(
    d: display.Display, window_ids: set[int], steam_assigned_appid: int
) -> display.Display:
    """Set Steam's assigned app ID on a list of windows."""
    log.debug("Steam app ID: %s", steam_assigned_appid)
    for window_id in window_ids:
        try:
            window: Window = d.create_resource_object("window", window_id)
            window.change_property(
                d.get_atom(GamescopeAtom.SteamGame.value),
                Xatom.CARDINAL,
                32,
                [steam_assigned_appid],
            )
            log.debug(
                "Successfully set %s property for window ID: %s",
                GamescopeAtom.SteamGame.value,
                window_id,
            )
        except Exception as e:
            log.error(
                "Error setting %s property for window ID: %s",
                GamescopeAtom.SteamGame.value,
                window_id,
            )
            log.exception(e)

    return d


def get_gamescope_baselayer_appid(
    d: display.Display,
) -> list[int] | None:
    """Get the GAMESCOPECTRL_BASELAYER_APPID value on the primary root window."""
    try:
        root_primary: Window = d.screen().root
        # Intern the atom for GAMESCOPECTRL_BASELAYER_APPID
        atom = d.get_atom(GamescopeAtom.BaselayerAppId.value)
        # Get the property value
        prop: GetProperty | None = root_primary.get_full_property(atom, Xatom.CARDINAL)
        # For GAMESCOPECTRL_BASELAYER_APPID, the value is a u32 array
        if prop and prop.value and isinstance(prop.value, array):
            # Ignore. Converting a u32 array to a list creates a list[int]
            return prop.value.tolist()  # type: ignore
        log.debug("%s property not found", GamescopeAtom.BaselayerAppId.value)
    except Exception as e:
        log.error("Error getting %s property", GamescopeAtom.BaselayerAppId.value)
        log.exception(e)

    return None


def get_steam_appid(env: MutableMapping) -> int:
    """Get the Steam app ID from the host environment variables."""
    steam_appid: int = 0

    if path := env.get("STEAM_COMPAT_TRANSCODED_MEDIA_PATH"):
        # Suppress cases when value is not a number or empty tuple
        with suppress(ValueError, IndexError):
            return int(Path(path).parts[-1])

    if path := env.get("STEAM_COMPAT_MEDIA_PATH"):
        with suppress(ValueError, IndexError):
            return int(Path(path).parts[-2])

    if path := env.get("STEAM_FOSSILIZE_DUMP_PATH"):
        with suppress(ValueError, IndexError):
            return int(Path(path).parts[-3])

    if path := env.get("DXVK_STATE_CACHE_PATH"):
        with suppress(ValueError, IndexError):
            return int(Path(path).parts[-2])

    with suppress(ValueError):
        return int(env.get("UMU_STEAM_GAME_ID", "")) >> 32

    return steam_appid


def _get_pstree_root_pid(env: MutableMapping, timeout: float = 60) -> int | None:
    """Return the PID of our pv-adverb, whose descendants create game windows.

    Gives up after timeout seconds (e.g. when the container failed to start)
    instead of searching forever.
    """
    # https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/raw/main/pressure-vessel/adverb.1.md
    target = "pv-adverb"
    inv_id = f"UMU_INVOCATION_ID={env['UMU_INVOCATION_ID']}".encode()
    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:
        for pid in _get_pids():
            try:
                # https://docs.kernel.org/filesystems/proc.html#id10
                path = Path(f"/proc/{pid}/status")
                st: dict[str, str] = {}
                with path.open(mode="r", encoding="utf-8") as file:
                    for line in file:
                        key, val = line.split(":", 1)
                        st[key] = val.strip()
                if st.get("Name") != target:
                    continue
                # Ensure the target process is related to the game
                if inv_id in Path(f"/proc/{pid}/environ").read_bytes():
                    return int(pid)
            except (FileNotFoundError, PermissionError, ProcessLookupError, ValueError):
                continue
        time.sleep(0.1)

    log.warning("No pv-adverb for this game after %ss: not tracking its windows", timeout)
    return None


def monitor_windows(d_secondary: display.Display, pid: int) -> None:
    """Monitor for new windows for a display and assign them Steam's assigned app ID."""
    window_ids: set[int] | None = None
    steam_appid: int = get_steam_appid(os.environ)

    log.debug(
        "Waiting for new windows IDs for DISPLAY=%s...",
        d_secondary.get_display_name(),
    )

    while not window_ids:
        window_ids = get_pstree_window_ids(
            d_secondary, get_pstree_from_pid(pid), get_window_ids(d_secondary)
        )
    set_steam_game_property(d_secondary, window_ids, steam_appid)

    log.debug(
        "Monitoring for new window IDs for DISPLAY=%s...",
        d_secondary.get_display_name(),
    )

    # Check if the window sequence has changed
    while True:
        current_window_ids: set[int] | None = get_pstree_window_ids(
            d_secondary, get_pstree_from_pid(pid), get_window_ids(d_secondary, window_ids)
        )
        if not current_window_ids:
            continue
        if diff := current_window_ids.difference(window_ids):
            log.debug("New window IDs detected: %s", current_window_ids)
            log.debug("Current tracked windows IDs: %s", window_ids)
            log.debug("Window IDs set difference: %s", diff)
            window_ids |= diff
            set_steam_game_property(d_secondary, diff, steam_appid)


def _monitor_game_windows(d_secondary: display.Display) -> None:
    """Find our pv-adverb, then tag the windows its descendants create."""
    if (root_pid := _get_pstree_root_pid(os.environ)) is not None:
        monitor_windows(d_secondary, root_pid)


def run_in_steammode(proc: Popen) -> int:
    """Set properties on gamescope windows when running in steam mode.

    Currently, Flatpak apps that use umu as their runtime will not have their
    game window brought to the foreground due to the base layer being out of
    order.

    See https://github.com/ValveSoftware/gamescope/issues/1341
    """
    # GAMESCOPECTRL_BASELAYER_APPID value on the primary's window
    gamescope_baselayer_sequence: list[int] | None = None

    # Currently, steamos creates two xwayland servers at :0 and :1
    # Despite the socket for display :0 being hidden at /tmp/.x11-unix in
    # in the Flatpak, it is still possible to connect to it.
    # TODO: Find a robust way to get gamescope displays both in a container
    # and outside a container
    try:
        with xdisplay(":0") as d_primary, xdisplay(":1") as d_secondary:
            gamescope_baselayer_sequence = get_gamescope_baselayer_appid(d_primary)
            # Dont do window fuckery if we're not inside gamescope
            if (
                gamescope_baselayer_sequence
                and os.environ.get("PROTON_VERB") == "waitforexitandrun"
            ):
                d_secondary.screen().root.change_attributes(
                    event_mask=X.SubstructureNotifyMask
                )

                # Monitor for new windows for the DISPLAY associated with game,
                # in the background: finding our pv-adverb can take a while
                window_thread = threading.Thread(
                    target=_monitor_game_windows, args=(d_secondary,)
                )
                window_thread.daemon = True
                window_thread.start()
            return proc.wait()
    except DisplayConnectionError as e:
        # Case where steamos changed its display outputs as we're currently
        # assuming connecting to :0 and :1 is stable
        log.exception(e)

    return proc.wait()


def signal_handler(sig: int, frame: FrameType | None):  # noqa: ARG001
    """Handle SIGINT/SIGTERM."""
    pstree = get_pstree_from_pid(os.getpid())
    for p in pstree:
        try:
            os.kill(p, sig)
        except ProcessLookupError:
            # The child already exited between the pstree snapshot and the
            # signal. This is a benign race, not an error — continue killing
            # the remaining descendents instead of aborting the handler.
            continue


def run_command(command: tuple[Path | str, ...]) -> int:
    """Run the executable using Proton within the Steam Runtime."""
    prctl: CFuncPtr
    cwd: Path | str
    proc: Popen
    ret: int = 0
    prctl_ret: int = 0
    libc: str = get_libc()
    is_flatpak: bool = os.environ.get("container") == "flatpak"  # noqa: SIM112
    # Note: STEAM_MULTIPLE_XWAYLANDS is steam mode specific and is
    # documented to be a legacy env var.
    is_steammode: bool = (
        is_gamescope_session
        and os.environ.get("STEAM_MULTIPLE_XWAYLANDS") == "1"
        and is_flatpak
    )

    if not command:
        err: str = f"Command list is empty or None: {command}"
        raise ValueError(err)

    # For winetricks, change directory to $PROTONPATH/protonfixes
    if os.environ.get("EXE", "").endswith("winetricks"):
        cwd = f"{os.environ['PROTONPATH']}/protonfixes"
    else:
        cwd = Path.cwd()

    prctl = CDLL(libc).prctl
    prctl.restype = c_int
    prctl.argtypes = [
        c_int,
        c_ulong,
        c_ulong,
        c_ulong,
        c_ulong,
    ]
    prctl_ret = prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0, 0)
    log.debug("prctl exited with status: %s", prctl_ret)

    signal.signal(signal.SIGTERM, signal_handler)
    signal.signal(signal.SIGINT, signal_handler)

    # command is constructed by the launcher logic; shell is not used.
    with Popen(command, start_new_session=True, cwd=cwd) as proc:  # nosec B603
        ret = run_in_steammode(proc) if is_steammode else proc.wait()
        log.debug("Child %s exited with wait status: %s", proc.pid, ret)

    return ret


def resolve_runtime() -> UmuRuntime:
    """Resolve the required runtime of a compatibility tool."""
    # Backwards compatibility stuff, map RUNTIMEPATH tokens to
    # umu's passthrough compatibility layers for runtimes.
    runtimepath_compat = {
        "steamrt2": ProtonVersion.UMUSoldier.value,
        "steamrt3": ProtonVersion.UMUSniper.value,
        "steamrt4": ProtonVersion.UMUSteamRT4.value,
        "umurt4": ProtonVersion.UMUUmuRT4.value,
    }
    if os.environ.get("RUNTIMEPATH") and (
        os.environ.get("UMU_NO_PROTON") or not os.environ.get("PROTONPATH")
    ):
        os.environ["PROTONPATH"] = runtimepath_compat[os.environ.get("RUNTIMEPATH", "")]

    # default to UMU-Latest if PROTONPATH is not set
    if not os.environ.get("PROTONPATH"):
        os.environ["PROTONPATH"] = ProtonVersion.UMULatest.value

    named_runtimes = {
        RUNTIME_NAMES["umurt4"]: {
            ProtonVersion.UMUUmuRT4.value,
            ProtonVersion.UMUSteamRT4.value,
            ProtonVersion.UMULatest.value,
            ProtonVersion.UMUProton.value,
            ProtonVersion.GEProton.value,
            ProtonVersion.GELatest.value,
        },
        RUNTIME_NAMES["umurt4-arm64"]: {
            ProtonVersion.UMUUmuRT4_arm64.value,
            ProtonVersion.UMUSteamRT4_arm64.value,
        },
        RUNTIME_NAMES["sniper"]: { ProtonVersion.UMUSniper.value },
        RUNTIME_NAMES["soldier"]: { ProtonVersion.UMUScout.value, ProtonVersion.UMUSoldier.value },
    }

    for name in named_runtimes:
        if (protonpath := os.environ.get("PROTONPATH")) in named_runtimes[name]:
            runtime = RUNTIME_VERSIONS[name]
            log.debug(
                "PROTONPATH is codename '%s', defaulting to '%s'",
                protonpath,
                runtime.name,
            )
            return runtime

    # Solve the required runtime for PROTONPATH
    log.debug("PROTONPATH set, resolving its required runtime")
    path: Path = Path(os.environ.get("PROTONPATH", "")).expanduser()
    if not path.is_absolute():
        path: Path = STEAM_COMPAT.joinpath(path).resolve()
        if os.environ.get("PROTONPATH") and path.is_dir():
            os.environ["PROTONPATH"] = str(path)

    toolmanifest = path.joinpath("toolmanifest.vdf")
    if toolmanifest.is_file():
        layer = CompatLayer(toolmanifest.parent, Path())
        runtime = layer.required_runtime
    else:
        err: str = (
            f"PROTONPATH '{os.environ['PROTONPATH']}' is not valid, toolmanifest.vdf not found"
        )
        raise FileNotFoundError(err)

    return runtime


def _prepare_passthrough_runtime() -> None:
    """Preserve legacy RUNTIMEPATH/UMU_NO_PROTON runtime tool behavior."""
    if os.environ.get("UMU_NO_PROTON") != "1" and not (
        os.environ.get("RUNTIMEPATH") and not os.environ.get("PROTONPATH")
    ):
        return

    runtime = resolve_runtime()
    os.environ["PROTONPATH"] = f"umu-{runtime.name}"


def umu_run(args: Namespace | tuple[str, list[str]]) -> int:
    """Prepare and run an executable within the Steam Runtime.

    The executable will typically be run through Proton, unless configured
    otherwise. Will additionally download or auto update an existing Steam
    Runtime version 2 (e.g., soldier, sniper) to be installed in
    $XDG_DATA_HOME/umu or $HOME/.local/share/umu when invoked.

    See umu(1) for details on other configuration options.
    """
    # Before anything reads a Steam name: UMU_COMPAT_* and friends.
    apply_umu_aliases(os.environ)

    # PYTHON_GIL is for umu-run's own interpreter, which read it at startup.
    # Proton runs on the runtime's Python, and one without free-threading
    # refuses to start at all with PYTHON_GIL=0.
    os.environ.pop("PYTHON_GIL", None)

    env: dict[str, str] = {
        "WINEPREFIX": "",
        "GAMEID": "",
        "PROTON_CRASH_REPORT_DIR": str(Path(gettempdir()) / "umu_crashreports"),
        "PROTONPATH": "",
        "STEAM_COMPAT_APP_ID": "",
        "STEAM_COMPAT_TOOL_PATHS": "",
        "STEAM_COMPAT_LIBRARY_PATHS": "",
        "STEAM_COMPAT_MOUNTS": "",
        "STEAM_COMPAT_INSTALL_PATH": "",
        "STEAM_COMPAT_CLIENT_INSTALL_PATH": "",
        "STEAM_COMPAT_DATA_PATH": "",
        "STEAM_COMPAT_SHADER_PATH": "",
        "STEAM_COMPAT_LAUNCHER_SERVICE": "",
        "FONTCONFIG_PATH": "",
        "EXE": "",
        "SteamAppId": "",
        "SteamGameId": "",
        "STEAM_RUNTIME_LIBRARY_PATH": "",
        "STORE": "",
        "PROTON_VERB": "",
        "UMU_ID": "",
        "UMU_NO_RUNTIME": "",
        "UMU_RUNTIME_UPDATE": "",
        "UMU_NO_PROTON": "",
        "UMU_CONTAINER_NSENTER": "",
        "RUNTIMEPATH": "",
    }
    opts: list[str] = []
    prereq: bool = False

    log.info("umu-launcher version %s (%s)", __version__, sys.version)

    # Ensure base runtime directory exists.
    UMU_LOCAL.mkdir(parents=True, exist_ok=True)

    if isinstance(args, Namespace):
        env, opts = set_env_toml(env, args)
        os.environ.update({k: v for k, v in env.items() if bool(v)})
    else:
        opts = args[1]  # Reference the executable options

    _prepare_passthrough_runtime()

    # Test the network environment and fail early if the user is trying
    # to run umu-run offline because an internet connection is required
    # for new setups
    def _check_offline_runtime(_rt: UmuRuntime) -> bool:
        if _rt.name == "host" or not _rt.path:
            return True
        if not has_umu_setup(_rt.path, _rt.machine) and check_runtime(
            _rt.path, _rt.as_tuple()
        ):
            return False
        write_install_marker(_rt.path)
        return True

    # Opt to use the system's native CA bundle rather than certifi's
    with suppress(ModuleNotFoundError):
        # Ignore. truststore is an optional dep
        import truststore  # noqa: PLC0415

        truststore.inject_into_ssl()

    # Configure retry and timeout count for HTTP requests.
    # Note, the interface for urllib3's Retry and Timeout is a bit awkward
    # in that some parameters accept 3 types, and depending on the value
    # creates different results. To keep the UX simple, only allow setting
    # a value that achieves a disable effect or overriding the default value.
    retries: bool | int
    if os.environ.get("UMU_HTTP_RETRIES") == "0":  # Disables retries
        retries = False
    elif "UMU_HTTP_RETRIES" in os.environ:
        retries = int(os.environ["UMU_HTTP_RETRIES"])
    else:
        retries = NET_RETRIES

    timeouts: None | float
    if os.environ.get("UMU_HTTP_TIMEOUT") == "0":  # Disables timeouts
        timeouts = None
    elif "UMU_HTTP_TIMEOUT" in os.environ:
        timeouts = float(os.environ["UMU_HTTP_TIMEOUT"])
    else:
        timeouts = NET_TIMEOUT

    http_pool: PoolManager
    if "https_proxy" in os.environ:
        http_pool = ProxyManager(
            proxy_url=os.environ["https_proxy"],
            timeout=Timeout(connect=timeouts, read=timeouts),
            retries=Retry(total=retries, redirect=True),
        )
    else:
        http_pool = PoolManager(
            timeout=Timeout(connect=timeouts, read=timeouts),
            retries=Retry(total=retries, redirect=True),
        )
    thread_pool = ThreadPoolExecutor()
    with thread_pool, http_pool:
        session_pools: tuple[ThreadPoolExecutor, PoolManager] = (thread_pool, http_pool)

        # Setup the launcher and runtime files
        _, do_download = check_env(env)
        download_proton(env, session_pools, download=do_download)

        # Resolve the runtime from the concrete compatibility tool. This must
        # happen after Proton download/selection so tokens like GE-Proton use
        # the runtime required by the selected build's toolmanifest.vdf.
        runtime: UmuRuntime = resolve_runtime()
        runtime_version: RuntimeVersion = runtime.as_tuple()
        if not runtime_version:
            err: str = (
                f"Failed to match '{os.environ.get('PROTONPATH')}' with a container runtime"
            )
            raise ValueError(err)
        if runtime.machine == 'aarch64' and platform.machine() == 'x86_64':
            err: str = 'Refusing to use aarch64 runtime on x86_64. Did you download the wrong Proton variant?'
            raise ValueError(err)

        # runtime_name, runtime_variant, runtime_appid
        runtime_name, runtime_variant, _ = runtime_version
        os.environ["RUNTIMEPATH"] = runtime_variant

        # FIXME: When UMU_NO_PROTON is set, but a compatibility tools has also been set,
        # either manually or automatically, run the required runtime tool of the requested tool.
        # I.e. if set proton needs umurt4-arm64, with UMU_NO_PROTON=1 run its required runtime.
        if (
            os.environ.get("UMU_NO_PROTON") == "1"
            and Path(env["PROTONPATH"]).name != f"umu-{runtime_name}"
        ):
            os.environ["PROTONPATH"] = f"umu-{runtime_name}"
            env["PROTONPATH"] = os.environ["PROTONPATH"]
            get_umu_proton(env, session_pools)
            runtime = resolve_runtime()
            runtime_version = runtime.as_tuple()
            runtime_name, runtime_variant, _ = runtime_version
            os.environ["RUNTIMEPATH"] = runtime_variant

        try:
            log.debug("Connecting to '1.1.1.1'...")
            with socket(AF_INET, SOCK_DGRAM) as sock:
                sock.settimeout(5)
                sock.connect(("1.1.1.1", 53))
            prereq = True
        except TimeoutError:  # Request to a server timed out
            log.debug("Request timed out")
            prereq = _check_offline_runtime(runtime)
        except OSError as e:  # No internet
            if e.errno != ENETUNREACH:
                raise
            log.debug("Network is unreachable")
            prereq = _check_offline_runtime(runtime)

        if not prereq:
            err: str = (
                "umu has not been setup for the user\n"
                "An internet connection is required to setup umu"
            )
            raise RuntimeError(err)

        if runtime_name == "host":
            pass
        elif runtime_variant:
            UMU_LOCAL.joinpath(runtime_variant).mkdir(parents=True, exist_ok=True)

            future: Future = thread_pool.submit(
                setup_umu, UMU_LOCAL / runtime_variant, runtime_version, session_pools
            )

            try:
                future.result()
            except HTTPError as e:
                if not has_runtime_installed(UMU_LOCAL / runtime_variant):
                    err: str = (
                        "umu has not been setup for the user\n"
                        "An internet connection is required to setup umu"
                    )
                    raise RuntimeError(err)
                log.debug(e)
            except Exception as e:
                log.exception(e)

        # Restore shim if missing
        if not UMU_LOCAL.joinpath("umu-shim").is_file():
            create_shim(UMU_LOCAL / "umu-shim")

        protonpath: Path = Path(env["PROTONPATH"]).expanduser().resolve(strict=True)
        layer = CompatLayer(protonpath, UMU_LOCAL.joinpath("umu-shim"))

        # Prepare the prefix
        if layer.is_proton:
            compat_path: Path = (
                Path(env["WINEPREFIX"]).expanduser().resolve(strict=False)
            )
            compat_path.mkdir(parents=True, exist_ok=True)
            with unix_flock(f"{compat_path}/{FileLock.Prefix.value}"):
                setup_pfx(compat_path)

        # Configure the environment
        set_env(env, args)
        if env.get("UMU_CONTAINER_NSENTER") == "1":
            env["STEAM_COMPAT_LAUNCHER_SERVICE"] = layer.launcher_service

        # Set all environment variables
        # NOTE: `env` after this block should be read only
        for key, val in env.items():
            log.debug("%s=%s", key, val)
            os.environ[key] = val
            # Keep the umu name equal to the Steam name we set, so both
            # agree inside the runtime
            if alias := umu_alias_name(key):
                os.environ[alias] = val

    # Exit if the winetricks verb is already installed to avoid reapplying it
    if env["EXE"].endswith("winetricks") and is_installed_verb(
        opts, Path(env["WINEPREFIX"])
    ):
        sys.exit(1)

    # Build the command
    command: tuple[str, ...] = build_command(env, layer, opts)
    log.debug("%s", command)

    # Run the command
    return run_command(command)
