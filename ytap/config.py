import os
import sys
from pathlib import Path
from types import ModuleType

from platformdirs import user_config_path

keyring: ModuleType | None
try:
    import keyring
except ImportError:  # keyring is optional at runtime; the file fallback still works
    keyring = None

# YTAP_CONFIG_DIR relocates the config directory on every platform
# (portable installs, separate profiles, tests). It is resolved once
# at import: a fresh process (for example `python -m ytap`) picks up
# the value from its environment. When the variable is unset or
# empty, platformdirs picks the per-user config directory as before
# (XDG on Linux, %LOCALAPPDATA% on Windows — where XDG_CONFIG_HOME
# alone would be ignored).
_config_override = os.environ.get("YTAP_CONFIG_DIR", "").strip()
CONFIG_DIR = (
    Path(_config_override).expanduser().absolute()
    if _config_override
    else user_config_path("ytap", appauthor=False)
)
API_KEY_FILE = CONFIG_DIR / "API_KEY"
KEYRING_SERVICE = "ytap"
KEYRING_USERNAME = "youtube-api-key"


def _keyring_load() -> str:
    if keyring is None:
        return ""
    try:
        return (keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME) or "").strip()
    except Exception:
        # No usable backend (headless Linux, locked keyring, ...): use the file.
        return ""


def _keyring_save(key: str) -> bool:
    if keyring is None:
        return False
    try:
        keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, key)
    except Exception:
        return False
    return True


def _migrate_file_to_keyring(key: str) -> None:
    """Move a legacy plain-text key into the keyring, if possible."""
    if not _keyring_save(key):
        return
    if _keyring_load() != key:  # verify before deleting anything
        return
    try:
        API_KEY_FILE.unlink(missing_ok=True)
    except OSError:
        return
    print("Migrated API key from plain-text file to system keyring.", file=sys.stderr)


def _remove_legacy_file_if_duplicate(key: str) -> None:
    """Remove the legacy file only when it holds exactly *key*."""
    try:
        if API_KEY_FILE.is_file() and API_KEY_FILE.read_text(encoding="utf-8").strip() == key:
            API_KEY_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def load_api_key() -> str:
    key = os.environ.get("YTAP_API_KEY", "").strip()
    if key:
        return key
    key = _keyring_load()
    if key:
        _remove_legacy_file_if_duplicate(key)
        return key
    if API_KEY_FILE.is_file():
        key = API_KEY_FILE.read_text(encoding="utf-8").strip()
        if key:
            _migrate_file_to_keyring(key)
        return key
    return ""


def save_api_key(key: str) -> str:
    """Save the key in the system keyring, or in a private file as a fallback.

    Returns "keyring" or "file" to tell where the key was stored.
    """
    key = key.strip()
    if not key:
        raise ValueError("The API key cannot be empty.")

    _keyring_save(key)
    readback = _keyring_load()
    if readback and readback != key:
        # The keyring holds a different key (the write was lost or
        # refused): it would shadow any file fallback on load, so
        # claiming success would lie. Report the failure and leave
        # everything untouched.
        raise OSError(
            "the system keyring did not store the new API key "
            "(read-back mismatch); the previously stored key is "
            "still in effect"
        )
    if readback == key:
        # The read-back matches, so the keyring really holds the
        # key: remove any older plain-text copy to keep it in
        # one place.
        try:
            API_KEY_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        return "keyring"
    # Empty read-back: the keyring stored nothing, so the file
    # fallback below is the effective storage.

    API_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    API_KEY_FILE.write_text(f"{key}\n", encoding="utf-8")
    if os.name != "nt":
        API_KEY_FILE.chmod(0o600)
    return "file"
