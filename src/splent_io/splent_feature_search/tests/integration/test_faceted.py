"""The faceted search on a real Elasticsearch: what a reader finds as they
type, inside the authors, and how many results each choice leaves. Skipped
where the product has no engine running."""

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
from splent_framework.services.service_locator import get_service_class
from splent_io.splent_feature_search.faceted import Browse, FacetedSearch

SOURCE = "faceted_test_datasets"

DATASETS = [
    {
        "id": 1,
        "title": "Sample dataset about LLM feature models",
        "tags": ["llm", "automotive"],
        "authors": [
            {
                "name": "José A. Galindo",
                "affiliation": "Universidad de Sevilla",
                "orcid": "0000-0001",
            }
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
            {
                "name": "David Benavides",
                "affiliation": "University of Seville",
                "orcid": "0000-0002",
            }
        ],
        "published_at": "2023-05-01",
        "n": 12,
        "conf": 300,
    },
    {
        "id": 3,
        "title": "Linux kernel variability",
        "tags": ["os", "llm"],
        "authors": [
            {"name": "Ana Pérez", "affiliation": "TU Wien", "orcid": "0000-0003"}
        ],
        "published_at": "2024-09-01",
        "n": 6000,
        "conf": 1e30,
    },
]


@pytest.fixture
def faceted(test_app):
    with test_app.app_context():
        try:
            engine = get_service_class(test_app, "ElasticsearchService")()
        except (KeyError, RuntimeError):
            pytest.skip("this product has no elasticsearch feature")
        if not engine.available():
            pytest.skip("no search engine running")
        clear_search_sources()
        register_search_source(
            SOURCE,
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
                "authors": nested(
                    name=text(suggest=True),
                    affiliation=text(suggest=True),
                    orcid=keyword(),
                ),
                "published_at": date(),
            },
            public=True,
        )
        register_search_field(SOURCE, "features", integer(), value=lambda d: d["n"])
        register_search_field(
            SOURCE,
            "configurations",
            number(),
            batch=lambda items: [d["conf"] for d in items],
        )
        register_search_facet("tags", "Tags", field="tags", kind=TERMS)
        register_search_facet("features", "Features", field="features", kind=RANGE)
        register_search_facet(
            "configurations", "Configurations", field="configurations", kind=LOG_RANGE
        )
        register_search_facet("year", "Year", field="published_at", kind=DATE_FACET)
        register_search_sort("newest", "Newest", ("published_at", "desc"))
        search = FacetedSearch(engine)
        search.reindex(SOURCE)
        yield search
        engine.delete_index(SOURCE)
        clear_search_sources()


def _titles(search, **asked):
    return sorted(
        r["document"]["title"] for r in search.browse(Browse(**asked))["results"]
    )


@pytest.mark.parametrize("typed", ["sam", "samp", "sampl", "datas", "LLM feat"])
def test_a_word_is_found_while_it_is_typed(faceted, typed):
    assert _titles(faceted, query=typed) == ["Sample dataset about LLM feature models"]


def test_a_typo_in_a_whole_word_is_forgiven(faceted):
    assert _titles(faceted, query="pizas") == ["Pizzas product line"]


@pytest.mark.parametrize("typed", ["galindo", "jose", "benavid", "wien"])
def test_the_authors_and_their_affiliations_are_searched(faceted, typed):
    assert len(_titles(faceted, query=typed)) == 1


def test_each_choice_says_how_many_results_it_leaves(faceted):
    answer = faceted.browse(Browse(choices={"tags": ["llm"]}))

    assert answer["total"] == 2
    tags = {value["value"]: value["count"] for value in answer["facets"]["tags"]}
    assert tags == {"llm": 2, "automotive": 1, "food": 1, "os": 1}
    assert answer["facets"]["year"] == [{"value": "2024", "label": "2024", "count": 2}]


def test_ranges_orders_of_magnitude_and_orders(faceted):
    assert len(_titles(faceted, choices={"configurations": ["1G", "1T"]})) == 2
    assert _titles(faceted, choices={"features": (100, 1000)}) == [
        "Sample dataset about LLM feature models"
    ]
    newest = faceted.browse(Browse(sorting="newest"))["results"]
    assert [r["id"] for r in newest] == ["3", "1", "2"]
