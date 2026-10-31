"""The faceted search of a hub without a search engine: the same answers
as on Elasticsearch, from the sources' documents."""

import pytest

from splent_framework.search import (
    DATE_FACET,
    LOG_RANGE,
    RANGE,
    TERMS,
    clear_search_sources,
    date,
    integer,
    keyword,
    nested,
    number,
    register_search_facet,
    register_search_field,
    register_search_sort,
    register_search_source,
    text,
)
from splent_io.splent_feature_search import memory
from splent_io.splent_feature_search.faceted import Browse, decode_cursor

DATASETS = [
    {
        "id": 1,
        "title": "Sample dataset about LLM feature models",
        "tags": ["llm", "automotive"],
        "authors": [
            {"name": "José A. Galindo", "affiliation": "Universidad de Sevilla"}
        ],
        "published_at": "2024-03-01",
        "n": 120,
        "conf": 5e9,
    },
    {
        "id": 2,
        "title": "Pizzas product line",
        "tags": ["food"],
        "authors": [
            {"name": "David Benavides", "affiliation": "University of Seville"}
        ],
        "published_at": "2023-05-01",
        "n": 12,
        "conf": 300,
    },
    {
        "id": 3,
        "title": "Linux kernel variability",
        "tags": ["os", "llm"],
        "authors": [{"name": "Ana Pérez", "affiliation": "TU Wien"}],
        "published_at": "2024-09-01",
        "n": 6000,
        "conf": 1e30,
    },
]


@pytest.fixture
def search(test_app):
    with test_app.app_context():
        clear_search_sources()
        memory.forget()
        register_search_source(
            "datasets",
            "Datasets",
            fetch=None,
            resolve=lambda doc_id, user: None,
            items=lambda: DATASETS,
            document=lambda d: {
                key: d[key]
                for key in ("id", "title", "tags", "authors", "published_at")
            },
            fields={
                "title": text(boost=3, suggest=True),
                "tags": keyword(text=True),
                "authors": nested(name=text(), affiliation=text()),
                "published_at": date(),
            },
            public=True,
        )
        register_search_field("datasets", "features", integer(), value=lambda d: d["n"])
        register_search_field(
            "datasets", "configurations", number(), value=lambda d: d["conf"]
        )
        register_search_facet("tags", "Tags", field="tags", kind=TERMS)
        register_search_facet("features", "Features", field="features", kind=RANGE)
        register_search_facet(
            "configurations", "Configurations", field="configurations", kind=LOG_RANGE
        )
        register_search_facet("year", "Year", field="published_at", kind=DATE_FACET)
        register_search_sort("newest", "Newest", ("published_at", "desc"))
        yield memory.MemoryFacetedSearch()
        memory.forget()
        clear_search_sources()


def _ids(search, **asked):
    return [r["id"] for r in search.browse(Browse(**asked))["results"]]


@pytest.mark.parametrize(
    "typed", ["sam", "datas", "LLM feat", "galindo", "jose", "wien"]
)
def test_words_begin_words_of_the_document_its_authors_included(search, typed):
    assert len(_ids(search, query=typed)) == 1


def test_each_choice_says_how_many_results_it_leaves(search):
    answer = search.browse(Browse(choices={"tags": ["llm"]}))

    assert answer["total"] == 2
    assert {v["value"]: v["count"] for v in answer["facets"]["tags"]} == {
        "llm": 2,
        "automotive": 1,
        "food": 1,
        "os": 1,
    }
    assert answer["facets"]["year"] == [{"value": "2024", "label": "2024", "count": 2}]
    assert answer["facets"]["features"] == {"min": 120, "max": 6000}


def test_ranges_orders_of_magnitude_orders_and_pages(search):
    assert sorted(_ids(search, choices={"configurations": ["1G", "1T"]})) == ["1", "3"]
    assert _ids(search, choices={"features": (100, 1000)}) == ["1"]
    assert _ids(search, sorting="newest") == ["3", "1", "2"]

    first = search.browse(Browse(sorting="newest", size=2))
    assert [r["id"] for r in first["results"]] == ["3", "1"]
    rest = search.browse(
        Browse(sorting="newest", size=2, search_after=decode_cursor(first["next"]))
    )
    assert [r["id"] for r in rest["results"]] == ["2"] and rest["next"] is None
