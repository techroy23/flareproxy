from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path

from utils.request_metrics import (
    RequestCounterCollector,
    RequestHistoryStore,
    parse_gost_request_total,
)


class GostMetricParsingTests(unittest.TestCase):
    def test_sums_request_counters_for_all_gost_services(self):
        metrics_text = (
            "# HELP gost_service_requests_total Total number of requests.\n"
            "# TYPE gost_service_requests_total counter\n"
            'gost_service_requests_total{host="host-0",service="socks5-1180"} 12\n'
            'gost_service_requests_total{host="host-0",service="socks5-1181"} 8\n'
            'gost_service_requests_in_flight{host="host-0",service="socks5-1180"} 1\n'
        )

        self.assertEqual(parse_gost_request_total(metrics_text), 20)

    def test_returns_zero_when_gost_has_not_counted_any_requests_yet(self):
        metrics_text = 'gost_services{host="host-0"} 1\n'

        self.assertEqual(parse_gost_request_total(metrics_text), 0)

    def test_rejects_metrics_without_any_samples(self):
        with self.assertRaisesRegex(ValueError, "metrics response"):
            parse_gost_request_total("# HELP gost_services Current services.\n")

    def test_rejects_fractional_request_counter_values(self):
        with self.assertRaisesRegex(ValueError, "integer"):
            parse_gost_request_total("gost_service_requests_total 1.5\n")


class RequestHistoryStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temporary_directory.name) / "health.sqlite3"

    def tearDown(self):
        self.temporary_directory.cleanup()

    def test_persists_rolling_request_rates_across_store_restarts(self):
        request_history_store = RequestHistoryStore(str(self.database_path))
        request_history_store.record_request_delta(1_000, 2)
        request_history_store.record_request_delta(1_030, 3)
        request_history_store.record_request_delta(1_060, 0)
        del request_history_store

        reopened_store = RequestHistoryStore(str(self.database_path))
        request_rates = reopened_store.get_rates(now_timestamp=1_060)

        self.assertEqual(request_rates["average_requests_per_minute"], 5.0)
        self.assertEqual(request_rates["average_requests_per_hour"], 300.0)
        self.assertEqual(request_rates["average_requests_per_day"], 7_200.0)

    def test_uses_exact_sample_times_at_rolling_window_boundary(self):
        request_history_store = RequestHistoryStore(str(self.database_path))
        request_history_store.record_request_delta(1_000.0, 7)
        request_history_store.record_request_delta(1_000.5, 2)
        request_history_store.record_request_delta(1_060.1, 3)

        request_rates = request_history_store.get_rates(now_timestamp=1_060.5)

        self.assertEqual(request_rates["average_requests_per_minute"], 3.0)

    def test_excludes_sample_at_the_open_rolling_window_boundary(self):
        request_history_store = RequestHistoryStore(str(self.database_path))
        request_history_store.record_request_delta(1_000.0, 0)
        request_history_store.record_request_delta(1_001.0, 2)
        request_history_store.record_request_delta(1_002.0, 3)

        request_rates = request_history_store.get_rates(now_timestamp=1_002.0)

        self.assertEqual(request_rates["average_requests_per_second"], 3.0)

    def test_accepts_subsecond_samples_in_an_existing_integer_affinity_database(self):
        with (
            closing(sqlite3.connect(self.database_path)) as database_connection,
            database_connection,
        ):
            database_connection.execute(
                "CREATE TABLE second_buckets ("
                "bucket_start INTEGER PRIMARY KEY, request_count INTEGER NOT NULL)"
            )
            database_connection.execute(
                "CREATE TABLE minute_buckets ("
                "bucket_start INTEGER PRIMARY KEY, request_count INTEGER NOT NULL)"
            )
            database_connection.execute(
                "CREATE TABLE health_metadata ("
                "metadata_key TEXT PRIMARY KEY, metadata_value REAL NOT NULL)"
            )
            database_connection.execute(
                "INSERT INTO second_buckets VALUES (1000, 3)"
            )

        request_history_store = RequestHistoryStore(str(self.database_path))
        request_history_store.record_request_delta(1_000.5, 2)

        with (
            closing(sqlite3.connect(self.database_path)) as database_connection,
            database_connection,
        ):
            stored_samples = database_connection.execute(
                "SELECT sampled_at, request_count, typeof(sampled_at) "
                "FROM request_samples ORDER BY sampled_at"
            ).fetchall()

        self.assertEqual(
            stored_samples,
            [(1000.0, 3, "real"), (1_000.5, 2, "real")],
        )

    def test_prunes_second_buckets_older_than_seven_days_after_long_gap(self):
        request_history_store = RequestHistoryStore(str(self.database_path), retention_days=7)
        old_sample_time = 1_000
        recent_sample_time = old_sample_time + (8 * 24 * 60 * 60)
        request_history_store.record_request_delta(old_sample_time, 6)
        request_history_store.record_request_delta(recent_sample_time, 4)

        with (
            closing(sqlite3.connect(self.database_path)) as database_connection,
            database_connection,
        ):
            retained_buckets = database_connection.execute(
                "SELECT sampled_at FROM request_samples ORDER BY sampled_at"
            ).fetchall()

        self.assertEqual(retained_buckets, [(recent_sample_time,)])
        self.assertEqual(
            request_history_store.get_rates(now_timestamp=recent_sample_time)[
                "average_requests_per_day"
            ],
            4.0,
        )


class RequestCounterCollectorTests(unittest.TestCase):
    def test_persists_counter_deltas_and_handles_a_counter_reset(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            request_history_store = RequestHistoryStore(
                str(Path(temporary_directory) / "health.sqlite3")
            )
            counter_values = iter([5, 8, 2])
            sample_times = iter([1_000, 1_001, 1_002])
            collector = RequestCounterCollector(
                metrics_url="http://127.0.0.1:9000/metrics",
                request_history_store=request_history_store,
                fetch_request_total=lambda metrics_url: next(counter_values),
                current_time=lambda: next(sample_times),
            )

            collector.collect_once()
            collector.collect_once()
            collector.collect_once()

            self.assertEqual(
                request_history_store.get_rates(now_timestamp=1_002)[
                    "average_requests_per_minute"
                ],
                150.0,
            )
            self.assertTrue(collector.metrics_available)


if __name__ == "__main__":
    unittest.main()
