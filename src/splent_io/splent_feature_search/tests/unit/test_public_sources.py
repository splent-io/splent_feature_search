"""The service in front of the public sources' faceted search: the engine's
index while one answers, the documents in memory otherwise, and a change of
one item that never takes the request that made it down."""

from unittest.mock import patch

import pytest
from flask import Flask
from flask_babel import Babel, lazy_gettext

from splent_framework.search.search_registry import (
    clear_search_sources,
    register_search_source,
)
from splent_framework.services.service_locator import register_service

from splent_io.splent_feature_search import memory, services
from splent_io.splent_feature_search.faceted import FacetedSearch
from splent_io.splent_feature_search.memory import MemoryFacetedSearch
from splent_io.splent_feature_search.services import (
    ElasticsearchUnavailable,
    SearchService,
)


class Engine:
    up = True

    def available(self):
        return Engine.up

    def index_name(self, name):
        return f"hub_{name}"


@pytest.fixture
def app(monkeypatch):
    app = Flask(__name__)
    app.config.update(SEARCH_LIMIT=20, SEARCH_MIN_CHARS=2)
    Babel(app)
    monkeypatch.setattr(services, "ENGINE_INSTALLED", True)
    Engine.up = True
    with app.app_context():
        yield app
    clear_search_sources()


@pytest.fixture
def engine(app):
    register_service(app, "ElasticsearchService", Engine)
    return Engine


def test_an_engine_answering_browses_the_index(engine):
    assert isinstance(SearchService().faceted(), FacetedSearch)


def test_an_engine_down_browses_the_documents_in_memory(engine):
    engine.up = False

    assert isinstance(SearchService().faceted(), MemoryFacetedSearch)
    assert SearchService().available() is False


def test_a_product_whose_engine_was_never_registered_has_none(app):
    assert SearchService().engine() is None
    assert SearchService().available() is False
    assert isinstance(SearchService().faceted(), MemoryFacetedSearch)


def test_an_engine_that_fails_mid_browse_is_answered_from_memory(engine):
    with (
        patch.object(FacetedSearch, "browse", side_effect=ElasticsearchUnavailable()),
        patch.object(MemoryFacetedSearch, "browse", return_value={"total": 0}) as kept,
    ):
        assert SearchService().browse("asked") == {"total": 0}

    kept.assert_called_once_with("asked")


@pytest.mark.parametrize(
    "method,args,answer",
    [
        ("index_item", ("datasets", "item"), True),
        ("remove_item", ("datasets", 7), True),
        ("remove_matching", ("datasets", "dataset_id", 7), 3),
    ],
)
def test_a_change_reaches_the_index_and_forgets_the_kept_documents(
    engine, method, args, answer
):
    target = {"index_item": "index", "remove_item": "remove"}.get(method, method)
    with (
        patch.object(FacetedSearch, target, return_value=answer) as written,
        patch.object(memory, "forget") as forgot,
    ):
        assert getattr(SearchService(), method)(*args) == answer

    written.assert_called_once_with(*args)
    forgot.assert_called_once_with("datasets")


@pytest.mark.parametrize(
    "method,args,answer",
    [
        ("index_item", ("datasets", "item"), False),
        ("remove_item", ("datasets", 7), False),
        ("remove_matching", ("datasets", "dataset_id", 7), 0),
    ],
)
def test_an_engine_that_fails_a_change_is_logged_not_raised(
    engine, method, args, answer, caplog
):
    target = {"index_item": "index", "remove_item": "remove"}.get(method, method)
    with patch.object(FacetedSearch, target, side_effect=ElasticsearchUnavailable()):
        assert getattr(SearchService(), method)(*args) == answer

    assert caplog.records, "the failure is logged"


def test_a_public_source_is_reindexed_by_the_faceted_search(engine):
    register_search_source(
        "datasets",
        "Datasets",
        fetch=None,
        resolve=lambda doc_id, user: None,
        items=lambda: [],
        document=lambda item: item,
        fields={},
        public=True,
    )
    report = {"indexed": 4, "failed": 0, "errors": []}

    with patch.object(FacetedSearch, "reindex", return_value=report) as rebuilt:
        assert SearchService().reindex("datasets") == {"datasets": report}

    rebuilt.assert_called_once_with("datasets")


def test_a_group_label_given_lazily_is_read_as_text(app):
    label = SearchService._label({"key": "pages", "label": lazy_gettext("Pages")})

    assert label == "Pages"
