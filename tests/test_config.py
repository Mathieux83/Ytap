import os
import tempfile
import unittest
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


if __name__ == "__main__":
    unittest.main()
