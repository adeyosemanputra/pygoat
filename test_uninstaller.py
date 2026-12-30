import sys
import unittest
from unittest.mock import MagicMock, patch

# colorama is not part of requirements.txt, so stub it for the import.
sys.modules.setdefault("colorama", MagicMock())

import uninstaller  # noqa: E402


class UninstallPipPackagesTests(unittest.TestCase):
    """The pip self-upgrade is meant to run everywhere except Windows."""

    def test_windows_skips_the_pip_self_upgrade(self):
        with patch.object(uninstaller.platform, "system", return_value="Windows"), \
                patch("builtins.print"), \
                patch.object(uninstaller.subprocess, "run") as run, \
                patch.object(uninstaller.subprocess, "check_call") as check_call:
            uninstaller.uninstall_pip_packages()
        run.assert_not_called()
        check_call.assert_called_once_with(
            [sys.executable, "-m", "pip", "uninstall", "-yr", "requirements.txt"]
        )

    def test_other_platforms_upgrade_pip_before_uninstalling(self):
        with patch.object(uninstaller.platform, "system", return_value="Linux"), \
                patch("builtins.print"), \
                patch.object(uninstaller, "which", return_value=None), \
                patch.object(uninstaller.subprocess, "run") as run, \
                patch.object(uninstaller.subprocess, "check_call") as check_call:
            uninstaller.uninstall_pip_packages()
        run.assert_called_once_with(
            ["pip", "install", "--upgrade", "pip"],
            stdout=uninstaller.subprocess.DEVNULL,
            stderr=uninstaller.subprocess.DEVNULL,
        )
        check_call.assert_called_once()


if __name__ == "__main__":
    unittest.main()
