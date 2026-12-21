import os
import sys
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import Mock, patch

from ytap import keyboard
from ytap.keyboard import Key, KeyKind


class FakeReader:
    """KeyReader adapter feeding a fixed key sequence."""

    def __init__(self, keys):
        self._keys = iter(keys)
        self.closed = False

    def read_key(self):
        return next(self._keys, None)

    def close(self):
        self.closed = True


class KeyContractTests(unittest.TestCase):
    def test_character_keys_carry_their_char(self):
        for char in ("a", "q", " ", "9", "0", "m", "p"):
            key = Key.character(char)
            self.assertEqual(key.kind, KeyKind.CHAR)
            self.assertEqual(key.char, char)

    def test_special_keys_are_singletons_without_char(self):
        for key, kind in (
            (Key.UP, KeyKind.UP),
            (Key.DOWN, KeyKind.DOWN),
            (Key.LEFT, KeyKind.LEFT),
            (Key.RIGHT, KeyKind.RIGHT),
            (Key.ENTER, KeyKind.ENTER),
            (Key.ESCAPE, KeyKind.ESCAPE),
            (Key.BACKSPACE, KeyKind.BACKSPACE),
        ):
            self.assertEqual(key.kind, kind)
            self.assertIsNone(key.char)

    def test_invalid_key_combinations_are_rejected(self):
        with self.assertRaises(ValueError):
            Key(KeyKind.CHAR)
        with self.assertRaises(ValueError):
            Key.character("ab")
        with self.assertRaises(ValueError):
            Key(KeyKind.UP, "x")

    def test_key_is_immutable(self):
        import dataclasses

        with self.assertRaises(dataclasses.FrozenInstanceError):
            setattr(Key.UP, "char", "x")  # noqa: B010 -- deliberate: ty rejects direct assignment to a frozen dataclass


class KeyNormalizationTests(unittest.TestCase):
    def test_char_normalization(self):
        self.assertEqual(keyboard._key_from_char("a"), Key.character("a"))
        self.assertEqual(keyboard._key_from_char(" "), Key.character(" "))
        self.assertEqual(keyboard._key_from_char("\r"), Key.ENTER)
        self.assertEqual(keyboard._key_from_char("\n"), Key.ENTER)
        self.assertEqual(keyboard._key_from_char("\x08"), Key.BACKSPACE)
        self.assertEqual(keyboard._key_from_char("\x7f"), Key.BACKSPACE)
        self.assertEqual(keyboard._key_from_char("\x1b"), Key.ESCAPE)
        self.assertIsNone(keyboard._key_from_char(""))

    def test_ctrl_c_always_raises_keyboard_interrupt(self):
        with self.assertRaises(KeyboardInterrupt):
            keyboard._key_from_char("\x03")

    def test_win_record_normalization(self):
        record = keyboard._win_key_from_record
        self.assertEqual(record(0x25, "", True), Key.LEFT)
        self.assertEqual(record(0x27, "", True), Key.RIGHT)
        self.assertEqual(record(0x26, "", True), Key.UP)
        self.assertEqual(record(0x28, "", True), Key.DOWN)
        self.assertEqual(record(0x51, "q", True), Key.character("q"))
        self.assertEqual(record(0x20, " ", True), Key.character(" "))
        self.assertEqual(record(0x20, "", True), Key.character(" "))
        self.assertEqual(record(0x0D, "\r", True), Key.ENTER)
        self.assertIsNone(record(0x51, "q", False))
        self.assertIsNone(record(0x10, "", True))

    def test_win_record_ctrl_c_raises(self):
        with self.assertRaises(KeyboardInterrupt):
            keyboard._win_key_from_record(0x43, "\x03", True)


class MsvcrtAdapterTests(unittest.TestCase):
    def _reader(self, chars, hit=True):
        fake = Mock()
        fake.kbhit.return_value = hit
        fake.getwch.side_effect = list(chars)
        return keyboard._MsvcrtKeyReader(fake)

    def test_no_key_available(self):
        self.assertIsNone(self._reader([], hit=False).read_key())

    def test_plain_and_special_chars(self):
        self.assertEqual(self._reader(["q"]).read_key(), Key.character("q"))
        self.assertEqual(self._reader(["\r"]).read_key(), Key.ENTER)

    def test_arrow_prefix_codes(self):
        for code, expected in (("H", Key.UP), ("P", Key.DOWN), ("K", Key.LEFT), ("M", Key.RIGHT)):
            self.assertEqual(self._reader(["\xe0", code]).read_key(), expected)
            self.assertEqual(self._reader(["\x00", code]).read_key(), expected)

    def test_unknown_prefix_code_is_ignored(self):
        self.assertIsNone(self._reader(["\xe0", "Z"]).read_key())

    def test_ctrl_c_raises(self):
        with self.assertRaises(KeyboardInterrupt):
            self._reader(["\x03"]).read_key()


@unittest.skipUnless(sys.platform != "win32", "POSIX adapter")
class PosixAdapterTests(unittest.TestCase):
    def _reader(self):
        # ty narrowing: skipUnless does not narrow sys.platform for the pty/termios imports below.
        if sys.platform == "win32":
            raise unittest.SkipTest("POSIX adapter")
        import pty
        import termios

        master, slave = pty.openpty()
        # Deliver Ctrl+C as a raw byte: with ISIG on, the pty line
        # discipline would turn it into a signal for a foreground
        # process group this test process does not belong to.
        attrs = termios.tcgetattr(slave)
        attrs[3] &= ~termios.ISIG
        termios.tcsetattr(slave, termios.TCSANOW, attrs)
        self.addCleanup(os.close, master)
        stdin = os.fdopen(slave, "rb", buffering=0)
        self.addCleanup(stdin.close)
        reader = keyboard._PosixKeyReader(stdin)
        self.addCleanup(reader.close)
        return master, reader

    def test_plain_char_and_arrows(self):
        master, reader = self._reader()
        os.write(master, b"q")
        self.assertEqual(reader.read_key(), Key.character("q"))
        os.write(master, b"\x1b[A")
        self.assertEqual(reader.read_key(), Key.UP)
        os.write(master, b"\x1b[D")
        self.assertEqual(reader.read_key(), Key.LEFT)

    def test_bare_escape_and_ctrl_c(self):
        master, reader = self._reader()
        os.write(master, b"\x1b")
        self.assertEqual(reader.read_key(), Key.ESCAPE)
        os.write(master, b"\x03")
        with self.assertRaises(KeyboardInterrupt):
            reader.read_key()

    def test_no_key_available(self):
        _master, reader = self._reader()
        self.assertIsNone(reader.read_key())


class ReadLineTests(unittest.TestCase):
    def test_read_line_echoes_and_handles_backspace(self):
        reader = FakeReader([
            Key.character("a"),
            Key.character("b"),
            Key.BACKSPACE,
            Key.character("c"),
            Key.ENTER,
        ])
        out = StringIO()
        with patch("ytap.keyboard.make_key_reader", return_value=reader):
            with redirect_stdout(out):
                self.assertEqual(keyboard.read_line("Prompt: "), "ac")
        self.assertIn("Prompt: ", out.getvalue())
        self.assertTrue(reader.closed)

    def test_read_line_ignores_arrows_and_escape(self):
        reader = FakeReader([Key.UP, Key.ESCAPE, Key.character("7"), Key.ENTER])
        with patch("ytap.keyboard.make_key_reader", return_value=reader):
            with redirect_stdout(StringIO()):
                self.assertEqual(keyboard.read_line("Prompt: "), "7")

    def test_read_line_timeout(self):
        reader = FakeReader([])
        with patch("ytap.keyboard.make_key_reader", return_value=reader):
            with redirect_stdout(StringIO()):
                with self.assertRaises(keyboard.InputTimeout):
                    keyboard.read_line("Prompt: ", timeout=0.05)
        self.assertTrue(reader.closed)

    def test_read_line_ctrl_c_propagates(self):
        reader = Mock()
        reader.read_key.side_effect = KeyboardInterrupt
        with patch("ytap.keyboard.make_key_reader", return_value=reader):
            with redirect_stdout(StringIO()):
                with self.assertRaises(KeyboardInterrupt):
                    keyboard.read_line("Prompt: ")
        reader.close.assert_called_once()

    def test_read_line_falls_back_to_input(self):
        with patch("ytap.keyboard.make_key_reader", return_value=None):
            with patch("builtins.input", return_value="typed"):
                self.assertEqual(keyboard.read_line("Prompt: "), "typed")

    def test_read_line_fallback_ctrl_c_char_raises(self):
        with patch("ytap.keyboard.make_key_reader", return_value=None):
            with patch("builtins.input", return_value="\x03"):
                with self.assertRaises(KeyboardInterrupt):
                    keyboard.read_line("Prompt: ")


class MakeKeyReaderTests(unittest.TestCase):
    def test_non_tty_returns_none(self):
        with patch.object(sys.stdin, "isatty", return_value=False):
            self.assertIsNone(keyboard.make_key_reader())

    def _tty(self):
        return (
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(sys.stdout, "isatty", return_value=True),
        )

    @unittest.skipUnless(sys.platform != "win32", "POSIX adapter selection")
    def test_posix_tty_builds_posix_reader(self):
        stdin_tty, stdout_tty = self._tty()
        with stdin_tty, stdout_tty:
            with patch("ytap.keyboard._PosixKeyReader") as reader_cls:
                self.assertIs(keyboard.make_key_reader(), reader_cls.return_value)

    @unittest.skipUnless(sys.platform != "win32", "POSIX adapter selection")
    def test_posix_reader_failure_returns_none(self):
        stdin_tty, stdout_tty = self._tty()
        with stdin_tty, stdout_tty:
            with patch("ytap.keyboard._PosixKeyReader", side_effect=OSError):
                self.assertIsNone(keyboard.make_key_reader())

    def test_windows_tty_builds_console_reader(self):
        stdin_tty, stdout_tty = self._tty()
        with stdin_tty, stdout_tty:
            with patch.object(sys, "platform", "win32"):
                with patch("ytap.keyboard._WinKeyReader") as reader_cls:
                    self.assertIs(keyboard.make_key_reader(), reader_cls.return_value)

    def test_windows_console_failure_falls_back_to_msvcrt(self):
        stdin_tty, stdout_tty = self._tty()
        fake_msvcrt = Mock()
        with stdin_tty, stdout_tty:
            with patch.object(sys, "platform", "win32"):
                with patch.dict(sys.modules, {"msvcrt": fake_msvcrt}):
                    with patch("ytap.keyboard._WinKeyReader", side_effect=OSError):
                        reader = keyboard.make_key_reader()
        self.assertIsInstance(reader, keyboard._MsvcrtKeyReader)


if __name__ == "__main__":
    unittest.main()
