"""Bounded same-origin HTML fetching used for server-side static population reads."""

from __future__ import annotations

import threading
import time
from queue import SimpleQueue
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

FETCH_TIMEOUT_SECONDS = 20.0
_ACCEPT_HTML = "text/html,application/xhtml+xml"


def _deadline_result(url: str) -> dict[str, Any]:
    return {"url": url, "ok": False, "error": "static fetch deadline exhausted", "deadline_exceeded": True}


def _expired(deadline: float | None) -> bool:
    return deadline is not None and time.monotonic() >= deadline


def _origin_parts(url: str) -> tuple[str, str, int | None]:
    parsed = urlparse(url)
    return parsed.scheme, parsed.hostname or "", parsed.port


def _same_origin(url: str, origin: str) -> bool:
    return _origin_parts(url) == _origin_parts(origin)


def _cookie_applies(cookie: dict[str, Any], url: str) -> bool:
    """Browser cookie matching: domain, path prefix, and Secure only over https."""
    parsed = urlparse(url)
    hostname, path = parsed.hostname or "", parsed.path or "/"
    domain = str(cookie.get("domain") or "").lstrip(".")
    if not domain or not (hostname == domain or hostname.endswith(f".{domain}")):
        return False
    if cookie.get("secure") and parsed.scheme != "https":
        return False
    cookie_path = str(cookie.get("path") or "/")
    return path == cookie_path or path.startswith(cookie_path.rstrip("/") + "/") or cookie_path == "/"


def _cookie_header(cookies: list[dict[str, Any]], url: str) -> str:
    hostname = urlparse(url).hostname or ""
    chosen: dict[str, tuple[int, str]] = {}
    for cookie in cookies:
        name, value = str(cookie.get("name") or ""), str(cookie.get("value") or "")
        if not name or not _cookie_applies(cookie, url):
            continue
        exact = 1 if hostname == str(cookie.get("domain") or "").lstrip(".") else 0
        if exact >= chosen.get(name, (-1, ""))[0]:
            chosen[name] = (exact, value)
    return "; ".join(f"{name}={value}" for name, (_exact, value) in sorted(chosen.items()))


def _read_bounded(response: httpx.Response, max_bytes: int, deadline: float | None = None) -> tuple[str, str]:
    chunks: list[bytes] = []
    total = 0
    chunks_iter = iter(response.iter_bytes())
    while True:
        if _expired(deadline):
            return "", "static fetch deadline exhausted"
        try:
            chunk = next(chunks_iter)
        except StopIteration:
            break
        if _expired(deadline):
            return "", "static fetch deadline exhausted"
        total += len(chunk)
        if total > max_bytes:
            return "", f"response exceeds {max_bytes} bytes"
        chunks.append(chunk)
    encoding = response.encoding or "utf-8"
    return b"".join(chunks).decode(encoding, errors="replace"), ""


def _fetch_response(url: str, response: httpx.Response, max_bytes: int, deadline: float | None = None) -> dict[str, Any]:
    final_url = str(response.url)
    content_type = response.headers.get("content-type", "")
    if response.status_code >= 400:
        return {"url": url, "finalUrl": final_url, "ok": False, "status": response.status_code, "error": f"HTTP {response.status_code}"}
    if content_type and "html" not in content_type and "xml" not in content_type:
        return {"url": url, "finalUrl": final_url, "ok": False, "status": response.status_code, "error": f"unsupported content-type {content_type}"}
    html, error = _read_bounded(response, max_bytes, deadline)
    if error:
        if _expired(deadline):
            return _deadline_result(url)
        return {"url": url, "finalUrl": final_url, "ok": False, "status": response.status_code, "error": error}
    return {"url": url, "finalUrl": final_url, "ok": True, "status": response.status_code, "bytes": len(html), "html": html}


def _request_headers(cookies: list[dict[str, Any]], url: str) -> dict[str, str]:
    cookie = _cookie_header(cookies, url)
    return {"accept": _ACCEPT_HTML, **({"cookie": cookie} if cookie else {})}


def _fetch_one_impl(
    client: httpx.Client, url: str, origin: str, max_bytes: int, cookies: list[dict[str, Any]],
    deadline: float | None = None, timeout_seconds: float = FETCH_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    current = url
    try:
        for _redirects in range(6):
            if _expired(deadline):
                return _deadline_result(url)
            if not _same_origin(current, origin):
                return {"url": url, "ok": False, "error": f"redirect left the same origin: {current}"}
            request_options: dict[str, Any] = {}
            if deadline is not None:
                remaining = min(timeout_seconds, deadline - time.monotonic())
                if remaining <= 0:
                    return _deadline_result(url)
                request_options["timeout"] = httpx.Timeout(remaining, connect=min(3.0, remaining))
            with client.stream("GET", current, headers=_request_headers(cookies, current), follow_redirects=False, **request_options) as response:
                if _expired(deadline):
                    return _deadline_result(url)
                if response.is_redirect:
                    location = response.headers.get("location", "")
                    if not location:
                        return {"url": url, "ok": False, "status": response.status_code, "error": "redirect without a location"}
                    current = urljoin(str(response.url), location)
                    continue
                return _fetch_response(url, response, max_bytes, deadline)
        return {"url": url, "ok": False, "error": "too many redirects"}
    except httpx.TimeoutException as exc:
        if _expired(deadline):
            return _deadline_result(url)
        return {"url": url, "ok": False, "error": str(exc) or "timed out", "timeout": True}
    except httpx.HTTPError as exc:
        if _expired(deadline):
            return _deadline_result(url)
        return {"url": url, "ok": False, "error": str(exc), "transient": True}


def _fetch_one(
    client: httpx.Client, url: str, origin: str, max_bytes: int, cookies: list[dict[str, Any]],
    deadline: float | None = None, timeout_seconds: float = FETCH_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    started = time.monotonic()
    result = _fetch_one_impl(client, url, origin, max_bytes, cookies, deadline, timeout_seconds)
    result["elapsed_seconds"] = time.monotonic() - started
    return result


def _worker(
    work: SimpleQueue,
    urls: list[str],
    origin: str,
    max_bytes: int,
    cookies: list[dict[str, Any]],
    user_agent: str,
    out: list[dict[str, Any] | None],
    timeout_seconds: float,
    deadline: float | None,
) -> None:
    if _expired(deadline):
        return
    headers = {"user-agent": user_agent} if user_agent else {}
    timeout = httpx.Timeout(timeout_seconds, connect=min(3.0, timeout_seconds))
    with httpx.Client(timeout=timeout, follow_redirects=False, headers=headers, trust_env=False) as client:
        while True:
            item = work.get()
            if item is None:
                return
            if _expired(deadline):
                return
            out[item] = _fetch_one(client, urls[item], origin, max_bytes, cookies, deadline, timeout_seconds)


def fetch_html_documents(
    urls: list[str],
    *,
    origin: str,
    cookies: list[dict[str, Any]],
    concurrency: int,
    max_bytes: int,
    user_agent: str = "",
    timeout_seconds: float = FETCH_TIMEOUT_SECONDS,
    deadline: float | None = None,
) -> list[dict[str, Any]]:
    """Fetch URLs in input order, marking unfinished slots when the monotonic deadline ends.

    A blocking socket operation may finish in its worker after return, within its request
    timeout. Workers check the deadline before further reads, redirects, or queued URLs.
    """
    if not urls:
        return []
    if _expired(deadline):
        return [_deadline_result(url) for url in urls]
    workers = max(1, min(int(concurrency), len(urls)))
    work: SimpleQueue = SimpleQueue()
    for index in range(len(urls)):
        work.put(index)
    for _ in range(workers):
        work.put(None)
    out: list[dict[str, Any] | None] = [None] * len(urls)
    threads = [
        threading.Thread(target=_worker, args=(work, urls, origin, max_bytes, list(cookies), user_agent, out, timeout_seconds, deadline), daemon=True)
        for _ in range(workers)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=None if deadline is None else max(0.0, deadline - time.monotonic()))
    # Snapshot results: workers finishing an in-flight read after the deadline must not
    # mutate the returned batch or schedule additional URLs. Unfinished slots are retryable.
    return [
        item if item is not None else (
            _deadline_result(urls[index]) if deadline is not None else
            {"url": urls[index], "ok": False, "error": "fetch worker did not complete", "transient": True}
        )
        for index, item in enumerate(list(out))
    ]
