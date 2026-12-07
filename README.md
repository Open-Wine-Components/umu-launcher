# umu
[![Github release](https://img.shields.io/github/v/release/Open-Wine-Components/umu-launcher)](https://github.com/Open-Wine-Components/umu-launcher/releases)
[![GPLv3 license](https://img.shields.io/github/license/Open-Wine-Components/umu-launcher)](https://github.com/Open-Wine-Components/umu-launcher/blob/main/LICENSE)
[![Actions status](https://github.com/Open-Wine-Components/umu-launcher/actions/workflows/umu-python.yml/badge.svg)](https://github.com/Open-Wine-Components/umu-launcher/actions)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Discord](https://img.shields.io/badge/Discord-%235865F2.svg?logo=discord&logoColor=white)](https://discord.com/invite/6y3BdzC)

## Description

### What is this?

This is a unified launcher for Windows games on Linux. It is essentially a copy of the [Steam Runtime Tools](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools) and [Steam Linux Runtime](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/main/docs/container-runtime.md) that Valve uses for [Proton](https://github.com/ValveSoftware/Proton), with some modifications made so that it can be used outside of Steam.

### Why is it called UMU?

An umu is an above-ground oven of hot volcanic stones originating from Polynesian culture. After the stones are heated, the top layer is removed and the food placed on top to heat/cook. We chose the name because Valve's containerization tool is named pressure-vessel. We're "preparing" the pressure vessel similar to how you would use a stove top pressure-cooker -- by placing it on our umu's "stovetop"

### What does it do?

When Steam launches a Proton game, it launches it like this:

```
/home/tcrider/.local/share/Steam/ubuntu12_32/reaper SteamLaunch AppId=348550 -- /home/tcrider/.local/share/Steam/ubuntu12_32/steam-launch-wrapper -- /home/tcrider/.local/share/Steam/steamapps/common/SteamLinuxRuntime_sniper/_v2-entry-point --verb=waitforexitandrun -- /home/tcrider/.local/share/Steam/compatibilitytools.d/GE-Proton8-27/proton waitforexitandrun /home/tcrider/.local/share/Steam/steamapps/common/Guilty Gear XX Accent Core Plus R/GGXXACPR_Win.exe
```

We can ignore this `/home/tcrider/.local/share/Steam/ubuntu12_32/steam-launch-wrapper`, it's just a process runner with no real value other than forwarding environment variables (more on that later).

I managed to pull the environment variables it uses by making Steam run `printenv` for the game's command line. We needed these envvars because Proton expects them in order to function. With them we can essentially make Proton run without needing steam at all.

Next this part `/home/tcrider/.local/share/Steam/steamapps/common/SteamLinuxRuntime_sniper/_v2-entry-point`

The first part `/home/tcrider/.local/share/Steam/steamapps/common/SteamLinuxRuntime_sniper/` is steam-runtime-tools compiled and is used alongside the sniper runtime container used during Proton builds.

The second part `_v2-entry-point` is just a bash script which loads Proton into the container and runs the game.

So, umu is basically a copy paste of `SteamLinuxRuntime_sniper`, which is a compiled version of steam-runtime-tools. We've renamed `_v2-entry-point` to `umu` and added `umu-run` to replace `steam-launch-wrapper`.

When you use `umu-run` to run a game, it uses the specified `WINEPREFIX`, Proton version, executable, and arguments passed to it to run the game in Proton, inside Steam's runtime container JUST like if you were running the game through Steam, except now you're no longer limited to Steam's game library or forced to add the game to Steam's library. In fact, you don't even have to have Steam installed.

### How do I use it?

```
umu-run "$HOME/Games/epic-games-store/drive_c/Program Files (x86)/Epic Games/Launcher/Portal/Binaries/Win32/EpicGamesLauncher.exe" -opengl -SkipBuildPatchPrereq
```

Optionally, with `WINEPREFIX`, `GAMEID`, `STORE`, and `PROTONPATH`:

```
WINEPREFIX=$HOME/Games/epic-games-store GAMEID=umu-dauntless STORE=egs PROTONPATH="$HOME/.steam/steam/compatibilitytools.d/GE-Proton8-28" umu-run "$HOME/Games/epic-games-store/drive_c/Program Files (x86)/Epic Games/Launcher/Portal/Binaries/Win32/EpicGamesLauncher.exe" -opengl -SkipBuildPatchPrereq
```

Notes:

- `WINEPREFIX` designates where to create the wine prefix. If not specified it will default to /home/username/Games/umu/GAMEID
- `GAMEID` designates a corresponding umu-id from the [umu-database](https://umu.openwinecomponents.org/) for games that have fixes that need to be applied. Defaults to umu-default
- `PROTONPATH` designates the full path to a specific proton version. Alternatively you can use value "GE-Proton" to auto-download and use the latest GE-Proton build. Defaults to UMU-Proton. (UMU-Proton is the latest stable version of Valve's proton tool with UMU compatibility added)
- `STORE` designates what storefront to use. UMU uses GAMEID and STORE to search the [umu-database](https://umu.openwinecomponents.org/) for fixes to apply to a game. Defaults to "none".

See the [documentation](https://github.com/Open-Wine-Components/umu-launcher/blob/main/docs/umu.1.scd) for more examples and the [project's wiki](https://github.com/Open-Wine-Components/umu-launcher/wiki/Frequently-asked-questions-(FAQ)) for Frequently Asked Questions.

**Note**: umu-launcher will automatically use and download the latest Steam Runtime that is required by Proton, and move its files to `$HOME/.local/share/umu`.

### What does this mean for other launchers (Lutris, Bottles, Heroic, Legendary, etc.)?

- Everyone can use + contribute to the same protonfixes, no more managing individual install scripts per launcher
- Everyone can run their games through Proton just like a native Steam game
- No Steam or Steam binaries required
- A unified online database of game fixes (protonfixes)

Right now protonfixes packages a folder of 'gamefixes' however it could likely be recoded to pull from online quite easily. The idea is to get all of these tools using this same `umu-run` and just feeding their envvars into it. That way any changes that need to happen can happen in proton-ge and/or protonfixes, or a 'unified proton' build based off GE, or whatever they want.

### What is the basic plan of putting this into action?

1. We build a database containing various game titles, their IDs from different stores, and their correlating umu ID.
2. Various launchers then search the database to pull the umu ID, and feed it as the game ID to `umu-run` alongside the store type, Proton version, wine prefix, game executable, and launch arguments.
3. When the game gets launched from `umu-run`, protonfixes picks up the store type and umu ID and finds the appropriate fix script for it, then applies it before running the game.
4. protonfixes has folders separated for each store type. The umu ID for a game remains the exact same across multiple stores, the only difference being it can have store specific scripts OR it can just symlink to another existing script that already has the fixes it needs.

Example:

Borderlands 3 from EGS store.
1. Generally a launcher is going to know which store it is using already, so that is easy enough to determine and feed the `STORE` variable to the launcher.
2. To determine the game title, EGS has various codenames such as 'Catnip'. The launcher would see "ok store is egs and codename is Catnip, let's search the umu database for those"
3. In our umu unified database, we create a 'title' column, 'store' column, 'codename' column, 'umu-ID' column. We add a line for Borderlands 3 and fill in the details for each column.
4. Now the launcher can search 'Catnip' and 'egs' as the codename and store in the database and correlate it with Borderlands 3 and umu-12345. It can then feed umu-12345 to the `umu-run` script.

## Environment variables

umu-launcher is configured entirely through environment variables. They fall
into two groups:

1. **umu-only variables**: umu-launcher's own settings. Steam has no
   equivalent.
2. **Steam interface variables**: the variables Steam sets for Proton, the
   Steam Linux Runtime and games. Each has a umu name as well, so a launcher
   (for example a fullscreen game-mode app running under gamescope) can use
   umu names only. Valve's official names keep working unchanged.

### umu-only variables

| Variable | What it does |
|---|---|
| `GAMEID` | The game's id in the [umu-database](https://umu.openwinecomponents.org/), e.g. `umu-1091500`, used to apply protonfixes. Defaults to `umu-default` (no fixes). Also sets the game id Proton sees (`SteamAppId`/`SteamGameId`): the part after `umu-`, otherwise `0`. |
| `STORE` | Store the game comes from (`egs`, `gog`, `amazon`, `battlenet`, `ea`, `humble`, `itchio`, `ubisoft`, `zoomplatform`; protonfixes has a folder for each), used with `GAMEID` to find fixes. Defaults to none. |
| `WINEPREFIX` | Wine prefix to use. Defaults to `~/Games/$STORE` if `STORE` is set, otherwise `~/Games/umu/$GAMEID`. Must be an absolute path. |
| `PROTONPATH` | Proton to use: a path, a folder name in `~/.local/share/Steam/compatibilitytools.d`, or a codename that umu-launcher downloads: `UMU-Proton` (default), `UMU-Latest`, `GE-Proton`, `GE-Latest`. Codenames for running without Proton: `umu-umurt4`, `umu-umurt4-arm64`, `umu-sniper`, `umu-soldier`, `umu-scout` (`umu-steamrt4` is an alias of `umu-umurt4`). |
| `PROTON_VERB` | Proton verb, e.g. `run`, `waitforexitandrun` (default), `runinprefix`. Can also be given as the first argument. |
| `UMU_NO_PROTON` | `1`: run a native Linux program in the runtime, without Proton. |
| `RUNTIMEPATH` | With `UMU_NO_PROTON=1`: which runtime to use (`umurt4`, `sniper`, `soldier`, ...; `steamrt4` is an alias of `umurt4`). |
| `UMU_RUNTIME_UPDATE` | `0`: don't check for runtime updates. |
| `UMU_RUNTIME_MIRRORS` | Mirrors to download umu-runtime from (host names or URLs, comma-separated). Default: the six Open-Wine-Components mirrors; the fastest one is used. |
| `UMU_RUNTIME_INDEX_URL`, `UMU_RUNTIME_FILES_URL`, `UMU_RUNTIME_ARCHIVE_PREFIX` | Download the runtime from somewhere else. See `umu(1)`. |
| `UMU_HTTP_TIMEOUT` | Timeout of each download request, in seconds. Default `5`; `0` for none. |
| `UMU_HTTP_RETRIES` | Retries for failed downloads. Default `3`; `0` for none. |
| `UMU_FOLDERS_PATH` | Base folder for umu's files (`umu/` and `Steam/compatibilitytools.d/` inside it) instead of `$XDG_DATA_HOME`. |
| `UMU_CONTAINER_NSENTER` | `1`: if the same prefix is already running, start the program inside that running container instead of a new one. |
| `UMU_ZENITY` | `1`: show download progress with zenity. (Not to be confused with `UMU_ZENITY_COMMAND` below.) |
| `UMU_LOG` | `1` or `debug`: debug output from umu-launcher. |
| `UMU_NO_RUNTIME` | Passed on unchanged; current umu-launcher no longer acts on it. |
| `https_proxy` | Proxy for downloads. |

Read for detection only: `XDG_CURRENT_DESKTOP`/`XDG_SESSION_DESKTOP`
(`gamescope` turns on gamescope handling), `container=flatpak` and
`HOST_XDG_DATA_HOME` (running as a Flatpak).

Set by umu-launcher for Proton and protonfixes (don't set them yourself):
`UMU_ID` (from `GAMEID`), `UMU_INVOCATION_ID`, `UMU_STEAM_GAME_ID` (the host's
`SteamGameId`, see below).

### Steam interface variables and their umu names

Set either name. If both are set, the Steam name wins, so a value Steam
sets is never changed. umu-launcher passes both names on with the same
value, so programs in the runtime see the same value whichever name they
read.

| umu name | Steam name | What umu-launcher does with it |
|---|---|---|
| `UMU_COMPAT_INSTALL_PATH` | `STEAM_COMPAT_INSTALL_PATH` | Game's install folder. Uses yours; defaults to the executable's folder. Made available in the container. |
| `UMU_COMPAT_LIBRARY_PATHS` | `STEAM_COMPAT_LIBRARY_PATHS` | Game library folders to make available in the container. Adds the mount point of the install folder to yours. |
| `UMU_COMPAT_MEDIA_PATH`, `UMU_COMPAT_TRANSCODED_MEDIA_PATH` | `STEAM_COMPAT_MEDIA_PATH`, `STEAM_COMPAT_TRANSCODED_MEDIA_PATH` | Passed to Proton (game video files). Under gamescope, also used to find the game's app id for gamescope. |
| `UMU_GAME_ID` | `SteamGameId` | On the host: the game id gamescope knows the game by, in Steam's format (app id × 2³²); when umu-launcher runs in a Flatpak in a gamescope session with multiple Xwaylands, it tags the game's windows with it (`STEAM_GAME`). Inside: replaced by the id from `GAMEID`. |
| `UMU_MULTIPLE_XWAYLANDS` | `STEAM_MULTIPLE_XWAYLANDS` | `1`, in a gamescope session: gamescope runs several Xwaylands, as in Steam's game mode. umu-launcher then puts the game on the right display and, when it runs in a Flatpak, tags the game's windows. |
| `UMU_FOSSILIZE_DUMP_PATH` | `STEAM_FOSSILIZE_DUMP_PATH` | Shader pipeline cache folder. Passed on; under gamescope, also used to find the app id. |
| `UMU_ZENITY_COMMAND` | `STEAM_ZENITY` | zenity program the runtime uses for its error dialogs; empty to show none. Passed to the runtime. |
| `UMU_COMPAT_CONFIG`, `UMU_COMPAT_FLAGS`, `UMU_COMPAT_FEX_CONFIG` and any other `UMU_COMPAT_<X>` | `STEAM_COMPAT_<X>` | Passed to the runtime and Proton, which read them. |
| `UMU_COMPAT_DATA_PATH` | `STEAM_COMPAT_DATA_PATH` | **Set by umu-launcher** to `WINEPREFIX`. Use `WINEPREFIX` to choose it. |
| `UMU_APP_ID` | `SteamAppId` | **Set by umu-launcher** from `GAMEID`. |
| `UMU_COMPAT_APP_ID` | `STEAM_COMPAT_APP_ID` | **Set by umu-launcher** (an id derived from the prefix). |
| `UMU_COMPAT_SHADER_PATH` | `STEAM_COMPAT_SHADER_PATH` | **Set by umu-launcher** to `$WINEPREFIX/shadercache`. |
| `UMU_COMPAT_TOOL_PATHS`, `UMU_COMPAT_MOUNTS` | `STEAM_COMPAT_TOOL_PATHS`, `STEAM_COMPAT_MOUNTS` | **Set by umu-launcher** to Proton's and the runtime's folders. |
| `UMU_COMPAT_CLIENT_INSTALL_PATH` | `STEAM_COMPAT_CLIENT_INSTALL_PATH` | **Set by umu-launcher** to empty: there is no Steam client install (Proton uses it to link Steam's files into the prefix). |
| `UMU_COMPAT_LAUNCHER_SERVICE` | `STEAM_COMPAT_LAUNCHER_SERVICE` | **Set by umu-launcher** when `UMU_CONTAINER_NSENTER=1`. |

The runtime (umu-runtime, used for Proton's Steam Linux Runtime 4) renamed
some of its own settings and accepts both names: `UMU_RUNTIME_<X>` or
`STEAM_RUNTIME_<X>` (e.g. `UMU_RUNTIME_LIBRARY_PATH`, set by umu-launcher),
and `UMU_LINUX_RUNTIME_<X>` or `STEAM_LINUX_RUNTIME_<X>` (e.g.
`UMU_LINUX_RUNTIME_VERBOSE=1`, `UMU_LINUX_RUNTIME_LOG=1`). The runtime also
applies the `UMU_COMPAT_<X>`, `UMU_APP_ID`, `UMU_GAME_ID` and
`UMU_ZENITY_COMMAND` aliases itself, so they also work for launchers that
start it without umu-launcher. (`UMU_MULTIPLE_XWAYLANDS` and
`UMU_FOSSILIZE_DUMP_PATH` only matter to umu-launcher, which reads them on
the host.)

## Reporting issues

When reporting issues for games that fail to run, be sure to attach a log with your issue report. To acquire a log from umu, add `UMU_LOG=1` to your environment variables for verbose logging. Furthermore, you can use `PROTON_LOG=1` for proton to create a verbose log in your `$HOME` directory. The log will be named `steam-<appid>.log`, where `<appid>` will be `default` if you haven't set a `GAMEID` or a number, depending on what you have set for `GAMEID`.

Do **NOT** report issues here when using compatibility tools that are **NOT** explictly supported, report them to their maintainers first. This includes non-Proton compatibility tools, as well as third-party Proton compatibility tools that are not provided through `umu-launcher`.

## Building

Building umu-launcher currently requires `bash`, `make`, and `scdoc` for distribution, as well as the following Python build tools: [build](https://github.com/pypa/build), [hatchling](https://github.com/pypa/hatch), [installer](https://github.com/pypa/installer), and [pip](https://github.com/pypa/pip).

Additionally, [cargo](https://github.com/rust-lang/cargo) will be required with the minimum MSRV being the latest stable versions of it's direct dependencies.

To build umu-launcher, clone the repository including the submodules
```shell
git clone --recurse-submodules https://github.com/Open-Wine-Components/umu-launcher

```
Then change current directory to the cloned directory

```shell
cd umu-launcher
```

To configure the installation `PREFIX` (this is not related to wine's `WINEPREFIX`) use the `configure.sh` script
```shell
./configure.sh --prefix=/usr
```
Change the `--prefix` as fit for your distribution, for example `/usr/local`, or `/app` for packaging through Flatpak.

Then run `make` to build. After a successful build the resulting files should be available in the `./builddir` directory


## Installing

To install umu-launcher run the following command after completing the steps described above
```shell
make install
```

Or if you are packaging umu-launcher
```shell
make DESTDIR=<packaging_directory> install
```

### Installing as user

Additionally, user installations are supported if desired.

First, configure the build for a user installation
```shell
./configure.sh --user-install
```

Then run `make` install
```shell
make install
```

**Note**: When installing as a user, this will place the executable `umu-run` in `$HOME/.local/bin`. You will need to add `$HOME/.local/bin` in your `$PATH` to be able to run umu-launcher this way by exporting the path in your shell's configuration, for example `$HOME/.bash_profile`
```shell
export PATH="$HOME/.local/bin:$PATH"
```

### Installing through uv
Alternatively, [uv](https://github.com/astral-sh/uv) can be used to quickly setup umu-launcher. For more detail on how this feature works, see the [documentation](https://docs.astral.sh/uv/guides/scripts/).

First, create the script within the project directory.
```shell
touch umu-run
```

Then, assuming you have `uv` installed, create the virtual environment and install the [project's dependencies](https://github.com/Open-Wine-Components/umu-launcher/blob/main/pyproject.toml).

For example
```shell
uv add --script umu-run 'python-xlib' 'urllib3' 'truststore'
```

Afterwards, run the script through `uv`
```shell
uv run umu-run -h
```

## Packaging

### Nobara
```shell
dnf install umu-launcher
```

### Arch Linux
```shell
pacman -S umu-launcher
```

### Nix

#### From nixpkgs

[Available in nixpkgs][nixos search] since 25.05. Simply add `pkgs.umu-launcher` to your configuration.

<details><summary><strong>NixOS example</strong></summary>

```nix
# configuration.nix
{pkgs, ...}: {
  environment.systemPackages = [
    pkgs.umu-launcher
  ];
}
```

</details>

<details><summary><strong>home-manager example</strong></summary>

```nix
# home.nix
{pkgs, ...}: {
  home.packages = [
    pkgs.umu-launcher
  ];
}
```

</details>

If you're using an older nixpkgs channel, such as `nixos-24.11`, you could consider [using multiple nixpkgs channels] or using our flake (see below).

[nixos search]: https://search.nixos.org/packages?channel=unstable&type=packages&query=umu-launcher&show=umu-launcher
[using multiple nixpkgs channels]: https://wiki.nixos.org/wiki/Flakes#Importing_packages_from_multiple_nixpkgs_branches

#### From our flake

> [!NOTE]
> If there is any problem with the flake, please [open a bug report] and tag at lease one of the maintainers: \
> @beh-10257, @MattSturgeon, & @LovingMelody

[open a bug report]: https://github.com/Open-Wine-Components/umu-launcher/issues/new

If the version in nixpkgs is not up-to-date enough for you, the latest git snapshot can be installed using the flake in this repo.

<details><summary><strong>Example flake</strong> (NixOS)</summary>

```nix
# flake.nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    umu.url = "github:Open-Wine-Components/umu-launcher?dir=packaging/nix";
    umu.inputs.nixpkgs.follows = "nixpkgs";
  };
  outputs = {nixpkgs, ...} @ inputs: {
    nixosConfigurations.desktop = nixpkgs.lib.nixosSystem {
      # Pass `inputs` to the nixos configuration,
      # allowing it to be used as a module arg
      specialArgs = {inherit inputs;};
      modules = [./configuration.nix];
    };
  };
}
```

```nix
# configuration.nix
{
  inputs,
  pkgs,
  ...
}: let
  # Get `system` from `pkgs`
  inherit (pkgs.stdenv.hostPlatform) system;
in {
  environment.systemPackages = [
    # Install the `default` package from the umu input
    inputs.umu.packages.${system}.default;
  ];
}
```

</details>

<details><summary><strong>Example flake</strong> (using overlays)</summary>

If you pass your flake inputs to `specialArgs`, you can apply the overlay within your `configuration.nix`:

```nix
# flake.nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    umu.url = "github:Open-Wine-Components/umu-launcher?dir=packaging/nix";
    umu.inputs.nixpkgs.follows = "nixpkgs";
  };
  outputs = {nixpkgs, ...} @ inputs: {
    nixosConfigurations.desktop = nixpkgs.lib.nixosSystem {
      # Pass `inputs` to the nixos configuration,
      # allowing it to be used as a module arg
      specialArgs = {inherit inputs;};
      modules = [./configuration.nix];
    };
  };
}
```

```nix
# configuration.nix
{
  inputs,
  pkgs,
  ...
}: {
  nixpkgs.overlays = [
    inputs.umu.overlays.default
  ];
  environment.systemPackages = [
    pkgs.umu-launcher
  ];
}
```

Alternatively, you can avoid `specialArgs` by applying the overlay directly within `flake.nix`:

```nix
# flake.nix
{
  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    umu.url = "github:Open-Wine-Components/umu-launcher?dir=packaging/nix";
    umu.inputs.nixpkgs.follows = "nixpkgs";
  };
  outputs = {nixpkgs, ...} @ inputs: {
    nixosConfigurations.desktop = nixpkgs.lib.nixosSystem {
      modules = [
        ./configuration.nix
        {
          # Use the umu overlay
          nixpkgs.overlays = [inputs.umu.overlays.default];
        }
      ];
    };
  };
}
```

```nix
# configuration.nix
{pkgs, ...}: {
  environment.systemPackages = [
    pkgs.umu-launcher
  ];
}
```

</details>

#### Nix package overrides

You can view the [`nixpkgs` source code] to see the package args that can be overridden.
Currently, they include:

- `extraPkgs` allows adding extra packages to the FHS environment (default `pkgs: []`)
- `extraLibraries` allows adding extra library packages to the FHS environment (default `pkgs: []`)
- `withMultiArch` whether to add 32-bit libraries to the FHS environment (default `true`)

[`nixpkgs` source code]: https://github.com/NixOS/nixpkgs/blob/nixos-unstable/pkgs/by-name/um/umu-launcher/package.nix

If you're using our flake, you can also configure the following optional dependencies:

- `withTruststore` adds dependencies that allow using the system trust store (default `true`)
- `withDeltaUpdates` adds dependencies that enable "delta updates" to Proton builds (default `true`)

<details><summary><strong>Example override</strong></summary>

```nix
environment.systemPackages = [
  (inputs.umu.packages.${system}.default.override {
    withTruststore = false;
    withDeltaUpdates = false;
  })
];
```

</details>

> [!NOTE]
> If you're using our flake in an unconventional way, you may also need to provide a `lastModifiedDate`. E.g. if you're fetching our repo manually, _without_ using nix flakes.
>
> This is a date-string formatted as `"YYYYMMDDhhmmss"`, representing when umu was last modified.
>
> By default, we set `lastModifiedDate` to our flake's `sourceInfo.lastModifiedDate`. Typically, this should be the commit date.

## Contributing

Contributions are welcome and appreciated. To get started, install [ruff](https://github.com/astral-sh/ruff) from your distribution and enable [ruff server](https://github.com/astral-sh/ruff/blob/main/crates/ruff_server/README.md) in your editor.

# README notes from Valve's steam-runtime-tools

Steam Linux Runtime 3.0 (sniper)
================================

This container-based release of the Steam Runtime is used for native Linux games, and for Proton 8.0+.

See [container-runtime](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/main/docs/container-runtime.md) for details and the [steamrt wiki](https://gitlab.steamos.cloud/steamrt/steamrt/-/wikis/home) for a list of container-based runtimes.

Release notes
-------------

<https://gitlab.steamos.cloud/steamrt/steamrt/-/wikis/Sniper-release-notes>

Known issues
------------

<https://github.com/ValveSoftware/steam-runtime/blob/master/doc/steamlinuxruntime-known-issues.md>

Reporting bugs
--------------

<https://github.com/ValveSoftware/steam-runtime/blob/master/doc/reporting-steamlinuxruntime-bugs.md>

Development and debugging
--------------

The runtime's behaviour can be changed by running the Steam client with environment variables set.

`STEAM_LINUX_RUNTIME_LOG=1` will enable logging. Log files appear in `SteamLinuxRuntime_sniper/var/slr-*.log`, with filenames containing the app ID. `slr-latest.log` is a symbolic link to whichever one was created most recently.

`STEAM_LINUX_RUNTIME_VERBOSE=1` produces more detailed log output, either to a log file (if `STEAM_LINUX_RUNTIME_LOG=1` is also used) or to the same place as `steam` output (otherwise).

`PRESSURE_VESSEL_SHELL=instead` runs an interactive shell in the container instead of running the game.

Please see [distribution assumptions](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/main/docs/distro-assumptions.md) for details of assumptions made about the host operating system, and some advice on debugging the container runtime on new Linux distributions.

Game developers who are interested in targeting this environment should check the [SDK documentation](https://gitlab.steamos.cloud/steamrt/sniper/sdk) and [general information for game developers](https://gitlab.steamos.cloud/steamrt/steam-runtime-tools/-/blob/main/docs/slr-for-game-developers.md).

Licensing and copyright
--------------

The Steam Runtime contains many third-party software packages under various open-source licenses.

For full source code, please see the [version-numbered subdirectory](https://repo.steampowered.com/steamrt-images-sniper/snapshots) corresponding to the version numbers listed in `VERSIONS.txt`.
