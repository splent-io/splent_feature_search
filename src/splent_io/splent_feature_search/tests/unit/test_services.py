"""Unit tests for the search service.

Two things are being pinned down here, and only one of them is "search
works". The other is the rule the whole seam exists for: the index proposes
and the owning feature disposes. A test that only checked that a matching
document comes back would pass just as happily for an implementation that
answered straight out of the index, which is the implementation that shows
a withheld exam to whoever asks for it.

So the sources here are fakes registered through the framework registry,
never a real content feature, and the engine is a fake index that proposes
exactly what a test put in it, including documents the resolver then
refuses. Nothing touches a database or a network.
"""

import json

import pytest
from flask import Flask
from flask_babel import Babel

from splent_framework.search.search_registry import (
    clear_search_sources,
    get_search_sources,
    register_search_source,
)
from splent_framework.services.service_locator import register_service

from splent_io.splent_feature_search import services
from splent_io.splent_feature_search.services import (
    ElasticsearchRequestError,
    ElasticsearchUnavailable,
    SearchService,
)

# Every product on a node shares one flat namespace, so the engine puts each
# index in the product's own. The fake does the same, and the tests name
# indices through index_of() rather than by hand.
INDEX_PREFIX = "test"


def index_of(source_key: str) -> str:
    return f"{INDEX_PREFIX}_{source_key}"


def scope_filtered_on(query_body) -> str | None:
    """The scope a query narrows to, read out of the query itself.

    Taken apart here rather than handed to the fake beside the query, so
    what is being checked is the request the service really sends. A
    service that started passing the scope some other way, or stopped
    passing it at all, would leave these tests answering the whole site.
    """
    clauses = (query_body.get("query", {}).get("bool") or {}).get("filter", [])
    for clause in clauses:
        term = clause.get("term", {})
        if "scope" in term:
            return term["scope"]
    return None


# ── A fake index ─────────────────────────────────────────────────────────


class FakeEngine:
    """An index that proposes exactly what a test put in it.

    The service locator stores classes and builds a fresh instance on every
    lookup, so everything this fake remembers lives on the class.

    ``up`` is what a ping answers and ``answering`` is what a query does.
    They are separate because the interesting failure is the one in
    between: an engine that was reachable when the search started and gone
    by the time it was asked anything.

    An index nobody created is refused rather than answered empty, the way
    the real one refuses a search against a missing index.
    """

    up = True
    answering = True
    hits: dict = {}
    documents: dict = {}
    deleted: list = []

    @classmethod
    def reset(cls):
        cls.up = True
        cls.answering = True
        cls.hits = {}
        cls.documents = {}
        cls.deleted = []

    def index_name(self, name):
        name = str(name)
        if name == INDEX_PREFIX or name.startswith(f"{INDEX_PREFIX}_"):
            return name
        return f"{INDEX_PREFIX}_{name}"

    def available(self):
        return self.up

    def _guard(self):
        if not self.answering:
            raise ElasticsearchUnavailable("the node stopped answering")

    def ensure_index(self, name, mappings=None, settings=None):
        self._guard()
        FakeEngine.documents.setdefault(self.index_name(name), {})
        return True

    def delete_index(self, name):
        self._guard()
        index = self.index_name(name)
        FakeEngine.deleted.append(index)
        FakeEngine.documents.pop(index, None)
        FakeEngine.hits.pop(index, None)
        return True

    def bulk_index(self, index, documents, batch_size=500):
        self._guard()
        stored = FakeEngine.documents.setdefault(self.index_name(index), {})
        indexed, errors = 0, []
        for document in documents:
            doc_id = document.get("id")
            if doc_id is None:
                errors.append({"id": None, "error": "document has no id"})
                continue
            stored[str(doc_id)] = document.get("body") or {}
            indexed += 1
        return {"indexed": indexed, "failed": len(errors), "errors": errors}

    def refresh_index(self, name):
        self._guard()

    def search(self, index, query_body, missing_ok=False):
        self._guard()
        real = self.index_name(index)
        if real not in FakeEngine.documents and real not in FakeEngine.hits:
            raise ElasticsearchRequestError(f"no such index [{real}]")
        if query_body.get("size") == 0:
            return {"hits": [], "total": len(FakeEngine.documents.get(real, {}))}
        ids = FakeEngine.hits.get(real, [])
        wanted = scope_filtered_on(query_body)
        if wanted is not None:
            # A narrowed query only proposes documents stored under that
            # scope, the way a term filter does. Answered out of what was
            # indexed rather than out of a list a test wrote by hand, so a
            # source that stopped putting a scope in its documents would
            # stop being findable here too.
            stored = FakeEngine.documents.get(real, {})
            ids = [
                doc_id
                for doc_id in ids
                if (stored.get(doc_id) or {}).get("scope") == wanted
            ]
        # from/size, honoured, because the service pages through candidates
        # until the reader's page is full and a fake that ignored the window
        # would make that loop untestable.
        start = int(query_body.get("from", 0))
        size = int(query_body.get("size", len(ids)))
        window = ids[start : start + size]
        hits = [{"_id": doc_id, "_score": 1.0} for doc_id in window]
        return {"hits": hits, "total": len(ids)}


# ── Fixtures ─────────────────────────────────────────────────────────────


@pytest.fixture
def app():
    """A bare app, because that is all the service needs.

    Config, a logger and a service locator. No database, no product and no
    other feature: a search feature that needed one to be unit tested would
    be a search feature that knew too much about its sources.
    """
    app = Flask(__name__)
    app.config.update(
        SEARCH_PATH="search",
        SEARCH_LIMIT=20,
        SEARCH_MIN_CHARS=2,
        SEARCH_NAV=True,
    )
    # Group labels go through gettext, which wants Babel on the app.
    Babel(app)
    with app.app_context():
        yield app


@pytest.fixture(autouse=True)
def registry():
    """A registry holding only what a test registered.

    It is global and filled at startup by the real features, so whatever
    was there is put back afterwards. A test that cleared it and walked
    away would leave every later test searching a product with nothing in
    it, and would pass while doing so.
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
def engine(app, monkeypatch):
    """A reachable engine, registered where the service looks for one.

    ENGINE_INSTALLED is forced on so these tests exercise the index path
    whether or not this checkout has the engine feature importable.
    """
    FakeEngine.reset()
    monkeypatch.setattr(services, "ENGINE_INSTALLED", True)
    register_service(app, "ElasticsearchService", FakeEngine)
    yield FakeEngine
    FakeEngine.reset()


@pytest.fixture
def no_engine(app, monkeypatch):
    """A product that installed search and no engine at all."""
    monkeypatch.setattr(services, "ENGINE_INSTALLED", False)
    return app


@pytest.fixture
def service():
    return SearchService()


def a_source(
    key,
    resolve,
    *,
    label=None,
    documents=None,
    find=None,
    scopes=None,
    order=100,
):
    """Register a fake content feature and hand back its documents."""
    documents = documents if documents is not None else []
    register_search_source(
        key=key,
        label=label or key.title(),
        fetch=lambda: list(documents),
        resolve=resolve,
        find=find,
        scopes=scopes,
        order=order,
    )
    return documents


def offers(*scopes):
    """The scopes callable a real content feature registers.

    A source that does not offer a scope cannot be narrowed to it: query()
    refuses the scope rather than trusting it, because the offered list is
    the authorisation list. Tests that narrow therefore have to offer, which
    is not ceremony, it is the same statement a course feature makes about
    which courses this reader may see.
    """
    return lambda user: [{"key": key, "label": key} for key in scopes]


def allow_all(doc_id, user):
    return {"title": f"Title {doc_id}", "url": f"/pages/{doc_id}", "snippet": "..."}


def deny_all(doc_id, user):
    return None


# ── The rule the seam exists for ─────────────────────────────────────────


def test_a_document_the_resolver_rejects_never_appears(engine, service):
    """The index proposing it counts for nothing."""
    a_source("pages", resolve=deny_all)
    engine.hits[index_of("pages")] = ["1", "2", "3"]

    answer = service.query("anything", user=None)

    assert answer["groups"] == []
    assert answer["total"] == 0
    assert answer["engine"] == "elasticsearch"


def test_a_stale_index_does_not_leak_a_withheld_title(engine, service):
    """The case this whole design is for.

    The exam was indexed while it was published and withheld an hour ago.
    Until the next reindex the index still holds its title, and a title
    gives away as much as a body does.
    """
    withheld = {"id": "7", "title": "Exam answers", "body": "1. b 2. c 3. a"}
    a_source("pages", resolve=deny_all, documents=[withheld])
    service.reindex()
    engine.hits[index_of("pages")] = ["7"]

    answer = service.query("exam", user=None)

    assert "Exam answers" not in json.dumps(answer)
    assert answer["total"] == 0


def test_what_is_shown_comes_from_the_resolver_and_not_from_the_index(engine, service):
    """A page renamed since the last reindex is shown under its new name."""
    a_source(
        "pages",
        resolve=lambda doc_id, user: {"title": "Renamed", "url": "/pages/1"},
        documents=[{"id": "1", "title": "Old name", "body": "body"}],
    )
    service.reindex()
    engine.hits[index_of("pages")] = ["1"]

    answer = service.query("name", user=None)

    assert answer["groups"][0]["results"][0]["title"] == "Renamed"
    assert "Old name" not in json.dumps(answer)


def test_the_index_is_asked_for_ids_and_nothing_else(app, monkeypatch, service):
    """Taking the stored copy back is what would leak it, so it is not asked
    for: a query that returned _source would put a title written before the
    last edit, or before the page was withheld, in front of a reader."""
    bodies = []

    class Watching(FakeEngine):
        def search(self, index, query_body, missing_ok=False):
            bodies.append(query_body)
            return FakeEngine.search(self, index, query_body)

    FakeEngine.reset()
    FakeEngine.hits[index_of("pages")] = ["1"]
    monkeypatch.setattr(services, "ENGINE_INSTALLED", True)
    register_service(app, "ElasticsearchService", Watching)
    a_source("pages", resolve=allow_all)

    service.query("anything", user=None)

    assert bodies and bodies[0]["_source"] is False


def test_a_resolver_that_raises_drops_only_its_own_hit(engine, service):
    def resolve(doc_id, user):
        if doc_id == "2":
            raise RuntimeError("the row it points at is gone")
        return {"title": f"Page {doc_id}", "url": f"/pages/{doc_id}"}

    a_source("pages", resolve=resolve)
    engine.hits[index_of("pages")] = ["1", "2", "3"]

    answer = service.query("page", user=None)

    titles = [result["title"] for result in answer["groups"][0]["results"]]
    assert titles == ["Page 1", "Page 3"]


def test_a_source_nobody_registered_is_dropped(engine, service):
    """An index left behind by a feature the product no longer installs.

    Nothing can vouch for those documents, so nothing shows them.
    """
    a_source("pages", resolve=allow_all)
    engine.hits[index_of("ghosts")] = ["1"]
    engine.hits[index_of("pages")] = []

    answer = service.query("anything", user=None)

    assert answer["total"] == 0


def test_a_result_with_no_url_is_dropped(engine, service):
    a_source("pages", resolve=lambda doc_id, user: {"title": "Nowhere", "url": ""})
    engine.hits[index_of("pages")] = ["1"]

    assert service.query("nowhere", user=None)["total"] == 0


def test_the_reader_is_handed_to_the_resolver(engine, service):
    seen = []

    def resolve(doc_id, user):
        seen.append(user)
        return {"title": "Page", "url": "/p"}

    a_source("pages", resolve=resolve)
    engine.hits[index_of("pages")] = ["1"]
    reader = object()

    service.query("page", user=reader)

    assert seen == [reader]


def test_an_index_nobody_built_sends_the_whole_search_to_the_fallback(engine, service):
    """Installing the engine and never reindexing is not a broken search.

    Leaving only that source out would be worse than it sounds: the reader
    would be told nothing matches, in an answer still labelled as coming
    from the index, while the source had a find() that would have answered.
    A missing index means nobody has reindexed, so the honest response is
    to answer the way a product with no engine answers, and to say so.
    """
    a_source("built", resolve=allow_all, find=lambda term, user: [], order=10)
    a_source(
        "never_built",
        resolve=allow_all,
        find=lambda term, user: [{"title": "Found anyway", "url": "/n/1"}],
        order=20,
    )
    engine.hits[index_of("built")] = ["1"]

    answer = service.query("anything", user=None)

    assert answer["engine"] == "fallback"
    assert [group["key"] for group in answer["groups"]] == ["never_built"]


# ── Ranking, grouping and limits ─────────────────────────────────────────


def test_engine_order_is_kept_within_a_group(engine, service):
    a_source("pages", resolve=allow_all)
    engine.hits[index_of("pages")] = ["3", "1", "2"]

    answer = service.query("page", user=None)

    urls = [result["url"] for result in answer["groups"][0]["results"]]
    assert urls == ["/pages/3", "/pages/1", "/pages/2"]


def test_groups_come_back_in_the_order_the_sources_registered(engine, service):
    a_source("second", resolve=allow_all, order=200)
    a_source("first", resolve=allow_all, order=10)
    engine.hits[index_of("first")] = ["1"]
    engine.hits[index_of("second")] = ["2"]

    answer = service.query("anything", user=None)

    assert [group["key"] for group in answer["groups"]] == ["first", "second"]


def test_an_empty_group_is_left_out(engine, service):
    a_source("pages", resolve=allow_all)
    a_source("posts", resolve=deny_all)
    engine.hits[index_of("pages")] = ["1"]
    engine.hits[index_of("posts")] = ["9"]

    answer = service.query("anything", user=None)

    assert [group["key"] for group in answer["groups"]] == ["pages"]


def test_the_limit_is_per_source(engine, service):
    a_source("pages", resolve=allow_all)
    engine.hits[index_of("pages")] = ["1", "2", "3", "4", "5"]

    answer = service.query("page", user=None, limit=2)

    assert len(answer["groups"][0]["results"]) == 2


def test_a_term_shorter_than_the_minimum_is_not_a_search(engine, service):
    a_source("pages", resolve=allow_all)
    engine.hits[index_of("pages")] = ["1"]

    answer = service.query("a", user=None)

    assert answer["engine"] == "none"
    assert answer["groups"] == []
    assert answer["query"] == "a"


# ── Falling back ─────────────────────────────────────────────────────────


def test_the_fallback_is_used_and_labelled_when_the_engine_is_down(
    app, monkeypatch, service
):
    a_source(
        "pages",
        resolve=deny_all,
        find=lambda term, user: [{"title": "Found by hand", "url": "/pages/1"}],
    )
    FakeEngine.reset()
    FakeEngine.up = False
    monkeypatch.setattr(services, "ENGINE_INSTALLED", True)
    register_service(app, "ElasticsearchService", FakeEngine)

    answer = service.query("hand", user=None)

    assert answer["engine"] == "fallback"
    assert answer["groups"][0]["results"][0]["title"] == "Found by hand"


def test_an_engine_that_goes_away_mid_query_falls_back(engine, service):
    a_source(
        "pages",
        resolve=allow_all,
        find=lambda term, user: [{"title": "Found by hand", "url": "/pages/1"}],
    )
    engine.hits[index_of("pages")] = ["1"]
    # It answers the ping and is gone by the time it is asked anything.
    engine.answering = False

    answer = service.query("hand", user=None)

    assert answer["engine"] == "fallback"
    assert answer["total"] == 1


def test_a_product_with_no_engine_at_all_falls_back(no_engine, service):
    a_source(
        "pages",
        resolve=deny_all,
        find=lambda term, user: [{"title": "Found by hand", "url": "/pages/1"}],
    )

    answer = service.query("hand", user=None)

    assert answer["engine"] == "fallback"
    assert answer["total"] == 1


def test_a_source_with_no_find_contributes_nothing_without_an_engine(
    no_engine, service
):
    a_source("pages", resolve=allow_all)

    answer = service.query("anything", user=None)

    assert answer["engine"] == "none"
    assert answer["total"] == 0


def test_a_find_that_raises_drops_only_its_own_source(no_engine, service):
    def exploding(term, user):
        raise RuntimeError("its table is gone")

    a_source("broken", resolve=deny_all, find=exploding, order=10)
    a_source(
        "fine",
        resolve=deny_all,
        find=lambda term, user: [{"title": "Still here", "url": "/fine/1"}],
        order=20,
    )

    answer = service.query("anything", user=None)

    assert [group["key"] for group in answer["groups"]] == ["fine"]


def test_the_fallback_is_capped_at_the_limit(no_engine, service):
    many = [{"title": f"Item {n}", "url": f"/items/{n}"} for n in range(50)]
    a_source("pages", resolve=deny_all, find=lambda term, user: many)

    assert service.query("item", user=None, limit=3)["total"] == 3


def test_the_fallback_is_given_the_term_and_the_reader(no_engine, service):
    seen = []

    def find(term, user):
        seen.append((term, user))
        return []

    a_source("pages", resolve=deny_all, find=find)
    reader = object()

    service.query("  spaced  ", user=reader)

    assert seen == [("spaced", reader)]


# ── Narrowing ────────────────────────────────────────────────────────────
#
# A wiki holding fourteen academic years has a page called "Lab 5" in every
# one of them, so "everywhere" is the least useful answer it can give and
# the reason a reader stops using the box. What follows is the narrowing,
# and the one property that matters more than it working: a scope may only
# ever take material away.


def test_a_scope_narrows_the_answer_to_one_place(engine, service):
    a_source(
        "pages",
        resolve=allow_all,
        documents=[
            {"id": "1", "title": "Lab 5", "body": "sockets", "scope": "egc-20252026"},
            {"id": "2", "title": "Lab 5", "body": "sockets", "scope": "egc-20242025"},
        ],
        scopes=offers("egc-20252026", "egc-20242025"),
    )
    service.reindex()
    engine.hits[index_of("pages")] = ["1", "2"]

    answer = service.query("lab", user=None, scope="egc-20252026")

    assert [r["url"] for r in answer["groups"][0]["results"]] == ["/pages/1"]
    assert answer["scope"] == "egc-20252026"


def test_no_scope_searches_everywhere(engine, service):
    a_source(
        "pages",
        resolve=allow_all,
        documents=[
            {"id": "1", "title": "Lab 5", "body": "sockets", "scope": "egc-20252026"},
            {"id": "2", "title": "Lab 5", "body": "sockets", "scope": "egc-20242025"},
        ],
    )
    service.reindex()
    engine.hits[index_of("pages")] = ["1", "2"]

    answer = service.query("lab", user=None)

    assert answer["total"] == 2
    assert answer["scope"] is None


def test_a_scope_nobody_offers_answers_nothing_rather_than_everything(engine, service):
    """Somebody editing the address bar, or a stale bookmark from a course
    that was taken down. Answering with the whole site is the one thing
    that must not happen: it is the reader's question inverted, and it is
    what checking the scope against the list and falling back would do."""
    a_source(
        "pages",
        resolve=allow_all,
        documents=[
            {"id": "1", "title": "Lab 5", "body": "sockets", "scope": "egc-20252026"}
        ],
    )
    service.reindex()
    engine.hits[index_of("pages")] = ["1"]

    answer = service.query("lab", user=None, scope="egc-19992000")

    assert answer["total"] == 0
    assert answer["groups"] == []
    assert answer["scope"] == "egc-19992000"


def test_material_that_belongs_nowhere_is_not_inside_any_scope(engine, service):
    """A source that stores no scope has nothing to narrow to, so it sits
    out a narrowed search rather than turning up in every one of them."""
    a_source(
        "pages",
        resolve=allow_all,
        documents=[{"id": "1", "title": "About this site", "body": "sockets"}],
    )
    service.reindex()
    engine.hits[index_of("pages")] = ["1"]

    assert service.query("about", user=None, scope="egc-20252026")["total"] == 0
    assert service.query("about", user=None)["total"] == 1


def test_the_answer_carries_the_selector_with_everything_first(engine, service):
    a_source(
        "pages",
        resolve=allow_all,
        scopes=lambda user: [{"key": "egc-20252026", "label": "EGC 2025/2026"}],
    )
    engine.hits[index_of("pages")] = []

    answer = service.query("anything", user=None)

    assert answer["scopes"][0]["key"] == ""
    assert answer["scopes"][0]["label"]
    assert [scope["key"] for scope in answer["scopes"]] == ["", "egc-20252026"]


def test_a_term_too_short_still_says_where_it_could_have_looked(engine, service):
    """The box is redrawn from the answer, so an answer that dropped the
    selector would take the control away mid keystroke."""
    a_source(
        "pages", resolve=allow_all, scopes=lambda user: [{"key": "a", "label": "A"}]
    )

    answer = service.query("x", user=None, scope="a")

    assert answer["engine"] == "none"
    assert answer["scope"] == "a"
    assert [scope["key"] for scope in answer["scopes"]] == ["", "a"]


def test_an_empty_scope_means_everywhere(engine, service):
    """Blank is what the selector's own "everything" entry submits."""
    a_source(
        "pages",
        resolve=allow_all,
        documents=[
            {"id": "1", "title": "Lab 5", "body": "sockets", "scope": "egc-20252026"}
        ],
    )
    service.reindex()
    engine.hits[index_of("pages")] = ["1"]

    answer = service.query("lab", user=None, scope="   ")

    assert answer["scope"] is None
    assert answer["total"] == 1


def test_the_fallback_is_narrowed_too(no_engine, service):
    """Without an index there is nothing else between the reader and the
    whole site, so the scope has to reach the source itself."""
    pages = [
        {"title": "Lab 5", "url": "/pages/1", "scope": "egc-20252026"},
        {"title": "Lab 5", "url": "/pages/2", "scope": "egc-20242025"},
    ]

    def find(term, user, scope=None):
        return [page for page in pages if scope is None or page["scope"] == scope]

    a_source("pages", resolve=deny_all, find=find, scopes=offers("egc-20252026"))

    answer = service.query("lab", user=None, scope="egc-20252026")

    assert answer["engine"] == "fallback"
    assert [result["url"] for result in answer["groups"][0]["results"]] == ["/pages/1"]


def test_the_fallback_is_given_the_scope_it_was_asked_for(no_engine, service):
    seen = []

    def find(term, user, scope=None):
        seen.append((term, scope))
        return []

    a_source("pages", resolve=deny_all, find=find, scopes=offers("egc-20252026"))

    service.query("lab", user=None, scope="egc-20252026")

    assert seen == [("lab", "egc-20252026")]


def test_a_source_that_cannot_narrow_sits_out_a_narrowed_search(no_engine, service):
    """find() took two arguments before the selector existed, and such a
    source still works. What it must not do is answer "search this course"
    with the other thirteen, so it contributes nothing instead."""
    everything = [{"title": "Every year at once", "url": "/pages/1"}]
    a_source("pages", resolve=deny_all, find=lambda term, user: everything)

    assert service.query("year", user=None, scope="egc-20252026")["total"] == 0
    assert service.query("year", user=None)["total"] == 1


def test_the_count_inside_a_scope_does_not_move_with_what_is_withheld(
    engine, service, app
):
    """The oracle again, one course at a time. Narrowing must not turn the
    number on the page into a measurement of how much of that course this
    reader is not allowed to read."""
    app.config["SEARCH_LIMIT"] = 5
    visible = ["100", "101", "102"]
    documents = [
        {"id": str(n), "title": str(n), "body": "kubernetes", "scope": "egc"}
        for n in list(range(1, 40)) + [100, 101, 102]
    ]

    def resolve(doc_id, user):
        if doc_id not in visible:
            return None
        return {"title": doc_id, "url": f"/pages/{doc_id}"}

    a_source("pages", resolve=resolve, documents=documents, scopes=offers("egc"))
    service.reindex()

    engine.hits[index_of("pages")] = ["1", "2"] + visible
    few = service.query("kubernetes", user=None, scope="egc")["total"]

    engine.hits[index_of("pages")] = [str(n) for n in range(1, 40)] + visible
    many = service.query("kubernetes", user=None, scope="egc")["total"]

    assert few == many == 3


# ── Indexing ─────────────────────────────────────────────────────────────


def test_reindex_reports_what_it_indexed_per_source(engine, service):
    a_source(
        "pages",
        resolve=allow_all,
        documents=[
            {"id": "1", "title": "One", "body": "first"},
            {"id": "2", "title": "Two", "body": "second"},
        ],
    )
    a_source("posts", resolve=allow_all, documents=[{"id": "9", "title": "Nine"}])

    reports = service.reindex()

    assert reports["pages"]["indexed"] == 2
    assert reports["posts"]["indexed"] == 1


def test_reindex_can_be_limited_to_one_source(engine, service):
    a_source("pages", resolve=allow_all, documents=[{"id": "1", "title": "One"}])
    a_source("posts", resolve=allow_all, documents=[{"id": "9", "title": "Nine"}])

    reports = service.reindex("posts")

    assert list(reports) == ["posts"]
    assert index_of("pages") not in engine.documents


def test_the_index_holds_what_the_source_gave_minus_its_id(engine, service):
    a_source(
        "pages",
        resolve=allow_all,
        documents=[
            {"id": "1", "title": "One", "body": "first", "url": "/pages/1", "rank": 3}
        ],
    )

    service.reindex()

    stored = engine.documents[index_of("pages")]["1"]
    assert stored == {"title": "One", "body": "first", "url": "/pages/1", "rank": 3}


def test_a_rebuild_drops_what_the_feature_no_longer_has(engine, service):
    documents = [
        {"id": "1", "title": "Kept", "body": "kept"},
        {"id": "2", "title": "Deleted since", "body": "gone"},
    ]
    a_source("pages", resolve=allow_all, documents=documents)
    service.reindex()

    documents.pop()
    service.reindex()

    assert list(engine.documents[index_of("pages")]) == ["1"]
    assert engine.deleted.count(index_of("pages")) == 2


def test_a_document_the_engine_refuses_is_counted_and_not_raised(engine, service):
    a_source(
        "pages",
        resolve=allow_all,
        documents=[{"title": "No id at all"}, {"id": "2", "title": "Fine"}],
    )

    report = service.reindex()["pages"]

    assert report["indexed"] == 1
    assert report["failed"] == 1


def test_reindexing_without_an_engine_says_so(no_engine, service):
    a_source("pages", resolve=allow_all, documents=[{"id": "1", "title": "One"}])

    with pytest.raises(ElasticsearchUnavailable):
        service.reindex()


def test_the_engine_names_the_index(engine, service):
    assert service.index_name("pages") == index_of("pages")


def test_without_an_engine_there_is_no_index_to_name(no_engine, service):
    assert service.index_name("pages") == "pages"


def test_the_status_report_names_every_source(engine, service):
    a_source("pages", resolve=allow_all, documents=[{"id": "1", "title": "One"}])
    a_source("posts", resolve=allow_all, find=lambda term, user: [])
    service.reindex("pages")

    report = {row["key"]: row for row in service.index_report()}

    assert report["pages"]["index"] == index_of("pages")
    assert report["pages"]["documents"] == 1
    assert report["pages"]["find"] is False
    # Never built, which is the ordinary state and not a failure.
    assert report["posts"]["documents"] is None
    assert report["posts"]["find"] is True


# ── The count is not a measuring instrument ──────────────────────────────
#
# Found by an adversarial review of the first version, which took the top
# SEARCH_LIMIT candidates and only then asked who may see them. Two things
# went wrong at once, and the second is the one that matters.


def test_visible_results_are_not_pushed_out_by_withheld_ones(engine, service, app):
    """Twenty withheld documents outranking three visible ones must not
    leave the reader with an empty page."""
    app.config["SEARCH_LIMIT"] = 5
    withheld = {str(n) for n in range(1, 21)}

    def resolve(doc_id, user):
        if doc_id in withheld:
            return None
        return {"title": f"Title {doc_id}", "url": f"/pages/{doc_id}"}

    a_source("pages", resolve=resolve)
    engine.hits[index_of("pages")] = [str(n) for n in range(1, 24)]

    answer = service.query("anything", user=None)

    assert [r["url"] for r in answer["groups"][0]["results"]] == [
        "/pages/21",
        "/pages/22",
        "/pages/23",
    ]


def test_the_count_does_not_move_with_how_much_is_withheld(engine, service, app):
    """The oracle. Same visible material, more withheld material ranked
    above it, and the number the reader is shown must not change: it is
    printed on the page, so anything it tracks can be measured."""
    app.config["SEARCH_LIMIT"] = 5
    visible = ["100", "101", "102"]

    def resolve(doc_id, user):
        if doc_id not in visible:
            return None
        return {"title": doc_id, "url": f"/pages/{doc_id}"}

    a_source("pages", resolve=resolve)

    engine.hits[index_of("pages")] = ["1", "2"] + visible
    few = service.query("kubernetes", user=None)["total"]

    engine.hits[index_of("pages")] = [str(n) for n in range(1, 40)] + visible
    many = service.query("kubernetes", user=None)["total"]

    assert few == many == 3


def test_the_scan_stops_somewhere(engine, service, app, monkeypatch):
    """A reader who may see nothing must not be able to walk the whole
    index on every keystroke."""
    monkeypatch.setattr(services, "SCAN_CEILING", 20)
    app.config["SEARCH_LIMIT"] = 5
    a_source("pages", resolve=deny_all)
    engine.hits[index_of("pages")] = [str(n) for n in range(1, 500)]

    answer = service.query("anything", user=None)

    assert answer["total"] == 0


def test_a_result_may_not_point_at_javascript(engine, service):
    """The one place every result passes through is the right place to
    refuse a URL a link must not carry."""
    a_source(
        "pages",
        resolve=lambda doc_id, user: {
            "title": "Click me",
            "url": "javascript:alert(document.cookie)",
        },
    )
    engine.hits[index_of("pages")] = ["1"]

    answer = service.query("anything", user=None)

    assert answer["total"] == 0


def test_an_ordinary_link_still_works(engine, service):
    a_source(
        "pages",
        resolve=lambda doc_id, user: {
            "title": "Elsewhere",
            "url": "https://example.org/a",
        },
    )
    engine.hits[index_of("pages")] = ["1"]

    assert service.query("anything", user=None)["total"] == 1


def test_a_source_that_answers_a_batch_is_asked_once(engine, service, app):
    """resolve_many exists so a page of candidates costs one query and the
    time a search takes stops depending on how much is withheld."""
    app.config["SEARCH_LIMIT"] = 5
    calls = []

    def resolve_many(doc_ids, user):
        calls.append(list(doc_ids))
        return {doc_id: {"title": doc_id, "url": f"/p/{doc_id}"} for doc_id in doc_ids}

    register_search_source(
        key="batched",
        label="Batched",
        fetch=lambda: [],
        resolve=lambda doc_id, user: pytest.fail("the batch resolver was skipped"),
        resolve_many=resolve_many,
        order=10,
    )
    engine.hits[index_of("batched")] = ["1", "2", "3"]

    answer = service.query("anything", user=None)

    assert answer["total"] == 3
    assert calls == [["1", "2", "3"]]


def test_a_hub_takes_the_engine_without_the_page():
    """SEARCH_PAGE=false: explore draws the search of a hub under the same
    word, so this feature serves no page, no results.json and no box."""
    from splent_io.splent_feature_search import routes, search_bp

    pages = {"search.index", "search.results"}
    for page, served in ((True, pages), (False, set())):
        app = Flask(__name__)
        app.config.update(SEARCH_PATH="search", SEARCH_PAGE=page)
        app.register_blueprint(search_bp)
        endpoints = {rule.endpoint for rule in app.url_map.iter_rules()}
        assert endpoints & pages == served, routes
