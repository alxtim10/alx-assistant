"""Client HTTP async untuk Google OAuth2 & Google Calendar API v3."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import urlencode

import httpx

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GOOGLE_CALENDAR_API = "https://www.googleapis.com/calendar/v3"

CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.events"


class CalendarError(Exception):
    """Kesalahan umum modul Calendar."""


class CalendarNotConnectedError(CalendarError):
    """Google Calendar belum terhubung."""


class CalendarAuthError(CalendarError):
    """Refresh token tidak valid atau sudah dicabut oleh pengguna."""


@dataclass
class CalendarEvent:
    id: str
    summary: str
    start: str  # ISO datetime atau YYYY-MM-DD (all-day)
    end: str
    all_day: bool = False
    location: str | None = None
    description: str | None = None
    meet_link: str | None = None
    html_link: str | None = None
    extended_private: dict[str, str] = field(default_factory=dict)


def _parse_google_event(raw: dict[str, Any]) -> CalendarEvent:
    start_obj = raw.get("start") or {}
    end_obj = raw.get("end") or {}
    all_day = "date" in start_obj and "dateTime" not in start_obj
    start = str(start_obj.get("dateTime") or start_obj.get("date") or "")
    end = str(end_obj.get("dateTime") or end_obj.get("date") or "")

    meet_link = raw.get("hangoutLink")
    if not meet_link:
        conf = raw.get("conferenceData") or {}
        for ep in conf.get("entryPoints") or []:
            if ep.get("entryPointType") == "video" and ep.get("uri"):
                meet_link = str(ep["uri"])
                break

    ext_priv = ((raw.get("extendedProperties") or {}).get("private")) or {}
    return CalendarEvent(
        id=str(raw["id"]),
        summary=str(raw.get("summary") or "(Tanpa judul)"),
        start=start,
        end=end,
        all_day=all_day,
        location=raw.get("location"),
        description=raw.get("description"),
        meet_link=meet_link,
        html_link=raw.get("htmlLink"),
        extended_private={str(k): str(v) for k, v in ext_priv.items()},
    )


class CalendarClient(ABC):
    @abstractmethod
    def build_auth_url(self, state: str) -> str: ...

    @abstractmethod
    async def exchange_code(self, code: str) -> dict[str, Any]: ...

    @abstractmethod
    async def refresh_access_token(self, refresh_token: str) -> str: ...

    @abstractmethod
    async def revoke_token(self, token: str) -> None: ...

    @abstractmethod
    async def list_events(
        self, access_token: str, time_min: datetime, time_max: datetime, calendar_id: str = "primary"
    ) -> list[CalendarEvent]: ...

    @abstractmethod
    async def create_event(
        self, access_token: str, payload: dict[str, Any], calendar_id: str = "primary"
    ) -> CalendarEvent: ...

    @abstractmethod
    async def update_event(
        self, access_token: str, event_id: str, payload: dict[str, Any], calendar_id: str = "primary"
    ) -> CalendarEvent: ...

    @abstractmethod
    async def delete_event(
        self, access_token: str, event_id: str, calendar_id: str = "primary"
    ) -> None: ...


class GoogleCalendarClient(CalendarClient):
    def __init__(self, client_id: str, client_secret: str, redirect_uri: str) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri

    def build_auth_url(self, state: str) -> str:
        params = {
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "response_type": "code",
            "scope": CALENDAR_SCOPE,
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
        }
        return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"

    async def exchange_code(self, code: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=15.0) as http:
            resp = await http.post(
                GOOGLE_TOKEN_URL,
                data={
                    "code": code,
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "redirect_uri": self._redirect_uri,
                    "grant_type": "authorization_code",
                },
            )
        data = resp.json() if resp.content else {}
        if resp.status_code >= 400:
            err = data.get("error_description") or data.get("error") or f"HTTP {resp.status_code}"
            raise CalendarAuthError(f"OAuth gagal menukar kode: {err}")
        return data

    async def refresh_access_token(self, refresh_token: str) -> str:
        async with httpx.AsyncClient(timeout=15.0) as http:
            resp = await http.post(
                GOOGLE_TOKEN_URL,
                data={
                    "refresh_token": refresh_token,
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "grant_type": "refresh_token",
                },
            )
        data = resp.json() if resp.content else {}
        if resp.status_code in (400, 401):
            err = str(data.get("error") or "")
            if err == "invalid_grant" or resp.status_code == 401:
                raise CalendarAuthError("Token Google Calendar dicabut atau kadaluarsa (invalid_grant).")
            raise CalendarError(f"Gagal refresh token Google: {data.get('error_description') or err}")
        if resp.status_code >= 500:
            raise CalendarError(f"Google OAuth error HTTP {resp.status_code}")
        tok = data.get("access_token")
        if not tok:
            raise CalendarError("Respons Google OAuth tidak mengandung access_token")
        return str(tok)

    async def revoke_token(self, token: str) -> None:
        async with httpx.AsyncClient(timeout=10.0) as http:
            await http.post(GOOGLE_REVOKE_URL, params={"token": token})

    async def list_events(
        self, access_token: str, time_min: datetime, time_max: datetime, calendar_id: str = "primary"
    ) -> list[CalendarEvent]:
        async with httpx.AsyncClient(timeout=15.0) as http:
            resp = await http.get(
                f"{GOOGLE_CALENDAR_API}/calendars/{calendar_id}/events",
                headers={"Authorization": f"Bearer {access_token}"},
                params={
                    "timeMin": time_min.isoformat(),
                    "timeMax": time_max.isoformat(),
                    "singleEvents": "true",
                    "orderBy": "startTime",
                    "timeZone": "Asia/Jakarta",
                    "maxResults": 100,
                },
            )
        if resp.status_code == 401:
            raise CalendarAuthError("Akses token Google Calendar ditolak (401).")
        if resp.status_code >= 400:
            raise CalendarError(f"Gagal membaca agenda Google Calendar (HTTP {resp.status_code}).")
        items = (resp.json() or {}).get("items") or []
        return [_parse_google_event(it) for it in items if it.get("status") != "cancelled"]

    async def create_event(
        self, access_token: str, payload: dict[str, Any], calendar_id: str = "primary"
    ) -> CalendarEvent:
        async with httpx.AsyncClient(timeout=15.0) as http:
            resp = await http.post(
                f"{GOOGLE_CALENDAR_API}/calendars/{calendar_id}/events",
                headers={"Authorization": f"Bearer {access_token}"},
                json=payload,
            )
        if resp.status_code == 401:
            raise CalendarAuthError("Akses token Google Calendar ditolak (401).")
        if resp.status_code >= 400:
            raise CalendarError(f"Gagal membuat event Google Calendar (HTTP {resp.status_code}).")
        return _parse_google_event(resp.json())

    async def update_event(
        self, access_token: str, event_id: str, payload: dict[str, Any], calendar_id: str = "primary"
    ) -> CalendarEvent:
        async with httpx.AsyncClient(timeout=15.0) as http:
            resp = await http.patch(
                f"{GOOGLE_CALENDAR_API}/calendars/{calendar_id}/events/{event_id}",
                headers={"Authorization": f"Bearer {access_token}"},
                json=payload,
            )
        if resp.status_code == 401:
            raise CalendarAuthError("Akses token Google Calendar ditolak (401).")
        if resp.status_code == 404:
            raise CalendarError("Event tidak ditemukan di Google Calendar.")
        if resp.status_code >= 400:
            raise CalendarError(f"Gagal mengubah event Google Calendar (HTTP {resp.status_code}).")
        return _parse_google_event(resp.json())

    async def delete_event(
        self, access_token: str, event_id: str, calendar_id: str = "primary"
    ) -> None:
        async with httpx.AsyncClient(timeout=15.0) as http:
            resp = await http.delete(
                f"{GOOGLE_CALENDAR_API}/calendars/{calendar_id}/events/{event_id}",
                headers={"Authorization": f"Bearer {access_token}"},
            )
        if resp.status_code == 401:
            raise CalendarAuthError("Akses token Google Calendar ditolak (401).")
        if resp.status_code == 404 or resp.status_code == 410:
            return  # sudah terhapus di Google
        if resp.status_code >= 400:
            raise CalendarError(f"Gagal menghapus event Google Calendar (HTTP {resp.status_code}).")


def make_google_client(settings: Any) -> GoogleCalendarClient:
    cid = getattr(settings, "google_client_id", None)
    csec = getattr(settings, "google_client_secret", None)
    if not cid or not csec:
        raise CalendarError("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET belum dikonfigurasi di .env")
    return GoogleCalendarClient(cid, csec, settings.google_redirect_uri)
