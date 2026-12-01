"""Start and supervise a local D-Bus system bus when requested."""

import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Callable


class DbusStartupError(RuntimeError):
    """Raised when the D-Bus system bus cannot become ready."""


def start_system_bus(
    dbus_daemon_path: str = "/usr/bin/dbus-daemon",
    runtime_directory: str = "/run/dbus",
    socket_path: str = "/run/dbus/system_bus_socket",
    readiness_timeout_seconds: float = 5.0,
    process_factory: Callable | None = None,
    socket_is_connectable: Callable[[str], bool] | None = None,
    sleep_function: Callable[[float], None] = time.sleep,
    monotonic_function: Callable[[], float] = time.monotonic,
) -> subprocess.Popen | None:
    """Reuse an existing system bus or start one and wait for its socket."""
    if process_factory is None:
        process_factory = subprocess.Popen
    if socket_is_connectable is None:
        socket_is_connectable = _is_system_bus_connectable

    os.makedirs(runtime_directory, mode=0o755, exist_ok=True)
    system_bus_socket = Path(socket_path)
    if socket_is_connectable(socket_path):
        return None

    if system_bus_socket.exists():
        if not system_bus_socket.is_socket():
            raise DbusStartupError(
                f"D-Bus socket path exists but is not a socket: {socket_path}"
            )
        system_bus_socket.unlink()

    dbus_process = process_factory(
        [dbus_daemon_path, "--system", "--nofork", "--nopidfile"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    startup_deadline = monotonic_function() + readiness_timeout_seconds

    try:
        while monotonic_function() < startup_deadline:
            if dbus_process.poll() is not None:
                raise DbusStartupError(
                    f"dbus-daemon exited before its socket became ready: {socket_path}"
                )
            if socket_is_connectable(socket_path):
                return dbus_process
            sleep_function(0.1)

        raise DbusStartupError(
            f"dbus-daemon did not create a connectable system bus within "
            f"{readiness_timeout_seconds:g} seconds: {socket_path}"
        )
    except Exception:
        _stop_dbus_process(dbus_process)
        if system_bus_socket.exists() and not socket_is_connectable(socket_path):
            system_bus_socket.unlink()
        raise


def _is_system_bus_connectable(socket_path: str) -> bool:
    """Return whether a process accepts a connection at the bus socket."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as bus_socket:
        bus_socket.settimeout(0.25)
        try:
            bus_socket.connect(socket_path)
        except OSError:
            return False
        return True


def _stop_dbus_process(dbus_process: subprocess.Popen) -> None:
    """Terminate a failed D-Bus startup process without leaving it behind."""
    if dbus_process.poll() is not None:
        return
    dbus_process.terminate()
    try:
        dbus_process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        dbus_process.kill()
        dbus_process.wait(timeout=5)
