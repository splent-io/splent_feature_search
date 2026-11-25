"""The search box in the header: drawn only while the product wants it and
the search page is served, opening on the scope the page applied."""

from unittest.mock import MagicMock, patch

import pytest
from flask import g
from werkzeug.routing import BuildError

from splent_io.splent_feature_search import hooks


@pytest.fixture
def request_context(test_app):
    with test_app.test_request_context("/"):
        yield


def _nav(on):
    return patch(
        "splent_framework.settings.settings_schema.setting_value", return_value=on
    )


def test_no_box_while_the_product_turns_it_off(request_context):
    with _nav(False):
        assert hooks.search_nav_box() == ""


def test_no_box_when_the_search_page_is_not_served(request_context):
    """Rather than take the whole header down with it."""
    with (
        _nav(True),
        patch.object(
            hooks, "url_for", side_effect=BuildError("search.index", {}, "GET")
        ),
    ):
        assert hooks.search_nav_box() == ""


def test_the_box_opens_on_what_the_page_searched(request_context, monkeypatch):
    service = MagicMock(min_chars=3)
    service.scopes.return_value = [
        {"key": "", "label": "Everything"},
        {"key": "lab", "label": "The lab"},
    ]
    monkeypatch.setattr(hooks, "search_service", service)
    g.search_scope = "lab"
    g.search_term = "mesh"

    with (
        _nav(True),
        patch.object(
            hooks,
            "url_for",
            side_effect=lambda e: {"search.index": "/find"}.get(
                e, "/find/results.json"
            ),
        ),
    ):
        html = str(hooks.search_nav_box())

    assert 'action="/find"' in html
    assert "/find/results.json" in html
    assert 'value="mesh"' in html
    assert "The lab" in html


def test_without_the_page_the_box_asks_where_the_reader_is(request_context):
    with patch.object(hooks, "get_current_scope", return_value="course-2"):
        assert hooks._current_scope() == "course-2"
