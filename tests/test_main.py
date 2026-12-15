import subprocess
import sys
import unittest

from ytap import __version__


class MainModuleTests(unittest.TestCase):
    def test_module_execution_prints_version(self):
        result = subprocess.run(
            [sys.executable, "-m", "ytap", "--version"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"ytap {__version__}")


if __name__ == "__main__":
    unittest.main()
