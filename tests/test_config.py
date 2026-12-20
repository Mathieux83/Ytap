import importlib
import os
import tempfile
import unittest
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from ytap import config


class FakeKeyring:
    def __init__(self, value=None, fail=False):
        self.value = value
        self.fail = fail

    def get_password(self, service, username):
        if self.fail:
            raise RuntimeError("no backend")
        return self.value

    def set_password(self, service, username, password):
        if self.fail:
            raise RuntimeError("no backend")
        self.value = password


class ConfigTests(unittest.TestCase):
    def test_environment_key_takes_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text("file-key", encoding="utf-8")
            with (
                patch.dict(os.environ, {"YTAP_API_KEY": " environment-key "}),
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", FakeKeyring("keyring-key")),
            ):
                self.assertEqual(config.load_api_key(), "environment-key")

    def test_keyring_key_takes_precedence_over_file(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text("file-key", encoding="utf-8")
            with (
                patch.dict(os.environ, {"YTAP_API_KEY": ""}),
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", FakeKeyring(" keyring-key ")),
            ):
                self.assertEqual(config.load_api_key(), "keyring-key")

    def test_key_loads_from_platform_config_file(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text(" saved-key \n", encoding="utf-8")
            with (
                patch.dict(os.environ, {"YTAP_API_KEY": ""}),
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", FakeKeyring(fail=True)),
            ):
                self.assertEqual(config.load_api_key(), "saved-key")

    def test_save_uses_keyring_and_removes_old_file(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text("old-key\n", encoding="utf-8")
            fake = FakeKeyring()
            with (
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", fake),
            ):
                self.assertEqual(config.save_api_key(" api-key "), "keyring")
                self.assertEqual(fake.value, "api-key")
                self.assertFalse(key_file.exists())

    def test_save_falls_back_to_file_and_rejects_empty_value(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "config" / "API_KEY"
            with (
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", FakeKeyring(fail=True)),
            ):
                self.assertEqual(config.save_api_key(" api-key "), "file")
                self.assertEqual(key_file.read_text(encoding="utf-8"), "api-key\n")
                with self.assertRaises(ValueError):
                    config.save_api_key(" ")

    def test_save_without_keyring_module_uses_file(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            with (
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", None),
            ):
                self.assertEqual(config.save_api_key("api-key"), "file")

    def test_legacy_file_is_migrated_to_keyring(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text(" legacy-key \n", encoding="utf-8")
            fake = FakeKeyring()
            with (
                patch.dict(os.environ, {"YTAP_API_KEY": ""}),
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", fake),
                patch("sys.stderr", new_callable=StringIO),
            ):
                self.assertEqual(config.load_api_key(), "legacy-key")
                self.assertEqual(fake.value, "legacy-key")
                self.assertFalse(key_file.exists())

    def test_legacy_file_is_kept_when_keyring_is_unavailable(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text("legacy-key\n", encoding="utf-8")
            with (
                patch.dict(os.environ, {"YTAP_API_KEY": ""}),
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", FakeKeyring(fail=True)),
            ):
                self.assertEqual(config.load_api_key(), "legacy-key")
                self.assertTrue(key_file.exists())

    def test_legacy_file_is_kept_when_keyring_readback_differs(self):
        class WriteOnlyKeyring(FakeKeyring):
            def get_password(self, service, username):
                return None

        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text("legacy-key\n", encoding="utf-8")
            with (
                patch.dict(os.environ, {"YTAP_API_KEY": ""}),
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", WriteOnlyKeyring()),
            ):
                self.assertEqual(config.load_api_key(), "legacy-key")
                self.assertTrue(key_file.exists())

    def test_save_falls_back_to_file_when_keyring_readback_differs(self):
        class WriteOnlyKeyring(FakeKeyring):
            def get_password(self, service, username):
                return None

        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text("old-key\n", encoding="utf-8")
            with (
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", WriteOnlyKeyring()),
            ):
                self.assertEqual(config.save_api_key("new-key"), "file")
                self.assertEqual(key_file.read_text(encoding="utf-8"), "new-key\n")

    def test_save_reports_failure_when_keyring_keeps_stale_key(self):
        class StaleKeyring(FakeKeyring):
            def set_password(self, service, username, password):
                pass  # write silently lost; old value remains

        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text("old-file-key\n", encoding="utf-8")
            with (
                patch.dict(os.environ, {"YTAP_API_KEY": ""}),
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", StaleKeyring("stale-keyring-key")),
            ):
                with self.assertRaises(OSError):
                    config.save_api_key("new-key")
                # Nothing was silently overwritten: the file keeps
                # its content and the effective key is unchanged,
                # which is exactly why the failure must be reported.
                self.assertEqual(key_file.read_text(encoding="utf-8"), "old-file-key\n")
                self.assertEqual(config.load_api_key(), "stale-keyring-key")

    def test_save_reports_failure_when_keyring_write_raises_with_stale_key(self):
        class RaisingStaleKeyring(FakeKeyring):
            def set_password(self, service, username, password):
                raise RuntimeError("backend refused the write")

        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text("old-file-key\n", encoding="utf-8")
            with (
                patch.dict(os.environ, {"YTAP_API_KEY": ""}),
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", RaisingStaleKeyring("stale-keyring-key")),
            ):
                with self.assertRaises(OSError):
                    config.save_api_key("new-key")
                self.assertEqual(key_file.read_text(encoding="utf-8"), "old-file-key\n")
                self.assertEqual(config.load_api_key(), "stale-keyring-key")

    def test_keyring_key_wins_and_distinct_legacy_file_is_kept(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text("file-key\n", encoding="utf-8")
            fake = FakeKeyring("keyring-key")
            with (
                patch.dict(os.environ, {"YTAP_API_KEY": ""}),
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", fake),
            ):
                self.assertEqual(config.load_api_key(), "keyring-key")
                self.assertEqual(fake.value, "keyring-key")
                self.assertTrue(key_file.exists())

    def test_legacy_file_matching_keyring_key_is_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            key_file = Path(directory) / "API_KEY"
            key_file.write_text("same-key\n", encoding="utf-8")
            with (
                patch.dict(os.environ, {"YTAP_API_KEY": ""}),
                patch.object(config, "API_KEY_FILE", key_file),
                patch.object(config, "keyring", FakeKeyring("same-key")),
            ):
                self.assertEqual(config.load_api_key(), "same-key")
                self.assertFalse(key_file.exists())

    def test_config_dir_env_override_points_config_into_given_directory(self):
        # YTAP_CONFIG_DIR is the documented lever that relocates the
        # config directory on every platform (XDG_CONFIG_HOME is a
        # no-op on Windows): after a reload with the variable set,
        # both CONFIG_DIR and API_KEY_FILE must live inside it, and
        # the plain-text fallback key must be read from there.
        with tempfile.TemporaryDirectory() as directory:
            expected_dir = Path(directory)
            (expected_dir / "API_KEY").write_text("override-key\n", encoding="utf-8")
            try:
                with patch.dict(
                    os.environ,
                    {"YTAP_CONFIG_DIR": directory, "YTAP_API_KEY": ""},
                ):
                    importlib.reload(config)
                    self.assertEqual(config.CONFIG_DIR, expected_dir)
                    self.assertEqual(config.API_KEY_FILE, expected_dir / "API_KEY")
                    with patch.object(config, "keyring", FakeKeyring(fail=True)):
                        self.assertEqual(config.load_api_key(), "override-key")
            finally:
                # Restore the module to the ambient environment so
                # later tests see the default config location again.
                importlib.reload(config)

    def test_config_dir_relative_override_is_resolved_absolute(self):
        # A relative YTAP_CONFIG_DIR must be pinned to an absolute
        # path at import: the config location must not move if the
        # process later changes its working directory.
        with tempfile.TemporaryDirectory() as directory:
            previous_cwd = os.getcwd()
            try:
                os.chdir(directory)
                with patch.dict(
                    os.environ,
                    {"YTAP_CONFIG_DIR": "relative-config", "YTAP_API_KEY": ""},
                ):
                    importlib.reload(config)
                    self.assertTrue(config.CONFIG_DIR.is_absolute())
                    self.assertEqual(config.CONFIG_DIR, Path(directory) / "relative-config")
            finally:
                os.chdir(previous_cwd)
                importlib.reload(config)

    def test_environment_key_is_never_migrated(self):
        fake = FakeKeyring()
        with (
            patch.dict(os.environ, {"YTAP_API_KEY": "environment-key"}),
            patch.object(config, "keyring", fake),
        ):
            self.assertEqual(config.load_api_key(), "environment-key")
            self.assertIsNone(fake.value)


if __name__ == "__main__":
    unittest.main()
