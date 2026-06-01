from __future__ import annotations

import logging
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

log = logging.getLogger(__name__)


class FrappeError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def _normalize_url(url: str) -> str:
    """
    Ensure URL is valid for requests library.
    Fixes:
      - missing http/https
      - trailing spaces
    """
    url = url.strip()

    if not url:
        raise ValueError("Frappe URL is empty")

    if " " in url:
        raise ValueError(f"Invalid Frappe URL (contains spaces): {url}")

    if not url.startswith(("http://", "https://")):
        url = "http://" + url

    return url.rstrip("/")


class FrappeClient:
    def __init__(
        self,
        url: str,
        api_key: str,
        api_secret: str,
        timeout: int = 30,
        max_retries: int = 5,
        backoff_factor: float = 1.5,
    ):
        self.base_url = _normalize_url(url)
        self.timeout = timeout

        self._session = self._build_session(max_retries, backoff_factor)
        self._session.headers.update(
            {
                "Authorization": f"token {api_key}:{api_secret}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            }
        )

        self._employee_cache: dict[str, str | None] = {}

    # ------------------------------------------------------------
    # HTTP session
    # ------------------------------------------------------------
    @staticmethod
    def _build_session(max_retries: int, backoff_factor: float) -> requests.Session:
        session = requests.Session()

        retry = Retry(
            total=max_retries,
            backoff_factor=backoff_factor,
            status_forcelist={429, 500, 502, 503, 504},
            allowed_methods={"GET", "POST"},
            raise_on_status=False,
        )

        adapter = HTTPAdapter(max_retries=retry)
        session.mount("http://", adapter)
        session.mount("https://", adapter)

        return session

    # ------------------------------------------------------------
    # Internal request helper
    # ------------------------------------------------------------
    def _request(self, method: str, endpoint: str, **kwargs) -> dict:
        url = f"{self.base_url}{endpoint}"

        try:
            resp = self._session.request(
                method,
                url,
                timeout=self.timeout,
                **kwargs,
            )
        except Exception as exc:
            raise FrappeError(f"Network error calling Frappe: {exc}")

        # Try JSON safely
        try:
            data = resp.json()
        except Exception:
            data = {"raw": resp.text}

        if not resp.ok:
            msg = data.get("message") or data.get("exc") or resp.text
            raise FrappeError(msg, resp.status_code)

        return data

    # ------------------------------------------------------------
    # Health check
    # ------------------------------------------------------------
    def ping(self) -> dict:
        """
        Lightweight health check.
        Works across most Frappe versions.
        """
        try:
            data = self._request("GET", "/api/method/frappe.ping")
            return {
                "ok": True,
                "response": data,
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc),
            }

    # ------------------------------------------------------------
    # Employee lookup
    # ------------------------------------------------------------
    def get_employee_id(self, device_uid: str) -> str | None:
        """
        Map biometric device UID → Frappe Employee.
        Cached for performance.
        """
        if device_uid in self._employee_cache:
            return self._employee_cache[device_uid]

        try:
            data = self._request(
                "GET",
                "/api/resource/Employee",
                params={
                    "filters": f'[["attendance_device_id","=","{device_uid}"]]',
                    "fields": '["name"]',
                    "limit": 1,
                },
            )

            employee = None
            items = data.get("data") or []

            if items:
                employee = items[0]["name"]

            self._employee_cache[device_uid] = employee
            return employee

        except Exception as exc:
            log.warning("Employee lookup failed for %s: %s", device_uid, exc)
            return None

    # ------------------------------------------------------------
    # Check-in creation (idempotent-safe)
    # ------------------------------------------------------------
    def post_checkin(
        self,
        *,
        employee: str,
        log_type: str,
        time: str,
        device_id: str | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "employee": employee,
            "log_type": log_type,
            "time": time,
            "device_id": device_id or "",
        }

        try:
            data = self._request(
                "POST",
                "/api/resource/Employee Checkin",
                json=payload,
            )

            return data.get("data", {}).get("name", "UNKNOWN")

        except FrappeError as exc:
            # Frappe duplicate handling varies by config/version
            if exc.status_code == 409 or "Duplicate" in str(exc):
                log.debug(
                    "Duplicate checkin ignored employee=%s time=%s",
                    employee,
                    time,
                )
                return "DUPLICATE"

            raise

    # ------------------------------------------------------------
    # Optional: safe bulk sync helper
    # ------------------------------------------------------------
    def post_checkins_bulk(self, records: list[dict]) -> list[str]:
        """
        Safer batch wrapper (still sequential to avoid API stress)
        """
        results = []

        for r in records:
            try:
                doc = self.post_checkin(
                    employee=r["employee"],
                    log_type=r["log_type"],
                    time=r["time"],
                    device_id=r.get("device_id"),
                )
                results.append(doc)
            except Exception as exc:
                log.error("Checkin failed: %s", exc)
                results.append("FAILED")

        return results