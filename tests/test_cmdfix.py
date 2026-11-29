import json
import unittest
from pathlib import Path

from cmdfix_pkg import cli


class TestCmdfix(unittest.TestCase):
    def test_parse_command_basic_and_sudo(self):
        self.assertEqual(cli.parse_command("nmcli wlan1 set mode unmanaged"), (False, "nmcli", ["wlan1", "set", "mode", "unmanaged"]))
        self.assertEqual(cli.parse_command("sudo -u root FOO=1 ip set wlan1 down"), (True, "ip", ["set", "wlan1", "down"]))
        self.assertEqual(cli.parse_command(""), (False, "", []))

    def test_extract_search_terms_stems(self):
        terms = cli.extract_search_terms(["wlan1", "set", "mode", "unmanaged", "--disable-foo"])
        self.assertIn("unmanaged", terms)
        self.assertIn("managed", terms)
        self.assertNotIn("wlan1", terms)

    def test_sanitize_command(self):
        self.assertEqual(cli.sanitize_command("```bash\n$ sudo ip link set wlan1 down\n```"), "sudo ip link set wlan1 down")
        self.assertEqual(cli.sanitize_command("`nmcli device status`"), "nmcli device status")

    def test_parse_model_json(self):
        res = cli.parse_model_json('{"command": "sudo nmcli device set wlan1 managed no", "reason": "Use device set"}')
        self.assertEqual(res["command"], "sudo nmcli device set wlan1 managed no")
        self.assertEqual(res["reason"], "Use device set")

    def test_shell_init_files_exist(self):
        for sh in ("zsh", "bash", "fish"):
            fname = {"zsh": "zsh.zsh", "bash": "bash.bash", "fish": "fish.fish"}[sh]
            p = cli.SHELLS_DIR / fname
            self.assertTrue(p.exists(), f"Missing {p}")
            self.assertGreater(len(p.read_text(encoding="utf-8")), 200)


if __name__ == "__main__":
    unittest.main()
