"""Cloudflare WARP daemon startup and proxy-mode configuration."""

import os
import subprocess
import time
from typing import Callable


class WarpStartupError(RuntimeError):
    """Raised when the WARP service or proxy configuration cannot start."""


def start_warp_service(
    warp_service_path: str = "/usr/bin/warp-svc",
    warp_cli_path: str = "/usr/bin/warp-cli",
    readiness_timeout_seconds: int = 45,
    run_command: Callable = subprocess.run,
    sleep_function: Callable = time.sleep,
) -> subprocess.Popen:
    """Start WARP, register if needed, and initiate proxy-mode connection."""
    if os.environ.get("WARP_ACCEPT_TOS", "false").strip().lower() != "true":
        raise WarpStartupError(
            "WARP_ACCEPT_TOS must be true after the operator has reviewed Cloudflare's terms."
        )

    warp_service_process = subprocess.Popen(
        [warp_service_path], stdout=None, stderr=None, start_new_session=True
    )

    try:
        _wait_for_cli(warp_cli_path, readiness_timeout_seconds, run_command, sleep_function)
        registration_result = _run_warp_cli(
            warp_cli_path, ["registration", "show"], run_command, check=False
        )
        registration_output = f"{registration_result.stdout}\n{registration_result.stderr}"
        if registration_result.returncode != 0 or "Registration Missing" in registration_output:
            _run_warp_cli(warp_cli_path, ["registration", "new"], run_command)

        configure_warp_proxy(warp_cli_path, run_command, sleep_function)
        return warp_service_process
    except Exception:
        warp_service_process.terminate()
        try:
            warp_service_process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            warp_service_process.kill()
            warp_service_process.wait(timeout=5)
        raise


def configure_warp_proxy(
    warp_cli_path: str,
    run_command: Callable = subprocess.run,
    sleep_function: Callable = time.sleep,
) -> str:
    """Enable proxy mode and initiate connection without blocking on status."""
    _run_warp_cli(warp_cli_path, ["mode", "proxy"], run_command)
    proxy_port = os.environ.get("WARP_PROXY_PORT", "6969")
    _run_warp_cli(warp_cli_path, ["proxy", "port", proxy_port], run_command)
    _run_warp_cli(
        warp_cli_path,
        ["tunnel", "protocol", "set", "MASQUE"],
        run_command,
    )
    _run_warp_cli(
        warp_cli_path,
        ["tunnel", "masque-options", "set", "h3-only"],
        run_command,
    )
    _run_warp_cli(warp_cli_path, ["connect"], run_command)
    sleep_function(5)
    status_result = _run_warp_cli(
        warp_cli_path, ["status"], run_command, check=False, timeout_seconds=10
    )
    status_output = f"{status_result.stdout}\n{status_result.stderr}".strip()
    print(f"Initial WARP status: {status_output}", flush=True)
    if status_result.returncode != 0:
        print("WARP status is not ready yet; GOST will start and retry with WARP.", flush=True)
    return status_output


def _wait_for_cli(
    warp_cli_path: str,
    timeout_seconds: int,
    run_command: Callable,
    sleep_function: Callable,
) -> None:
    """Wait until warp-cli can communicate with the background daemon."""
    deadline = time.monotonic() + timeout_seconds
    last_error = "warp-svc is not ready"
    while time.monotonic() < deadline:
        try:
            result = _run_warp_cli(
                warp_cli_path, ["status"], run_command, check=False, timeout_seconds=5
            )
            if result.returncode == 0:
                return
            last_error = (result.stderr or result.stdout or "warp-cli status failed").strip()
        except (OSError, subprocess.TimeoutExpired) as error:
            last_error = str(error)
        sleep_function(1)
    raise WarpStartupError(f"WARP daemon did not become ready: {last_error}")


def _run_warp_cli(
    warp_cli_path: str,
    arguments: list[str],
    run_command: Callable,
    check: bool = True,
    timeout_seconds: int = 30,
) -> subprocess.CompletedProcess:
    """Run warp-cli with the documented non-interactive TOS option."""
    command = [warp_cli_path, "--accept-tos", *arguments]
    print(f"Running WARP command: warp-cli {' '.join(arguments)}", flush=True)
    result = run_command(
        command,
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
    )
    if check and result.returncode != 0:
        details = (result.stderr or result.stdout or "no diagnostic output").strip()
        raise WarpStartupError(
            f"WARP command '{' '.join(arguments)}' failed with exit code {result.returncode}: {details}"
        )
    return result
