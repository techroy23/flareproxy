import io
import subprocess
import sys
import unittest

from utils.console import ConsoleInfoFilter, forward_console_logs_at_info_level


class ConsoleLogFilteringTests(unittest.TestCase):
    def test_filters_debug_lines_written_to_process_standard_streams(self):
        child_script = (
            "import subprocess, sys\n"
            "from utils.console import ConsoleInfoFilter\n"
            "console_filter = ConsoleInfoFilter()\n"
            "console_filter.start()\n"
            "subprocess.run([sys.executable, '-c', "
            "'import sys; print(\\\"DEBUG child: hidden\\\"); "
            "print(\\\"INFO child: visible\\\"); "
            "print(\\\"ERROR child: visible\\\", file=sys.stderr)'], check=True)\n"
            "console_filter.stop()\n"
        )
        completed_process = subprocess.run(
            [sys.executable, "-c", child_script],
            capture_output=True,
            text=True,
            timeout=10,
        )

        self.assertEqual(completed_process.returncode, 0, completed_process.stderr)
        self.assertNotIn("DEBUG child", completed_process.stdout)
        self.assertIn("INFO child", completed_process.stdout)
        self.assertIn("ERROR child", completed_process.stdout)

    def test_filters_debug_and_keeps_info_warnings_and_errors(self):
        source_logs = io.StringIO(
            "2026-12-01T11:00:00Z DEBUG warp::network: verbose detail\n"
            "\x1b[2m2026-12-01T11:00:00Z\x1b[0m \x1b[35mTRACE\x1b[0m warp::network: colored trace detail\n"
            "\x1b[2m2026-12-01T11:00:00Z\x1b[0m \x1b[34mDEBUG\x1b[0m warp::network: colored verbose detail\n"
            "2026-12-01T11:00:01Z INFO warp::service: connected\n"
            "2026-12-01T11:00:02Z WARN warp::service: retrying\n"
            "2026-12-01T11:00:03Z ERROR warp::service: failed\n"
            "startup completed\n"
        )
        console_output = io.StringIO()

        forward_console_logs_at_info_level(source_logs, console_output)

        self.assertEqual(
            console_output.getvalue(),
            "2026-12-01T11:00:01Z INFO warp::service: connected\n"
            "2026-12-01T11:00:02Z WARN warp::service: retrying\n"
            "2026-12-01T11:00:03Z ERROR warp::service: failed\n"
            "startup completed\n",
        )


if __name__ == "__main__":
    unittest.main()
