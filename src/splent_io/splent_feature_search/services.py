"""Answering a search over material this feature does not own.

Nothing here knows what a course, a post or a research project is. Features
that hold material declare it through the framework's search registry, and
this service does two things with those declarations. It copies the
documents into an index so a term can be matched quickly, and, when
somebody searches, it hands every candidate the index proposed back to the
feature that owns it.

The second step is the one that matters. An index is a copy taken at some
moment in the past, and material is withheld between one reindex and the
next: an answer read out of the index would show the title of an exam that
was pulled an hour ago, and a title gives away as much as a body does. So
the index is only ever asked which documents look like a match, and
resolve_search_hit asks the owning feature, at request time and with the
reader in hand, whether this reader may see it and how it is shown.
Nothing stored in the index is ever rendered, which is why the queries here
switch _source off: the ids are the only thing worth taking back.

The engine is optional twice over. A product may install this feature and
no engine at all, and a product that installed one may be running while the
node is down. Both end up on the same path, each source's own find(), and
on an answer that says where it came from rather than pretending it came
from an index.

A search may also be narrowed. A wiki holding fourteen academic years is
one site to an index and fourteen places to a reader, and "Lab 5" matches
in every one of them, so the box asks where to look and defaults to
wherever the reader already is. Nothing here knows what those places are:
the sources name them, the sources say which one the reader is standing in,
and this service does two mechanical things with the answer, filter the
index on the document's scope field and hand the same scope to each
source's find().
"""

from __future__ import annotations

import inspect
import re

from flask import current_app
from flask_babel import gettext

from splent_framework.search.search_registry import (
    get_search_scopes,
    get_search_sources,
    resolve_search_hits,
    search_documents,
)
from splent_framework.services.service_locator import get_service_class

try:
    # A product may install search without an engine, so this import has to
    # be allowed to fail. It is also what declares the dependency: the
    # contract scanner derives requires.features from import statements, so
    # this line is the reason the contract names elasticsearch at all.
    from splent_io.splent_feature_elasticsearch.services import (
        ElasticsearchError,
        ElasticsearchRequestError,
        ElasticsearchUnavailable,
    )

    ENGINE_INSTALLED = True
except ImportError:  # pragma: no cover - depends on the product's feature set
    ENGINE_INSTALLED = False

    class ElasticsearchError(RuntimeError):
        """Stand-in for the engine's exceptions when it is not installed.

        Defined, with the same shape as the real hierarchy, so the code
        below that degrades and the code that skips one index read the same
        in a product with an engine and in a product without one. Nothing
        ever raises these: a product with no engine feature never reaches
        the transport at all.
        """

    class ElasticsearchUnavailable(ElasticsearchError):
        """Stand-in for an engine that could not be reached."""

    class ElasticsearchRequestError(ElasticsearchError):
        """Stand-in for a request an engine refused."""


# ── Defaults ─────────────────────────────────────────────────────────────
#
# Held here as well as in config.py so the service still answers when it is
# used outside a fully configured app, in a unit test or a script.

DEFAULT_LIMIT = 20
DEFAULT_MIN_CHARS = 2

# How the answer was produced. Read by the page and by the JSON, because a
# reader deserves to know that a thin answer came from a degraded search
# rather than from a site that holds nothing.
ENGINE_INDEX = "elasticsearch"
ENGINE_FALLBACK = "fallback"
ENGINE_NONE = "none"

# What an index holds. Titles and bodies are text so they are analysed and
# matched; the URL is stored unanalysed and never queried, kept only so a
# document can be recognised while debugging. There is deliberately no
# field about who may read anything, and adding one would not help: the
# reader is not known when a document is indexed and is a different person
# tomorrow.
#
# The scope is a keyword rather than text because it is matched whole and
# never searched: analysing it would break "egc-20252026" into three terms,
# and narrowing to one course would then also answer with the other years
# that happen to share the word "egc".
# Accents and case do not matter ("practica" finds "Práctica"), and a title
# is also found by the beginning of the word being typed, from its prefix
# subfield. The analyzers are faceted.SETTINGS', so both kinds of index
# read words the same way. An index built before them has neither, and
# answers as it did until the next reindex.
DOCUMENT_MAPPING = {
    "properties": {
        "title": {
            "type": "text",
            "analyzer": "splent_text",
            "fields": {
                "prefix": {
                    "type": "text",
                    "analyzer": "splent_prefix",
                    "search_analyzer": "splent_text",
                }
            },
        },
        "body": {"type": "text", "analyzer": "splent_text"},
        "url": {"type": "keyword", "index": False},
        "scope": {"type": "keyword"},
    }
}

# The field a narrowed search filters on, and the key a source puts it
# under in the documents it yields.
SCOPE_FIELD = "scope"

# A title match says more about what somebody meant than a body match, so
# it counts for more. Fuzziness is on because a search box is typed in a
# hurry, and a missing letter should not hide the page somebody wanted.
TITLE_BOOST = "title^3"
TITLE_PREFIX = "title.prefix"
BODY_FIELD = "body"

# How many candidates to ask for per visible result wanted, and how many to
# examine before giving up on filling the page. Withheld material can
# outrank visible material, so a page of results is assembled by taking
# windows until it is full; these two numbers are the cost ceiling of that.
OVERFETCH = 4
SCAN_CEILING = 500

# Where a result is allowed to point: this site, or an ordinary web address.
# Anything else, and "javascript:" is the one that matters, is refused.
SAFE_URL = re.compile(r"^(?:/(?!/)|https://|http://)", re.IGNORECASE)


class SearchService:
    """One question, asked of every feature that has material to offer."""

    # ── Configuration ────────────────────────────────────────────────────

    # Read through the settings resolver rather than straight from
    # app.config: these are declared as admin-editable, so a value typed in
    # the panel has to win over the one the product set in its environment.
    # Reading the environment alone would make the panel look broken.

    @property
    def limit(self) -> int:
        return int(self._setting("limit") or DEFAULT_LIMIT)

    @property
    def min_chars(self) -> int:
        return int(self._setting("min_chars") or DEFAULT_MIN_CHARS)

    @staticmethod
    def _setting(key):
        from splent_framework.settings.settings_schema import setting_value

        return setting_value("search", key)

    def index_name(self, source_key: str, engine=None) -> str:
        """The real name of the index a source's documents live in.

        The engine names it. Every product on a node shares that node's flat
        namespace, so the prefix that keeps two products out of each other's
        documents belongs to the engine feature, and everything here passes
        the bare source key and lets the engine put it in the right
        namespace. This is only for showing a name in a status report or a
        log line. A product with no engine has no indices, so the key is
        all there is to show.
        """
        engine = engine if engine is not None else self.engine()
        if engine is None:
            return source_key
        return engine.index_name(source_key)

    # ── The engine ───────────────────────────────────────────────────────

    def engine(self):
        """The transport, or None when this product installed no engine.

        Asked for by name rather than imported, so the search feature works
        the same whether the product installs the engine, replaces it with
        a refinement, or installs neither.
        """
        if not ENGINE_INSTALLED:
            return None
        try:
            cls = get_service_class(
                current_app._get_current_object(), "ElasticsearchService"
            )
        except KeyError:
            return None
        return cls()

    def available(self) -> bool:
        """Whether an engine is there and answering. Never raises."""
        engine = self.engine()
        return bool(engine is not None and engine.available())

    def faceted(self):
        """What browses the public sources: the engine's index when there is
        one answering, else their documents in memory, as a light hub that
        runs no search node does. Both answer the same Browse the same way."""
        from splent_io.splent_feature_search.faceted import FacetedSearch
        from splent_io.splent_feature_search.memory import MemoryFacetedSearch

        engine = self.engine()
        if engine is not None and engine.available():
            return FacetedSearch(engine)
        return MemoryFacetedSearch()

    def browse(self, request):
        """The public sources for a faceted.Browse (see FacetedSearch.browse).
        An engine that goes away mid query answers from memory instead."""
        from splent_io.splent_feature_search.memory import MemoryFacetedSearch

        browser = self.faceted()
        try:
            return browser.browse(request)
        except ElasticsearchError:
            current_app.logger.warning(
                "the search engine did not answer a browse; answering from memory"
            )
            return MemoryFacetedSearch().browse(request)

    def index_item(self, source_key: str, item) -> bool:
        """Index one item of a public source again, after it changed."""
        from splent_io.splent_feature_search import memory

        memory.forget(source_key)
        browser = self.faceted()
        try:
            return browser.index(source_key, item)
        except ElasticsearchError:
            current_app.logger.warning("could not index %r of %r", item, source_key)
            return False

    def remove_matching(self, source_key: str, field_name: str, value) -> int:
        """Take out of a public source every document whose ``field_name`` is
        ``value``: the lineage and the files of a dataset that was deleted."""
        from splent_io.splent_feature_search import memory

        memory.forget(source_key)
        browser = self.faceted()
        try:
            return browser.remove_matching(source_key, field_name, value)
        except ElasticsearchError:
            current_app.logger.warning(
                "could not remove %s=%r of %r", field_name, value, source_key
            )
            return 0

    def remove_item(self, source_key: str, doc_id) -> bool:
        """Take one document of a public source out of the search."""
        from splent_io.splent_feature_search import memory

        memory.forget(source_key)
        browser = self.faceted()
        try:
            return browser.remove(source_key, doc_id)
        except ElasticsearchError:
            current_app.logger.warning("could not remove %r of %r", doc_id, source_key)
            return False

    def sources(self, source_key: str | None = None) -> list[dict]:
        """The registered sources, or the one named, in display order."""
        sources = get_search_sources()
        if source_key is None:
            return sources
        return [source for source in sources if source["key"] == source_key]

    def scopes(self, user) -> list[dict]:
        """What the scope selector offers this reader, everything first.

        The sources name their own places and this feature adds the one
        nobody owns: the empty key, meaning do not narrow at all. Its label
        is translated here rather than by whoever draws the selector,
        because the same list is handed to a script that has no gettext,
        and the two must not end up saying it differently.

        Everything comes first because it is the widest answer and the one
        a reader falls back to, not because it is the default: the default
        is wherever the reader is standing.
        """
        return [{"key": "", "label": gettext("Everything")}] + get_search_scopes(user)

    # ── Indexing ─────────────────────────────────────────────────────────

    def reindex(self, source_key: str | None = None) -> dict[str, dict]:
        """Rebuild the index of every source, or of one of them.

        Each index is dropped and built again rather than written over,
        because writing over it leaves behind every document the feature no
        longer has and the index grows for good. A rebuild costs a window
        in which a source answers with fewer documents than it holds, and
        that direction is the safe one: fewer results is a worse search,
        while more results is a leak.

        Returns the engine's bulk report per source key, which is
        ``{"indexed": int, "failed": int, "errors": [...]}``. Failures are
        counted rather than raised, because one page with a field the
        mapping refuses should not cost a wiki the other nine thousand.
        """
        engine = self.engine()
        if engine is None:
            raise ElasticsearchUnavailable(
                "This product has no search engine installed, so there is "
                "nothing to index into."
            )

        from splent_io.splent_feature_search.faceted import SETTINGS, FacetedSearch

        reports: dict[str, dict] = {}
        for source in self.sources(source_key):
            key = source["key"]
            if source.get("public"):
                # Its own fields, facets and the fields other features add,
                # read back by the faceted search.
                reports[key] = FacetedSearch(engine).reindex(key)
                continue
            engine.delete_index(key)
            engine.ensure_index(key, mappings=DOCUMENT_MAPPING, settings=SETTINGS)

            # Fed as a generator: a full reindex streams out of whatever
            # the feature is reading from and is never held in memory all
            # at once.
            report = engine.bulk_index(key, self._documents(source))

            # Elasticsearch only makes documents searchable at its next
            # refresh, about a second later, which is long enough for a
            # reindex followed by a search to look like it did nothing.
            engine.refresh_index(key)
            reports[key] = report
        return reports

    def _documents(self, source: dict):
        """Everything a source has, in the shape the transport bulk-indexes.

        Whatever the source hands over is stored, minus the id, which
        becomes the document's id and would otherwise be a field as well.
        A feature may want fields of its own to rank by later, so nothing
        is dropped. What is never stored is anything about who may read it,
        and the registry says as much: recording that would be wrong the
        moment somebody withheld a page, and nothing here would consult it
        anyway, because the reader is not known while indexing and is a
        different person tomorrow.
        """
        for document in search_documents(source["key"]):
            body = {key: value for key, value in document.items() if key != "id"}
            yield {"id": document.get("id"), "body": body}

    def index_report(self) -> list[dict]:
        """One row per source for the status command.

        ``documents`` is None when the index did not answer, which for a
        product that has never run a reindex is the ordinary state rather
        than a failure.
        """
        engine = self.engine()
        rows = []
        for source in self.sources():
            key = source["key"]
            rows.append(
                {
                    "key": key,
                    "index": self.index_name(key, engine),
                    "documents": None if engine is None else self._count(engine, key),
                    "find": source.get("find") is not None,
                }
            )
        return rows

    def _count(self, engine, source_key: str) -> int | None:
        try:
            answer = engine.search(source_key, {"query": {"match_all": {}}, "size": 0})
        except ElasticsearchError:
            # An index nobody has built yet answers with a refusal, and that
            # is the common case here. A status command that crashed on it
            # would be useless exactly when it is most needed.
            return None
        return answer.get("total")

    # ── Searching ────────────────────────────────────────────────────────

    def query(
        self,
        term: str,
        user,
        limit: int | None = None,
        scope: str | None = None,
    ) -> dict:
        """What this reader may see for this term, grouped by source.

        The shape is fixed, because a page and a JSON endpoint render the
        same answer:

            {"query": str, "engine": str, "scope": str | None,
             "scopes": [...], "total": int, "groups": [...]}

        ``engine`` says how the answer was produced, the index, the
        sources' own find(), or nothing at all. ``scope`` is the narrowing
        that was applied, and ``scopes`` is what the selector offers, which
        travels with every answer because the box that asked the question
        is redrawn with it.

        A reader may only narrow to somewhere they were offered. A scope
        that is not on their list answers nothing, and answers it here,
        before the engine is asked anything at all.

        That last part is the point. Applying an unoffered scope and
        letting the resolvers throw the candidates away gives the same
        empty answer, but not in the same time: a scope naming a course
        that exists and is withheld would match documents and pay for
        windows of resolution, while a scope naming nothing would come back
        at once. Slugs are guessable and next year's hidden course is a
        near-copy of this year's, so that difference is a way to ask
        whether a course exists and roughly what is in it. Refusing early
        makes both requests cost the same.

        Widening to everything instead would be worse than answering
        nothing: it is the one answer nobody asked for, and on a stale
        bookmark it would quietly change what the reader is looking at.
        """
        term = (term or "").strip()
        limit = limit or self.limit
        scope = (scope or "").strip() or None
        scopes = self.scopes(user)

        if scope is not None and scope not in {option["key"] for option in scopes}:
            return self._answer(term, ENGINE_NONE, [], scope, scopes)

        if len(term) < self.min_chars:
            # Somebody is still typing. Not an error, and not a search.
            return self._answer(term, ENGINE_NONE, [], scope, scopes)

        sources = self.sources()
        engine = self.engine()
        if engine is not None and engine.available():
            try:
                groups = self._from_index(engine, term, user, limit, sources, scope)
                return self._answer(term, ENGINE_INDEX, groups, scope, scopes)
            except ElasticsearchUnavailable:
                # It answered a ping and went away before the query. The
                # reader gets the degraded answer rather than an error page.
                current_app.logger.warning(
                    "the search engine went away mid query; answering from the sources"
                )
            except ElasticsearchRequestError:
                # Nearly always an index nobody has built yet, in a product
                # that installed the engine and never ran a reindex. Falling
                # back for the whole search rather than dropping that one
                # source keeps the answer honest: the reader is told this
                # did not come from the index, instead of being told that
                # nothing matches.
                current_app.logger.warning(
                    "the search index did not answer; answering from the sources. "
                    "Run: splent feature:search reindex"
                )

        engine_name, groups = self._from_sources(term, user, limit, sources, scope)
        return self._answer(term, engine_name, groups, scope, scopes)

    def _from_index(self, engine, term, user, limit, sources, scope) -> list[dict]:
        """Ask the index for candidates and the owning features for answers.

        Engine order is kept within a group, so the ranking a reader gets
        is the one the engine computed, minus whatever they may not see.

        Candidates are taken a window at a time and the windows keep coming
        until this reader has a full page or the scan limit is reached. The
        obvious version, ask for exactly ``limit`` candidates and filter,
        gets two things wrong at once. Released pages a reader is entitled
        to find silently stop appearing, pushed off the end by withheld
        ones that outranked them. And the number that is left becomes a
        measurement: search a word, count the results, and the shortfall
        says how much material you are not allowed to see matches it. In
        this product that is not a rare alignment. copy_course duplicates a
        whole year into a course born hidden, so from the day staff prepare
        next year, every ordinary term has a withheld near-duplicate
        ranking beside each visible page.
        """
        groups = []
        for source in sources:
            results = self._resolved_page(engine, source, term, user, limit, scope)
            if results:
                groups.append(self._group(source, results))
        return groups

    def _resolved_page(self, engine, source, term, user, limit, scope) -> list[dict]:
        """A full page of results for one source, or as close as it gets.

        Stops on the first of three things: the page is full, the engine
        has no more candidates, or SCAN_CEILING candidates have been
        examined. The ceiling exists because a reader who may see almost
        nothing would otherwise walk the entire index on every keystroke,
        and a search box that a student can turn into a table scan is its
        own problem. Reaching it is reported, not hidden.
        """
        key = source["key"]
        results, seen, offset = [], 0, 0
        while len(results) < limit and seen < SCAN_CEILING:
            window = min(limit * OVERFETCH, SCAN_CEILING - seen)
            candidates, exhausted = self._candidates(
                engine, key, term, offset, window, scope
            )
            if not candidates:
                break
            seen += len(candidates)
            offset += len(candidates)
            resolved = resolve_search_hits(key, candidates, user)
            for doc_id in candidates:
                result = self._presentable(resolved.get(doc_id))
                if result is not None:
                    results.append(result)
                    if len(results) == limit:
                        break
            if exhausted:
                break
        if len(results) < limit and seen >= SCAN_CEILING:
            current_app.logger.info(
                "search for %r in %r stopped after %d candidates; the page may be "
                "short",
                term,
                key,
                seen,
            )
        return results[:limit]

    def _candidates(
        self,
        engine,
        source_key: str,
        term: str,
        offset: int,
        window: int,
        scope: str | None = None,
    ) -> tuple[list[str], bool]:
        """The ids the index thinks match, best first.

        ``_source`` is off on purpose. The only thing wanted from the index
        is which documents to ask about, and taking the stored title back
        would put a copy that may be an hour old in front of a reader. The
        copy is exactly the thing nobody may trust.

        A scope goes in as a filter rather than as a second thing to match.
        A filter decides what is in the running without touching how the
        rest is ranked, so narrowing to one course gives the reader the
        same order they saw across the whole site, minus everywhere else.
        """
        # The words, forgiving a typo in a whole word, or the beginning of
        # the word being typed in the title ("lab" while typing "laborat").
        match = {
            "bool": {
                "should": [
                    {
                        "multi_match": {
                            "query": term,
                            "fields": [TITLE_BOOST, BODY_FIELD],
                            "fuzziness": "AUTO",
                        }
                    },
                    {"match": {TITLE_PREFIX: {"query": term, "operator": "and"}}},
                ],
                "minimum_should_match": 1,
            }
        }
        if scope:
            # A document that never stored a scope cannot match a term
            # filter, so a source whose material belongs nowhere in
            # particular contributes nothing to a narrowed search. That is
            # the honest reading of "not in that place".
            match = {
                "bool": {
                    "must": [match],
                    "filter": [{"term": {SCOPE_FIELD: scope}}],
                }
            }
        body = {
            "from": offset,
            "size": window,
            "_source": False,
            "query": match,
        }
        try:
            answer = engine.search(source_key, body)
        except ElasticsearchUnavailable:
            # The engine itself is gone, which is the whole search's
            # problem and not this source's. Let it reach query().
            raise
        except ElasticsearchRequestError:
            # Nearly always an index nobody has built yet, in a product that
            # installed the engine and never ran a reindex. Raised rather
            # than swallowed: query() turns it into the fallback for the
            # whole search, so the reader is told the answer did not come
            # from an index instead of being told that nothing matches.
            # query() logs it, so this does not log it twice.
            raise
        ids = [hit.get("_id") for hit in answer.get("hits", []) if hit.get("_id")]
        # Fewer than asked for means the engine has nothing else to give,
        # so the caller can stop rather than paging into an empty tail.
        return ids, len(ids) < window

    def _from_sources(
        self, term, user, limit, sources, scope
    ) -> tuple[str, list[dict]]:
        """Search without an index, by asking each source to search itself.

        A source that registered no find() contributes nothing here, which
        is the registry's own rule. When no source has one, the honest
        answer is that nothing produced this, not that nothing matched.
        """
        finders = [source for source in sources if source.get("find") is not None]
        if not finders:
            return ENGINE_NONE, []

        groups = []
        for source in finders:
            try:
                found = list(self._find(source, term, user, scope) or [])
            except Exception:
                # Deny by default, one source at a time: the rest of the
                # product is still searchable.
                current_app.logger.exception(
                    "search source %r failed to answer without an index; dropping it",
                    source["key"],
                )
                continue
            results = [
                result
                for result in (self._presentable(item) for item in found[:limit])
                if result is not None
            ]
            if results:
                groups.append(self._group(source, results))
        return ENGINE_FALLBACK, groups

    @staticmethod
    def _find(source: dict, term: str, user, scope: str | None):
        """Ask one source to search itself, narrowed if it can be.

        find() takes the scope as an optional third argument, so a source
        written before the selector existed is still a working source and
        is called the way it was written. What such a source must never do
        is answer a narrowed search with everything it holds: a reader who
        asked for one course would silently be shown the other thirteen. It
        stands down instead, and the answer is short rather than wrong.

        The signature is inspected rather than the call being tried and the
        TypeError caught, because a TypeError raised inside somebody's
        find() looks identical from out here and retrying would run half of
        it a second time.
        """
        find = source["find"]
        try:
            signature = inspect.signature(find)
            signature.bind(term, user, scope)
        except (TypeError, ValueError):
            # ValueError is a callable with no introspectable signature,
            # which is rare and answered the same way: assume the older
            # shape rather than call it with an argument it may not take.
            return [] if scope else find(term, user)
        return find(term, user, scope)

    # ── Shaping the answer ───────────────────────────────────────────────

    def _answer(
        self,
        term: str,
        engine: str,
        groups: list[dict],
        scope: str | None,
        scopes: list[dict],
    ) -> dict:
        return {
            "query": term,
            "engine": engine,
            "scope": scope,
            "scopes": scopes,
            "total": sum(len(group["results"]) for group in groups),
            "groups": groups,
        }

    def _group(self, source: dict, results: list[dict]) -> dict:
        return {
            "key": source["key"],
            "label": self._label(source),
            "results": results,
        }

    @staticmethod
    def _label(source: dict) -> str:
        """The heading of a group, in the reader's language.

        A source is registered at startup, when no language is known, so it
        passes either an untranslated string or a lazy one. A lazy string
        resolves when it is turned into text; a plain one is looked up in
        the catalogues, which is where the owning feature keeps its own
        translation of it.
        """
        label = source.get("label") or source["key"]
        if isinstance(label, str):
            return gettext(label)
        return str(label)

    @staticmethod
    def _presentable(result) -> dict | None:
        """One result reduced to what a page and a JSON answer can carry.

        A result missing a title or a URL is dropped rather than rendered
        as a broken link. Extra fields survive only when they are plain
        JSON values: a resolver returning its own model object in the dict
        is doing nothing wrong, but it must not be able to take the JSON
        endpoint down for everybody else.

        The URL has to be somewhere a link may point. Escaping stops a URL
        from breaking out of the attribute it sits in and does nothing
        about what the attribute then says: "javascript:" in an href runs
        when clicked, in the reader's session, on a page assembled from
        whatever every installed feature had to say. This is the one place
        every result passes through, so the check belongs here rather than
        in each source, and a source that stores links somebody typed will
        arrive eventually.
        """
        if not isinstance(result, dict):
            return None
        title = str(result.get("title") or "").strip()
        url = str(result.get("url") or "").strip()
        if not title or not url:
            return None
        if not SAFE_URL.match(url):
            current_app.logger.warning(
                "a search result offered a URL a link may not point at; dropping it"
            )
            return None

        presentable = {
            "title": title,
            "url": url,
            "snippet": str(result.get("snippet") or ""),
        }
        for key, value in result.items():
            if key in presentable:
                continue
            if value is None or isinstance(value, (str, int, float, bool)):
                presentable[key] = value
        return presentable
