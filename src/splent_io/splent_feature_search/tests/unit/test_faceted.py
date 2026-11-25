"""The faceted search over public sources: the mapping and the queries it
builds from the framework's schema, without an engine."""

import pytest

from splent_framework.search import (
    LOG_RANGE,
    RANGE,
    TERMS,
    clear_search_sources,
    date,
    integer,
    keyword,
    nested,
    register_search_facet,
    register_search_field,
    register_search_sort,
    register_search_source,
    text,
)
from splent_io.splent_feature_search.faceted import (
    KEY_FIELD,
    SOURCE_FIELD,
    Browse,
    FacetedSearch,
    decode_cursor,
    encode_cursor,
    mapping,
    text_query,
)


@pytest.fixture(autouse=True)
def datasets():
    clear_search_sources()
    register_search_source(
        "datasets",
        "Datasets",
        fetch=None,
        resolve=lambda doc_id, user: None,
        items=lambda: [],
        document=lambda item: item,
        fields={
            "title": text(boost=3, suggest=True),
            "filename": text(parts=True, suggest=True),
            "tags": keyword(text=True),
            "authors": nested(name=text(suggest=True), orcid=keyword()),
            "published_at": date(),
        },
        public=True,
    )
    register_search_field("datasets", "features", integer(), value=lambda item: 1)
    register_search_facet("tags", "Tags", field="tags", kind=TERMS)
    register_search_facet("features", "Features", field="features", kind=RANGE)
    register_search_facet(
        "configurations", "Configurations", field="configurations", kind=LOG_RANGE
    )
    yield
    clear_search_sources()


def test_the_mapping_comes_from_the_schema():
    properties = mapping("datasets")["properties"]

    assert properties["title"]["fields"]["prefix"]["analyzer"] == "splent_prefix"
    assert properties["filename"]["analyzer"] == "splent_parts"
    assert properties["tags"] == {
        "type": "keyword",
        "fields": {"text": {"type": "text", "analyzer": "splent_text"}},
    }
    assert properties["authors"]["type"] == "nested"
    assert properties["authors"]["properties"]["orcid"] == {"type": "keyword"}
    assert properties["features"] == {"type": "long"}
    assert properties[KEY_FIELD] == properties[SOURCE_FIELD] == {"type": "keyword"}


def test_words_are_matched_whole_with_typos_by_their_beginning_and_in_the_authors():
    should = text_query("sam", mapping_fields())["bool"]["should"]
    kinds = [list(clause)[0] for clause in should]

    assert kinds == ["multi_match", "multi_match", "multi_match", "nested"]
    assert "title^3" in should[0]["multi_match"]["fields"]
    assert "tags.text" in should[0]["multi_match"]["fields"]
    assert should[1]["multi_match"]["fuzziness"] == "AUTO"
    assert "title.prefix^3" in should[2]["multi_match"]["fields"]
    assert should[3]["nested"]["path"] == "authors"


def mapping_fields():
    from splent_framework.search import get_search_fields

    return get_search_fields("datasets")


def test_a_facet_is_counted_with_every_choice_but_its_own():
    body, _, _ = FacetedSearch(engine=None).body(
        Browse(choices={"tags": ["llm"], "features": (10, None)})
    )

    tags = body["aggs"]["facet_tags"]["filter"]["bool"]["filter"]
    features = body["aggs"]["facet_features"]["filter"]["bool"]["filter"]
    assert tags == [{"range": {"features": {"gte": 10}}}]
    assert features == [{"terms": {"tags": ["llm"]}}]
    assert {"terms": {"tags": ["llm"]}} in body["post_filter"]["bool"]["filter"]


def test_orders_of_magnitude_and_a_registered_sort():
    register_search_sort("most_features", "Most features", ("features", "desc"))
    body, _, _ = FacetedSearch(engine=None).body(
        Browse(choices={"configurations": ["1G", "1T"]}, sorting="most_features")
    )

    should = body["post_filter"]["bool"]["filter"][0]["bool"]["should"]
    assert should == [
        {"range": {"configurations": {"gte": 1_000_000_000, "lt": 1e12}}},
        {"range": {"configurations": {"gte": 1e12}}},
    ]
    assert body["sort"] == [
        {"features": {"order": "desc", "missing": "_last", "unmapped_type": "long"}},
        {KEY_FIELD: {"order": "asc"}},
    ]


def test_words_order_by_the_best_match_and_pages_follow_a_cursor():
    body, _, _ = FacetedSearch(engine=None).body(Browse(query="x", page=3, size=5))
    assert body["sort"] == ["_score", {KEY_FIELD: {"order": "asc"}}]
    assert body["from"] == 10

    after = [1.5, "datasets:7"]
    body, _, _ = FacetedSearch(engine=None).body(
        Browse(search_after=decode_cursor(encode_cursor(after)))
    )
    assert body["search_after"] == after and "from" not in body
    with pytest.raises(ValueError):
        decode_cursor("not-a-cursor!")


def test_the_counts_are_of_the_sources_the_reader_looks_in():
    body, _, _ = FacetedSearch(engine=None).body(Browse(sources=("datasets",)))

    counted = body["aggs"]["facet_tags"]["filter"]["bool"]["filter"]
    assert {"terms": {SOURCE_FIELD: ["datasets"]}} in counted


# ── Choices, cursors, facets read back and writes, one at a time ─────────

from unittest.mock import MagicMock  # noqa: E402

from flask import Flask  # noqa: E402

from splent_framework.search import BOOLEAN_FACET, DATE_FACET, Facet  # noqa: E402
from splent_io.splent_feature_search.faceted import (  # noqa: E402
    _filter_of,
    _read,
    sort_clauses,
)


def test_a_cursor_that_is_not_a_list_is_refused():
    with pytest.raises(ValueError):
        decode_cursor(encode_cursor({"after": 3}))


def test_a_yes_or_no_facet_narrows_only_once_chosen():
    facet = Facet("open", "Open", "is_open", BOOLEAN_FACET)

    assert _filter_of(facet, None) is None
    assert _filter_of(facet, 1) == {"term": {"is_open": True}}
    assert _filter_of(facet, False) == {"term": {"is_open": False}}


def test_a_date_facet_narrows_to_a_period_or_to_years():
    facet = Facet("published", "Published", "published_at", DATE_FACET)

    assert _filter_of(facet, ("2024-01-01", None)) == {
        "range": {"published_at": {"gte": "2024-01-01"}}
    }
    assert _filter_of(facet, (None, "2024-06-30")) == {
        "range": {"published_at": {"lte": "2024-06-30"}}
    }
    assert _filter_of(facet, (None, None)) is None
    assert _filter_of(facet, []) is None
    assert _filter_of(facet, ["2023"]) == {
        "bool": {
            "should": [
                {"range": {"published_at": {"gte": "2023-01-01", "lt": "2024-01-01"}}}
            ],
            "minimum_should_match": 1,
        }
    }


def test_an_order_over_a_field_no_source_has_sorts_as_a_keyword():
    register_search_sort("by_venue", "Venue", ("venue", "asc"))

    clause = sort_clauses("by_venue", False, ["datasets"])[0]

    assert clause["venue"]["unmapped_type"] == "keyword"


def test_counts_kept_by_key_and_yes_or_no_values_are_read_back():
    keyed = Facet("tags", "Tags", "tags", TERMS)
    yes_no = Facet("open", "Open", "is_open", BOOLEAN_FACET)

    assert _read(keyed, {"values": {"buckets": {"llm": {"doc_count": 2}}}}) == [
        {"value": "llm", "label": "llm", "count": 2}
    ]
    assert [
        b["value"]
        for b in _read(
            yes_no,
            {"values": {"buckets": [{"key": 1, "doc_count": 3}, {"key": 0}]}},
        )
    ] == [True, False]


@pytest.fixture
def engine():
    app = Flask(__name__)
    with app.app_context():
        yield MagicMock()


def test_one_item_is_indexed_again_under_its_key(engine):
    register_search_source(
        "notes",
        "Notes",
        fetch=None,
        resolve=lambda doc_id, user: None,
        items=lambda: [],
        document=lambda item: item if item.get("public") else None,
        fields={"title": text()},
        public=True,
    )

    assert FacetedSearch(engine).index(
        "notes", {"id": 5, "title": "Mesh", "public": True}
    )
    assert not FacetedSearch(engine).index("notes", {"id": 6, "public": False})

    doc_id, body = engine.index_document.call_args.args[1:]
    assert doc_id == "5"
    assert body["title"] == "Mesh"
    assert body[KEY_FIELD] == "notes:5" and body[SOURCE_FIELD] == "notes"
    assert engine.index_document.call_count == 1


def test_documents_are_taken_out_one_or_by_a_field(engine):
    engine.delete_document.return_value = True
    engine.delete_by_query.return_value = 4

    assert FacetedSearch(engine).remove("datasets", 9) is True
    assert FacetedSearch(engine).remove_matching("datasets", "dataset_id", 9) == 4

    engine.delete_document.assert_called_once_with("datasets", "9")
    engine.delete_by_query.assert_called_once_with(
        "datasets", {"term": {"dataset_id": 9}}, refresh=True
    )


def test_a_browse_the_engine_fails_is_logged_and_raised(engine, caplog):
    engine.search.side_effect = RuntimeError("node gone")

    with pytest.raises(RuntimeError):
        FacetedSearch(engine).browse(Browse(query="mesh"))

    assert "the faceted search failed" in caplog.text
