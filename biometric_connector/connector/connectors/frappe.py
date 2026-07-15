"""
connector/connectors/frappe.py — HRMS connector for Frappe HR / ERPNext.

This is the single, real Frappe client. It replaces BOTH of the old parallel
implementations (``frappe_client.FrappeClient`` and the broken ``frappe_sync`` path)
and moves every Frappe-specific field/doctype name into ``options`` so an ERPNext
customization is a config change, not a code change.
"""
from __future__ import annotations

import logging
from datetime import datetime

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from connector.connectors.base import HRMSConnector
from connector.tzutil import get_tz
from connector.models import (
    Capabilities,
    CanonicalCheckin,
    CanonicalEmployee,
    CheckinChange,
    ConnResult,
    ConnectorError,
    Direction,
    Feature,
    PushResult,
)

log = logging.getLogger(__name__)


def _normalize_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise ConnectorError("Frappe URL is empty")
    if " " in url:
        raise ConnectorError(f"Invalid Frappe URL (contains spaces): {url}")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url   # hosted Frappe/ERPNext is https; http would 301→https and
                                 # downgrade POST→GET (writes silently become reads)
    return url.rstrip("/")


class FrappeConnector(HRMSConnector):
    connector_name = "frappe"
    display_name = "Frappe HR / ERPNext"

    # option defaults — override any of these in config hrms.options
    DEFAULT_OPTIONS = {
        "employee_doctype": "Employee",
        "checkin_doctype": "Employee Checkin",
        "device_id_field": "attendance_device_id",
        "skip_auto_attendance": 1,
        "active_status": "Active",
        "checkin_extra": {},   # extra fields merged into every checkin (site customizations)
        "timezone": "UTC",
        "timeout": 30,
        "max_retries": 5,
        "backoff_factor": 2.0,
    }

    def __init__(self, connection: dict, options: dict | None = None) -> None:
        super().__init__(connection, {**self.DEFAULT_OPTIONS, **(options or {})})
        self.base_url = _normalize_url(connection.get("url", ""))
        self.timeout = int(self.options["timeout"])
        self._session = self._build_session()
        self._session.headers.update({
            "Authorization": f"token {connection.get('api_key','')}:{connection.get('api_secret','')}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })
        self._emp_cache: dict[str, str | None] = {}

    def _build_session(self) -> requests.Session:
        s = requests.Session()
        retry = Retry(
            total=int(self.options["max_retries"]),
            backoff_factor=float(self.options["backoff_factor"]),
            status_forcelist={429, 500, 502, 503, 504},
            allowed_methods={"GET", "POST", "PUT"},
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        s.mount("http://", adapter)
        s.mount("https://", adapter)
        return s

    def _req(self, method: str, endpoint: str, **kw) -> dict:
        url = f"{self.base_url}{endpoint}"
        try:
            resp = self._session.request(method, url, timeout=self.timeout, **kw)
        except Exception as exc:
            raise ConnectorError(f"Network error calling Frappe: {exc}")
        try:
            data = resp.json()
        except Exception:
            data = {"raw": resp.text}
        if not resp.ok:
            msg = data.get("message") or data.get("exc") or resp.text
            err = ConnectorError(f"Frappe {resp.status_code}: {msg}")
            err.status_code = resp.status_code  # type: ignore[attr-defined]
            raise err
        return data

    def _tz(self):
        return get_tz(self.options.get("timezone"))

    # ── identity ────────────────────────────────────────────────
    def capabilities(self) -> Capabilities:
        return Capabilities.of(features=[
            Feature.ATTENDANCE_READ,     # push checkins (sink)
            Feature.USERS_READ,          # list employees (source for provisioning)
            Feature.USERS_WRITE,         # write device id back
        ])

    def test_connection(self) -> ConnResult:
        try:
            self._req("GET", "/api/method/frappe.ping")
            return ConnResult(ok=True)
        except Exception as exc:
            return ConnResult(ok=False, error=str(exc))

    # ── attendance sink ─────────────────────────────────────────
    def push_checkin(self, event: CanonicalCheckin) -> PushResult:
        # Frappe stores naive datetimes in the site timezone
        local = event.timestamp.astimezone(self._tz())
        doc = {
            "doctype": self.options["checkin_doctype"],
            "employee": event.employee_ext_id,
            "log_type": event.direction.value if event.direction != Direction.UNKNOWN else "",
            "time": local.strftime("%Y-%m-%d %H:%M:%S"),
            "device_id": event.device_id,
            "skip_auto_attendance": self.options["skip_auto_attendance"],
        }
        doc.update(self.options.get("checkin_extra") or {})   # site-specific fields (e.g. lat/long)
        # Use frappe.client.insert — a plain POST to /api/resource is treated as a list
        # query (no create) on some site configs; the method endpoint creates reliably.
        try:
            data = self._req("POST", "/api/method/frappe.client.insert", json={"doc": doc})
            msg = data.get("message")
            ref = msg.get("name") if isinstance(msg, dict) else None
            return PushResult(ok=True, ref=ref)
        except ConnectorError as exc:
            if getattr(exc, "status_code", None) == 409 or "Duplicate" in str(exc):
                return PushResult(ok=True, duplicate=True)
            return PushResult(ok=False, error=str(exc))

    # ── employee source ─────────────────────────────────────────
    def _to_employee(self, row: dict) -> CanonicalEmployee:
        did = row.get(self.options["device_id_field"])
        return CanonicalEmployee(
            ext_id=row["name"],
            name=row.get("employee_name", row["name"]),
            code=str(row.get(self.options["device_id_field"]) or ""),
            active=(row.get("status") == self.options["active_status"]) if row.get("status") else True,
            department=row.get("department", "") or "",
            device_uids=[str(did)] if did else [],
            raw=row,
        )

    def list_employees(self, changed_since: datetime | None = None) -> list[CanonicalEmployee]:
        did = self.options["device_id_field"]
        fields = f'["name","employee_name","status","department","{did}"]'
        filters = []
        if changed_since is not None:
            filters.append(["modified", ">=", changed_since.strftime("%Y-%m-%d %H:%M:%S")])
        out: list[CanonicalEmployee] = []
        start, page = 0, 100
        while True:
            params = {"fields": fields, "limit_start": start, "limit_page_length": page}
            if filters:
                params["filters"] = str(filters).replace("'", '"')
            data = self._req("GET", f"/api/resource/{self.options['employee_doctype']}", params=params)
            rows = data.get("data") or []
            out.extend(self._to_employee(r) for r in rows)
            if len(rows) < page:
                break
            start += page
        log.info("Frappe: listed %d employees", len(out))
        return out

    def get_employee(self, ext_id: str) -> CanonicalEmployee | None:
        try:
            data = self._req("GET", f"/api/resource/{self.options['employee_doctype']}/{ext_id}")
            return self._to_employee(data.get("data", {}))
        except ConnectorError:
            return None

    def resolve_employee(self, device_id: str, device_uid: str) -> str | None:
        if device_uid in self._emp_cache:
            return self._emp_cache[device_uid]
        did = self.options["device_id_field"]
        try:
            data = self._req(
                "GET", f"/api/resource/{self.options['employee_doctype']}",
                params={"filters": f'[["{did}","=","{device_uid}"]]', "fields": '["name"]', "limit_page_length": 1},
            )
            items = data.get("data") or []
            emp = items[0]["name"] if items else None
        except Exception as exc:
            log.warning("Employee resolve failed for %s: %s", device_uid, exc)
            emp = None
        self._emp_cache[device_uid] = emp
        return emp

    def set_device_uid(self, ext_id: str, device_uid: str) -> bool:
        did = self.options["device_id_field"]
        try:
            self._req("PUT", f"/api/resource/{self.options['employee_doctype']}/{ext_id}", json={did: device_uid})
            self._emp_cache[device_uid] = ext_id
            return True
        except Exception as exc:
            log.error("Frappe: failed to set %s=%s on %s: %s", did, device_uid, ext_id, exc)
            return False

    # ── corrections ─────────────────────────────────────────────
    def list_checkin_changes(self, since: datetime) -> list[CheckinChange]:
        local = since.astimezone(self._tz()).strftime("%Y-%m-%d %H:%M:%S")
        data = self._req(
            "GET", f"/api/resource/{self.options['checkin_doctype']}",
            params={
                "filters": f'[["modified",">=","{local}"]]',
                "fields": '["name","employee","time","log_type","modified"]',
                "limit_page_length": 500,
            },
        )
        out = []
        for r in data.get("data") or []:
            try:
                ts = datetime.strptime(r["time"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=self._tz())
            except Exception:
                continue
            out.append(CheckinChange(employee_ext_id=r["employee"], timestamp=ts, op="edit", ref=r["name"]))
        return out
