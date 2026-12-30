import json
import os
import platform
import shutil
import time
import urllib.parse
from concurrent.futures import ALL_COMPLETED, FIRST_EXCEPTION, ThreadPoolExecutor
from concurrent.futures import wait as futures_wait
from enum import Enum
from hashlib import sha512
from http import HTTPStatus
from importlib.util import find_spec
from itertools import chain
from pathlib import Path
from re import split as resplit
from shutil import move, rmtree
from tempfile import TemporaryDirectory, mkdtemp
from typing import Any

from urllib3.exceptions import HTTPError
from urllib3.poolmanager import PoolManager
from urllib3.response import BaseHTTPResponse

from umu import vdf
from umu.umu_bspatch import Content, ContentContainer, CustomPatcher
from umu.umu_consts import (
    STEAM_COMPAT,
    UMU_CACHE,
    UMU_COMPAT,
    UMU_LOCAL,
    FileLock,
    HTTPMethod,
)
from umu.umu_log import log
from umu.umu_runtime import RUNTIME_NAMES, RUNTIME_VERSIONS, CompatLayer
from umu.umu_util import (
    extract_tarfile,
    file_digest,
    get_http_retries,
    get_tempdir,
    run_zenity,
    unix_flock,
    write_file_chunks_resumable,
)

SessionPools = tuple[ThreadPoolExecutor, PoolManager]

# umu will download and extract fetched resources in separate directories
# First element is a subdir in /tmp which is to download, while second in $XDG_CACHE_HOME
SessionCaches = tuple[Path, Path]

# Releases can ship builds for multiple architectures side by side (e.g.
# GE-Proton11-1.tar.gz / GE-Proton11-1-x86_64.tar.gz and
# GE-Proton11-1-aarch64.tar.gz). umu_runtime.py only supports x86_64 and
# aarch64 as hosts today (anything else raises at import time), so the
# default (x86_64) build may carry no suffix while every other supported
# architecture is identified explicitly here.
_NON_DEFAULT_ARCH_MARKERS: dict[str, str] = {"aarch64": "-aarch64"}


def _matches_host_arch(name: str) -> bool:
    """Return whether a release asset or tool name matches the host architecture."""
    machine = platform.machine()
    required_marker = _NON_DEFAULT_ARCH_MARKERS.get(machine)
    if required_marker is not None:
        return required_marker in name
    foreign_markers = tuple(
        marker
        for arch, marker in _NON_DEFAULT_ARCH_MARKERS.items()
        if arch != machine
    )
    return not any(marker in name for marker in foreign_markers)


def _compat_arch(proton: Path) -> str | None:
    """Return the target architecture of an installed compatibility tool, if known."""
    if proton.joinpath("toolmanifest.vdf").is_file():
        try:
            runtime = CompatLayer(proton, Path()).required_runtime
        except (KeyError, OSError, SyntaxError, ValueError):
            pass
        else:
            if runtime.name != "host":
                return runtime.machine
    if proton.name in {
        ProtonVersion.GELatest.value,
        ProtonVersion.UMULatest.value,
        ProtonVersion.UMUScout.value,
    }:
        return None
    for arch, marker in _NON_DEFAULT_ARCH_MARKERS.items():
        if marker in proton.name:
            return arch
    return "x86_64"


class ProtonVersion(Enum):
    """Represent valid version keywords for Proton."""

    GEProton = "GE-Proton"
    UMUProton = "UMU-Proton"
    GELatest = "GE-Latest"
    UMULatest = "UMU-Latest"
    UMUScout = "umu-scout"
    UMUSoldier = "umu-soldier"
    UMUSniper = "umu-sniper"
    UMUSteamRT4 = "umu-steamrt4"
    UMUSteamRT4_arm64 = "umu-steamrt4-arm64"
    # Special case, non-invokable
    UMUHost = "umu-host"


def get_umu_proton(env: dict[str, str], session_pools: SessionPools) -> dict[str, str]:
    """Attempt to use the latest Proton when configured.

    When $PROTONPATH is not set or $PROTONPATH is 'GE-Proton', the launcher
    will make a request to Github for the latest UMU-Proton or GE-Proton build
    and attempt to use it if not already installed in '$HOME/.local/share/Steam
    /compatibilitytools.d'.

    Protons installed in system paths will not be searched. When the user's
    network is unreachable, the launcher will fallback to using the latest
    version of UMU-Proton or GE-Proton installed.
    """
    # Subset of Github release assets from the Github API (ver. 2022-11-28)
    # First element is the digest asset, second is the Proton asset. Each asset
    # will contain the asset's name and the URL that hosts it.
    assets: tuple[tuple[str, str], tuple[str, str]] | tuple[()] = ()
    patch: bytes = b""

    STEAM_COMPAT.mkdir(exist_ok=True, parents=True)
    UMU_CACHE.mkdir(parents=True, exist_ok=True)

    try:
        log.debug("Sending request to 'api.github.com'...")
        assets = _fetch_releases(session_pools)
        # TODO: Refactor this function later. It's basically the same as _fetch_releases
        patch = _fetch_patch(session_pools)
    except HTTPError:
        log.debug("Network is unreachable")

    with TemporaryDirectory(dir=UMU_CACHE) as tmpcache:
        tmpdirs: SessionCaches = (get_tempdir(), Path(tmpcache))
        compatdirs = (UMU_COMPAT, STEAM_COMPAT)
        if _get_umu_runtime_tool(env, os.environ.get("PROTONPATH", "")) is env:
            return env
        if _get_delta(env, UMU_COMPAT, patch, assets, session_pools) is env:
            return env
        if _get_latest(env, compatdirs, tmpdirs, assets, session_pools) is env:
            return env
        if _get_from_compat(env, compatdirs) is env:
            return env

    os.environ["PROTONPATH"] = ""

    return env


def _get_umu_runtime_tool(env: dict[str, str], name: str) -> dict[str, str] | None:
    """Create  a 'passthrough' compatibility tool for native linux applications.

    When 'PROTONPATH' is 'umu-soldier' or 'umu-sniper', create a shim compatibility
    tool that requires the respective runtime and launches the application in that runtime.
    """
    if not (
        name
        and name
        in {
            ProtonVersion.UMUSoldier.value,
            ProtonVersion.UMUSniper.value,
            ProtonVersion.UMUSteamRT4.value,
            ProtonVersion.UMUSteamRT4_arm64.value,
            ProtonVersion.UMUHost.value,
        }
    ):
        return None

    rt_appid = RUNTIME_VERSIONS[RUNTIME_NAMES[name.removeprefix("umu-")]].appid
    tool_path: Path = UMU_COMPAT.joinpath(name)
    entry_point_file: Path = tool_path.joinpath("entry-point")
    compatibilitytool_file: Path = tool_path.joinpath("compatibilitytool.vdf")
    toolmanifest_file: Path = tool_path.joinpath("toolmanifest.vdf")
    files = (entry_point_file, compatibilitytool_file, toolmanifest_file)

    if tool_path.is_dir():
        if all(f.is_file() for f in files):
            os.environ["PROTONPATH"] = str(tool_path)
            env["PROTONPATH"] = os.environ["PROTONPATH"]
            return env
        shutil.rmtree(tool_path)

    entry_point = '#!/bin/sh\nexec "$@"\n'
    compatibilitytool = {
        "compatibilitytools": {
            "compat_tools": {
                name: {
                    "display_name": name,
                    "install_path": ".",
                    "from_oslist": "linux",
                    "to_oslist": "linux",
                }
            }
        }
    }
    manifest = {
        "version": "2",
        "commandline": "/entry-point",
        "use_sessions": "1",
        # special value, see CompatLayer.layer_name()
        "compatmanager_layer_name": "umu-passthrough",
    }
    if rt_appid:
        manifest["require_tool_appid"] = rt_appid
    toolmanifest = { "manifest": manifest }

    if not tool_path.is_dir():
        tool_path.mkdir(parents=True, exist_ok=True)

    with entry_point_file.open("w") as fd:
        fd.write(entry_point)
    entry_point_file.chmod(0o700)

    with compatibilitytool_file.open("w") as fd:
        vdf.dump(compatibilitytool, fd, pretty=True)

    with toolmanifest_file.open("w") as fd:
        vdf.dump(toolmanifest, fd, pretty=True)

    os.environ["PROTONPATH"] = str(tool_path)
    env["PROTONPATH"] = str(tool_path)
    return env


def _fetch_patch(session_pools: SessionPools) -> bytes:
    resp: BaseHTTPResponse
    _, http_pool = session_pools
    url: str = "https://api.github.com"
    repo: str = "/repos/Open-Wine-Components/umu-mkpatch/releases/latest"
    headers: dict[str, str] = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "",
    }
    durl: str = ""

    # Skip the patch if a Latest codename is not set
    if os.environ.get("PROTONPATH") not in {
        ProtonVersion.GELatest.value,
        ProtonVersion.UMULatest.value,
    }:
        return b""

    # Skip if the opt dependencies are not installed
    if not find_spec("cbor2") and not find_spec("xxhash"):
        return b""

    resp = http_pool.request(HTTPMethod.GET.value, f"{url}{repo}", headers=headers)
    if resp.status != HTTPStatus.OK:
        return b""

    releases = resp.json()["assets"]
    for release in releases:
        if not release["name"].endswith("cbor"):
            continue
        if not _matches_host_arch(release["name"]):
            continue
        if release["name"].startswith(os.environ["PROTONPATH"]):
            durl = release["browser_download_url"]
            break

    if not durl:
        return b""

    resp = http_pool.request(HTTPMethod.GET.value, durl, headers=headers)
    if resp.status != HTTPStatus.OK:
        return b""

    return resp.data  # type: ignore


def _umu_scout_update(
    http_pool: PoolManager, headers: dict, protonpath: str, assets: list
) -> bool:
    """Check for updates to the umu-scout tool against the version manifest in the repo's releases."""
    umu_scout_versions = UMU_COMPAT.joinpath(protonpath, "VERSIONS.txt")
    if not umu_scout_versions.exists():
        return True
    for asset in assets:
        if asset["name"].endswith("version.json"):
            resp = http_pool.request(
                HTTPMethod.GET.value, asset["browser_download_url"], headers=headers
            )
            if resp.status != HTTPStatus.OK:
                return False
            version_json = json.loads(resp.data)
            with UMU_COMPAT.joinpath(protonpath, "VERSIONS.txt").open("r") as ver_fd:
                version_txt = ver_fd.read()
            if version_json["app1070560"] in version_txt:
                return False
    return True


def _fetch_releases(
    session_pools: SessionPools,
) -> tuple[tuple[str, str], tuple[str, str]] | tuple[()]:
    """Fetch the latest releases from the Github API."""
    resp: BaseHTTPResponse
    digest_asset: tuple[str, str] | None = None
    proton_asset: tuple[str, str] | None = None
    assets: list[dict[str, Any]]
    _, http_pool = session_pools
    url: str = "https://api.github.com"
    repo: str = "/repos/Open-Wine-Components/umu-proton/releases/latest"
    headers: dict[str, str] = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "",
    }

    protonpath = os.environ.get("PROTONPATH")

    if protonpath in (
        ProtonVersion.GEProton.value,
        ProtonVersion.GELatest.value,
    ):
        repo = "/repos/GloriousEggroll/proton-ge-custom/releases/latest"

    if protonpath == ProtonVersion.UMUScout.value:
        repo = "/repos/loathingKernel/umu-scout/releases/latest"

    resp = http_pool.request(HTTPMethod.GET.value, f"{url}{repo}", headers=headers)
    if resp.status != HTTPStatus.OK:
        return ()

    assets = resp.json()["assets"]

    # Special case version check for umu-scout, because why the hell not...
    if protonpath == ProtonVersion.UMUScout.value and not _umu_scout_update(
        http_pool, headers, protonpath, assets
    ):
        return ()

    filter_arch = protonpath != ProtonVersion.UMUScout.value
    for asset in assets:
        if filter_arch and not _matches_host_arch(asset["name"]):
            continue
        if digest_asset is None and asset["name"].endswith("sum"):
            digest_asset = (asset["name"], asset["browser_download_url"])
        elif (
            proton_asset is None
            and asset["name"].endswith(("tar.gz", "tar.xz"))
            and asset["name"].startswith(("UMU-Proton", "GE-Proton", "umu-scout"))
        ):
            proton_asset = (asset["name"], asset["browser_download_url"])
        if digest_asset is not None and proton_asset is not None:
            break

    if digest_asset is None or proton_asset is None:
        log.warning("Failed to acquire release assets from '%s'", url)
        log.debug("'%s' returned: %s", url, assets)
        return ()

    return digest_asset, proton_asset


def _fetch_proton(
    env: dict[str, str],
    session_caches: SessionCaches,
    assets: tuple[tuple[str, str], tuple[str, str]],
    session_pools: SessionPools,
) -> dict[str, str]:
    """Download the latest UMU-Proton or GE-Proton."""
    resp: BaseHTTPResponse
    tmpfs, cache = session_caches
    _, http_pool = session_pools
    proton_hash, proton_hash_url = assets[0]
    tarball, tar_url = assets[1]
    # remove any combination of .abc.xy suffix (realistically .tar.gz|xz)
    proton = ".".join(tarball.split(".")[:-2])
    ret: int = 0  # Exit code from zenity
    digest: str = ""  # Digest of the Proton archive
    hashsum = sha512()

    # Verify the scheme from Github for resources
    parsed_proton_hash_url: urllib.parse.ParseResult = urllib.parse.urlparse(
        proton_hash_url
    )
    parsed_tar_url: urllib.parse.ParseResult = urllib.parse.urlparse(tar_url)
    if parsed_tar_url.scheme != "https" or parsed_proton_hash_url.scheme != "https":
        err: str = f"Scheme in URLs is not 'https:': {(tar_url, proton_hash_url)}"
        raise ValueError(err)

    log.info("Downloading %s...", proton_hash)

    resp = http_pool.request(
        HTTPMethod.GET.value, proton_hash_url, preload_content=False
    )
    if resp.status != HTTPStatus.OK:
        err: str = (
            f"Unable to download {proton_hash}\n"
            f"{parsed_proton_hash_url.hostname} returned the status: {resp.status}"
        )
        raise HTTPError(err)

    # Parse data for the archive digest
    target: bytes = tarball.encode()
    while line := resp.readline():
        if line.rstrip().endswith(target):
            digest = line.split(b" ")[0].rstrip().decode()
            break

    resp.release_conn()

    # Create a popup with zenity when the env var is set
    if os.environ.get("UMU_ZENITY") == "1":
        curl: str = "curl"
        opts: list[str] = [
            "-LJ",
            "--silent",
            tar_url,
            "-o",
            str(tmpfs.joinpath(f"{tarball}.parts")),
        ]
        msg: str = f"Downloading {proton}..."
        ret = run_zenity(curl, opts, msg)

    if ret:
        tmpfs.joinpath(tarball).unlink(missing_ok=True)
        log.warning("zenity exited with the status code: %s", ret)
        log.info("Retrying from Python...")

    if not os.environ.get("UMU_ZENITY") or ret:
        parts: Path = tmpfs.joinpath(f"{tarball}.parts")
        cached_parts: Path = UMU_CACHE.joinpath(parts.name)
        headers: dict[str, str] | None = None
        has_cache: bool = cached_parts.is_file()

        # Resume from our cached file, if we were interrupted previously
        if has_cache:
            log.info("Found '%s' in cache, resuming...", cached_parts.name)
            headers = {"Range": f"bytes={cached_parts.stat().st_size}-"}
            parts = cached_parts.rename(f"{mkdtemp(dir=UMU_CACHE)}/{parts.name}")
            # Rebuild our hashed progress
            with parts.open("rb") as fp:
                hashsum = file_digest(fp, hashsum.name)
        else:
            log.info("Downloading %s...", tarball)

        resp = http_pool.request(
            HTTPMethod.GET.value, tar_url, preload_content=False, headers=headers
        )

        # Bail out for unexpected status codes
        if resp.status not in {
            HTTPStatus.OK,
            HTTPStatus.PARTIAL_CONTENT,
            HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
        }:
            err: str = f"{parsed_tar_url.hostname} returned the status: {resp.status}"
            raise HTTPError(err)

        # Only write our file if we're resuming or downloading first time
        if resp.status != HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE:
            try:
                log.debug("Writing: %s", parts)
                hashsum = write_file_chunks_resumable(
                    parts,
                    resp,
                    hashsum,
                    lambda headers: http_pool.request(
                        HTTPMethod.GET.value,
                        tar_url,
                        preload_content=False,
                        headers=headers,
                    ),
                    retries=get_http_retries(http_pool),
                )
            except HTTPError:
                log.error("Aborting Proton install due to network error")
                log.info("Moving '%s' to cache for future resumption", parts.name)
                log.debug("Moving: %s -> %s", parts, cache.parent)
                move(parts, cache.parent)
                raise

        # Release conn to the pool
        resp.release_conn()

        log.debug("Digest: %s", digest)
        if hashsum.hexdigest() != digest:
            parts.unlink(missing_ok=True)
            err: str = (
                f"Digest mismatched: {tarball}\n"
                "Possible reason: cached file corrupted or failed to acquire upstream digest\n"
                f"Link: {tar_url}"
            )
            raise ValueError(err)

        if has_cache:
            move(parts, UMU_CACHE)

        log.info("%s: SHA512 is OK", tarball)

    return env


def _get_from_compat(
    env: dict[str, str], compats: tuple[Path, Path]
) -> dict[str, str] | None:
    """Refer to any 'compatibilitytools' folders for any existing Protons.

    When an error occurs in the process of using the latest Proton build either
    from a digest mismatch, request failure or unreachable network, the latest
    existing Proton build of that same version will be used
    """
    version: str = os.environ.get("PROTONPATH", ProtonVersion.UMUProton.value)
    host_arch: str = platform.machine()
    arch_tiers: tuple[set[str | None], ...] = (
        ({host_arch, None}, {"x86_64"})
        if host_arch == "aarch64"
        else ({host_arch, None},)
    )

    for allowed_arches in arch_tiers:
        for compat in compats:
            try:
                latest: Path = max(
                    (
                        proton
                        for proton in compat.glob("*")
                        if proton.name.startswith(version)
                        and _compat_arch(proton) in allowed_arches
                    ),
                    key=lambda proton: [
                        int(text) if text.isdigit() else text.lower()
                        for text in resplit(r"(\d+)", proton.name)
                    ],
                )
                log.info("%s found in '%s'", latest.name, compat)
                log.info("Using %s", latest.name)
                os.environ["PROTONPATH"] = str(latest)
                env["PROTONPATH"] = os.environ["PROTONPATH"]
                return env
            except ValueError:
                continue

    return None


def _get_latest(
    env: dict[str, str],
    compat_tools: tuple[Path, Path],
    session_caches: SessionCaches,
    assets: tuple[tuple[str, str], tuple[str, str]] | tuple[()],
    session_pools: SessionPools,
) -> dict[str, str] | None:
    """Download the latest Proton for new installs.

    Either GE-Proton or UMU-Proton will be downloaded if they do not exist.
    Depending on the codename, the installation path for those builds will
    be different.

    When the digests mismatched or when the download is interrupted,
    an existing build in either $HOME/.local/share/Steam/compatibilitytool.d
    or $HOME/.local/share/umu/compatibilitytools will be used. The download
    state until the interrupt event will be persisted at $HOME/.cache/umu
    and resumed at next launch.
    """
    umu_compat, steam_compat = compat_tools
    # Name of the Proton archive (e.g., GE-Proton9-7.tar.gz)
    tarball: str
    # Name of the Proton directory (e.g., GE-Proton9-7)
    proton: str
    # Name of the Proton version, which is either UMU-Proton or GE-Proton
    version: str = ProtonVersion.UMUProton.value
    lock: str = f"{UMU_LOCAL}/{FileLock.Compat.value}"
    latest_candidates: set[str]

    if not assets:
        return None

    tarball = assets[1][0]
    # remove any combination of .abc.xy suffix (realistically .tar.gz|xz)
    proton = ".".join(tarball.split(".")[:-2])
    latest_candidates = {
        ProtonVersion.GELatest.value,
        ProtonVersion.UMULatest.value,
        ProtonVersion.UMUScout.value,
    }

    if os.environ.get("PROTONPATH") in {member.value for member in ProtonVersion}:
        version = os.environ["PROTONPATH"]

    # Return if the latest Proton is already installed
    if steam_compat.joinpath(proton).is_dir():
        log.info("%s is up to date", version)
        os.environ["PROTONPATH"] = str(steam_compat.joinpath(proton))
        env["PROTONPATH"] = os.environ["PROTONPATH"]
        return env

    # Use the latest UMU/GE-Proton
    try:
        log.debug("Acquiring file lock '%s'...", lock)
        with unix_flock(lock):
            # Once acquiring the lock check if Proton hasn't been installed
            if steam_compat.joinpath(proton).is_dir():
                raise FileExistsError
            if version != "umu-scout" and umu_compat.joinpath(version).is_dir():
                raise FileExistsError
            # Download the archive to a temporary directory
            _fetch_proton(env, session_caches, assets, session_pools)
            # Extract the archive then move the directory
            _install_proton(tarball, session_caches, compat_tools)
    except (ValueError, KeyboardInterrupt, HTTPError) as e:
        log.exception(e)
        return None
    except FileExistsError:
        # Proton was installed by another proc, continue
        pass

    # At this point, Proton is installed
    # Now depending on the codename, use a different base path
    if version in latest_candidates:
        os.environ["PROTONPATH"] = str(umu_compat.joinpath(version))
        log.info("Using %s", version)
    else:
        os.environ["PROTONPATH"] = str(steam_compat.joinpath(proton))
        log.info("Using %s", proton)

    env["PROTONPATH"] = os.environ["PROTONPATH"]

    return env


def _install_proton(
    tarball: str,
    session_caches: SessionCaches,
    compat_tools: tuple[Path, Path],
) -> None:
    """Install a Proton directory to Steam's compatibilitytools.d.

    An installation is primarily composed of two steps: extract and move. A
    UMU-Proton or GE-Proton build will first be extracted to a secure temporary
    directory then moved to compatibilitytools.d, which is expected to be in
    $HOME.
    """
    umu_compat, steam_compat = compat_tools
    tmpfs, cache = session_caches
    parts: str = f"{tarball}.parts"
    cached_parts: Path = cache.parent.joinpath(f"{tarball}.parts")
    latest_candidates: set[str] = {
        ProtonVersion.GELatest.value,
        ProtonVersion.UMULatest.value,
        ProtonVersion.UMUScout.value,
    }

    # Move our file and extract within our cache
    if cached_parts.is_file():
        # In this case, arc is already in cache and checksum'd
        log.debug("Moving: %s -> %s", cached_parts, cached_parts.with_suffix(""))
        move(cached_parts, cached_parts.with_suffix(""))
        # Move the archive to our unique subdir
        log.debug("Moving: %s -> %s", cached_parts.with_suffix(""), cache)
        move(cached_parts.with_suffix(""), cache)
        log.info("Extracting %s...", tarball)
        # Extract within the subdir
        extract_tarfile(cache.joinpath(tarball), cache.joinpath(tarball).parent)
    else:
        # The archive is in tmpfs. Remove the parts extension
        move(tmpfs.joinpath(parts), tmpfs.joinpath(tarball))
        move(tmpfs.joinpath(tarball), cache)
        log.info("Extracting %s...", tarball)
        extract_tarfile(cache.joinpath(tarball), cache.joinpath(tarball).parent)

    # Move decompressed archive to compatibilitytools.d or
    # $XDG_DATA_HOME/umu/compatibilitytools
    # remove any combination of .abc.xy suffix (realistically .tar.gz|xz)
    name = ".".join(tarball.split(".")[:-2])
    folder = cache.joinpath(name)
    if os.environ.get("PROTONPATH") in latest_candidates:
        log.info("%s -> %s", folder, umu_compat)
        target = umu_compat / os.environ["PROTONPATH"]
        if target.exists():
            rmtree(target)
        move(folder, target)
    else:
        log.info("%s -> %s", folder, steam_compat)
        move(folder, steam_compat)


def _get_delta(
    env: dict[str, str],
    umu_compat: Path,
    patch: bytes,
    assets: tuple[tuple[str, str], tuple[str, str]] | tuple[()],
    session_pools: SessionPools,
) -> dict[str, str] | None:
    thread_pool, _ = session_pools
    version: str = (
        "GE-Latest" if os.environ.get("PROTONPATH") == "GE-Latest" else "UMU-Latest"
    )
    proton: Path = umu_compat.joinpath(version)
    lock: str = f"{UMU_LOCAL}/{FileLock.Compat.value}"
    cbor: ContentContainer

    if not assets:
        return None

    if os.environ.get("PROTONPATH") not in {
        ProtonVersion.GELatest.value,
        ProtonVersion.UMULatest.value,
    }:
        log.debug("PROTONPATH not *-Latest, skipping")
        return None

    if not patch:
        log.debug("Received empty byte string for patch, skipping")
        return None

    # Ignore. cbor2 is an optional dep
    from cbor2 import CBORDecodeError, dumps, loads  # noqa: PLC0415

    # Ignore. umu_delta is relevant for sys packages when using *-Latest tokens
    from .umu_delta import valid_key, valid_signature  # noqa: PLC0415

    try:
        cbor = loads(patch)
    except CBORDecodeError as e:
        log.exception(e)
        return None

    log.debug("Acquiring lock '%s'", lock)
    with unix_flock(lock):
        tarball, _ = assets[1]
        build: str = tarball.removesuffix(".tar.gz")
        buildid: Path = umu_compat.joinpath(version, "compatibilitytool.vdf")
        log.debug("Acquired lock '%s'", lock)

        # Check if we're up to date by doing a simple file check
        # Avoids the cost of creating threads and memory-mapped IO
        try:
            with buildid.open(encoding="utf-8") as file:
                # Ignore. Upstream issue in mypy and this operation is safe
                # See https://github.com/python/mypy/issues/12682
                is_updated: bool = any(filter(lambda line: build in line, file))  # type: ignore
                if is_updated:
                    log.info("%s is up to date", version)
                    os.environ["PROTONPATH"] = str(umu_compat.joinpath(version))
                    env["PROTONPATH"] = os.environ["PROTONPATH"]
                    return env
        except (UnicodeDecodeError, FileNotFoundError):
            # Case when the VDF file DNE/or has non-utf-8 chars
            log.error(
                "Failed opening file '%s', unable to determine latest build", buildid
            )
            return None

        # Validate the integrity of the embedded public key. Use RustCrypto's SHA2
        # implementation to keep the security boundary consistent
        public_key, _ = cbor["public_key"]
        if not valid_key(public_key):
            # OWC maintainer forgot to add digest to whitelist, a different public key
            # was accidentally used or patch was created by a 3rd party
            log.error(
                "Digest mismatched for public key '%s', skipping", cbor["public_key"]
            )
            return None

        # With the public key, verify the signature and data
        signature, _ = cbor["signature"]
        if not valid_signature(
            public_key, dumps(cbor["contents"], canonical=True), signature
        ):
            log.error("Digital signature verification failed, skipping")
            return None

        patchers: list[CustomPatcher | None] = []
        renames: list[tuple[Path, Path]] = []

        # Apply the patch
        for content in cbor["contents"]:
            src: str = content["source"]
            if src.startswith((ProtonVersion.GEProton.value, ProtonVersion.UMUProton.value)):
                patchers.append(_apply_delta(proton, content, thread_pool))
                continue
            subdir: Path | None = next(umu_compat.joinpath(version).rglob(src), None)
            if not subdir:
                log.error("Could not find subdirectory '%s', skipping", subdir)
                continue
            patchers.append(_apply_delta(subdir, content, thread_pool))
            renames.append((subdir, subdir.parent / content["target"]))

        # Wait for results and rename versioned subdirectories
        start: float = time.time_ns()
        for patcher in filter(None, patchers):
            _, *futures = patcher.result()
            futures_wait(list(chain.from_iterable(futures)), return_when=ALL_COMPLETED)

        for rename in renames:
            orig, new = rename
            orig.rename(new)
        log.debug("Update time (ns): %s", time.time_ns() - start)

    # At this point, the update was successful. Assuming no bugs, this
    # statement is expected to be incorrect if the user tampered with the build
    log.info("%s is up to date", version)
    os.environ["PROTONPATH"] = str(umu_compat.joinpath(version))
    env["PROTONPATH"] = os.environ["PROTONPATH"]

    return env


def _apply_delta(
    path: Path,
    content: Content,
    thread_pool: ThreadPoolExecutor,
) -> CustomPatcher | None:
    patcher: CustomPatcher = CustomPatcher(content, path, thread_pool)

    # Verify the identity of the build. At this point the patch file is authenticated.
    # Note, this will skip the update if the user had tinkered with their build. We do
    # this so we can ensure the result of each binary patch isn't garbage
    patcher.verify_integrity()

    # Handle tasks that failed metadata validation. On success, skip waiting for results
    futures, *_ = patcher.result()
    done, not_done = futures_wait(futures, return_when=FIRST_EXCEPTION)
    for future in done:
        try:
            future.result()
        except (FileNotFoundError, ValueError) as e:
            log.exception(e)
            for future in not_done:
                future.cancel()
            return None

    futures_wait(not_done, return_when=ALL_COMPLETED)

    # Patch the current build, upgrading proton to the latest
    log.info("%s is OK, applying partial update...", os.environ["PROTONPATH"])
    patcher.update_binaries()
    patcher.add_binaries()
    patcher.delete_binaries()

    return patcher
