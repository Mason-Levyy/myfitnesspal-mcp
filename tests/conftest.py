from http.cookiejar import Cookie
from pathlib import Path
from types import SimpleNamespace

import pytest

from myfitnesspal_mcp import config, mfp_client, server
from myfitnesspal_mcp.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _own_files(tmp_path, monkeypatch):
    """Keeps tests away from the developer's own cache and saved login."""
    monkeypatch.setattr(config, "config_dir", lambda: tmp_path)
    monkeypatch.setattr(config, "data_dir", lambda: tmp_path)
    monkeypatch.setattr(server, "_store", None)


class FakeResponse:
    def __init__(self, status_code=200, text="", json_data=None, headers=None):
        self.status_code = status_code
        self.text = text
        self._json = json_data
        self.headers = headers or {}

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeSession:
    def __init__(self):
        self.routes = {}
        self.calls = []

    def route(self, method, path_fragment, response):
        self.routes[(method, path_fragment)] = response

    def _match(self, method, url):
        for (m, fragment), response in self.routes.items():
            if m == method and fragment in url:
                return response(self.calls) if callable(response) else response
        raise AssertionError(f"no fake route for {method} {url}")

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self._match("GET", url)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self._match("POST", url)

    def put(self, url, **kwargs):
        self.calls.append(("PUT", url, kwargs))
        return self._match("PUT", url)

    def delete(self, url, **kwargs):
        self.calls.append(("DELETE", url, kwargs))
        return self._match("DELETE", url)


class FakeClient:
    BASE_URL_SECURE = "https://www.myfitnesspal.com/"
    BASE_API_URL = "https://api.myfitnesspal.com/"

    def __init__(self):
        self.session = FakeSession()
        self.access_token = "fake-token"
        self.user_id = "user-1"
        self.effective_username = "tester"

    def add_food_details(
        self, mfp_id, *, calories, nutrition, serving_sizes, verified=True
    ):
        item = {
            "verified": verified,
            "nutritional_contents": {"energy": {"value": calories}, **nutrition},
            "serving_sizes": serving_sizes,
        }
        self.session.route(
            "GET", f"v2/foods/{mfp_id}?", FakeResponse(json_data={"item": item})
        )


ADDED_ROW = (
    '<tr><td><a data-food-entry-id="e-new{n}">Added Food, 1 serving</a></td></tr>'
)


def diary_after_add(before_html, new_row=ADDED_ROW):
    def respond(calls):
        adds = sum(1 for m, url, _ in calls if m == "POST" and "food/add" in url)
        rows = "".join(new_row.replace("{n}", str(n)) + "\n  " for n in range(adds))
        return FakeResponse(
            text=before_html.replace(
                '<tr class="bottom">', rows + '<tr class="bottom">'
            )
        )

    return respond


@pytest.fixture
def lapsed_session():
    """What the website's /api routes answered on a real account whose NextAuth
    session had expired."""
    return FakeResponse(
        status_code=400,
        text='{"error":"validation/3","error_description":"Invalid request '
        'received: Missing HTTP header: Authorization"}',
    )


@pytest.fixture
def make_response():
    return FakeResponse


@pytest.fixture
def diary_with_adds():
    return diary_after_add


@pytest.fixture
def search_html():
    return (FIXTURES / "search.html").read_text()


@pytest.fixture
def diary_html():
    return (FIXTURES / "diary.html").read_text()


@pytest.fixture
def exercise_html():
    return (FIXTURES / "exercise.html").read_text()


@pytest.fixture
def exercise_client(exercise_html):
    fake = FakeClient()
    fake.session.route("GET", "exercise/diary/tester", FakeResponse(text=exercise_html))
    fake.session.route("POST", "exercise/remove", FakeResponse(status_code=200))
    return fake


@pytest.fixture
def custom_meals_diary_html():
    return (FIXTURES / "diary_custom_meals.html").read_text()


@pytest.fixture
def client(search_html, diary_html):
    fake = FakeClient()
    fake.session.route("GET", "food/search", FakeResponse(text=search_html))
    fake.session.route("GET", "food/diary?date=", diary_after_add(diary_html))
    fake.session.route("POST", "food/add", FakeResponse(status_code=204))
    fake.session.route("POST", "food/remove", FakeResponse(status_code=200))
    fake.session.route(
        "GET", "food/note", FakeResponse(json_data={"item": {"body": "hello world"}})
    )
    fake.session.route("POST", "food/note", FakeResponse(status_code=200))
    return fake


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "test.db")


@pytest.fixture
def jar_client():
    """Builds a client whose cookie jar looks the way curl_cffi leaves it after
    a sign-in: the loaded cookies on .myfitnesspal.com, with MFP's own sets,
    each (name, value, domain, expires), beside them."""

    def build(loaded, set_by_mfp=()):
        jar = mfp_client.cookies_to_jar(loaded)
        for name, value, domain, expires in set_by_mfp:
            jar.set_cookie(
                Cookie(
                    version=0,
                    name=name,
                    value=value,
                    port=None,
                    port_specified=False,
                    domain=domain,
                    domain_specified=True,
                    domain_initial_dot=domain.startswith("."),
                    path="/",
                    path_specified=True,
                    secure=True,
                    expires=expires,
                    discard=expires is None,
                    comment=None,
                    comment_url=None,
                    rest={},
                    rfc2109=False,
                )
            )
        return SimpleNamespace(
            session=SimpleNamespace(cookies=SimpleNamespace(jar=jar)),
            loaded_cookies=dict(loaded),
            saved_cookies=dict(loaded),
            session_renewed=True,
            effective_username="tester",
        )

    return build
