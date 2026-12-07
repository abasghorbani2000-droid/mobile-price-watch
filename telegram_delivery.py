"""Bounded retry wrapper for Telegram Bot API delivery."""
import time

import requests


def _rewind_uploads(files):
    for value in (files or {}).values():
        if isinstance(value, tuple) and len(value) >= 2:
            stream = value[1]
            if hasattr(stream, "seek"):
                stream.seek(0)


def telegram_post(url, *, data=None, json=None, files=None, timeout=30, attempts=3):
    """Retry transient transport failures, HTTP 429 and 5xx; never retry permanent 4xx."""
    for attempt in range(attempts):
        try:
            _rewind_uploads(files)
            response = requests.post(
                url, data=data, json=json, files=files, timeout=timeout
            )
            status_code = getattr(response, "status_code", 200)
            if not isinstance(status_code, int):
                status_code = 200
            if status_code == 429 or status_code >= 500:
                if attempt + 1 >= attempts:
                    response.raise_for_status()
                retry_after = response.headers.get("Retry-After")
                try:
                    delay = min(30.0, max(0.0, float(retry_after))) if retry_after else 2 ** attempt
                except ValueError:
                    delay = 2 ** attempt
                time.sleep(delay)
                continue
            response.raise_for_status()
            payload = response.json()
            if not payload.get("ok"):
                error_code = payload.get("error_code")
                if error_code == 429 and attempt + 1 < attempts:
                    time.sleep(min(30.0, 2 ** attempt))
                    continue
                raise RuntimeError(f"Telegram API rejected request: {payload}")
            return response
        except (requests.Timeout, requests.ConnectionError):
            if attempt + 1 >= attempts:
                raise
            time.sleep(2 ** attempt)
    raise RuntimeError("Telegram delivery failed after retries.")
