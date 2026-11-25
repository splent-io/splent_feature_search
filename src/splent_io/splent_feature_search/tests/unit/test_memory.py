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
        "authors": [{"name": "José A. Ruiz", "affiliation": "Universidad de Ejemplo"}],
        "published_at": "2024-03-01",
        "n": 120,
        "conf": 5e9,
    },
    {
        "id": 2,
        "title": "Pizzas product line",
        "tags": ["food"],
        "authors": [{"name": "Laura Medina", "affiliation": "Example University"}],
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


@pytest.mark.parametrize("typed", ["sam", "datas", "LLM feat", "ruiz", "jose", "wien"])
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


# ── Periods, yes or no, values repeated, orders, and writes ──────────────

from splent_framework.search import BOOLEAN_FACET, boolean  # noqa: E402


def test_a_period_narrows_by_the_date(search):
    register_search_facet(
        "published", "Published", field="published_at", kind=DATE_FACET
    )

    assert sorted(_ids(search, choices={"published": ("2024-01-01", None)})) == [
        "1",
        "3",
    ]
    assert _ids(search, choices={"published": (None, "2023-12-31")}) == ["2"]
    assert len(_ids(search, choices={"published": (None, None)})) == 3


def test_a_yes_or_no_facet_counts_both_and_narrows_to_one(search):
    register_search_field("datasets", "open", boolean(), value=lambda d: d["id"] != 2)
    register_search_facet("open", "Open", field="open", kind=BOOLEAN_FACET)
    memory.forget()

    answer = search.browse(Browse(choices={"open": False}))

    assert [r["id"] for r in answer["results"]] == ["2"]
    assert {v["value"]: v["count"] for v in answer["facets"]["open"]} == {
        True: 2,
        False: 1,
    }


def test_a_value_repeated_in_a_document_counts_it_once(search):
    register_search_field(
        "datasets", "formats", keyword(), value=lambda d: ["uvl", "uvl", "json"]
    )
    register_search_facet("formats", "Formats", field="formats", kind=TERMS)
    memory.forget()

    counts = search.browse(Browse())["facets"]["formats"]

    assert {v["value"]: v["count"] for v in counts} == {"uvl": 3, "json": 3}


def test_a_number_that_is_not_one_is_in_no_order_of_magnitude(search):
    register_search_field(
        "datasets",
        "ratio",
        number(),
        value=lambda d: float("nan") if d["id"] == 1 else 50,
    )
    register_search_facet("ratio", "Ratio", field="ratio", kind=LOG_RANGE)
    memory.forget()

    counts = search.browse(Browse())["facets"]["ratio"]

    assert sum(v["count"] for v in counts) == 2


def test_orders_by_text_both_ways_with_the_missing_last(search):
    register_search_sort("title_az", "Title A-Z", ("title", "asc"))
    register_search_sort("title_za", "Title Z-A", ("title", "desc"))
    register_search_sort("features_desc", "Most features", ("features", "desc"))
    register_search_sort("venue", "Venue", ("venue", "asc"))

    assert _ids(search, sorting="title_az") == ["3", "2", "1"]
    assert _ids(search, sorting="title_za") == ["1", "2", "3"]
    assert _ids(search, sorting="features_desc") == ["3", "1", "2"]
    # Nobody has a venue: all of them, in the order of their keys.
    assert _ids(search, sorting="venue") == ["1", "2", "3"]


def test_a_change_forgets_the_kept_documents_of_its_source(search):
    search.browse(Browse())
    assert "datasets" in memory._cache

    assert search.index("datasets", DATASETS[0]) is True
    assert "datasets" not in memory._cache
    search.browse(Browse())
    assert search.remove("datasets", 1) is True
    assert search.remove_matching("datasets", "id", 1) == 0
    assert "datasets" not in memory._cache
    assert search.reindex("datasets") == {"indexed": 3, "failed": 0, "errors": []}
