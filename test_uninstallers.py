import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parent


class UninstallerDirectoryTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.other = Path(directory.name)
        # Even another checkout with its own requirements must be left alone.
        (self.other / "requirements.txt").touch()
        (self.other / "pygoat").mkdir()
        (self.other / "pygoat" / "settings.py").touch()

    def test_python_rejects_a_different_working_directory(self):
        with patch.dict(sys.modules, colorama=Mock()):
            import uninstaller

        with (
            patch("os.getcwd", return_value=str(self.other)),
            patch.object(uninstaller, "is_user_admin", return_value=True),
            patch.object(
                uninstaller, "uninstall_pip_packages",
                side_effect=AssertionError("package removal started"),
            ),
            self.assertRaisesRegex(SystemExit, "PyGoat checkout root"),
        ):
            uninstaller.main()

    @unittest.skipUnless(
        os.name == "posix" and shutil.which("bash") and shutil.which("realpath"),
        "requires Bash and realpath on a Unix system",
    )
    def test_shell_rejects_a_different_working_directory(self):
        # Keep package managers and removal commands off PATH even when run as root.
        (self.other / "realpath").symlink_to(shutil.which("realpath"))
        result = subprocess.run(
            [shutil.which("bash"), str(ROOT / "uninstaller.sh")],
            cwd=self.other, env={"PATH": str(self.other)}, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("PyGoat checkout root", result.stderr)
