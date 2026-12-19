"""Small ServiceNow Table API client.

Reads are retried. Creates are not retried blindly: after a timeout the server may already have
saved the record, so the caller's lookup decides whether to send it again.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Iterator
from urllib.parse import urlsplit

import httpx

from incident_rag.config import Settings

log = logging.getLogger(__name__)
MAX_TRIES = 5


class ServiceNowError(RuntimeError):
    pass


class UnknownOutcome(ServiceNowError):
    """A write may or may not have reached the instance."""


class ServiceNowClient:
    def __init__(self, url: str, username: str, password: str, *, transport: httpx.BaseTransport | None = None, sleep: Callable[[float], None] = time.sleep):
        parts = urlsplit(url)
        # The password goes out with every request, so refuse anything that is not an instance over TLS.
        if parts.scheme != "https" or not (parts.hostname or "").endswith(".service-now.com") or parts.username:
            raise ServiceNowError("INCIDENT_RAG_SN_INSTANCE_URL must look like https://<instance>.service-now.com")
        self.url = f"https://{parts.hostname}"
        self._sleep = sleep
        self._http = httpx.Client(
            base_url=self.url, auth=(username, password), timeout=60, transport=transport, follow_redirects=False,
            headers={"Accept": "application/json", "User-Agent": "incident-rag"},
        )

    @classmethod
    def from_settings(cls, s: Settings) -> ServiceNowClient:
        if not (s.sn_instance_url and s.sn_username and s.sn_password):
            raise ServiceNowError("Set INCIDENT_RAG_SN_INSTANCE_URL, INCIDENT_RAG_SN_USERNAME and INCIDENT_RAG_SN_PASSWORD in .env")
        return cls(s.sn_instance_url, s.sn_username, s.sn_password.get_secret_value())

    def close(self) -> None:
        self._http.close()

    def _send(self, method: str, path: str, *, params: dict | None = None, json: dict | None = None) -> Any:
        safe_to_repeat = method in ("GET", "PATCH")
        for attempt in range(1, MAX_TRIES + 1):
            try:
                r = self._http.request(method, path, params=params, json=json)
            except httpx.ConnectError as e:  # never reached the server
                problem: Exception = e
            except httpx.TransportError as e:
                if not safe_to_repeat:
                    raise UnknownOutcome(f"{method} {path}: {type(e).__name__}") from e
                problem = e
            else:
                if r.status_code == 429:  # rejected before processing, so any method can be repeated
                    problem = ServiceNowError("rate limited (429)")
                    if attempt < MAX_TRIES:
                        after = r.headers.get("Retry-After", "")
                        self._sleep(min(int(after), 120) if after.isdigit() else 2**attempt)
                        continue
                elif r.status_code >= 500:
                    if not safe_to_repeat:
                        raise UnknownOutcome(f"{method} {path}: HTTP {r.status_code}")
                    problem = ServiceNowError(f"HTTP {r.status_code}")
                else:
                    return self._body(method, path, r)
            if attempt < MAX_TRIES:
                self._sleep(2**attempt)
        raise ServiceNowError(f"{method} {path} failed after {MAX_TRIES} tries: {problem}")

    @staticmethod
    def _body(method: str, path: str, r: httpx.Response) -> Any:
        if r.status_code == 204:
            return None
        if r.status_code == 401:
            raise ServiceNowError("Login failed (401). Check the user name and password in .env.")
        if r.is_redirect or "json" not in r.headers.get("content-type", ""):
            raise ServiceNowError("The instance did not answer with JSON. A developer instance may be hibernating: log in to wake it, then try again.")
        body = r.json()
        if r.status_code >= 400:
            err = body.get("error") or {}
            raise ServiceNowError(f"{method} {path}: HTTP {r.status_code} {err.get('message', '')} {err.get('detail') or ''}".strip())
        return body["result"]

    # -- Table API ---------------------------------------------------------------------------------
    def query(self, table: str, query: str = "", fields: list[str] | None = None, *, display: str = "false", page: int = 200) -> Iterator[dict]:
        """All records that match an encoded query. display='all' returns {value, display_value} per field."""
        ordered = f"{query}^ORDERBYsys_id" if query else "ORDERBYsys_id"
        offset = 0
        while True:
            params = {"sysparm_query": ordered, "sysparm_limit": page, "sysparm_offset": offset,
                      "sysparm_display_value": display, "sysparm_exclude_reference_link": "true"}
            if fields:
                params["sysparm_fields"] = ",".join(fields)
            rows = self._send("GET", f"/api/now/table/{table}", params=params)
            yield from rows
            if len(rows) < page:
                return
            offset += page

    def first(self, table: str, query: str, fields: list[str] | None = None) -> dict | None:
        return next(self.query(table, query, fields, page=1), None)

    def create(self, table: str, record: dict, *, find: Callable[[], dict | None]) -> dict:
        """Create a record. `find` looks it up by a unique value if the outcome of a create is unknown."""
        for _ in range(3):
            try:
                return self._send("POST", f"/api/now/table/{table}", params={"sysparm_exclude_reference_link": "true"}, json=record)
            except UnknownOutcome as e:
                log.warning("%s; checking whether the record exists", e)
                self._sleep(5)
                if found := find():
                    return found
        raise ServiceNowError(f"Could not create a record in {table}")

    def update(self, table: str, sys_id: str, record: dict) -> dict:
        return self._send("PATCH", f"/api/now/table/{table}/{sys_id}", params={"sysparm_exclude_reference_link": "true"}, json=record)

    def delete(self, table: str, sys_id: str) -> None:
        self._send("DELETE", f"/api/now/table/{table}/{sys_id}")
