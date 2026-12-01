import os
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app import ProxyApplication


class ApplicationStartupTests(unittest.TestCase):
    def test_exits_if_supervised_system_bus_stops(self):
        application = ProxyApplication()
        application.dbus_process = Mock()
        application.dbus_process.poll.return_value = 1
        application.dbus_process.returncode = 1
        application.warp_service_process = Mock()
        application.warp_service_process.poll.return_value = None
        application.gost_process = Mock()
        application.gost_process.poll.return_value = None

        def request_shutdown_after_one_check(delay_seconds):
            application.shutdown_requested = True

        with patch("app.time.sleep", side_effect=request_shutdown_after_one_check):
            with self.assertRaisesRegex(RuntimeError, "D-Bus system bus exited"):
                application._supervise_children()

    def test_starts_system_bus_before_warp_when_autostart_is_enabled(self):
        startup_sequence = []
        dbus_process = Mock()
        dbus_process.poll.return_value = 0
        warp_process = Mock()
        warp_process.poll.return_value = 0
        gost_process = Mock()
        gost_process.poll.return_value = 0
        settings = SimpleNamespace(socks5_base_port=1180, socks5_ports=1)

        with patch.dict(os.environ, {"DBUS_AUTOSTART": "true"}):
            with patch("app.load_settings", return_value=settings), \
                    patch("app.start_system_bus", side_effect=lambda: startup_sequence.append("dbus") or dbus_process), \
                    patch("app.start_warp_service", side_effect=lambda: startup_sequence.append("warp") or warp_process), \
                    patch("app.write_gost_config"), \
                    patch("app.subprocess.Popen", return_value=gost_process), \
                    patch.object(ProxyApplication, "_supervise_children"):
                application = ProxyApplication()
                result = application.run()

        self.assertEqual(result, 0)
        self.assertEqual(startup_sequence, ["dbus", "warp"])


if __name__ == "__main__":
    unittest.main()
