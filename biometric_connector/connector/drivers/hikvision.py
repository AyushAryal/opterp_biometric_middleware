"""
connector/drivers/hikvision.py — driver for Hikvision access-control / attendance
devices via the ISAPI HTTP interface (JSON), with HTTP Digest auth.

Completely different transport from the ZK driver (HTTP/ISAPI vs pyzk's UDP/TCP binary),
which is the whole point of the driver seam — the engine is unaffected.

Connection config (device.connection):
    ip, port (default 80), username, password,
    use_https (bool, default false), verify_ssl (bool, default false),
    auth ("digest" | "basic", default "digest"),
    lookback_days (int, default 7)   # how far back to pull events when no cursor

Not implemented (Hikvision stores face/card, not portable fingerprint templates, and
this is untested against hardware): biometric template read/write — so the driver does
not advertise TEMPLATES_* and the engine won't attempt it.
"""
from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from requests.auth import HTTPBasicAuth, HTTPDigestAuth

from connector.drivers.base import BiometricDriver
from connector.models import (
    Capabilities,
    CommandResult,
    CommandType,
    ConnResult,
    DeviceCommand,
    DeviceInfo,
    DeviceUser,
    Direction,
    DriverError,
    Feature,
    PunchEvent,
)

log = logging.getLogger(__name__)

# Hikvision attendanceStatus → canonical direction
_ATT_MAP = {
    "checkIn": Direction.IN, "breakIn": Direction.IN, "overtimeIn": Direction.IN,
    "checkOut": Direction.OUT, "breakOut": Direction.OUT, "overtimeOut": Direction.OUT,
}


class HikvisionDriver(BiometricDriver):
    driver_name = "hikvision"
    display_name = "Hikvision (ISAPI)"

    def _tz(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.timezone or "UTC")
        except Exception:
            return ZoneInfo("UTC")

    def _base(self) -> str:
        c = self.connection
        scheme = "https" if c.get("use_https") else "http"
        port = int(c.get("port", 443 if c.get("use_https") else 80))
        return f"{scheme}://{c['ip']}:{port}"

    def _session(self) -> requests.Session:
        c = self.connection
        s = requests.Session()
        user, pw = c.get("username", "admin"), c.get("password", "")
        s.auth = HTTPBasicAuth(user, pw) if c.get("auth") == "basic" else HTTPDigestAuth(user, pw)
        s.verify = bool(c.get("verify_ssl", False))
        return s

    def _req(self, method: str, path: str, body: dict | None = None) -> dict:
        url = self._base() + path
        try:
            r = self._session().request(
                method, url, json=body,
                timeout=int(self.connection.get("timeout", 10)),
            )
        except Exception as exc:
            raise DriverError(f"ISAPI {method} {path} network error: {exc}")
        try:
            data = r.json()
        except Exception:
            data = {"_raw": r.text}
        if not r.ok:
            msg = data.get("statusString") or data.get("errorMsg") or data.get("_raw") or r.reason
            raise DriverError(f"ISAPI {path} HTTP {r.status_code}: {msg}")
        return data

    # ── identity ────────────────────────────────────────────────
    def capabilities(self) -> Capabilities:
        return Capabilities.of(
            features=[Feature.ATTENDANCE_READ, Feature.USERS_READ, Feature.USERS_WRITE],
            commands=[CommandType.RESTART, CommandType.SET_TIME, CommandType.OPEN_DOOR],
        )

    def test_connection(self) -> ConnResult:
        import time
        t0 = time.time()
        try:
            info = self.device_info()
            return ConnResult(ok=True, device_id=self.device_id, info=info,
                              latency_ms=round((time.time() - t0) * 1000, 1))
        except Exception as exc:
            return ConnResult(ok=False, device_id=self.device_id, error=str(exc))

    def device_info(self) -> DeviceInfo:
        data = self._req("GET", "/ISAPI/System/deviceInfo?format=json")
        d = data.get("DeviceInfo")
        if not d and "_raw" in data:   # some firmwares ignore ?format=json → XML
            import re
            raw = data["_raw"]
            def g(tag):
                m = re.search(rf"<{tag}>(.*?)</{tag}>", raw)
                return m.group(1) if m else None
            d = {"serialNumber": g("serialNumber"), "firmwareVersion": g("firmwareVersion"),
                 "model": g("model") or g("deviceType")}
        d = d or {}
        return DeviceInfo(
            device_id=self.device_id,
            serial=d.get("serialNumber") or "unknown",
            firmware=d.get("firmwareVersion") or "unknown",
            platform=d.get("model") or "hikvision",
        )

    # ── attendance (AcsEvent search) ────────────────────────────
    def fetch_attendance(self, since: datetime | None = None) -> list[PunchEvent]:
        tz = self._tz()
        if since is None:
            since = datetime.now(timezone.utc) - timedelta(days=int(self.connection.get("lookback_days", 7)))
        start = since.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S%z")
        end = datetime.now(tz).strftime("%Y-%m-%dT%H:%M:%S%z")
        start = start[:-2] + ":" + start[-2:]   # +0545 → +05:45
        end = end[:-2] + ":" + end[-2:]

        search_id = uuid.uuid4().hex
        pos, events, seen = 0, [], set()
        while True:
            resp = self._req("POST", "/ISAPI/AccessControl/AcsEvent?format=json", {
                "AcsEventCond": {
                    "searchID": search_id, "searchResultPosition": pos, "maxResults": 50,
                    "major": 5, "minor": 0, "startTime": start, "endTime": end,
                }
            }).get("AcsEvent", {})
            infos = resp.get("InfoList", []) or []
            for it in infos:
                emp = it.get("employeeNoString") or (str(it["employeeNo"]) if it.get("employeeNo") else None)
                t = it.get("time")
                if not emp or not t:
                    continue
                try:
                    ts = datetime.fromisoformat(t).astimezone(timezone.utc)
                except Exception:
                    continue
                key = (emp, ts)
                if key in seen:
                    continue
                seen.add(key)
                events.append(PunchEvent(
                    device_id=self.device_id, device_uid=emp, timestamp=ts,
                    direction=_ATT_MAP.get(it.get("attendanceStatus", ""), Direction.UNKNOWN),
                    raw={"minor": it.get("minor"), "attendanceStatus": it.get("attendanceStatus")},
                ))
            got = int(resp.get("numOfMatches", len(infos)) or 0)
            pos += max(got, len(infos))
            if resp.get("responseStatusStrg") != "MORE" or not infos:
                break
        log.info("%s: fetched %d Hikvision events", self.device_id, len(events))
        return events

    # ── users / provisioning ────────────────────────────────────
    def list_users(self) -> list[DeviceUser]:
        search_id = uuid.uuid4().hex
        pos, out = 0, []
        while True:
            resp = self._req("POST", "/ISAPI/AccessControl/UserInfo/Search?format=json", {
                "UserInfoSearchCond": {"searchID": search_id, "searchResultPosition": pos, "maxResults": 50}
            }).get("UserInfoSearch", {})
            users = resp.get("UserInfo", []) or []
            for u in users:
                out.append(DeviceUser(
                    uid=str(u.get("employeeNo", "")),
                    name=u.get("name", ""),
                    privilege=1 if u.get("userType") == "administrator" else 0,
                ))
            got = int(resp.get("numOfMatches", len(users)) or 0)
            pos += max(got, len(users))
            if resp.get("responseStatusStrg") != "MORE" or not users:
                break
        return out

    def _user_body(self, user: DeviceUser) -> dict:
        return {"UserInfo": {
            "employeeNo": str(user.uid),
            "name": user.name[:32] or f"User {user.uid}",
            "userType": "administrator" if user.privilege else "normal",
            "Valid": {"enable": True, "beginTime": "2020-01-01T00:00:00", "endTime": "2037-12-31T23:59:59"},
        }}

    def upsert_user(self, user: DeviceUser) -> None:
        body = self._user_body(user)
        try:
            self._req("POST", "/ISAPI/AccessControl/UserInfo/Record?format=json", body)
        except DriverError:
            # already exists → modify
            self._req("PUT", "/ISAPI/AccessControl/UserInfo/Modify?format=json", body)
        log.info("%s: upserted Hikvision user %s", self.device_id, user.uid)

    def delete_user(self, uid: str) -> None:
        self._req("PUT", "/ISAPI/AccessControl/UserInfo/Delete?format=json",
                  {"UserInfoDelCond": {"EmployeeNoList": [{"employeeNo": str(uid)}]}})
        log.info("%s: deleted Hikvision user %s", self.device_id, uid)

    # ── commands ────────────────────────────────────────────────
    def execute(self, cmd: DeviceCommand) -> CommandResult:
        try:
            if cmd.type == CommandType.RESTART:
                self._req("PUT", "/ISAPI/System/reboot")
            elif cmd.type == CommandType.SET_TIME:
                now = datetime.now(self._tz()).strftime("%Y-%m-%dT%H:%M:%S")
                self._req("PUT", "/ISAPI/System/time?format=json",
                          {"Time": {"timeMode": "manual", "localTime": now}})
            elif cmd.type == CommandType.OPEN_DOOR:
                door = int(cmd.payload.get("door", 1))
                self._req("PUT", f"/ISAPI/AccessControl/RemoteControl/door/{door}?format=json",
                          {"RemoteControlDoor": {"cmd": "open"}})
            else:
                return CommandResult(ok=False, error=f"unsupported command '{cmd.type}'")
            return CommandResult(ok=True, output="ok")
        except Exception as exc:
            return CommandResult(ok=False, error=str(exc))
