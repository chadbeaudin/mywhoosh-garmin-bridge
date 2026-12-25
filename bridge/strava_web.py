"""Downloads and deletes Strava activities through the website, since the bridge holds no API token
and the API has had no delete endpoint since 2017.

Password login is behind reCAPTCHA and an emailed code, so the session is the `_strava4_session`
cookie copied from a logged-in browser. It carries no expiry date.
"""
import hashlib
import logging
import re
from pathlib import Path

import requests

log = logging.getLogger(__name__)

BASE_URL = "https://www.strava.com"
CSRF_PARAM = re.compile(r'<meta[^>]+name="csrf-param"[^>]+content="([^"]+)"')
CSRF_TOKEN = re.compile(r'<meta[^>]+name="csrf-token"[^>]+content="([^"]+)"')
FIT_SIGNATURE = b".FIT"
SESSION_COOKIE = "_strava4_session"
SESSION_REFRESH_INSTRUCTIONS = (
    "To update:\n"
    "1. Sign in at strava.com, and don't log out there afterwards: that ends the bridge's session too.\n"
    "2. Open DevTools (F12 / Cmd+Opt+I) and copy the value of the _strava4_session cookie:\n"
    "   - Firefox: Storage -> Cookies -> https://www.strava.com\n"
    "   - Chrome: Application -> Cookies -> https://www.strava.com\n"
    "3. Paste it into STRAVA_SESSION_COOKIE in the container config and apply."
)


class StravaWebError(RuntimeError):
    pass


class StravaAuthError(StravaWebError):
    """The session cookie is missing or Strava won't accept it; nothing works until it's replaced."""


def write_private(path: Path, data: str | bytes) -> None:
    """Write a file only its owner can read, tightening one that already exists first."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(mode=0o600)
    path.chmod(0o600)
    if isinstance(data, bytes):
        path.write_bytes(data)
    else:
        path.write_text(data)


class SessionCookie:
    """The configured session cookie, or a renewed one Strava set that was saved to disk.

    A renewed cookie is saved with a hash of the configured one it replaced, so configuring a new cookie overrides it.
    """

    def __init__(self, configured: str | None, store: Path):
        self._configured = configured
        self._store = store

    def current(self) -> str | None:
        if not self._configured or not self._store.exists():
            return self._configured
        replaced, _, renewed = self._store.read_text().partition("\n")
        return renewed if replaced == self._configured_hash() else self._configured

    def save(self, cookie: str) -> None:
        write_private(self._store, f"{self._configured_hash()}\n{cookie}")

    def _configured_hash(self) -> str:
        return hashlib.sha256(self._configured.encode()).hexdigest()


class StravaWeb:
    def __init__(self, cookie: SessionCookie, athlete_id: int):
        self._cookie = cookie
        self._athlete_id = athlete_id

    def _session(self) -> requests.Session:
        cookie = self._cookie.current()
        if not cookie:
            raise StravaAuthError("STRAVA_SESSION_COOKIE is not set")
        session = requests.Session()
        session.headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
        session.cookies.set(SESSION_COOKIE, cookie, domain=".strava.com", secure=True)
        return session

    def _keep_renewed_cookie(self, session: requests.Session) -> None:
        cookie = session.cookies.get(SESSION_COOKIE, domain=".strava.com")
        if cookie and cookie != self._cookie.current():
            self._cookie.save(cookie)
            log.info("Saved renewed Strava session cookie")

    def _logged_in_session(self) -> requests.Session:
        session = self._session()
        me = session.get(f"{BASE_URL}/me", allow_redirects=False, timeout=30)
        if not me.is_redirect or not me.headers.get("Location", "").rstrip("/").endswith(f"/{self._athlete_id}"):
            raise StravaAuthError("Strava rejected the session cookie (not logged in)")
        self._keep_renewed_cookie(session)
        return session

    def check_login(self) -> None:
        self._logged_in_session()

    def download_original(self, activity_id: int) -> bytes:
        session = self._logged_in_session()
        response = session.get(f"{BASE_URL}/activities/{activity_id}/export_original", allow_redirects=False, timeout=60)
        if response.status_code != 200:
            raise StravaWebError(f"Strava download of {activity_id} failed (HTTP {response.status_code})")
        self._keep_renewed_cookie(session)
        if response.content[8:12] != FIT_SIGNATURE:
            content_type = response.headers.get("Content-Type")
            raise StravaWebError(f"Strava's original file for {activity_id} is not a FIT file ({content_type})")
        log.info("Downloaded Strava activity %s (%d bytes)", activity_id, len(response.content))
        return response.content

    def delete_activity(self, activity_id: int) -> None:
        session = self._logged_in_session()
        page = session.get(f"{BASE_URL}/about", timeout=30).text
        param, token = CSRF_PARAM.search(page), CSRF_TOKEN.search(page)
        if not (param and token):
            raise StravaWebError("Couldn't find Strava's CSRF token")

        response = session.post(
            f"{BASE_URL}/activities/{activity_id}",
            data={"_method": "delete", param.group(1): token.group(1)},
            allow_redirects=False,
            timeout=30,
        )
        if not response.is_redirect or not response.headers.get("Location", "").endswith("/athlete/training"):
            raise StravaWebError(f"Strava delete of {activity_id} failed (HTTP {response.status_code})")
        self._keep_renewed_cookie(session)
        log.info("Deleted Strava activity %s", activity_id)
