# flareproxy

`flareproxy` gives you a username-and-password-protected SOCKS5 proxy. It sends proxy traffic through Cloudflare WARP and is intended for Linux.

Choose one way to run it:

- **Docker Compose:** recommended for most users. Dependencies stay in the container.
- **No Docker:** install WARP and GOST on Linux, then run the Python app directly. Use the included `systemd` example to keep it running after logout and restart it if it fails.

The default proxy port is `1180`. Docker publishes it on `127.0.0.1` only. The native install also binds to `127.0.0.1` by default.

## Before you start

- Review and accept Cloudflare's terms yourself before setting `WARP_ACCEPT_TOS=true`. The app uses WARP's non-interactive TOS option when starting.
- Use a strong SOCKS5 password. Do not share the proxy on a public interface unless you understand the access-control and firewall implications.
- Do not run this app at the same time as another `warp-svc` service on the same Linux installation. The app starts and supervises its own WARP daemon.
- WARP uses MASQUE over HTTP/3 here. The network must allow outbound UDP to Cloudflare; see Cloudflare's [firewall requirements](https://developers.cloudflare.com/cloudflare-one/team-and-resources/devices/cloudflare-one-client/deployment/firewall/).

## Option 1: Run with Docker Compose

### 1. Install Docker

Install Docker Engine and its Compose plugin for your Linux distribution. Confirm Compose is available:

```sh
docker compose version
```

### 2. Configure the proxy

From the project folder:

```sh
chmod 600 docker-compose.yml
openssl rand -hex 24
nano docker-compose.yml
```

All Docker configuration is in `docker-compose.yml`; no `.env` file is required. In the commented `environment` section, fill in `SOCKS5_USER` and paste the random password from `openssl` into `SOCKS5_PASS`. Change `WARP_ACCEPT_TOS` to `"true"` only after reviewing and agreeing to Cloudflare's terms. The shipped file defaults to `"false"` and empty credentials, so the application refuses to start until configured.

If upgrading from the old version, transfer your settings from the old `.env` into the Compose file before recreating the container. If changing the internal SOCKS5 port, update the container-side port mapping too.

**Keep your configured Compose file private. Never commit it with real credentials.** If you develop with Git or regularly pull updates, you can instead copy the unconfigured file to the ignored `docker-compose.local.yml`, set its permissions to 600, and edit that copy. Use `docker compose -f docker-compose.local.yml` instead of `docker compose` in every command below. Review upstream configuration changes when updating your local copy.

### 3. Start it

```sh
docker compose up -d --build
docker compose ps
docker compose logs -f flareproxy
```

The console shows `INFO` and higher. Debug-level lines from `warp-svc` are filtered before they reach the application console; informational, warning, and error messages remain visible. This controls console output without changing the WARP daemon itself.

The Compose file gives the container only the `NET_ADMIN` capability needed by WARP. It does **not** use `privileged: true`. The Docker image includes `dbus-daemon`; Compose starts a private system bus before WARP. The D-Bus socket stays inside the container and is not published. The GOST listener binds inside the container, while Docker exposes the host port only on `127.0.0.1:1180`.

Compose also exposes the health endpoint at `http://127.0.0.1:8080/health`. The host binding is loopback-only. The server binds inside the container for Docker forwarding, so containers attached to the `flareproxy_default` network can also query this unauthenticated status endpoint; attach only trusted containers to that network.

### 4. Check WARP and test the proxy

```sh
docker compose exec flareproxy warp-cli --accept-tos status
```

Look for `Connected` and `Network: healthy`. Then test an HTTPS request. Replace the sample credentials with the values in your configured Compose file:

```sh
curl --socks5-hostname 'USER:PASSWORD@127.0.0.1:1180' \
  -o /dev/null -w 'HTTP %{http_code}\n' \
  https://www.cloudflare.com/cdn-cgi/trace
```

The response should be HTTP 200. To confirm WARP egress, request the trace without `-o /dev/null` and look for `warp=on`:

```sh
curl --socks5-hostname 'USER:PASSWORD@127.0.0.1:1180' \
  https://www.cloudflare.com/cdn-cgi/trace
```

You can stop it without deleting its saved WARP registration:

```sh
docker compose down
```

### Health endpoint

Request the JSON health status:

```sh
curl -i http://127.0.0.1:8080/health
```

The endpoint returns HTTP `200` when WARP and GOST are healthy, or `503` when either is degraded. The JSON includes WARP and GOST status plus rolling average request rates:

```json
{
  "status": "healthy",
  "warp_status": "connected",
  "gost_status": "running",
  "average_requests_per_second": 0.0,
  "average_requests_per_minute": 0.0,
  "average_requests_per_hour": 0.0,
  "average_requests_per_day": 0.0
}
```

Each rate uses its matching rolling window: the last second, minute, hour, or day. The collector samples GOST's request counter once per second and stores one aggregate per sample, not individual request records. Seven days is capped at 604,800 sample rows; a local SQLite test with that many rows occupied about 16 MB. SQLite prunes samples older than seven days; Docker Compose stores the database in a separate `flareproxy-health-data` volume so recreating the container does not erase the rates. Until a full window of history exists, rates are normalized over the available recorded period.

For a native Linux install, the health endpoint defaults to `127.0.0.1:8080`. Set `HEALTH_BIND_ADDRESS=0.0.0.0` only if you intentionally need network access and have secured that access.

To delete both the saved WARP registration and health history, use `docker compose down -v`. The next start will register WARP again and begin collecting new rates.

## Option 2: Run without Docker

This option installs WARP and GOST on the Linux host. The app itself uses only Python's standard library; there are no `pip` packages to install.

### 1. Install the prerequisites

Install Python 3.10 or newer, `curl`, and `less`. On Ubuntu or another apt-based system:

```sh
sudo apt update
sudo apt install -y python3 curl less
```

Install the official Cloudflare WARP Linux package. Follow Cloudflare's [Linux installation guide](https://developers.cloudflare.com/warp-client/get-started/linux/) for your distribution. For an apt-based system, install the package after setting up Cloudflare's package repository:

```sh
sudo apt install cloudflare-warp
```

The project uses GOST `v3.2.5`, matching the version in the tested Docker image. Use GOST's [official installer](https://github.com/go-gost/gost/blob/master/install.sh). It checks the release checksum by default:

```sh
curl -fsSL https://raw.githubusercontent.com/go-gost/gost/master/install.sh \
  -o "$HOME/gost-install.sh"
less "$HOME/gost-install.sh"
sudo bash "$HOME/gost-install.sh" --version v3.2.5
rm "$HOME/gost-install.sh"
gost -V
```

Check that the required programs are available:

```sh
python3 --version
command -v warp-cli
command -v warp-svc
gost -V
```

The app expects `warp-cli`, `warp-svc`, and `gost` in the normal Linux locations. A root GOST install uses `/usr/local/bin/gost`.

### 2. Put the project and credentials in place

From the project folder, copy the application files to `/opt/flareproxy`, then create a root-only environment file:

```sh
sudo install -d -m 755 /opt/flareproxy
sudo cp -a app.py utils /opt/flareproxy/
sudo install -d -m 700 /etc/flareproxy
sudo sh -c 'test -e /etc/flareproxy/flareproxy.env || install -m 600 /dev/null /etc/flareproxy/flareproxy.env'
sudo nano /etc/flareproxy/flareproxy.env
```

For native Linux only, fill in the root-owned environment file with the settings below. Set your own username and a strong password (generate one with `openssl rand -hex 24`). Use shell-compatible values because the foreground example sources this file. Change the terms setting to true only after reviewing and accepting Cloudflare's terms.

```ini
WARP_ACCEPT_TOS=false
SOCKS5_USER=
SOCKS5_PASS=
SOCKS5_BASE_PORT=1180
SOCKS5_PORTS=1
SOCKS5_BIND_ADDRESS=127.0.0.1
GOST_LOGGER_LEVEL=info
HEALTH_BIND_ADDRESS=127.0.0.1
HEALTH_PORT=8080
HEALTH_DATABASE_PATH=/var/lib/flareproxy/health.sqlite3
GOST_METRICS_ADDRESS=127.0.0.1:9000
```

`SOCKS5_BIND_ADDRESS=127.0.0.1` keeps the native proxy reachable only from this machine. Do not change it to `0.0.0.0` unless you intentionally want network access and have independently secured that access.

### 3. Avoid starting two WARP daemons

The [Linux WARP package](https://developers.cloudflare.com/warp-client/get-started/linux/) normally runs `warp-svc` as a systemd service. This app starts and supervises its own `warp-svc` process. If the package service is active, stop and disable it before using the native flareproxy service:

```sh
sudo systemctl disable --now warp-svc.service
```

This makes flareproxy take over WARP on that host. To return to the package-managed WARP service later, stop flareproxy first, then run `sudo systemctl enable --now warp-svc.service`.

### 4. Run in the foreground once

The foreground run is useful for the first test. It runs as root because the WARP daemon needs network-administration privileges:

```sh
sudo bash -c 'set -a; . /etc/flareproxy/flareproxy.env; set +a; exec /usr/bin/python3 /opt/flareproxy/app.py'
```

Leave this terminal open for the test. In another terminal, test the proxy using the same curl command from the Docker section, with the native credentials. Press `Ctrl+C` to stop it.

### 5. Keep it running with systemd (recommended)

Create a service file:

```sh
sudo nano /etc/systemd/system/flareproxy.service
```

Paste this in:

```ini
[Unit]
Description=flareproxy authenticated WARP SOCKS5 proxy
Wants=network-online.target
After=network-online.target
Conflicts=warp-svc.service

[Service]
Type=simple
User=root
WorkingDirectory=/opt/flareproxy
EnvironmentFile=/etc/flareproxy/flareproxy.env
ExecStart=/usr/bin/python3 /opt/flareproxy/app.py
Restart=on-failure
RestartSec=5
UMask=0077
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
```

Enable and start it:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now flareproxy.service
sudo systemctl status flareproxy.service --no-pager
```

Follow its logs:

```sh
sudo journalctl -u flareproxy.service -f
```

Stop it with:

```sh
sudo systemctl disable --now flareproxy.service
```

The unit runs as root so it can start WARP. Only use this native method if you are comfortable running the project as a root-owned service.

### Alternative: quick background run with `nohup`

Use this for a short test, not as a replacement for systemd. `nohup` does not restart the app if it crashes.

```sh
sudo install -d -m 700 /var/log/flareproxy
sudo bash -c 'set -a; . /etc/flareproxy/flareproxy.env; set +a; nohup /usr/bin/python3 /opt/flareproxy/app.py >> /var/log/flareproxy/flareproxy.log 2>&1 < /dev/null & echo $! > /run/flareproxy.pid'
```

View the log and stop the process:

```sh
sudo tail -f /var/log/flareproxy/flareproxy.log
sudo kill "$(sudo cat /run/flareproxy.pid)"
```

## Troubleshooting

- **WARP is not `Connected`:** check `docker compose logs -f flareproxy` or `sudo journalctl -u flareproxy.service -f`. Confirm the container has `NET_ADMIN` (Docker) or that the native service is running as root.
- **The proxy port responds but websites do not load:** check WARP status and test through the proxy. A running SOCKS5 listener alone does not prove WARP egress.
- **Cloudflare trace does not show `warp=on`:** confirm you used `--socks5-hostname` and the correct proxy credentials.
- **Native install says it cannot contact the daemon:** check that `warp-svc.service` is stopped before starting flareproxy, and check the flareproxy logs.
- **D-Bus warning still appears:** check that the logs show `D-Bus system bus is ready.` before WARP starts. Confirm the container has `/run/dbus/system_bus_socket` with `docker compose exec flareproxy test -S /run/dbus/system_bus_socket`.

## Configuration reference

- `WARP_ACCEPT_TOS`: must be `true` after you review and agree to Cloudflare's terms.
- `SOCKS5_USER` and `SOCKS5_PASS`: both are required; the app refuses to start without them.
- `SOCKS5_BASE_PORT`: SOCKS5 port; default `1180`.
- `SOCKS5_PORTS`: number of sequential listeners; default `1`.
- `SOCKS5_BIND_ADDRESS`: native listener address; defaults to `127.0.0.1`. Docker Compose sets the container-side listener to `0.0.0.0` and still publishes the host port on loopback only.
- `GOST_LOGGER_LEVEL`: GOST log verbosity; default `info`.
- `HEALTH_BIND_ADDRESS`: health HTTP bind address; defaults to `127.0.0.1`.
- `HEALTH_PORT`: health HTTP port; default `8080`.
- `HEALTH_DATABASE_PATH`: SQLite history database path; default `/var/lib/flareproxy/health.sqlite3`.
- `GOST_METRICS_ADDRESS`: internal GOST metrics bind address; default `127.0.0.1:9000`. Do not publish this port.

Keep the configured Docker Compose file and the native-only `/etc/flareproxy/flareproxy.env` private. Do not commit real credentials. The legacy `.env` file is no longer used by Docker configuration.

## Star History

[![Star History Chart](https://api.star-history.com/chart?repos=techroy23/flareproxy&type=timeline&logscale&legend=bottom-right)](https://www.star-history.com/?repos=techroy23%2Fflareproxy&type=timeline&logscale=&legend=bottom-right)
