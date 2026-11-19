"""Integration tests for the search feature, inside a real product.

The unit tests prove the service refuses what a resolver refuses. These
prove the two endpoints do the same thing once a template, a JSON encoder
and a request are involved, because that is where a leak would actually
happen: a title that never reaches a result dict can still reach a page if
something renders the answer twice, and a JSON endpoint is a second door
into the same material.

The source registered here is a fake, so none of this depends on the
product installing courses, posts or anything else. The engine is a fake
too: a real one is a container that may or may not be up, and a test whose
meaning changes with that is not a test.
"""

import json
import re

import pytest

from splent_framework.search.search_registry import (
    clear_search_sources,
    get_search_sources,
    register_search_source,
)
from splent_framework.services.service_locator import register_service

from splent_io.splent_feature_search import services

INDEX_PREFIX = "test"


def index_of(source_key: str) -> str:
    return f"{INDEX_PREFIX}_{source_key}"


def scope_filtered_on(query_body) -> str | None:
    """The scope a query narrows to, read out of the query itself."""
    clauses = (query_body.get("query", {}).get("bool") or {}).get("filter", [])
    for clause in clauses:
        term = clause.get("term", {})
        if "scope" in term:
            return term["scope"]
    return None


class FakeEngine:
    """The smallest engine these tests need: it proposes ids and nothing else.

    ``placed`` says which scope each id was indexed under, which is all a
    narrowed search needs from an index. Nothing is indexed here, so it is
    written by hand rather than by a reindex.
    """

    up = True
    hits: dict = {}
    placed: dict = {}

    @classmethod
    def reset(cls):
        cls.up = True
        cls.hits = {}
        cls.placed = {}

    def index_name(self, name):
        name = str(name)
        if name.startswith(f"{INDEX_PREFIX}_"):
            return name
        return f"{INDEX_PREFIX}_{name}"

    def available(self):
        return self.up

    def search(self, index, query_body, missing_ok=False):
        real = self.index_name(index)
        ids = FakeEngine.hits.get(real, [])
        wanted = scope_filtered_on(query_body)
        if wanted is not None:
            placed = FakeEngine.placed.get(real, {})
            ids = [doc_id for doc_id in ids if placed.get(doc_id) == wanted]
        return {
            "hits": [{"_id": doc_id, "_score": 1.0} for doc_id in ids],
            "total": len(ids),
        }


@pytest.fixture
def paths(test_app):
    """Where this product decided to serve its search."""
    if not test_app.config.get("SEARCH_PAGE", True):
        pytest.skip(
            "this product draws the search with another feature (SEARCH_PAGE=false)"
        )
    word = test_app.config.get("SEARCH_PATH", "search")
    return {"page": f"/{word}", "json": f"/{word}/results.json"}


@pytest.fixture(autouse=True)
def registry():
    """Only the sources a test registered, and the product's own put back.

    The registry is global and filled at startup by whichever features have
    material. Clearing it and walking away would leave every later test
    searching an empty product and passing while it did so.
    """
    original = get_search_sources()
    clear_search_sources()
    yield
    clear_search_sources()
    for source in original:
        register_search_source(
            key=source["key"],
            label=source["label"],
            fetch=source["fetch"],
            resolve=source["resolve"],
            resolve_many=source["resolve_many"],
            find=source["find"],
            scopes=source["scopes"],
            current_scope=source["current_scope"],
            order=source["order"],
        )


@pytest.fixture
def engine(test_app, monkeypatch):
    """A fake engine standing in for whatever the product installed."""
    FakeEngine.reset()
    monkeypatch.setattr(services, "ENGINE_INSTALLED", True)
    # The locator keeps its registry on the app, so the product's own entry
    # is restored by hand rather than left pointing at a fake.
    registry = test_app.splent_services
    previous = registry.get("ElasticsearchService")
    register_service(test_app, "ElasticsearchService", FakeEngine)
    yield FakeEngine
    if previous is None:
        registry.pop("ElasticsearchService", None)
    else:
        register_service(test_app, "ElasticsearchService", previous)


def a_source(
    key,
    resolve,
    *,
    label="Pages",
    find=None,
    scopes=None,
    current_scope=None,
    order=100,
):
    register_search_source(
        key=key,
        label=label,
        fetch=lambda: [],
        resolve=resolve,
        find=find,
        scopes=scopes,
        current_scope=current_scope,
        order=order,
    )


def visible(doc_id, user):
    return {
        "title": f"Page {doc_id}",
        "url": f"/pages/{doc_id}",
        "snippet": "A sentence out of the page.",
    }


def withheld(doc_id, user):
    return None


# ── The page ─────────────────────────────────────────────────────────────


def test_the_page_answers_without_any_javascript(test_client, paths, engine):
    a_source("pages", resolve=visible)
    engine.hits[index_of("pages")] = ["1"]

    response = test_client.get(f"{paths['page']}?q=page")

    assert response.status_code == 200
    assert b"Page 1" in response.data
    assert b"/pages/1" in response.data


def test_a_withheld_document_never_reaches_the_page(test_client, paths, engine):
    """The index still proposes it. The page must not show a word of it."""
    a_source("pages", resolve=withheld)
    engine.hits[index_of("pages")] = ["exam-answers"]

    response = test_client.get(f"{paths['page']}?q=exam")

    assert response.status_code == 200
    assert b"exam-answers" not in response.data


def test_a_short_term_renders_the_empty_state_rather_than_an_error(
    test_client, paths, engine
):
    a_source("pages", resolve=visible)
    engine.hits[index_of("pages")] = ["1"]

    response = test_client.get(f"{paths['page']}?q=a")

    assert response.status_code == 200
    assert b"Page 1" not in response.data


def test_arriving_with_nothing_typed_is_not_an_error(test_client, paths):
    assert test_client.get(paths["page"]).status_code == 200


def test_a_title_carrying_markup_is_escaped(test_client, paths, engine):
    a_source(
        "pages",
        resolve=lambda doc_id, user: {
            "title": "<script>alert(1)</script>",
            "url": "/pages/1",
        },
    )
    engine.hits[index_of("pages")] = ["1"]

    response = test_client.get(f"{paths['page']}?q=script")

    assert b"<script>alert(1)</script>" not in response.data
    assert b"&lt;script&gt;" in response.data


def test_the_page_is_never_cached_by_anything_in_between(test_client, paths):
    """Two readers searching the same word are answered differently."""
    response = test_client.get(f"{paths['page']}?q=anything")

    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.headers["X-Robots-Tag"] == "noindex"


# ── The JSON ─────────────────────────────────────────────────────────────


def test_the_json_answer_has_the_agreed_shape(
    test_app, test_client, paths, engine, monkeypatch
):
    # Spanish whatever the product under test speaks, so the label shows
    # it is translated: a product answering in English would say "Pages"
    # either way.
    monkeypatch.setitem(test_app.config, "BABEL_DEFAULT_LOCALE", "es")
    monkeypatch.setitem(test_app.config, "BABEL_SUPPORTED_LOCALES", ["es", "en"])
    a_source("pages", resolve=visible, label="Pages")
    engine.hits[index_of("pages")] = ["1", "2"]

    response = test_client.get(f"{paths['json']}?q=page")
    answer = json.loads(response.data)

    assert response.status_code == 200
    assert answer["query"] == "page"
    assert answer["engine"] == "elasticsearch"
    assert answer["total"] == 2
    assert answer["groups"][0]["key"] == "pages"
    # The key is the stable identifier a caller matches on; the label is
    # for a person, so it arrives translated. A source registers it
    # untranslated on purpose and whoever displays it decides the
    # language, which is why "Pages" comes back as "Páginas" on a product
    # answering in Spanish. Both are asserted, because a label that
    # stopped being translated and a key that started being would each be
    # a regression and they look alike from one line.
    assert answer["groups"][0]["label"] == "Páginas"
    first = answer["groups"][0]["results"][0]
    assert first["title"] == "Page 1"
    assert first["url"] == "/pages/1"
    assert "snippet" in first


def test_the_json_drops_what_the_resolver_rejects(test_client, paths, engine):
    a_source("pages", resolve=withheld)
    engine.hits[index_of("pages")] = ["exam-answers"]

    answer = json.loads(test_client.get(f"{paths['json']}?q=exam").data)

    assert answer["total"] == 0
    assert answer["groups"] == []
    assert "exam-answers" not in json.dumps(answer)


def test_a_short_term_is_answered_and_not_refused(test_client, paths, engine):
    a_source("pages", resolve=visible)
    engine.hits[index_of("pages")] = ["1"]

    response = test_client.get(f"{paths['json']}?q=a")
    answer = json.loads(response.data)

    assert response.status_code == 200
    assert answer["engine"] == "none"
    assert answer["total"] == 0


def test_the_json_is_never_cached_by_anything_in_between(test_client, paths):
    response = test_client.get(f"{paths['json']}?q=anything")

    assert response.headers["Cache-Control"] == "private, no-store"


# ── Degrading ────────────────────────────────────────────────────────────


def test_the_fallback_is_used_and_labelled_when_the_engine_is_down(
    test_client, paths, engine
):
    a_source(
        "pages",
        resolve=withheld,
        find=lambda term, user: [{"title": "Found by hand", "url": "/pages/1"}],
    )
    engine.up = False

    answer = json.loads(test_client.get(f"{paths['json']}?q=hand").data)

    assert answer["engine"] == "fallback"
    assert answer["groups"][0]["results"][0]["title"] == "Found by hand"


def test_the_page_says_when_the_answer_came_from_the_fallback(
    test_client, paths, engine
):
    a_source(
        "pages",
        resolve=withheld,
        find=lambda term, user: [{"title": "Found by hand", "url": "/pages/1"}],
    )
    engine.up = False

    response = test_client.get(f"{paths['page']}?q=hand")

    assert b"Found by hand" in response.data
    # The note is written in whatever language this product renders in, so
    # what is checked is that the slot came back filled rather than empty.
    note = re.search(rb"data-search-note>(.*?)</p>", response.data, re.S)
    assert note is not None and note.group(1).strip()


def test_the_page_says_nothing_of_the_kind_when_the_engine_answered(
    test_client, paths, engine
):
    a_source("pages", resolve=visible)
    engine.hits[index_of("pages")] = ["1"]

    response = test_client.get(f"{paths['page']}?q=page")

    note = re.search(rb"data-search-note>(.*?)</p>", response.data, re.S)
    assert note is not None and not note.group(1).strip()


# ── The box, and where it looks ──────────────────────────────────────────


def test_every_page_carries_the_box(test_client, paths):
    """It is rendered into the header by the layout hook, so a reader never
    has to find the search before using it."""
    response = test_client.get(paths["page"])

    assert b"data-search-box" in response.data


def test_the_box_offers_the_places_the_sources_declared(test_client, paths, engine):
    a_source(
        "pages",
        resolve=visible,
        scopes=lambda user: [{"key": "egc-20252026", "label": "EGC 2025/2026"}],
    )

    response = test_client.get(paths["page"])

    assert b'name="scope"' in response.data
    assert b"EGC 2025/2026" in response.data


def test_a_product_with_nowhere_to_narrow_to_gets_no_selector(
    test_client, paths, engine
):
    """One entry saying everything is a control that only takes up room."""
    a_source("pages", resolve=visible)

    response = test_client.get(paths["page"])

    assert b'name="scope"' not in response.data


def test_the_header_and_the_page_agree_on_what_was_searched(test_client, paths, engine):
    """Both boxes are drawn from the same answer, so the one in the header
    cannot sit there claiming to search everything while the page below it
    shows one course."""
    a_source(
        "pages",
        resolve=visible,
        scopes=lambda user: [{"key": "egc-20252026", "label": "EGC 2025/2026"}],
    )

    response = test_client.get(f"{paths['page']}?q=page&scope=egc-20252026")

    assert response.data.count(b'value="egc-20252026" selected') >= 2


def test_the_scope_defaults_to_where_the_reader_is(test_client, paths, engine):
    """Nobody asked for a scope, so the source that owns the reader's URL
    is the one that says which one they are in."""
    a_source(
        "pages",
        resolve=visible,
        scopes=lambda user: [{"key": "egc-20252026", "label": "EGC 2025/2026"}],
        current_scope=lambda: "egc-20252026",
    )
    engine.hits[index_of("pages")] = ["1", "2"]
    engine.placed[index_of("pages")] = {"1": "egc-20252026", "2": "egc-20242025"}

    answer = json.loads(test_client.get(f"{paths['json']}?q=page").data)

    assert answer["scope"] == "egc-20252026"
    assert [result["url"] for result in answer["groups"][0]["results"]] == ["/pages/1"]


def test_choosing_everything_is_not_the_same_as_choosing_nothing(
    test_client, paths, engine
):
    """An empty scope is the reader picking everything, and it has to
    outrank the default, or the widest option in the selector would be the
    one option they cannot reach."""
    a_source("pages", resolve=visible, current_scope=lambda: "egc-20252026")
    engine.hits[index_of("pages")] = ["1", "2"]
    engine.placed[index_of("pages")] = {"1": "egc-20252026", "2": "egc-20242025"}

    answer = json.loads(test_client.get(f"{paths['json']}?q=page&scope=").data)

    assert answer["scope"] is None
    assert answer["total"] == 2


def test_a_scope_nobody_offers_answers_nothing(test_client, paths, engine):
    a_source("pages", resolve=visible)
    engine.hits[index_of("pages")] = ["1"]
    engine.placed[index_of("pages")] = {"1": "egc-20252026"}

    answer = json.loads(test_client.get(f"{paths['json']}?q=page&scope=made-up").data)

    assert answer["total"] == 0
    assert answer["groups"] == []


def test_the_json_carries_the_selector(test_client, paths, engine):
    """The script redraws the box from the answer, so the answer has to
    hold everything the box shows, including the option nobody owns."""
    a_source(
        "pages",
        resolve=visible,
        scopes=lambda user: [{"key": "egc-20252026", "label": "EGC 2025/2026"}],
    )
    engine.hits[index_of("pages")] = []

    answer = json.loads(test_client.get(f"{paths['json']}?q=page").data)

    assert [scope["key"] for scope in answer["scopes"]] == ["", "egc-20252026"]
    assert answer["scopes"][0]["label"]
