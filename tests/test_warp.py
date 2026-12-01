import subprocess
import unittest

from utils.warp import configure_warp_proxy


class WarpStartupTests(unittest.TestCase):
    def test_starts_proxy_when_warp_is_connecting_and_reports_status(self):
        recorded_commands = []
        requested_delays = []

        def fake_run_command(command, **options):
            recorded_commands.append(command)
            if command[-1] == "status":
                return subprocess.CompletedProcess(
                    command,
                    0,
                    stdout="Status update: Connecting\nReason: Establishing connection",
                    stderr="",
                )
            return subprocess.CompletedProcess(command, 0, stdout="Success", stderr="")

        status_output = configure_warp_proxy(
            "/usr/bin/warp-cli",
            fake_run_command,
            lambda delay_seconds: requested_delays.append(delay_seconds),
        )

        self.assertIn("Status update: Connecting", status_output)
        self.assertEqual(requested_delays, [5])
        required_protocol_commands = [
            ["/usr/bin/warp-cli", "--accept-tos", "tunnel", "protocol", "set", "MASQUE"],
            ["/usr/bin/warp-cli", "--accept-tos", "tunnel", "masque-options", "set", "h3-only"],
            ["/usr/bin/warp-cli", "--accept-tos", "connect"],
        ]
        command_positions = [recorded_commands.index(command) for command in required_protocol_commands]
        self.assertEqual(command_positions, sorted(command_positions))


if __name__ == "__main__":
    unittest.main()
