import os
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, Mock, patch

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
        request_history_store = Mock()
        request_counter_collector = Mock()
        health_endpoint_server = Mock()
        settings = SimpleNamespace(socks5_base_port=1180, socks5_ports=1)

        with patch.dict(os.environ, {"DBUS_AUTOSTART": "true"}):
            with patch("app.load_settings", return_value=settings), \
                    patch("app.start_system_bus", side_effect=lambda: startup_sequence.append("dbus") or dbus_process), \
                    patch("app.start_warp_service", side_effect=lambda: startup_sequence.append("warp") or warp_process), \
                    patch("app.write_gost_config"), \
                    patch("app.RequestHistoryStore", return_value=request_history_store), \
                    patch("app.RequestCounterCollector", return_value=request_counter_collector), \
                    patch("app.HealthEndpointServer", return_value=health_endpoint_server), \
                    patch("app.subprocess.Popen", return_value=gost_process), \
                    patch.object(ProxyApplication, "_supervise_children"):
                application = ProxyApplication()
                result = application.run()

        self.assertEqual(result, 0)
        self.assertEqual(startup_sequence, ["dbus", "warp"])

    def test_starts_metrics_collector_and_health_endpoint_with_gost(self):
        gost_process = Mock()
        settings = SimpleNamespace(socks5_base_port=1180, socks5_ports=1)
        request_history_store = Mock()
        request_counter_collector = Mock()
        health_endpoint_server = Mock()
        environment_values = {
            "DBUS_AUTOSTART": "false",
            "HEALTH_BIND_ADDRESS": "127.0.0.1",
            "HEALTH_PORT": "8080",
            "HEALTH_DATABASE_PATH": "/tmp/flareproxy-health-test.sqlite3",
            "GOST_METRICS_ADDRESS": "127.0.0.1:9000",
            "GOST_CONFIG_PATH": "/tmp/flareproxy-gost-test.json",
            "GOST_BINARY_PATH": "/usr/local/bin/gost",
        }

        with patch.dict(os.environ, environment_values):
            with patch("app.load_settings", return_value=settings), \
                    patch("app.start_warp_service", return_value=Mock()), \
                    patch("app.write_gost_config"), \
                    patch("app.RequestHistoryStore", return_value=request_history_store), \
                    patch("app.RequestCounterCollector", return_value=request_counter_collector) as collector_factory, \
                    patch("app.HealthEndpointServer", return_value=health_endpoint_server) as health_server_factory, \
                    patch("app.subprocess.Popen", return_value=gost_process) as gost_process_factory, \
                    patch.object(ProxyApplication, "_supervise_children"):
                application = ProxyApplication()
                result = application.run()

        self.assertEqual(result, 0)
        self.assertEqual(
            gost_process_factory.call_args.args[0],
            [
                "/usr/local/bin/gost",
                "-C",
                "/tmp/flareproxy-gost-test.json",
                "-metrics=127.0.0.1:9000",
            ],
        )
        collector_factory.assert_called_once_with(
            metrics_url="http://127.0.0.1:9000/metrics",
            request_history_store=request_history_store,
        )
        health_server_factory.assert_called_once_with(
            bind_address="127.0.0.1",
            port=8080,
            health_payload_provider=ANY,
        )
        request_counter_collector.start.assert_called_once()
        health_endpoint_server.start.assert_called_once()
        request_counter_collector.stop.assert_called_once()
        health_endpoint_server.stop.assert_called_once()


if __name__ == "__main__":
    unittest.main()
