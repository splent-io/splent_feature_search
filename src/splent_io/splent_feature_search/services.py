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
"""

from __future__ import annotations

import re

from flask import current_app
from flask_babel import gettext

from splent_framework.search.search_registry import (
    get_search_sources,
    resolve_search_hits,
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
DOCUMENT_MAPPING = {
    "properties": {
        "title": {"type": "text"},
        "body": {"type": "text"},
        "url": {"type": "keyword", "index": False},
    }
}

# A title match says more about what somebody meant than a body match, so
# it counts for more. Fuzziness is on because a search box is typed in a
# hurry, and a missing letter should not hide the page somebody wanted.
TITLE_BOOST = "title^3"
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

    @property
    def limit(self) -> int:
        return int(current_app.config.get("SEARCH_LIMIT") or DEFAULT_LIMIT)

    @property
    def min_chars(self) -> int:
        return int(current_app.config.get("SEARCH_MIN_CHARS") or DEFAULT_MIN_CHARS)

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

    def sources(self, source_key: str | None = None) -> list[dict]:
        """The registered sources, or the one named, in display order."""
        sources = get_search_sources()
        if source_key is None:
            return sources
        return [source for source in sources if source["key"] == source_key]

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

        reports: dict[str, dict] = {}
        for source in self.sources(source_key):
            key = source["key"]
            engine.delete_index(key)
            engine.ensure_index(key, mappings=DOCUMENT_MAPPING)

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
        for document in source["fetch"]() or ():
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

    def query(self, term: str, user, limit: int | None = None) -> dict:
        """What this reader may see for this term, grouped by source.

        The shape is fixed, because a page and a JSON endpoint render the
        same answer:

            {"query": str, "engine": str, "total": int, "groups": [...]}

        ``engine`` says how the answer was produced, the index, the
        sources' own find(), or nothing at all.
        """
        term = (term or "").strip()
        limit = limit or self.limit

        if len(term) < self.min_chars:
            # Somebody is still typing. Not an error, and not a search.
            return self._answer(term, ENGINE_NONE, [])

        sources = self.sources()
        engine = self.engine()
        if engine is not None and engine.available():
            try:
                groups = self._from_index(engine, term, user, limit, sources)
                return self._answer(term, ENGINE_INDEX, groups)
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

        engine_name, groups = self._from_sources(term, user, limit, sources)
        return self._answer(term, engine_name, groups)

    def _from_index(self, engine, term, user, limit, sources) -> list[dict]:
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
            results = self._resolved_page(engine, source, term, user, limit)
            if results:
                groups.append(self._group(source, results))
        return groups

    def _resolved_page(self, engine, source, term, user, limit) -> list[dict]:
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
            candidates, exhausted = self._candidates(engine, key, term, offset, window)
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
        self, engine, source_key: str, term: str, offset: int, window: int
    ) -> tuple[list[str], bool]:
        """The ids the index thinks match, best first.

        ``_source`` is off on purpose. The only thing wanted from the index
        is which documents to ask about, and taking the stored title back
        would put a copy that may be an hour old in front of a reader. The
        copy is exactly the thing nobody may trust.
        """
        body = {
            "from": offset,
            "size": window,
            "_source": False,
            "query": {
                "multi_match": {
                    "query": term,
                    "fields": [TITLE_BOOST, BODY_FIELD],
                    "fuzziness": "AUTO",
                }
            },
        }
        try:
            answer = engine.search(source_key, body)
        except ElasticsearchUnavailable:
            # The engine itself is gone, which is the whole search's
            # problem and not this source's. Let it reach query().
            raise
        except ElasticsearchRequestError:
            # Nearly always an index nobody has built yet, in a product
            # that installed the engine and never ran a reindex. A cache is
            # not allowed to take the search down with it, so this source
            # contributes nothing and the rest of the product is still
            # searchable.
            current_app.logger.info("search index for %r did not answer", source_key)
            raise
        ids = [hit.get("_id") for hit in answer.get("hits", []) if hit.get("_id")]
        # Fewer than asked for means the engine has nothing else to give,
        # so the caller can stop rather than paging into an empty tail.
        return ids, len(ids) < window

    def _from_sources(self, term, user, limit, sources) -> tuple[str, list[dict]]:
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
                found = list(source["find"](term, user) or [])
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

    # ── Shaping the answer ───────────────────────────────────────────────

    def _answer(self, term: str, engine: str, groups: list[dict]) -> dict:
        return {
            "query": term,
            "engine": engine,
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
