"""Collect GOST request counters and retain compact rolling history in SQLite."""

from __future__ import annotations

from contextlib import closing
from http.client import HTTPException
import math
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Callable
from urllib.error import URLError
from urllib.request import urlopen


REQUEST_COUNTER_PATTERN = re.compile(
    r"^gost_service_requests_total(?:\{[^}]*\})?\s+([0-9.eE+-]+)(?:\s+.*)?$"
)
DEFAULT_RETENTION_DAYS = 7


def parse_gost_request_total(metrics_text: str) -> int:
    """Sum the GOST Prometheus request counter across all proxy services."""
    total_requests = 0
    counter_found = False
    for metric_line in metrics_text.splitlines():
        metric_match = REQUEST_COUNTER_PATTERN.match(metric_line.strip())
        if metric_match is None:
            continue
        try:
            counter_value = float(metric_match.group(1))
        except ValueError as error:
            raise ValueError("GOST request counter contains an invalid value.") from error
        if not math.isfinite(counter_value) or counter_value < 0:
            raise ValueError("GOST request counter contains an invalid value.")
        if not counter_value.is_integer():
            raise ValueError("GOST request counter values must be integers.")
        total_requests += int(counter_value)
        counter_found = True

    if not counter_found:
        has_metric_sample = any(
            metric_line.strip() and not metric_line.lstrip().startswith("#")
            for metric_line in metrics_text.splitlines()
        )
        if has_metric_sample:
            return 0
        raise ValueError("GOST metrics response does not contain any metric samples.")
    return total_requests


def fetch_gost_request_total(metrics_url: str, timeout_seconds: float = 3) -> int:
    """Fetch and parse the internal GOST Prometheus metrics endpoint."""
    with urlopen(metrics_url, timeout=timeout_seconds) as metrics_response:
        metrics_body = metrics_response.read().decode("utf-8", errors="replace")
    return parse_gost_request_total(metrics_body)


class RequestHistoryStore:
    """Persist request-counter samples with a fixed retention window."""

    def __init__(
        self,
        database_path: str,
        retention_days: int = DEFAULT_RETENTION_DAYS,
    ) -> None:
        if retention_days < 1:
            raise ValueError("retention_days must be at least 1.")
        self.database_path = Path(database_path)
        self.retention_seconds = retention_days * 24 * 60 * 60
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize_database()

    def _connect(self) -> sqlite3.Connection:
        database_connection = sqlite3.connect(self.database_path, timeout=5)
        database_connection.execute("PRAGMA busy_timeout = 5000")
        database_connection.execute("PRAGMA synchronous = NORMAL")
        return database_connection

    def _initialize_database(self) -> None:
        with closing(self._connect()) as database_connection, database_connection:
            database_connection.execute(
                "CREATE TABLE IF NOT EXISTS second_buckets ("
                "bucket_start REAL PRIMARY KEY, request_count INTEGER NOT NULL)"
            )
            database_connection.execute(
                "CREATE TABLE IF NOT EXISTS minute_buckets ("
                "bucket_start INTEGER PRIMARY KEY, request_count INTEGER NOT NULL)"
            )
            database_connection.execute(
                "CREATE TABLE IF NOT EXISTS health_metadata ("
                "metadata_key TEXT PRIMARY KEY, metadata_value REAL NOT NULL)"
            )
            database_connection.execute(
                "CREATE TABLE IF NOT EXISTS request_samples ("
                "sampled_at REAL PRIMARY KEY, request_count INTEGER NOT NULL)"
            )
            database_connection.execute(
                "INSERT OR IGNORE INTO request_samples (sampled_at, request_count) "
                "SELECT bucket_start, request_count FROM second_buckets"
            )
        os.chmod(self.database_path, 0o600)

    def record_request_delta(self, sampled_at: float, request_delta: int) -> None:
        """Add a non-negative counter delta at its observation timestamp."""
        if request_delta < 0:
            raise ValueError("request_delta must not be negative.")

        minute_retention_cutoff = int(sampled_at) // 60 * 60 - self.retention_seconds
        second_retention_cutoff = sampled_at - self.retention_seconds

        with closing(self._connect()) as database_connection, database_connection:
            database_connection.execute(
                "INSERT INTO request_samples (sampled_at, request_count) VALUES (?, ?) "
                "ON CONFLICT(sampled_at) DO UPDATE SET "
                "request_count = request_count + excluded.request_count",
                (sampled_at, request_delta),
            )
            database_connection.execute(
                "DELETE FROM request_samples WHERE sampled_at < ?",
                (second_retention_cutoff,),
            )
            database_connection.execute(
                "DELETE FROM second_buckets WHERE bucket_start < ?",
                (int(second_retention_cutoff),),
            )
            database_connection.execute(
                "DELETE FROM minute_buckets WHERE bucket_start < ?",
                (minute_retention_cutoff,),
            )
            database_connection.execute(
                "INSERT INTO health_metadata (metadata_key, metadata_value) "
                "VALUES ('history_start', ?) ON CONFLICT(metadata_key) DO UPDATE SET "
                "metadata_value = MAX(metadata_value, "
                "excluded.metadata_value - ?)",
                (sampled_at, self.retention_seconds),
            )

    def get_rates(self, now_timestamp: float | None = None) -> dict[str, float]:
        """Return rolling average request rates in their named time units."""
        current_timestamp = time.time() if now_timestamp is None else now_timestamp
        rate_windows = {
            "average_requests_per_second": (1, 1),
            "average_requests_per_minute": (60, 60),
            "average_requests_per_hour": (60 * 60, 60 * 60),
            "average_requests_per_day": (24 * 60 * 60, 24 * 60 * 60),
        }
        rate_values = {}

        with closing(self._connect()) as database_connection, database_connection:
            metadata_row = database_connection.execute(
                "SELECT metadata_value FROM health_metadata "
                "WHERE metadata_key = 'history_start'"
            ).fetchone()
            history_start = current_timestamp if metadata_row is None else metadata_row[0]

            for rate_name, (window_seconds, unit_seconds) in rate_windows.items():
                window_start = max(
                    current_timestamp - window_seconds,
                    history_start,
                )
                coverage_seconds = max(1.0, current_timestamp - window_start)
                window_start_operator = ">=" if window_start == history_start else ">"
                request_count_row = database_connection.execute(
                    "SELECT COALESCE(SUM(request_count), 0) FROM request_samples "
                    f"WHERE sampled_at {window_start_operator} ? AND sampled_at <= ?",
                    (window_start, current_timestamp),
                ).fetchone()
                request_count = int(request_count_row[0])
                rate_values[rate_name] = round(
                    request_count / coverage_seconds * unit_seconds,
                    6,
                )

        return rate_values


class RequestCounterCollector:
    """Poll GOST's cumulative request counter and save observed deltas."""

    def __init__(
        self,
        metrics_url: str,
        request_history_store: RequestHistoryStore,
        fetch_request_total: Callable[[str], int] = fetch_gost_request_total,
        current_time: Callable[[], float] = time.time,
        poll_interval_seconds: float = 1,
    ) -> None:
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be greater than zero.")
        self.metrics_url = metrics_url
        self.request_history_store = request_history_store
        self.fetch_request_total = fetch_request_total
        self.current_time = current_time
        self.poll_interval_seconds = poll_interval_seconds
        self._previous_request_total: int | None = None
        self._stop_event = threading.Event()
        self._collector_thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._metrics_available = False
        self._last_successful_sample: float | None = None

    @property
    def metrics_available(self) -> bool:
        """Report whether the most recent GOST metrics scrape succeeded."""
        with self._state_lock:
            return self._metrics_available

    @property
    def last_successful_sample(self) -> float | None:
        """Return the timestamp of the most recent successful scrape."""
        with self._state_lock:
            return self._last_successful_sample

    def collect_once(self) -> bool:
        """Fetch one counter sample and persist its non-negative delta."""
        try:
            current_request_total = self.fetch_request_total(self.metrics_url)
            if current_request_total < 0:
                raise ValueError("GOST request counter must not be negative.")
            previous_request_total = self._previous_request_total
            if previous_request_total is None:
                # Establish a baseline; do not attribute pre-scrape traffic to one instant.
                request_delta = 0
            elif current_request_total >= previous_request_total:
                request_delta = current_request_total - previous_request_total
            else:
                request_delta = current_request_total
            sample_time = self.current_time()
            self.request_history_store.record_request_delta(sample_time, request_delta)
            self._previous_request_total = current_request_total
        except (HTTPException, OSError, URLError, UnicodeError, ValueError, sqlite3.Error):
            with self._state_lock:
                self._metrics_available = False
            return False

        with self._state_lock:
            self._metrics_available = True
            self._last_successful_sample = sample_time
        return True

    def start(self) -> None:
        """Start the background metrics polling thread once."""
        if self._collector_thread is not None and self._collector_thread.is_alive():
            return
        self._stop_event.clear()
        self._collector_thread = threading.Thread(
            target=self._collect_repeatedly,
            name="gost-request-counter-collector",
            daemon=True,
        )
        self._collector_thread.start()

    def stop(self) -> None:
        """Stop the polling thread and wait for its current request to finish."""
        self._stop_event.set()
        if self._collector_thread is not None:
            self._collector_thread.join(timeout=self.poll_interval_seconds + 5)
            self._collector_thread = None

    def _collect_repeatedly(self) -> None:
        while not self._stop_event.is_set():
            self.collect_once()
            self._stop_event.wait(self.poll_interval_seconds)
