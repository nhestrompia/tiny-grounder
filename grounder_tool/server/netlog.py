"""Incremental HAR-entry network logging for live web surfaces."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


class NetLog:
    """Write one HAR entry per finished or failed request, flushing every line.

    The incremental format survives a killed benchmark server. `tools.webarena score` wraps the lines in a HAR
    envelope for the official evaluator.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self.path.open("a", encoding="utf-8")
        self._closed = False

    @staticmethod
    def _pairs(headers: dict[str, str]) -> list[dict[str, str]]:
        return [{"name": name, "value": value} for name, value in headers.items()]

    def attach(self, context: Any) -> None:
        """Attach Playwright request listeners to one browser context."""

        def entry(request, finished: bool) -> None:
            try:
                response = request.response() if finished else None
                req = {
                    "method": request.method,
                    "url": request.url,
                    "httpVersion": "HTTP/1.1",
                    "headers": self._pairs(request.all_headers()),
                    "queryString": [],
                    "cookies": [],
                    "headersSize": -1,
                    "bodySize": -1,
                }
                body = request.post_data
                if body is not None:
                    req["postData"] = {"mimeType": request.headers.get("content-type", ""), "text": body}
                if response is not None:
                    headers = response.all_headers()
                    res = {
                        "status": response.status,
                        "statusText": response.status_text,
                        "httpVersion": "HTTP/1.1",
                        "headers": self._pairs(headers),
                        "cookies": [],
                        "redirectURL": headers.get("location", ""),
                        "content": {"size": -1, "mimeType": headers.get("content-type", "")},
                        "headersSize": -1,
                        "bodySize": -1,
                    }
                else:
                    res = {
                        "status": 0,
                        "statusText": "",
                        "httpVersion": "",
                        "headers": [],
                        "cookies": [],
                        "redirectURL": "",
                        "content": {"size": 0, "mimeType": ""},
                        "headersSize": -1,
                        "bodySize": -1,
                    }
                self._fh.write(json.dumps({
                    "startedDateTime": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
                    "time": 0,
                    "request": req,
                    "response": res,
                    "cache": {},
                    "timings": {},
                    "_resourceType": request.resource_type,
                }) + "\n")
                self._fh.flush()
            except Exception:
                # Network logging must never change the behaviour of the surface being measured.
                pass

        context.on("requestfinished", lambda request: entry(request, True))
        context.on("requestfailed", lambda request: entry(request, False))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._fh.close()
        except Exception:
            pass
