"""HTTP health endpoint and process-status helpers."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import subprocess
import threading
from typing import Callable, Mapping
from urllib.parse import urlsplit


HealthPayloadProvider = Callable[[], dict[str, object]]


def query_warp_status(warp_cli_binary_path: str = "warp-cli") -> str:
    """Return connected, disconnected, or unknown from the WARP CLI status."""
    try:
        status_result = subprocess.run(
            [warp_cli_binary_path, "--accept-tos", "status"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"

    if status_result.returncode != 0:
        return "unknown"
    for line in status_result.stdout.splitlines():
        label, separator, value = line.partition(":")
        if separator and label.strip().lower() in {"status update", "status"}:
            return "connected" if value.strip().lower() == "connected" else "disconnected"
    return "unknown"


def build_health_payload(
    warp_status: str,
    gost_status: str,
    request_rates: Mapping[str, float],
) -> dict[str, object]:
    """Combine service statuses and rolling request rates into JSON fields."""
    overall_status = (
        "healthy"
        if warp_status == "connected" and gost_status == "running"
        else "degraded"
    )
    return {
        "status": overall_status,
        "warp_status": warp_status,
        "gost_status": gost_status,
        **request_rates,
    }


class BoundedHealthHTTPServer(ThreadingHTTPServer):
    """Limit simultaneous health requests and idle socket reads."""

    def __init__(self, server_address, request_handler):
        self._request_slots = threading.BoundedSemaphore(16)
        super().__init__(server_address, request_handler)

    def get_request(self):
        request, client_address = super().get_request()
        request.settimeout(5)
        return request, client_address

    def process_request(self, request, client_address):
        if not self._request_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._request_slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_slots.release()


class HealthEndpointServer:
    """Serve one JSON health route from a configurable local HTTP address."""

    def __init__(
        self,
        bind_address: str,
        port: int,
        health_payload_provider: HealthPayloadProvider,
    ) -> None:
        request_handler = self._build_request_handler(health_payload_provider)
        self._http_server = BoundedHealthHTTPServer(
            (bind_address, port),
            request_handler,
        )
        self._http_server.daemon_threads = True
        self._server_thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        """Return the bound port, including an ephemeral test port."""
        return int(self._http_server.server_address[1])

    def start(self) -> None:
        """Start the HTTP server in a daemon thread."""
        if self._server_thread is not None and self._server_thread.is_alive():
            return
        self._server_thread = threading.Thread(
            target=self._http_server.serve_forever,
            kwargs={"poll_interval": 0.25},
            name="flareproxy-health-endpoint",
            daemon=True,
        )
        self._server_thread.start()

    def stop(self) -> None:
        """Stop the HTTP server and release its listening socket."""
        if self._server_thread is not None and self._server_thread.is_alive():
            self._http_server.shutdown()
            self._server_thread.join(timeout=5)
        self._http_server.server_close()
        self._server_thread = None

    @staticmethod
    def _build_request_handler(
        health_payload_provider: HealthPayloadProvider,
    ) -> type[BaseHTTPRequestHandler]:
        class HealthRequestHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if urlsplit(self.path).path != "/health":
                    self.send_error(404)
                    return
                try:
                    health_payload = health_payload_provider()
                    response_body = json.dumps(health_payload).encode("utf-8")
                except Exception:
                    health_payload = {"status": "degraded", "error": "health check failed"}
                    response_body = json.dumps(health_payload).encode("utf-8")

                response_status = 200 if health_payload.get("status") == "healthy" else 503
                self.send_response(response_status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(response_body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(response_body)

            def log_message(self, format: str, *arguments: object) -> None:
                return

        return HealthRequestHandler
