"""Validated runtime settings and GOST proxy configuration."""

from dataclasses import dataclass
import ipaddress
import json
from typing import Mapping


@dataclass(frozen=True)
class ProxySettings:
    """Settings required to expose one authenticated SOCKS5 listener."""

    warp_accept_tos: bool
    socks5_ports: int
    socks5_base_port: int
    socks5_bind_address: str
    socks5_username: str
    socks5_password: str
    warp_proxy_address: str
    warp_proxy_port: int
    gost_log_level: str


def load_settings(environment: Mapping[str, str]) -> ProxySettings:
    """Read environment settings and reject unsafe or invalid configurations."""
    if environment.get("WARP_ACCEPT_TOS", "false").strip().lower() != "true":
        raise ValueError(
            "Set WARP_ACCEPT_TOS=true only after reviewing and agreeing to Cloudflare's terms."
        )

    proxy_username = environment.get("SOCKS5_USER", "").strip()
    proxy_password = environment.get("SOCKS5_PASS", "")
    if not proxy_username or not proxy_password:
        raise ValueError("Both SOCKS5_USER and SOCKS5_PASS must be set to enable authentication.")

    raw_bind_address = environment.get("SOCKS5_BIND_ADDRESS", "127.0.0.1").strip()
    try:
        socks5_bind_address = str(ipaddress.IPv4Address(raw_bind_address))
    except ipaddress.AddressValueError as error:
        raise ValueError("SOCKS5_BIND_ADDRESS must be a valid IPv4 address.") from error

    port_count = _read_integer(environment, "SOCKS5_PORTS", "1", minimum=1)
    base_port = _read_integer(environment, "SOCKS5_BASE_PORT", "1180", minimum=1)
    warp_proxy_port = _read_integer(environment, "WARP_PROXY_PORT", "6969", minimum=1)
    end_port = base_port + port_count - 1
    if end_port > 65535:
        raise ValueError("SOCKS5_BASE_PORT and SOCKS5_PORTS exceed the valid port range.")
    if not 1 <= warp_proxy_port <= 65535:
        raise ValueError("WARP_PROXY_PORT must be between 1 and 65535.")

    log_level = environment.get("GOST_LOGGER_LEVEL", "info").strip().lower()
    if log_level not in {"trace", "debug", "info", "warn", "error", "fatal"}:
        raise ValueError("GOST_LOGGER_LEVEL must be trace, debug, info, warn, error, or fatal.")

    return ProxySettings(
        warp_accept_tos=True,
        socks5_ports=port_count,
        socks5_base_port=base_port,
        socks5_bind_address=socks5_bind_address,
        socks5_username=proxy_username,
        socks5_password=proxy_password,
        warp_proxy_address=environment.get("WARP_PROXY_ADDRESS", "127.0.0.1"),
        warp_proxy_port=warp_proxy_port,
        gost_log_level=log_level,
    )


def _read_integer(
    environment: Mapping[str, str],
    setting_name: str,
    default_value: str,
    minimum: int,
) -> int:
    raw_value = environment.get(setting_name, default_value)
    try:
        parsed_value = int(raw_value)
    except ValueError as error:
        raise ValueError(f"{setting_name} must be an integer.") from error
    if parsed_value < minimum:
        raise ValueError(f"{setting_name} must be at least {minimum}.")
    return parsed_value


def build_gost_config(settings: ProxySettings) -> dict:
    """Build GOST config routing authenticated SOCKS5 through WARP's proxy."""
    services = []
    for offset in range(settings.socks5_ports):
        services.append({
            "name": f"socks5-{settings.socks5_base_port + offset}",
            "addr": f"{settings.socks5_bind_address}:{settings.socks5_base_port + offset}",
            "handler": {
                "type": "socks5",
                "auth": {
                    "username": settings.socks5_username,
                    "password": settings.socks5_password,
                },
                "chain": "warp-chain",
            },
        })

    return {
        "log": {"level": settings.gost_log_level},
        "services": services,
        "chains": [{
            "name": "warp-chain",
            "hops": [{
                "name": "warp-hop",
                "nodes": [{
                    "name": "warp-socks5",
                    "addr": f"{settings.warp_proxy_address}:{settings.warp_proxy_port}",
                    "connector": {"type": "socks5"},
                }],
            }],
        }],
    }


def write_gost_config(settings: ProxySettings, destination_path: str) -> None:
    """Write the generated GOST configuration with owner-only permissions."""
    from pathlib import Path
    import os
    import tempfile

    config_path = Path(destination_path)
    config_path.parent.mkdir(parents=True, exist_ok=True)
    # Create the replacement with restrictive permissions before writing secrets.
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=config_path.parent,
            prefix=".gost-config-", delete=False,
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(json.dumps(build_gost_config(settings), indent=2) + "\n")
        os.replace(temporary_path, config_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
