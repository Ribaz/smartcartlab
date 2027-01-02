# tests/test_dashboard_login.py
# Checks that both dashboards are closed without the right login.

import pytest
from fastapi.testclient import TestClient

from dashboard_auth import basic_auth
from database.schema_social import initialize_social_db
from database.schema_tasks import initialize_task_db
from social_dashboard.dashboard_social import app as social_app
from tasks_dashboard.dashboard_task import app as tasks_app

PASSWORD = "pr0va:è-x"
LOGIN = ("admin", PASSWORD)

# The post does not exist, so nothing can be published.
PUBLISH_URL = "/posts/999/publish-now"


@pytest.fixture(params=[social_app, tasks_app], ids=["social", "tasks"])
def dashboard(request):
    return TestClient(request.param, follow_redirects=False)


@pytest.fixture
def social():
    return TestClient(social_app, follow_redirects=False)


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(basic_auth, "DASHBOARD_PASSWORD", PASSWORD)
    initialize_social_db()
    initialize_task_db()


@pytest.mark.parametrize("path", ["/", "/docs", "/openapi.json", "/does-not-exist"])
def test_every_page_asks_for_the_login(dashboard, path):
    response = dashboard.get(path)
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"].startswith("Basic")


@pytest.mark.parametrize("login", [("admin", "wrong"), ("root", PASSWORD), ("admin", ""), ("", "")])
def test_a_wrong_login_is_refused(dashboard, login):
    user, password = login
    assert dashboard.get("/", auth=(user.encode(), password.encode())).status_code == 401


@pytest.mark.parametrize("header", ["Basic %%%", "Basic", "Bearer abc"])
def test_a_malformed_header_is_refused(dashboard, header):
    assert dashboard.get("/", headers={"Authorization": header}).status_code == 401


def test_the_right_login_opens_the_dashboard(dashboard):
    user, password = LOGIN
    assert dashboard.get("/", auth=(user.encode(), password.encode())).status_code == 200


@pytest.mark.parametrize("password", [None, ""])
def test_without_a_configured_password_nobody_enters(dashboard, monkeypatch, password):
    monkeypatch.setattr(basic_auth, "DASHBOARD_PASSWORD", password)
    for attempt in ("", "None", PASSWORD):
        response = dashboard.get("/", auth=(b"admin", attempt.encode()))
        assert response.status_code == 503


@pytest.mark.parametrize(
    ("origin", "status"),
    [
        ("http://testserver", 303),
        ("http://evil.example", 403),
        ("http://testserver:9999", 403),
        ("null", 403),
    ],
)
def test_other_sites_cannot_publish(social, origin, status):
    user, password = LOGIN
    response = social.post(
        PUBLISH_URL, auth=(user.encode(), password.encode()), headers={"Origin": origin}
    )
    assert response.status_code == status
