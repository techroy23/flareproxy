"""Bootstrap Cloudflare WARP and run an authenticated SOCKS5 proxy."""

import os
import signal
import sqlite3
import subprocess
import sys
import time

from utils.config import load_settings, write_gost_config
from utils.console import ConsoleInfoFilter
from utils.dbus import DbusStartupError, start_system_bus
from utils.health import HealthEndpointServer, build_health_payload, query_warp_status
from utils.request_metrics import RequestCounterCollector, RequestHistoryStore
from utils.warp import WarpStartupError, start_warp_service


class ProxyApplication:
    """Manage WARP and GOST child processes for the container lifetime."""

    def __init__(self) -> None:
        self.dbus_process = None
        self.warp_service_process = None
        self.gost_process = None
        self.request_history_store = None
        self.request_counter_collector = None
        self.health_endpoint_server = None
        self.shutdown_requested = False

    def request_shutdown(self, signal_number: int, frame: object) -> None:
        """Record a shutdown request for orderly child-process cleanup."""
        self.shutdown_requested = True
        print(f"Received signal {signal_number}; stopping proxy services.", flush=True)

    def run(self) -> int:
        """Validate configuration, connect WARP, and supervise GOST."""
        try:
            settings = load_settings(os.environ)
            health_database_path = os.environ.get(
                "HEALTH_DATABASE_PATH",
                "/var/lib/flareproxy/health.sqlite3",
            )
            self.request_history_store = RequestHistoryStore(health_database_path)
            print("Starting Cloudflare WARP proxy bootstrap.", flush=True)
            if os.environ.get("DBUS_AUTOSTART", "false").strip().lower() == "true":
                self.dbus_process = start_system_bus()
                print("D-Bus system bus is ready.", flush=True)
            self.warp_service_process = start_warp_service()
            gost_config_path = os.environ.get("GOST_CONFIG_PATH", "/run/gost/config.json")
            write_gost_config(settings, gost_config_path)
            gost_binary_path = os.environ.get("GOST_BINARY_PATH", "/usr/local/bin/gost")
            self.gost_process = subprocess.Popen(
                [
                    gost_binary_path,
                    "-C",
                    gost_config_path,
                    f"-metrics={os.environ.get('GOST_METRICS_ADDRESS', '127.0.0.1:9000')}",
                ],
                stdout=None,
                stderr=None,
                start_new_session=True,
            )
            self._start_health_services()
            print(
                f"Authenticated SOCKS5 proxy started on port {settings.socks5_base_port} "
                f"({settings.socks5_ports} listener(s)).",
                flush=True,
            )
            print(
                f"Health endpoint started on port "
                f"{os.environ.get('HEALTH_PORT', '8080')} at /health.",
                flush=True,
            )
            self._supervise_children()
            return 0
        except (
            OSError,
            ValueError,
            DbusStartupError,
            WarpStartupError,
            subprocess.SubprocessError,
            sqlite3.Error,
        ) as error:
            print(f"Startup failed: {error}", file=sys.stderr, flush=True)
            return 1
        finally:
            if self.health_endpoint_server is not None:
                self.health_endpoint_server.stop()
                self.health_endpoint_server = None
            if self.request_counter_collector is not None:
                self.request_counter_collector.stop()
                self.request_counter_collector = None
            self._stop_child(self.gost_process, "GOST")
            self._stop_child(self.warp_service_process, "WARP")
            self._stop_child(self.dbus_process, "D-Bus")

    def _start_health_services(self) -> None:
        """Start request-counter polling and the JSON health HTTP endpoint."""
        if self.request_history_store is None:
            raise RuntimeError("Request history store was not initialized.")

        metrics_address = os.environ.get("GOST_METRICS_ADDRESS", "127.0.0.1:9000")
        metrics_url = f"http://{metrics_address}/metrics"
        self.request_counter_collector = RequestCounterCollector(
            metrics_url=metrics_url,
            request_history_store=self.request_history_store,
        )
        self.request_counter_collector.start()

        health_port = int(os.environ.get("HEALTH_PORT", "8080"))
        if not 1 <= health_port <= 65535:
            raise ValueError("HEALTH_PORT must be between 1 and 65535.")
        health_bind_address = os.environ.get("HEALTH_BIND_ADDRESS", "127.0.0.1")
        warp_cli_binary_path = os.environ.get("WARP_CLI_BINARY_PATH", "warp-cli")
        self.health_endpoint_server = HealthEndpointServer(
            bind_address=health_bind_address,
            port=health_port,
            health_payload_provider=lambda: self._build_health_payload(
                warp_cli_binary_path
            ),
        )
        self.health_endpoint_server.start()

    def _build_health_payload(self, warp_cli_binary_path: str) -> dict[str, object]:
        """Build a fresh status payload without exposing internal diagnostics."""
        warp_status = query_warp_status(warp_cli_binary_path)
        if self.gost_process is None or self.gost_process.poll() is not None:
            gost_status = "stopped"
        elif self.request_counter_collector is None:
            gost_status = "starting"
        elif self.request_counter_collector.metrics_available:
            gost_status = "running"
        elif self.request_counter_collector.last_successful_sample is None:
            gost_status = "starting"
        else:
            gost_status = "unavailable"

        if self.request_history_store is None:
            raise RuntimeError("Request history store is unavailable.")
        return build_health_payload(
            warp_status=warp_status,
            gost_status=gost_status,
            request_rates=self.request_history_store.get_rates(),
        )

    def _supervise_children(self) -> None:
        """Exit if D-Bus, GOST, or WARP exits unexpectedly."""
        while not self.shutdown_requested:
            if self.dbus_process is not None and self.dbus_process.poll() is not None:
                raise RuntimeError(
                    f"D-Bus system bus exited with status {self.dbus_process.returncode}."
                )
            if self.gost_process.poll() is not None:
                raise RuntimeError(f"GOST exited with status {self.gost_process.returncode}.")
            if self.warp_service_process.poll() is not None:
                raise RuntimeError(
                    f"warp-svc exited with status {self.warp_service_process.returncode}."
                )
            time.sleep(1)

    @staticmethod
    def _stop_child(child_process: subprocess.Popen | None, service_name: str) -> None:
        """Stop a child process, escalating to kill only after timeout."""
        if child_process is None or child_process.poll() is not None:
            return
        print(f"Stopping {service_name}.", flush=True)
        child_process.terminate()
        try:
            child_process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child_process.kill()
            child_process.wait(timeout=5)


def main() -> int:
    """Install signal handlers and start the proxy application."""
    console_info_filter = ConsoleInfoFilter()
    console_info_filter.start()
    proxy_application = ProxyApplication()
    signal.signal(signal.SIGTERM, proxy_application.request_shutdown)
    signal.signal(signal.SIGINT, proxy_application.request_shutdown)
    try:
        return proxy_application.run()
    finally:
        console_info_filter.stop()


if __name__ == "__main__":
    raise SystemExit(main())
