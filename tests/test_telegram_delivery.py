import unittest
from io import BytesIO
from unittest.mock import Mock, patch

import requests

from telegram_delivery import telegram_post


class TelegramDeliveryTests(unittest.TestCase):
    @patch("telegram_delivery.time.sleep")
    @patch("telegram_delivery.requests.post")
    def test_retries_connection_reset_then_succeeds(self, post, sleep):
        response = Mock()
        response.status_code = 200
        response.json.return_value = {"ok": True}
        post.side_effect = [requests.ConnectionError("connection reset"), response]

        result = telegram_post("https://api.telegram.org/test", json={"text": "x"})

        self.assertIs(result, response)
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(1)

    @patch("telegram_delivery.time.sleep")
    @patch("telegram_delivery.requests.post")
    def test_retries_server_error_and_honors_retry_after(self, post, sleep):
        busy = Mock()
        busy.status_code = 429
        busy.headers = {"Retry-After": "3"}
        ok = Mock()
        ok.status_code = 200
        ok.json.return_value = {"ok": True}
        post.side_effect = [busy, ok]

        self.assertIs(telegram_post("https://api.telegram.org/test"), ok)
        sleep.assert_called_once_with(3.0)

    @patch("telegram_delivery.time.sleep")
    @patch("telegram_delivery.requests.post")
    def test_rewinds_chart_stream_before_retry(self, post, sleep):
        stream = BytesIO(b"chart-bytes")
        ok = Mock()
        ok.status_code = 200
        ok.json.return_value = {"ok": True}
        def consume_then_reset(*args, **kwargs):
            kwargs["files"]["photo"][1].read()
            raise requests.ConnectionError("reset")

        def verify_rewound(*args, **kwargs):
            self.assertEqual(kwargs["files"]["photo"][1].read(), b"chart-bytes")
            return ok

        calls = {"count": 0}
        def dispatch(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                return consume_then_reset(*args, **kwargs)
            return verify_rewound(*args, **kwargs)

        post.side_effect = dispatch

        telegram_post(
            "https://api.telegram.org/test",
            files={"photo": ("chart.png", stream, "image/png")},
        )

        self.assertEqual(post.call_count, 2)

    @patch("telegram_delivery.time.sleep")
    @patch("telegram_delivery.requests.post")
    def test_does_not_retry_permanent_client_error(self, post, sleep):
        bad = Mock()
        bad.status_code = 400
        bad.raise_for_status.side_effect = requests.HTTPError("bad request")
        post.return_value = bad

        with self.assertRaises(requests.HTTPError):
            telegram_post("https://api.telegram.org/test")

        post.assert_called_once()
        sleep.assert_not_called()

    @patch("telegram_delivery.time.sleep")
    @patch("telegram_delivery.requests.post")
    def test_stops_after_bounded_network_retries(self, post, sleep):
        post.side_effect = requests.Timeout("timed out")

        with self.assertRaises(requests.Timeout):
            telegram_post("https://api.telegram.org/test", attempts=3)

        self.assertEqual(post.call_count, 3)
        self.assertEqual(sleep.call_count, 2)


if __name__ == "__main__":
    unittest.main()
