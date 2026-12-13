import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from utils.config import build_gost_config, load_settings, write_gost_config


class ConfigurationTests(unittest.TestCase):
    def test_builds_authenticated_socks5_proxy_chain(self):
        settings = load_settings({
            "WARP_ACCEPT_TOS": "true",
            "SOCKS5_PORTS": "1",
            "SOCKS5_BASE_PORT": "1180",
            "SOCKS5_USER": "proxy-user",
            "SOCKS5_PASS": "proxy-password",
        })

        configuration = build_gost_config(settings)

        self.assertEqual(configuration["services"][0]["addr"], "127.0.0.1:1180")
        self.assertEqual(configuration["services"][0]["handler"]["auth"], {
            "username": "proxy-user",
            "password": "proxy-password",
        })
        self.assertEqual(configuration["services"][0]["handler"]["chain"], "warp-chain")
        self.assertEqual(configuration["chains"][0]["hops"][0]["nodes"][0]["addr"], "127.0.0.1:6969")

    def test_config_replacement_is_private_and_does_not_follow_symlink(self):
        settings = load_settings({
            "WARP_ACCEPT_TOS": "true", "SOCKS5_USER": "u", "SOCKS5_PASS": "p",
        })
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "target"
            target.write_text("unchanged")
            config = Path(directory) / "config.json"
            config.symlink_to(target)
            write_gost_config(settings, str(config))
            self.assertFalse(config.is_symlink())
            self.assertEqual(target.read_text(), "unchanged")
            self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o600)
            self.assertEqual(json.loads(config.read_text()), build_gost_config(settings))
            self.assertEqual(set(os.listdir(directory)), {"target", "config.json"})

    def test_uses_explicit_socks5_bind_address(self):
        settings = load_settings({
            "WARP_ACCEPT_TOS": "true",
            "SOCKS5_PORTS": "1",
            "SOCKS5_BASE_PORT": "1180",
            "SOCKS5_USER": "proxy-user",
            "SOCKS5_PASS": "proxy-password",
            "SOCKS5_BIND_ADDRESS": "0.0.0.0",
        })

        configuration = build_gost_config(settings)

        self.assertEqual(configuration["services"][0]["addr"], "0.0.0.0:1180")

    def test_rejects_invalid_socks5_bind_address(self):
        with self.assertRaisesRegex(ValueError, "SOCKS5_BIND_ADDRESS"):
            load_settings({
                "WARP_ACCEPT_TOS": "true",
                "SOCKS5_PORTS": "1",
                "SOCKS5_USER": "proxy-user",
                "SOCKS5_PASS": "proxy-password",
                "SOCKS5_BIND_ADDRESS": "not-an-ip-address",
            })

    def test_rejects_missing_credentials(self):
        with self.assertRaisesRegex(ValueError, "Both SOCKS5_USER and SOCKS5_PASS"):
            load_settings({"WARP_ACCEPT_TOS": "true", "SOCKS5_PORTS": "1", "SOCKS5_USER": "proxy-user"})

    def test_rejects_invalid_port_ranges(self):
        with self.assertRaisesRegex(ValueError, "SOCKS5_BASE_PORT"):
            load_settings({"WARP_ACCEPT_TOS": "true", "SOCKS5_PORTS": "1", "SOCKS5_BASE_PORT": "70000", "SOCKS5_USER": "u", "SOCKS5_PASS": "p"})

    def test_requires_explicit_tos_acknowledgement(self):
        with self.assertRaisesRegex(ValueError, "WARP_ACCEPT_TOS=true"):
            load_settings({"SOCKS5_PORTS": "1", "SOCKS5_USER": "u", "SOCKS5_PASS": "p"})


if __name__ == "__main__":
    unittest.main()
