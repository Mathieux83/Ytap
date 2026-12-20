import argparse
from getpass import getpass

from . import __version__
from .config import load_api_key, save_api_key
from .utils import (
    SUPPORTED_PLAYERS,
    InputTimeout,
    get_search_query,
    play_audio,
    play_playlist,
    search_youtube,
    select_option,
    show_help,
    show_menu,
)


def _configure():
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
        return

    if storage == "keyring":
        print("API key saved in the system keyring.")
    else:
        print(
            "Warning: the system keyring is unavailable. "
            "The API key was saved in a plain-text configuration file."
        )


def _announce_and_play(video_id, title, loop=False, player=None):
    """Announce *title* and play it with the chosen player.

    Single entry point for starting a track, used by the menu and
    by --query, so both paths announce and play identically.
    """
    print(f"Now Playing: {title}")
    play_audio(video_id, title, loop=loop, player=player)


def _select_from_results(results, prompt):
    """Offer *results* ((id, title) pairs); return the chosen pair.

    Returns (None, None) when the user selects nothing.
    """
    options = "\n".join(f"{title} ({identifier})" for identifier, title in results)
    try:
        selected_id = select_option(options, prompt)
    except InputTimeout:
        # Idle selection prompt (fzf path): no selection, back to
        # the menu — same as the numbered path timing out.
        return None, None
    if not selected_id:
        return None, None
    title = next(title for identifier, title in results if identifier == selected_id)
    return selected_id, title


def _run_player(loop=False, player=None):
    while True:
        selected_option = show_menu()

        if selected_option == "1":
            while True:
                query = get_search_query()
                if query:
                    results = search_youtube(query, search_type="video")
                    if results:
                        video_id, title = _select_from_results(results, "Select a video: ")
                        if video_id:
                            _announce_and_play(video_id, title, loop=loop, player=player)
                    else:
                        print("No videos found for the query.")
                        break
                else:
                    print("No query entered.")
                    break

        elif selected_option == "2":
            query = get_search_query()
            if query:
                results = search_youtube(query, search_type="playlist")
                if results:
                    playlist_id, _title = _select_from_results(results, "Select a playlist: ")
                    if playlist_id:
                        play_playlist(playlist_id, loop=loop, player=player)
                    else:
                        print("No playlist selected.")
                else:
                    print("No playlists found for the query.")
            else:
                print("No query entered.")

        elif selected_option == "3":
            show_help()
        elif selected_option == "4":
            print("Exiting the application...")
            break
        else:
            print("Invalid option. Please try again.")


def _build_parser():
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


def main(argv=None):
    args = _build_parser().parse_args(argv)

    try:
        if args.command == "configure":
            _configure()
            return
        if not load_api_key():
            print("No YouTube API key configured. Run 'ytap configure' to set it up.")
            return
        if args.query:
            results = search_youtube(args.query, search_type="video")
            if results:
                video_id, title = results[0]
                _announce_and_play(video_id, title, loop=args.loop, player=args.player)
            else:
                print("No videos found for the query.")
            return
        if args.playlist:
            play_playlist(args.playlist, loop=args.loop, confirm=False, player=args.player)
            return
        _run_player(loop=args.loop, player=args.player)
    except (KeyboardInterrupt, EOFError):
        print("\nExiting the application...")


if __name__ == "__main__":
    main()
