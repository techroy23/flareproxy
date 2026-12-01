import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from utils.dbus import DbusStartupError, start_system_bus


class SystemBusStartupTests(unittest.TestCase):
    def test_reuses_existing_system_bus_without_starting_another_daemon(self):
        with patch("utils.dbus.subprocess.Popen") as process_factory:
            bus_process = start_system_bus(
                runtime_directory="/run/dbus",
                socket_path="/run/dbus/system_bus_socket",
                socket_is_connectable=lambda socket_path: True,
            )

        self.assertIsNone(bus_process)
        process_factory.assert_not_called()

    def test_starts_system_bus_and_waits_for_socket_readiness(self):
        fake_process = Mock()
        fake_process.poll.return_value = None
        socket_checks = iter([False, True])

        with tempfile.TemporaryDirectory() as runtime_directory:
            expected_socket_path = str(Path(runtime_directory) / "system_bus_socket")
            with patch("utils.dbus.subprocess.Popen", return_value=fake_process) as process_factory:
                bus_process = start_system_bus(
                    runtime_directory=runtime_directory,
                    socket_path=expected_socket_path,
                    socket_is_connectable=lambda socket_path: next(socket_checks),
                    sleep_function=lambda delay_seconds: None,
                )

        self.assertIs(bus_process, fake_process)
        process_factory.assert_called_once_with(
            ["/usr/bin/dbus-daemon", "--system", "--nofork", "--nopidfile"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

    def test_reports_daemon_exit_before_system_bus_becomes_ready(self):
        fake_process = Mock()
        fake_process.poll.return_value = 1

        with tempfile.TemporaryDirectory() as runtime_directory:
            expected_socket_path = str(Path(runtime_directory) / "system_bus_socket")
            with patch("utils.dbus.subprocess.Popen", return_value=fake_process):
                with self.assertRaisesRegex(DbusStartupError, "exited before its socket"):
                    start_system_bus(
                        runtime_directory=runtime_directory,
                        socket_path=expected_socket_path,
                        socket_is_connectable=lambda socket_path: False,
                        sleep_function=lambda delay_seconds: None,
                    )


if __name__ == "__main__":
    unittest.main()
