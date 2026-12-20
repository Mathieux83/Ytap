# Ytap

Ytap is a cross-platform terminal application for searching YouTube and playing
audio with mpv or VLC. It supports Linux and Windows. `fzf` is optional; without
it, Ytap uses numbered menus.

Features:

- Search YouTube videos and playlists from the terminal and play audio only.
- Silent, windowless playback: no player window ever opens, everything is
  displayed and controlled in the terminal (progress bar, pause, seek, volume).
- Works with mpv or VLC, with automatic fallback between them when the
  player choice is not forced.
- Ctrl+C quits Ytap from anywhere — menus, prompts and playback — with
  exit code 130.

## Screenshots

### Main menu

![Ytap main menu](https://raw.githubusercontent.com/Mathieux83/Ytap/main/Docs/Screenshots/Menu.png)

### Search results

![Ytap search results](https://raw.githubusercontent.com/Mathieux83/Ytap/main/Docs/Screenshots/Result.png)

### Now playing

![Ytap player with progress bar](https://raw.githubusercontent.com/Mathieux83/Ytap/main/Docs/Screenshots/Now_Playing.png)

## Prerequisites

### Linux

Install Python 3.11–3.15 (with pip) — the versions tested in CI on Linux
and Windows; newer Python versions are not yet tested — and either mpv or
VLC using your distribution's package manager. For example:

```bash
# Arch Linux
sudo pacman -S python python-pip mpv

# Debian / Ubuntu
sudo apt install python3 python3-pip mpv

# Fedora
sudo dnf install python3-pip mpv
```

VLC can be installed instead of mpv. Install `fzf` if you want its interactive
selection interface; it is not required.

### Windows

Install Python 3.11–3.15 (with pip) — the versions tested in CI on Linux
and Windows; newer Python versions are not yet tested. Install either mpv
or VLC separately.
mpv's executable must be on `PATH`. VLC is detected automatically in the
standard installation folders (`Program Files\VideoLAN\VLC`), so it does not
need to be on `PATH`; for VLC installed in a non-standard location, set
`YTAP_VLC_PATH` to the executable path (if that path is invalid, Ytap falls
back to searching `PATH` and the standard folders).

## Install

After installing the prerequisites, install Ytap from PyPI with pip — the
command is the same on Linux and Windows:

```console
pip install ytap
```

Alternatively, for an isolated installation with
[pipx](https://pipx.pypa.io/) or [uv](https://docs.astral.sh/uv/):

```console
pipx install ytap
# or
uv tool install ytap
```

Once installed, `ytap` is available as a terminal command. If the command is
not found after installing with pipx, run `pipx ensurepath` and restart the
terminal. As a fallback, `python -m ytap` runs the same command (for example
when a pip installation put `ytap.exe` in a Scripts directory that is not on
`PATH`).

### Optional: `install.sh` (Debian/Ubuntu)

The repository's `install.sh` is a small helper for Debian/Ubuntu users
who want the pipx route. It runs `sudo apt-get update`, installs `pipx`
and `mpv` with `sudo apt-get install -y pipx mpv`, runs `pipx
ensurepath`, and then `pipx install ytap` (the published PyPI release).
It does not install VLC or `fzf`, and it needs `sudo` and network
access — read the script before running it. On other systems, follow
the prerequisites above and install with `pip install ytap`.

## First use

Ytap uses a YouTube Data API v3 key. You need to create your own key in the
Google Cloud Console before using Ytap.

### Create a YouTube Data API v3 key

1. Go to the [Google Cloud Console](https://console.cloud.google.com/) and sign
   in with your Google account.
2. Create a new project (or select an existing one) from the project selector at
   the top of the page.
3. In the sidebar, open **APIs & Services > Library**, search for
   **YouTube Data API v3**, open it and click **Enable**.
4. Open **APIs & Services > Credentials**, click **Create credentials** and
   choose **API key**.
5. Copy the generated key. Optionally, click **Edit API key** to restrict it:
   under **API restrictions**, select **Restrict key** and enable only
   **YouTube Data API v3** (this limits the damage if the key ever leaks).

Then save the key through the interactive prompt:

```console
ytap configure
ytap
```

### API key storage and automatic migration

Running `ytap configure` saves your API key in the system keyring when a
usable backend is available — Windows Credential Manager on Windows and
Secret Service on Linux, depending on the backend the `keyring` library
selects (its macOS backend is the Keychain; Ytap itself supports Linux
and Windows). You do not need to configure an environment variable, and
`ytap configure` tells you where the key was saved.

If no usable keyring backend is available (for example a headless system
or a locked keyring), Ytap falls back to a plain-text `API_KEY` file in
your operating system's user configuration directory, located using
`platformdirs`. On Linux, this file uses owner-only permissions (`600`).

For existing installations, Ytap automatically attempts to migrate the
legacy plain-text file to the system keyring when it next loads the saved
key and finds the file (with no `YTAP_API_KEY` set and no keyring key
already present). You do not need to run `ytap configure` again. An
existing keyring key is never overwritten from the legacy file.

The legacy file is removed only after Ytap reads back the same key from
the keyring — both for automatic migration and when saving with `ytap
configure`. If the read-back does not match, the file is kept so you can
continue using Ytap, and keyring storage is not claimed. If file removal
itself fails, a plain-text copy may remain.

Alternatively, set `YTAP_API_KEY` in your environment. It takes precedence
over saved credentials and is never copied into the keyring or the file.
While this variable is set, migration of the legacy file is skipped.

Set `YTAP_CONFIG_DIR` to relocate Ytap's configuration directory — the
folder holding the fallback `API_KEY` file — for example for a portable
installation or separate profiles. It is read at startup; when it is unset
or empty, Ytap uses the per-user configuration directory located with
`platformdirs` (the XDG configuration directory on Linux, `%LOCALAPPDATA%`
on Windows). The system keyring location is not affected.

> **Security:** fallback storage is plain text, including on Windows.
> Protect your configuration directory and never commit it to a repository.
> System keyring protection depends on the selected backend and does not
> protect against all software running under your account.

## Direct CLI usage

You can bypass the interactive menus and search/play directly from the command
line:

```console
# Search for a video and play the first result
ytap --query "never gonna give you up"

# Play a playlist immediately
ytap --playlist PLxxxxxxxxxxxxxxxx

# Force a specific player
ytap --query "song name" --player mpv
ytap --query "song name" --player vlc

# Loop the current track or playlist indefinitely
ytap --query "song name" --loop
ytap --playlist PLxxxxxxxxxxxxxxxx --loop

# Combine options
ytap --query "song name" --player vlc --loop
```

Run `ytap --help` for the full list of options, and `ytap --version` to print
the installed version.

Notes on the direct CLI mode:

- `--query` searches YouTube and plays the first result; a search returns up
  to 20 results.
- `--playlist` takes a bare playlist ID (`PL...`), not a full YouTube URL.
  Playlists are fetched page by page (50 tracks per page) up to a cap of
  500 tracks: if a playlist has more than 500 tracks, Ytap warns and
  plays only the first 500. Fetching also stops safely if YouTube
  repeats a page token or a page makes no progress.
- `--loop` also applies to tracks picked from the interactive menu when Ytap
  is started with it (`ytap --loop`).
- In `--query`/`--playlist` mode there is no menu behind the playback, so
  pressing `q` during playback ends the program instead of returning to a
  menu.
- Exit codes in direct mode: 0 on success (or a deliberate no-op such as
  `--help`/`--version`); 1 on a handled failure (no API key configured,
  an API error such as an invalid key or exceeded quota, or playback
  that could not start — the message is printed, and scripts can detect
  the failure from the code); 2 on command-line argument errors
  (argparse); 130 when interrupted with Ctrl+C or end of input. In the interactive menu,
  a handled failure prints its message and returns to the menu instead
  of ending the session; Ctrl+C still quits the whole application.

## Playback controls

Playback is silent and fully terminal-based with both players: mpv is driven
through its JSON IPC and VLC through its HTTP interface, so no player window
or console ever opens. On Windows VLC is tried first, elsewhere mpv first;
if the first player is unavailable or fails to start, Ytap falls back to
the other. When several mpv binaries are on `PATH`, each is tried until one
answers its IPC interface. Set `YTAP_PLAYER=mpv` or `YTAP_PLAYER=vlc` to
force one player.

If VLC starts but its HTTP control interface cannot be established, Ytap
stops that VLC process and, when the player choice is automatic, falls
back to mpv when available, so playback stays controlled from the
terminal. A forced player is never silently replaced: with `--player vlc`
(or `YTAP_PLAYER=vlc`), Ytap reports the failure instead of switching to
mpv. If no controlled player can be established, Ytap reports the failure
rather than playing without controls.

Ytap shows the progress bar and handles these keys during playback:

| Key | Action |
| --- | --- |
| Space / p | Pause or resume |
| q | Stop and back to the menu |
| Left / Right | Seek -5s / +5s |
| Down / Up | Seek -60s / +60s |
| 9 / 0 | Volume down / up |
| m | Mute |
| Ctrl+C | Quit Ytap (exit code 130) |

Ctrl+C also quits from the menus and prompts (including inside `fzf` — also
in the fzf search prompt); pressing Esc inside `fzf` quits the application
too. Use `q` during playback to return to the menu instead (in
`--query`/`--playlist` mode, `q` ends the program, as there is no menu to
return to). The in-app Help screen (menu option 3) lists the same controls.

## Update and uninstall

```console
pip install --upgrade ytap
pip uninstall ytap
```

With pipx, use `pipx upgrade ytap` and `pipx uninstall ytap`; with uv,
`uv tool upgrade ytap` and `uv tool uninstall ytap`.
Keep Ytap up to date: it relies on yt-dlp, and YouTube changes often break
older versions.

## Development

Install from a clone in editable mode with the dev extras, then run the
lint/format checks and the test suite (see
[CONTRIBUTING.md](CONTRIBUTING.md) for the full guide):

```console
python -m venv .venv
# Linux:
source .venv/bin/activate
# Windows PowerShell:
# .venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m ruff check ytap/ tests/
python -m ruff format --check ytap/ tests/
python -m unittest discover -s tests -v
```

Run all three checks before opening a pull request.

On other Linux distributions, install Python, pip, Git, and mpv or VLC using the
distribution's package manager, then use a virtual environment as above. Ytap's
Python package does not install the external audio player.

The automated tests cover packaging commands, configuration, simulated YouTube
API responses, and missing optional programs on Linux and Windows. Audio playback
itself should also be checked manually with the chosen player.
