import os
import sys

from platformdirs import user_config_path

try:
    import keyring
except ImportError:  # keyring is optional at runtime; the file fallback still works
    keyring = None

CONFIG_DIR = user_config_path("ytap", appauthor=False)
API_KEY_FILE = CONFIG_DIR / "API_KEY"
KEYRING_SERVICE = "ytap"
KEYRING_USERNAME = "youtube-api-key"


def _keyring_load():
    if keyring is None:
        return ""
    try:
        return (keyring.get_password(KEYRING_SERVICE, KEYRING_USERNAME) or "").strip()
    except Exception:
        # No usable backend (headless Linux, locked keyring, ...): use the file.
        return ""


def _keyring_save(key):
    if keyring is None:
        return False
    try:
        keyring.set_password(KEYRING_SERVICE, KEYRING_USERNAME, key)
    except Exception:
        return False
    return True


def _migrate_file_to_keyring(key):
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


def load_api_key():
    key = os.environ.get("YTAP_API_KEY", "").strip()
    if key:
        return key
    key = _keyring_load()
    if key:
        return key
    if API_KEY_FILE.is_file():
        key = API_KEY_FILE.read_text(encoding="utf-8").strip()
        if key:
            _migrate_file_to_keyring(key)
        return key
    return ""


def save_api_key(key):
    """Save the key in the system keyring, or in a private file as a fallback.

    Returns "keyring" or "file" to tell where the key was stored.
    """
    key = key.strip()
    if not key:
        raise ValueError("The API key cannot be empty.")

    if _keyring_save(key):
        # Remove any older plain-text copy so the key is stored in one place.
        try:
            API_KEY_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        return "keyring"

    API_KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    API_KEY_FILE.write_text(f"{key}\n", encoding="utf-8")
    if os.name != "nt":
        API_KEY_FILE.chmod(0o600)
    return "file"
