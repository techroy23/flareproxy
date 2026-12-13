import json
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen
from unittest.mock import Mock, patch

from utils.health import HealthEndpointServer, build_health_payload, query_warp_status


class HealthPayloadTests(unittest.TestCase):
    def test_reports_proxy_statuses_and_request_rates(self):
        request_rates = {
            "average_requests_per_second": 1.25,
            "average_requests_per_minute": 75.0,
            "average_requests_per_hour": 4_500.0,
            "average_requests_per_day": 108_000.0,
        }

        health_payload = build_health_payload(
            warp_status="connected",
            gost_status="running",
            request_rates=request_rates,
        )

        self.assertEqual(health_payload["status"], "healthy")
        self.assertEqual(health_payload["warp_status"], "connected")
        self.assertEqual(health_payload["gost_status"], "running")
        self.assertEqual(health_payload["average_requests_per_hour"], 4_500.0)

    def test_reports_degraded_when_warp_is_not_connected(self):
        health_payload = build_health_payload(
            warp_status="disconnected",
            gost_status="running",
            request_rates={},
        )

        self.assertEqual(health_payload["status"], "degraded")

    def test_maps_warp_cli_output_to_connected_or_disconnected(self):
        connected_result = Mock(returncode=0, stdout="Status update: Connected\nNetwork: healthy\n", stderr="")
        disconnected_result = Mock(returncode=0, stdout="Status update: Disconnected\n", stderr="")
        with patch("utils.health.subprocess.run", side_effect=[connected_result, disconnected_result]):
            self.assertEqual(query_warp_status("warp-cli"), "connected")
            self.assertEqual(query_warp_status("warp-cli"), "disconnected")

    def test_does_not_confuse_status_reason_with_connected(self):
        with patch("utils.health.subprocess.run", return_value=Mock(
            returncode=0, stdout="Status update: Connecting\nReason: previously connected\n", stderr=""
        )):
            self.assertEqual(query_warp_status(), "disconnected")
        with patch("utils.health.subprocess.run", return_value=Mock(
            returncode=0, stdout="No status found\n", stderr="connected"
        )):
            self.assertEqual(query_warp_status(), "unknown")

    def test_reports_warp_cli_failure_as_unknown(self):
        with patch("utils.health.subprocess.run", side_effect=OSError("not found")):
            self.assertEqual(query_warp_status("warp-cli"), "unknown")


class HealthEndpointServerTests(unittest.TestCase):
    def setUp(self):
        self.health_payload = {
            "status": "healthy",
            "warp_status": "connected",
            "gost_status": "running",
            "average_requests_per_second": 0.0,
            "average_requests_per_minute": 0.0,
            "average_requests_per_hour": 0.0,
            "average_requests_per_day": 0.0,
        }
        self.health_server = HealthEndpointServer(
            bind_address="127.0.0.1",
            port=0,
            health_payload_provider=lambda: self.health_payload,
        )
        self.health_server.start()
        self.endpoint_url = f"http://127.0.0.1:{self.health_server.port}"

    def tearDown(self):
        self.health_server.stop()

    def test_serves_health_json_from_health_path(self):
        with urlopen(f"{self.endpoint_url}/health", timeout=2) as response:
            response_payload = json.loads(response.read().decode("utf-8"))

        self.assertEqual(response.status, 200)
        self.assertEqual(response.headers.get_content_type(), "application/json")
        self.assertEqual(response_payload["warp_status"], "connected")
        self.assertEqual(response_payload["gost_status"], "running")

    def test_returns_service_unavailable_when_health_is_degraded(self):
        self.health_payload["status"] = "degraded"

        with self.assertRaises(HTTPError) as raised_error:
            urlopen(f"{self.endpoint_url}/health", timeout=2)

        self.assertEqual(raised_error.exception.code, 503)
        self.assertEqual(
            json.loads(raised_error.exception.read().decode("utf-8"))["status"],
            "degraded",
        )
        raised_error.exception.close()

    def test_returns_not_found_for_other_paths(self):
        with self.assertRaises(HTTPError) as raised_error:
            urlopen(f"{self.endpoint_url}/not-health", timeout=2)

        self.assertEqual(raised_error.exception.code, 404)
        raised_error.exception.close()


if __name__ == "__main__":
    unittest.main()
