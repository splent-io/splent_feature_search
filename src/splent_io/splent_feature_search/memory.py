"""The faceted search of a hub without a search engine.

A light hub runs no Elasticsearch node. Its public sources are small, so
this answers the same Browse as faceted.FacetedSearch by reading their
documents (search_documents, the sources' items and the fields other
features add) and narrowing, counting and ordering them here. The documents
of a source are kept for CACHE_SECONDS, and forgotten at once when this
process indexes or removes one of them; another worker sees the change when
its copy expires.

What a reader types is matched word by word: every word must begin a word of
the document, accents and case aside, in the searched fields, the entries of
the nested ones included. Typos are not forgiven here, which is what an
engine is for.
"""

from __future__ import annotations

import math
import re
import threading
import time
import unicodedata

from splent_framework.search.schema import (
    BOOLEAN_FACET,
    DATE_FACET,
    KEYWORD,
    LOG_RANGE,
    NESTED,
    RANGE,
    TERMS,
    TEXT,
    get_search_facets,
    get_search_sort,
)
from splent_framework.search.search_registry import (
    get_search_fields,
    search_documents,
)
from splent_io.splent_feature_search.faceted import (
    DECADES,
    MAX_SIZE,
    RELEVANCE,
    Browse,
    _text,
    encode_cursor,
    public_sources,
)

CACHE_SECONDS = 60

_cache: dict[str, tuple[float, list]] = {}
_lock = threading.Lock()


def forget(source_key: str | None = None) -> None:
    """Drop the documents kept of a source, or of every source."""
    with _lock:
        if source_key is None:
            _cache.clear()
        else:
            _cache.pop(source_key, None)


def _documents(source_key: str) -> list:
    now = time.monotonic()
    with _lock:
        kept = _cache.get(source_key)
        if kept and now - kept[0] < CACHE_SECONDS:
            return kept[1]
    documents = [dict(document) for document in search_documents(source_key)]
    with _lock:
        _cache[source_key] = (now, documents)
    return documents


def _plain(value) -> str:
    text = unicodedata.normalize("NFKD", str(value))
    return "".join(c for c in text if not unicodedata.combining(c)).lower()


def _words(value) -> list[str]:
    return [word for word in re.split(r"[\W_]+", _plain(value)) if word]


def _texts(document: dict, fields: dict) -> list[tuple[str, float]]:
    """(text, boost) of every searched part of a document."""
    found = []
    for name, field in fields.items():
        value = document.get(name)
        if value is None:
            continue
        if field.kind == NESTED:
            parts = dict(field.properties)
            for entry in value if isinstance(value, list) else [value]:
                if isinstance(entry, dict):
                    found += _texts(entry, parts)
            continue
        if field.kind == TEXT or (field.kind == KEYWORD and field.text):
            for item in value if isinstance(value, list) else [value]:
                found.append((str(item), field.boost))
    return found


def _score(document: dict, fields: dict, typed: list[str]) -> float:
    """0 when a typed word begins no word of the document, else how well
    it matches: each word counts its field's boost, and a whole word twice."""
    texts = [(set(_words(text)), boost) for text, boost in _texts(document, fields)]
    score = 0.0
    for word in typed:
        best = 0.0
        for words, boost in texts:
            if word in words:
                best = max(best, 2 * boost)
            elif any(candidate.startswith(word) for candidate in words):
                best = max(best, boost)
        if not best:
            return 0.0
        score += best
    return score


def _values(document: dict, field: str) -> list:
    value = document.get(field)
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _passes(facet, choice, document: dict) -> bool:
    values = _values(document, facet.field)
    if facet.kind == TERMS:
        wanted = [value for value in (choice or []) if value not in (None, "")]
        return not wanted or any(value in wanted for value in values)
    if facet.kind == BOOLEAN_FACET:
        return choice is None or any(bool(value) is bool(choice) for value in values)
    if facet.kind == RANGE:
        least, most = choice if choice else (None, None)
        if least is None and most is None:
            return True
        return any(
            isinstance(value, (int, float))
            and (least is None or value >= least)
            and (most is None or value <= most)
            for value in values
        )
    if facet.kind == LOG_RANGE:
        picked = [d for d in DECADES if d[0] in set(choice or [])]
        return not picked or any(
            _decade_of(value) in {d[0] for d in picked} for value in values
        )
    if facet.kind == DATE_FACET:
        if isinstance(choice, tuple):
            least, most = choice
            return any(
                (not least or str(value)[:10] >= str(least))
                and (not most or str(value)[:10] <= str(most))
                for value in values
            )
        years = {str(year) for year in (choice or [])}
        return not years or any(str(value)[:4] in years for value in values)
    return True


def _decade_of(value) -> str | None:
    if not isinstance(value, (int, float)) or math.isnan(value):
        return None
    for key, least, most in DECADES:
        if (least is None or value >= least) and (most is None or value < most):
            return key
    return None


def _count(facet, documents: list):
    if facet.kind == RANGE:
        numbers = [
            value
            for document in documents
            for value in _values(document, facet.field)
            if isinstance(value, (int, float))
        ]
        return {
            "min": min(numbers) if numbers else None,
            "max": max(numbers) if numbers else None,
        }
    counts: dict = {}
    for document in documents:
        seen = set()
        for value in _values(document, facet.field):
            if facet.kind == LOG_RANGE:
                value = _decade_of(value)
            elif facet.kind == DATE_FACET:
                value = str(value)[:4]
            elif facet.kind == BOOLEAN_FACET:
                value = bool(value)
            if value is None or value in seen:
                continue
            seen.add(value)
            counts[value] = counts.get(value, 0) + 1
    if facet.kind == LOG_RANGE:
        order = [key for key, _, _ in DECADES]
        keys = sorted(counts, key=order.index)
    elif facet.kind == DATE_FACET:
        keys = sorted(counts, reverse=True)
    else:
        keys = sorted(counts, key=lambda key: (-counts[key], str(key)))[: facet.size]
    return [
        {"value": key, "label": _text(facet.label_of(key)), "count": counts[key]}
        for key in keys
    ]


class MemoryFacetedSearch:
    """faceted.FacetedSearch's browse, without an engine."""

    def index(self, source_key: str, item) -> bool:
        forget(source_key)
        return True

    def remove(self, source_key: str, doc_id) -> bool:
        forget(source_key)
        return True

    def remove_matching(self, source_key: str, field_name: str, value) -> int:
        forget(source_key)
        return 0

    def reindex(self, source_key: str) -> dict:
        forget(source_key)
        return {"indexed": len(_documents(source_key)), "failed": 0, "errors": []}

    def browse(self, request: Browse) -> dict:
        all_sources = public_sources()
        asked = list(request.sources) or all_sources
        facets = [
            facet
            for facet in get_search_facets()
            if not facet.sources or set(facet.sources) & set(all_sources)
        ]
        typed = _words(request.query)

        candidates = []
        for source in all_sources:
            fields = get_search_fields(source)
            for document in _documents(source):
                score = _score(document, fields, typed) if typed else 1.0
                if score:
                    candidates.append((source, score, document))

        def chosen(document, but=None):
            return all(
                _passes(facet, request.choices.get(facet.key), document)
                for facet in facets
                if facet.key != but
            )

        narrowed = [c for c in candidates if chosen(c[2])]
        results = [c for c in narrowed if c[0] in asked]

        sort = (
            get_search_sort(request.sorting)
            if request.sorting and request.sorting != RELEVANCE
            else None
        )
        pairs = [(score, (source, document)) for source, score, document in results]
        pairs.sort(key=lambda pair: f"{pair[1][0]}:{pair[1][1].get('id')}")
        if sort is not None:
            pairs.sort(
                key=lambda pair: [
                    (
                        pair[1][1].get(name) is None,
                        _ordered(pair[1][1].get(name), direction),
                    )
                    for name, direction in sort.clauses
                ]
            )
        elif typed:
            pairs.sort(key=lambda pair: -pair[0])

        size = max(1, min(request.size, MAX_SIZE))
        start = (
            int(request.search_after[0])
            if request.search_after
            else (max(1, request.page) - 1) * size
        )
        page = pairs[start : start + size]
        end = start + len(page)

        sources = {}
        for source, _, _ in narrowed:
            sources[source] = sources.get(source, 0) + 1

        return {
            "total": len(results),
            "results": [
                {
                    "source": source,
                    "id": str(document.get("id")),
                    "score": score,
                    "document": {k: v for k, v in document.items() if k != "id"},
                }
                for score, (source, document) in page
            ],
            "sources": sources,
            "facets": {
                facet.key: _count(
                    facet,
                    [
                        d
                        for source, _, d in candidates
                        if (not facet.sources or source in facet.sources)
                        and source in asked
                        and chosen(d, but=facet.key)
                    ],
                )
                for facet in facets
            },
            "next": encode_cursor([end]) if end < len(pairs) else None,
        }


class _Reverse:
    """A value that orders the other way round, for a descending text."""

    def __init__(self, value):
        self.value = value

    def __lt__(self, other):
        return self.value > other.value

    def __eq__(self, other):
        return self.value == other.value


def _ordered(value, direction: str):
    if value is None:
        return 0
    if direction == "asc":
        return value
    if isinstance(value, (int, float)):
        return -value
    return _Reverse(value)
