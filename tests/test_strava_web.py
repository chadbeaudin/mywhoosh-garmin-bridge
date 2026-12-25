from urllib.parse import parse_qs

import pytest
import responses

from bridge.strava_web import BASE_URL, SessionCookie, StravaAuthError, StravaWeb, StravaWebError, write_private

from .conftest import ATHLETE_ID, make_fit

FIT_BYTES = make_fit()
ABOUT_HTML = '<html><head><meta name="csrf-param" content="authenticity_token" /><meta name="csrf-token" content="CSRF123" /></head></html>'


def web(tmp_path, cookie: str | None = "configured") -> StravaWeb:
    return StravaWeb(SessionCookie(cookie, tmp_path / "session"), ATHLETE_ID)


def mock_logged_in():
    responses.get(f"{BASE_URL}/me", status=302, headers={"Location": f"{BASE_URL}/athletes/{ATHLETE_ID}"})
    responses.get(f"{BASE_URL}/about", body=ABOUT_HTML)


@responses.activate
def test_delete_posts_method_override_with_csrf(tmp_path):
    mock_logged_in()
    responses.post(f"{BASE_URL}/activities/42", status=302, headers={"Location": f"{BASE_URL}/athlete/training"})
    web(tmp_path).delete_activity(42)
    form = parse_qs(responses.calls[2].request.body)
    assert form == {"_method": ["delete"], "authenticity_token": ["CSRF123"]}
    assert responses.calls[0].request.headers["Cookie"] == "_strava4_session=configured"


@responses.activate
def test_delete_rejected_when_not_logged_in(tmp_path):
    responses.get(f"{BASE_URL}/me", status=302, headers={"Location": f"{BASE_URL}/login"})
    with pytest.raises(StravaWebError, match="not logged in"):
        web(tmp_path).delete_activity(42)


@responses.activate
def test_delete_without_expected_redirect_fails(tmp_path):
    mock_logged_in()
    responses.post(f"{BASE_URL}/activities/42", status=200)
    with pytest.raises(StravaWebError, match="HTTP 200"):
        web(tmp_path).delete_activity(42)


@responses.activate
def test_missing_csrf_fails(tmp_path):
    responses.get(f"{BASE_URL}/me", status=302, headers={"Location": f"{BASE_URL}/athletes/{ATHLETE_ID}"})
    responses.get(f"{BASE_URL}/about", body="<html></html>")
    with pytest.raises(StravaWebError, match="CSRF"):
        web(tmp_path).delete_activity(42)


@responses.activate
def test_check_login_passes_when_logged_in(tmp_path):
    mock_logged_in()
    web(tmp_path).check_login()


@responses.activate
def test_check_login_rejected_when_not_logged_in(tmp_path):
    responses.get(f"{BASE_URL}/me", status=302, headers={"Location": f"{BASE_URL}/login"})
    with pytest.raises(StravaAuthError, match="not logged in"):
        web(tmp_path).check_login()


@responses.activate
def test_download_returns_the_original_fit_file(tmp_path):
    mock_logged_in()
    responses.get(f"{BASE_URL}/activities/42/export_original", body=FIT_BYTES)
    assert web(tmp_path).download_original(42) == FIT_BYTES


@responses.activate
def test_download_rejected_when_not_logged_in(tmp_path):
    responses.get(f"{BASE_URL}/me", status=302, headers={"Location": f"{BASE_URL}/login"})
    with pytest.raises(StravaWebError, match="not logged in"):
        web(tmp_path).download_original(42)


@responses.activate
def test_download_failure_reports_the_status(tmp_path):
    mock_logged_in()
    responses.get(f"{BASE_URL}/activities/42/export_original", status=404)
    with pytest.raises(StravaWebError, match="HTTP 404"):
        web(tmp_path).download_original(42)


@responses.activate
def test_download_rejects_an_original_that_is_not_fit(tmp_path):
    mock_logged_in()
    responses.get(f"{BASE_URL}/activities/42/export_original", json={"stream": []})
    with pytest.raises(StravaWebError, match="not a FIT file .*application/json"):
        web(tmp_path).download_original(42)


def renewal(value: str) -> dict:
    return {"Set-Cookie": f"_strava4_session={value}; Domain=.strava.com; Path=/; HttpOnly; Secure"}


def test_missing_cookie_fails_before_any_request(tmp_path):
    with pytest.raises(StravaAuthError, match="STRAVA_SESSION_COOKIE is not set"):
        web(tmp_path, None).delete_activity(42)


@responses.activate
def test_renewed_cookie_is_saved_privately_and_used_next_time(tmp_path):
    me = {"Location": f"{BASE_URL}/athletes/{ATHLETE_ID}"}
    responses.get(f"{BASE_URL}/me", status=302, headers=me | renewal("renewed"))
    web(tmp_path).check_login()
    web(tmp_path).check_login()
    assert responses.calls[1].request.headers["Cookie"] == "_strava4_session=renewed"
    assert (tmp_path / "session").stat().st_mode & 0o777 == 0o600


@responses.activate
def test_cookie_renewed_by_a_delete_is_saved(tmp_path):
    mock_logged_in()
    location = {"Location": f"{BASE_URL}/athlete/training"}
    responses.post(f"{BASE_URL}/activities/42", status=302, headers=location | renewal("renewed"))
    web(tmp_path).delete_activity(42)
    assert SessionCookie("configured", tmp_path / "session").current() == "renewed"


@responses.activate
def test_logged_out_session_does_not_replace_the_cookie(tmp_path):
    responses.get(f"{BASE_URL}/me", status=302, headers={"Location": f"{BASE_URL}/login"} | renewal("anonymous"))
    with pytest.raises(StravaAuthError):
        web(tmp_path).check_login()
    assert SessionCookie("configured", tmp_path / "session").current() == "configured"


def test_newly_configured_cookie_overrides_a_saved_one(tmp_path):
    SessionCookie("old", tmp_path / "session").save("renewed-from-old")
    assert SessionCookie("old", tmp_path / "session").current() == "renewed-from-old"
    assert SessionCookie("new", tmp_path / "session").current() == "new"


def test_write_private_tightens_a_file_that_was_world_readable(tmp_path):
    path = tmp_path / "session"
    path.write_text("old")
    path.chmod(0o644)
    write_private(path, "new")
    assert path.read_text() == "new"
    assert path.stat().st_mode & 0o777 == 0o600


def test_write_private_stores_bytes_readable_only_by_the_owner(tmp_path):
    write_private(tmp_path / "nested" / "1002.fit", b".FIT")
    assert (tmp_path / "nested" / "1002.fit").read_bytes() == b".FIT"
    assert (tmp_path / "nested" / "1002.fit").stat().st_mode & 0o777 == 0o600
