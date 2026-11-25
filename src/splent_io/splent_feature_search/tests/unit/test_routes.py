"""The search page and its JSON twin, out of any product: where they are
served, where a search looks, who is asking, and that no answer is ever
cached in between."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask, g

from splent_io.splent_feature_search import routes


class State:
    """What a blueprint's record_once hands over: the app and add_url_rule."""

    def __init__(self, **config):
        self.app = SimpleNamespace(config=config)
        self.rules = []

    def add_url_rule(self, rule, endpoint=None, view_func=None):
        self.rules.append((rule, endpoint))


def test_the_page_and_its_json_are_served_under_the_products_word():
    state = State(SEARCH_PATH="/buscar/")

    routes.register_search_routes(state)

    assert state.rules == [("/buscar", "index"), ("/buscar/results.json", "results")]


def test_without_a_word_the_page_is_at_search():
    state = State()

    routes.register_search_routes(state)

    assert state.rules[0] == ("/search", "index")


def test_a_product_that_draws_its_search_elsewhere_serves_neither():
    state = State(SEARCH_PAGE=False)

    routes.register_search_routes(state)

    assert state.rules == []


@pytest.fixture
def app():
    return Flask(__name__)


@pytest.mark.parametrize(
    "query,expected",
    [("?scope=course-7", "course-7"), ("?scope=", None), ("?scope=%20", None)],
)
def test_a_scope_asked_for_is_the_one_used(app, query, expected):
    with app.test_request_context(f"/search{query}"):
        assert routes.requested_scope() == expected


def test_without_a_scope_the_search_looks_where_the_reader_is(app):
    with (
        app.test_request_context("/search?q=x"),
        patch.object(routes, "get_current_scope", return_value="course-3"),
    ):
        assert routes.requested_scope() == "course-3"


def test_a_product_without_accounts_reads_as_nobody(app):
    # No login manager: flask_login's proxy raises instead of answering.
    with app.test_request_context("/search"):
        assert routes.reader() is None


@pytest.fixture
def service(monkeypatch):
    fake = MagicMock()
    fake.query.return_value = {"groups": [], "total": 0}
    fake.min_chars = 2
    monkeypatch.setattr(routes, "search_service", fake)
    return fake


def test_the_json_answer_is_one_readers_and_never_cached(app, service):
    with app.test_request_context("/search/results.json?q=%20mesh%20&scope="):
        response = routes.search_results()

        assert (g.search_term, g.search_scope) == ("mesh", None)

    service.query.assert_called_once_with("mesh", None, scope=None)
    assert response.get_json() == {"groups": [], "total": 0}
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.headers["X-Robots-Tag"] == "noindex"


def test_the_page_is_rendered_with_the_answer_and_never_cached(app, service):
    with (
        app.test_request_context("/search?q=mesh&scope=lab"),
        patch.object(routes, "render_template", return_value="page") as render,
    ):
        response = routes.search_page()

    assert render.call_args.args == ("search/results.html",)
    assert render.call_args.kwargs == {
        "term": "mesh",
        "answer": {"groups": [], "total": 0},
        "min_chars": 2,
    }
    service.query.assert_called_once_with("mesh", None, scope="lab")
    assert response.headers["Cache-Control"] == "private, no-store"
