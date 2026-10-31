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
