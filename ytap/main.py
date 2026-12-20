import argparse
import sys
from collections.abc import Callable, Sequence
from getpass import getpass
from typing import TypeVar

from . import __version__
from .catalogue import (
    PlaylistRef,
    Track,
    YtapApiError,
    search_playlists,
    search_videos,
)
from .config import load_api_key, save_api_key
from .utils import (
    SUPPORTED_PLAYERS,
    InputTimeout,
    get_search_query,
    play_audio,
    play_playlist,
    select_option,
    show_help,
    show_menu,
)

_T = TypeVar("_T")

# Exit-status contract (see main()):
#   0   success, or a deliberate no-op (menu exit, declined confirm)
#   1   handled operational failure in a direct mode (no API key,
#       API failure, no player, playback failure); "no results" is
#       a successful search and returns 0
#   2   argparse usage error (argparse raises SystemExit itself)
#   130 KeyboardInterrupt or EOFError (Ctrl+C / Ctrl+D)
EXIT_OK = 0
EXIT_FAILURE = 1
EXIT_INTERRUPTED = 130

NO_VIDEOS_MESSAGE = "No videos found for the query."


def _configure() -> bool:
    """Save the API key; True when stored, False on handled failure."""
    print(
        "Paste your YouTube Data API v3 key below. If you do not have one, you can create it at https://console.developers.google.com/apis/credentials."
    )
    print(
        "The pasted key will not display on the screen for security reasons. Please ensure you copy it correctly."
    )
    api_key = getpass("YouTube Data API v3 key: ")
    try:
        storage = save_api_key(api_key)
    except (OSError, ValueError) as error:
        print(f"Could not save the API key: {error}")
        return False

    if storage == "keyring":
        print("API key saved in the system keyring.")
    else:
        print(
            "Warning: the system keyring is unavailable. "
            "The API key was saved in a plain-text configuration file."
        )
    return True


def _announce_and_play(track: Track, loop: bool = False, player: str | None = None) -> bool:
    """Announce *track* and play it; True when playback succeeded.

    Single entry point for starting a track, used by the menu and
    by --query, so both paths announce and play identically.
    """
    print(f"Now Playing: {track.title}")
    return bool(play_audio(track.video_id, track.title, loop=loop, player=player))


def _search(search: Callable[[str], list[_T]], query: str) -> tuple[list[_T], bool]:
    """Search via the catalogue seam; return (results, failed).

    Seam contract: the catalogue search functions return a list of
    Track/PlaylistRef values on success, where an empty list means
    "no results", and raise YtapApiError on every failure (its
    str() is sanitized and printable; the seam itself prints
    nothing). Any other exception from the seam is reported with a
    fixed message so an unexpected error string can never leak
    request details.
    """
    try:
        results = search(query)
    except EOFError:
        raise
    except YtapApiError as error:
        print(str(error))
        return [], True
    except Exception:
        print("YouTube API request failed.")
        return [], True
    return list(results), False


def _play_playlist(
    playlist_id: str, loop: bool = False, confirm: bool = True, player: str | None = None
) -> bool:
    """Play a playlist via the seam; True on success or no-op.

    Seam contract: play_playlist raises YtapApiError when no track
    is recoverable, returns False for partial playback (a later
    page failed), and True when the playlist played completely,
    was empty, hit the track cap, or the user declined.
    """
    try:
        played = play_playlist(playlist_id, loop=loop, confirm=confirm, player=player)
    except EOFError:
        raise
    except YtapApiError as error:
        print(str(error))
        return False
    except Exception:
        print("YouTube API request failed.")
        return False
    return bool(played)


def _select_entry(
    results: Sequence[_T],
    prompt: str,
    identifier: Callable[[_T], str],
    title: Callable[[_T], str],
) -> _T | None:
    """Offer *results*; return the chosen entry, or None.

    The selector returns an ID string; the entry is recovered by
    dict lookup (first match wins, as the old linear scan did).
    An ID that is not in the results (stale fzf line, duplicate
    titles) selects nothing instead of crashing.
    """
    options = "\n".join(f"{title(entry)} ({identifier(entry)})" for entry in results)
    try:
        selected_id = select_option(options, prompt)
    except InputTimeout:
        # Idle selection prompt (fzf path): no selection, back to
        # the menu — same as the numbered path timing out.
        return None
    if not selected_id:
        return None
    by_id: dict[str, _T] = {}
    for entry in results:
        by_id.setdefault(identifier(entry), entry)
    return by_id.get(selected_id)


def _select_track(results: Sequence[Track], prompt: str) -> Track | None:
    """Offer *results*; return the chosen Track, or None."""
    return _select_entry(results, prompt, lambda track: track.video_id, lambda t: t.title)


def _select_playlist(results: Sequence[PlaylistRef], prompt: str) -> PlaylistRef | None:
    """Offer *results*; return the chosen PlaylistRef, or None."""
    return _select_entry(results, prompt, lambda ref: ref.playlist_id, lambda ref: ref.title)


def _run_video_search(loop: bool = False, player: str | None = None) -> None:
    """Video search submenu: search, select, play, then search again."""
    while True:
        query = get_search_query()
        if not query:
            print("No query entered.")
            return
        results, failed = _search(search_videos, query)
        if failed:
            return
        if not results:
            print(NO_VIDEOS_MESSAGE)
            return
        track = _select_track(results, "Select a video: ")
        if track is not None:
            _announce_and_play(track, loop=loop, player=player)


def _run_playlist_search(loop: bool = False, player: str | None = None) -> None:
    """Playlist search submenu: search, select, play the playlist."""
    query = get_search_query()
    if not query:
        print("No query entered.")
        return
    results, failed = _search(search_playlists, query)
    if failed:
        return
    if not results:
        print("No playlists found for the query.")
        return
    playlist = _select_playlist(results, "Select a playlist: ")
    if playlist is not None:
        _play_playlist(playlist.playlist_id, loop=loop, player=player)
    else:
        print("No playlist selected.")


def _run_player(loop: bool = False, player: str | None = None) -> int:
    """Interactive menu loop; returns EXIT_OK on a clean exit.

    Handled failures (API failure, no results, playback failure)
    print their message and return to the menu; only
    KeyboardInterrupt/EOFError leave the loop, through main().
    """
    while True:
        selected_option = show_menu()

        if selected_option == "1":
            _run_video_search(loop=loop, player=player)
        elif selected_option == "2":
            _run_playlist_search(loop=loop, player=player)

        elif selected_option == "3":
            show_help()
        elif selected_option == "4":
            print("Exiting the application...")
            return EXIT_OK
        else:
            print("Invalid option. Please try again.")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ytap", description="Search YouTube and play audio.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("command", nargs="?", choices=("configure",))
    play_target = parser.add_mutually_exclusive_group()
    play_target.add_argument(
        "--query",
        metavar="QUERY",
        help="Search for a video and play the first result immediately.",
    )
    play_target.add_argument(
        "--playlist",
        metavar="PLAYLIST_ID",
        help="Play a YouTube playlist immediately.",
    )
    parser.add_argument(
        "--player",
        choices=SUPPORTED_PLAYERS,
        help="Force a specific player (mpv or vlc).",
    )
    parser.add_argument(
        "--loop",
        action="store_true",
        help="Loop the current track or playlist indefinitely.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run Ytap and return its exit status (see EXIT_* constants).

    Direct modes (--query, --playlist, configure, missing key)
    return EXIT_FAILURE for every handled operational failure, so
    scripts can detect it. The interactive menu returns EXIT_OK
    when the user exits it; failures inside the menu return to the
    menu instead. KeyboardInterrupt and EOFError return
    EXIT_INTERRUPTED (130) in every mode. The console entry point
    and `python -m ytap` propagate this return value as the
    process exit code.
    """
    args = _build_parser().parse_args(argv)

    try:
        if args.command == "configure":
            return EXIT_OK if _configure() else EXIT_FAILURE
        if not load_api_key():
            print("No YouTube API key configured. Run 'ytap configure' to set it up.")
            return EXIT_FAILURE
        if args.query:
            results, failed = _search(search_videos, args.query)
            if failed:
                return EXIT_FAILURE
            if not results:
                # No results is a successful search, not a failure.
                print(NO_VIDEOS_MESSAGE)
                return EXIT_OK
            played = _announce_and_play(results[0], loop=args.loop, player=args.player)
            return EXIT_OK if played else EXIT_FAILURE
        if args.playlist:
            played = _play_playlist(
                args.playlist, loop=args.loop, confirm=False, player=args.player
            )
            return EXIT_OK if played else EXIT_FAILURE
        return _run_player(loop=args.loop, player=args.player)
    except (KeyboardInterrupt, EOFError):
        print("\nExiting the application...")
        return EXIT_INTERRUPTED


if __name__ == "__main__":
    sys.exit(main())
