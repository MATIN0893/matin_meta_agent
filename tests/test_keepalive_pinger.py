import os
import sys
import unittest
from unittest.mock import patch

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from services import keepalive_pinger


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code


class TestKeepalivePinger(unittest.TestCase):

    def test_default_targets(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MATIN_KEEPALIVE_TARGETS", None)
            targets = keepalive_pinger.get_targets()
        self.assertEqual(len(targets), 2)
        self.assertTrue(all(url.startswith("https://") for url in targets))
        self.assertIn("matin-forge-cloud.onrender.com", targets[1])

    def test_targets_from_env_deduplicated(self):
        raw = "https://a.example/health, https://b.example/health, https://a.example/health"
        with patch.dict(os.environ, {"MATIN_KEEPALIVE_TARGETS": raw}):
            targets = keepalive_pinger.get_targets()
        self.assertEqual(targets, ["https://a.example/health", "https://b.example/health"])

    def test_interval_clamped_and_default(self):
        with patch.dict(os.environ, {"MATIN_KEEPALIVE_INTERVAL": "10"}):
            self.assertEqual(keepalive_pinger.get_interval(), 60)
        with patch.dict(os.environ, {"MATIN_KEEPALIVE_INTERVAL": "120"}):
            self.assertEqual(keepalive_pinger.get_interval(), 120)
        with patch.dict(os.environ, {"MATIN_KEEPALIVE_INTERVAL": "abc"}):
            self.assertEqual(keepalive_pinger.get_interval(), keepalive_pinger.DEFAULT_INTERVAL)

    def test_ping_targets_records_results(self):
        before = keepalive_pinger.STATS["total_runs"]
        with patch.object(keepalive_pinger.requests, "get", return_value=FakeResponse(200)) as mocked:
            results = keepalive_pinger.ping_targets(["https://a.example/health"], timeout=5)
        self.assertEqual(results, {"https://a.example/health": 200})
        self.assertEqual(keepalive_pinger.STATS["total_runs"], before + 1)
        mocked.assert_called_once()

    def test_ping_targets_records_errors(self):
        with patch.object(keepalive_pinger.requests, "get", side_effect=RuntimeError("boom")) as mocked, \
                patch.object(keepalive_pinger.time, "sleep"):
            results = keepalive_pinger.ping_targets(["https://a.example/health"], timeout=5)
        self.assertIn("error", results["https://a.example/health"])
        self.assertEqual(mocked.call_count, keepalive_pinger.MAX_ATTEMPTS)

    def test_retry_on_429_then_success(self):
        with patch.object(keepalive_pinger.requests, "get",
                          side_effect=[FakeResponse(429), FakeResponse(200)]) as mocked, \
                patch.object(keepalive_pinger.time, "sleep") as slept:
            results = keepalive_pinger.ping_targets(["https://a.example/health"], timeout=5)
        self.assertEqual(results, {"https://a.example/health": 200})
        self.assertEqual(mocked.call_count, 2)
        slept.assert_called_once()

    def test_disabled_start_returns_none(self):
        with patch.dict(os.environ, {"MATIN_KEEPALIVE_ENABLED": "0"}):
            self.assertIsNone(keepalive_pinger.start_keepalive())


if __name__ == "__main__":
    unittest.main()
