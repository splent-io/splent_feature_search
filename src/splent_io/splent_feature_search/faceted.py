"""Browsing the public sources: words, facets with their counts, orders and
pages, answered from the index.

services.SearchService answers the search box over material whose
visibility depends on the reader, so the index only proposes and the owning
feature resolves every candidate. A source registered ``public=True`` (the
published datasets of a hub, their files) indexes only what anyone may read,
and this module answers from the index itself: the stored documents, how
many results each value of each facet leaves, and a page that follows the
one before. Nothing here knows what a dataset or a feature model is; the
sources, the fields other features add to them, and the facets and sorts
all come from splent_framework.search.

The engine is splent_feature_elasticsearch's service, asked for by name.
The words of the framework's schema become its mapping and its queries
here:

- a TEXT field is matched by its words, with typos forgiven in whole words,
  and, with ``suggest``, by the beginning of the word being typed, from an
  edge n-gram subfield ("sam" finds "Sample"); ``parts`` splits a name at
  its underscores, dots and dashes;
- a KEYWORD with ``text`` is narrowed by exactly and matched by its words;
- a NESTED field (the authors) is matched inside each entry;
- a facet is counted with every other facet's choice applied but its own,
  so picking one tag still shows how many results each other tag has.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass, field

from flask import current_app

from splent_framework.search.schema import (
    BOOLEAN,
    BOOLEAN_FACET,
    DATE,
    DATE_FACET,
    INTEGER,
    KEYWORD,
    LOG_RANGE,
    NESTED,
    NUMBER,
    RANGE,
    TERMS,
    TEXT,
    get_search_facets,
    get_search_sort,
)
from splent_framework.search.search_registry import (
    get_search_fields,
    get_search_sources,
    search_document,
    search_documents,
)

#: The field every document carries: its source and id, the last of every
#: sort, so equal results come in one order and a page can follow another.
KEY_FIELD = "doc_key"
SOURCE_FIELD = "doc_source"

#: The order of a query with words when nothing else is asked: the best match.
RELEVANCE = "relevance"

MAX_SIZE = 50
#: How far pages reach by number; past it a client follows ``next``.
MAX_WINDOW = 10_000

#: The orders of magnitude a LOG_RANGE facet counts in, as (key, from, to).
DECADES = (
    ("0", None, 1),
    ("1", 1, 10),
    ("10", 10, 100),
    ("100", 100, 1_000),
    ("1k", 1_000, 10_000),
    ("10k", 10_000, 1_000_000),
    ("1M", 1_000_000, 1_000_000_000),
    ("1G", 1_000_000_000, 1e12),
    ("1T", 1e12, None),
)

SETTINGS = {
    "analysis": {
        "filter": {
            "splent_edge": {"type": "edge_ngram", "min_gram": 1, "max_gram": 20},
        },
        "tokenizer": {
            "splent_parts": {"type": "pattern", "pattern": "[_\\W]+"},
        },
        "analyzer": {
            "splent_text": {
                "type": "custom",
                "tokenizer": "standard",
                "filter": ["lowercase", "asciifolding"],
            },
            "splent_prefix": {
                "type": "custom",
                "tokenizer": "standard",
                "filter": ["lowercase", "asciifolding", "splent_edge"],
            },
            "splent_parts": {
                "type": "custom",
                "tokenizer": "splent_parts",
                "filter": ["lowercase", "asciifolding"],
            },
            "splent_parts_prefix": {
                "type": "custom",
                "tokenizer": "splent_parts",
                "filter": ["lowercase", "asciifolding", "splent_edge"],
            },
        },
    },
    "index": {"number_of_shards": 1, "number_of_replicas": 0},
}

_TYPES = {
    INTEGER: "long",
    NUMBER: "double",
    DATE: "date",
    BOOLEAN: "boolean",
    KEYWORD: "keyword",
}


# ── The mapping ─────────────────────────────────────────────────────────


def _mapping_of(field) -> dict:
    if field.kind == TEXT:
        analyzer = "splent_parts" if field.parts else "splent_text"
        mapping = {"type": "text", "analyzer": analyzer}
        if field.suggest:
            mapping["fields"] = {
                "prefix": {
                    "type": "text",
                    "analyzer": f"{analyzer}_prefix"
                    if field.parts
                    else "splent_prefix",
                    "search_analyzer": analyzer,
                }
            }
        return mapping
    if field.kind == NESTED:
        return {
            "type": "nested",
            "properties": {name: _mapping_of(part) for name, part in field.properties},
        }
    mapping = {"type": _TYPES[field.kind]}
    if field.kind == KEYWORD and field.text:
        mapping["fields"] = {"text": {"type": "text", "analyzer": "splent_text"}}
    return mapping


def mapping(source_key: str) -> dict:
    """The engine's mapping of a source's documents."""
    properties = {
        KEY_FIELD: {"type": "keyword"},
        SOURCE_FIELD: {"type": "keyword"},
    }
    for name, field_ in get_search_fields(source_key).items():
        properties[name] = _mapping_of(field_)
    return {"properties": properties}


# ── The words ───────────────────────────────────────────────────────────


def _searched(fields: dict, prefix: str = "") -> tuple[list, list]:
    """(whole-word fields, beginning-of-word fields) with their boosts."""
    whole, beginning = [], []
    for name, field_ in fields.items():
        if field_.kind == NESTED or not field_.searched:
            continue
        path = f"{prefix}{name}"
        boost = f"^{field_.boost:g}" if field_.boost != 1 else ""
        whole.append(f"{path}.text{boost}" if field_.kind == KEYWORD else path + boost)
        if field_.suggest:
            beginning.append(f"{path}.prefix{boost}")
    return whole, beginning


def _words(term: str, whole: list, beginning: list) -> list:
    clauses = []
    if whole:
        clauses.append(
            {
                "multi_match": {
                    "query": term,
                    "fields": whole,
                    "type": "cross_fields",
                    "operator": "and",
                    "boost": 2,
                }
            }
        )
        clauses.append(
            {
                "multi_match": {
                    "query": term,
                    "fields": whole,
                    "fuzziness": "AUTO",
                    "prefix_length": 1,
                    "operator": "and",
                }
            }
        )
    if beginning:
        clauses.append(
            {"multi_match": {"query": term, "fields": beginning, "operator": "and"}}
        )
    return clauses


def text_query(term: str, fields: dict) -> dict:
    """What matches ``term`` in ``fields``: its words, forgiving typos in
    whole words, the beginning of the word being typed, and the entries of
    the nested fields."""
    should = _words(term, *_searched(fields))
    for name, field_ in fields.items():
        if field_.kind != NESTED:
            continue
        inner = _words(term, *_searched(dict(field_.properties), prefix=f"{name}."))
        if inner:
            should.append(
                {
                    "nested": {
                        "path": name,
                        "score_mode": "max",
                        # An index of another source has no such entries.
                        "ignore_unmapped": True,
                        "query": {"bool": {"should": inner, "minimum_should_match": 1}},
                    }
                }
            )
    return {"bool": {"should": should, "minimum_should_match": 1}}


# ── The request ─────────────────────────────────────────────────────────


@dataclass
class Browse:
    """What a reader asks: words, the sources to look in (all the public
    ones when empty), the choice of each facet, an order and a page.

    ``choices`` maps a facet's key to: a list of values (TERMS, LOG_RANGE's
    keys, DATE's years), a ``(least, most)`` pair (RANGE, DATE), or a bool
    (BOOLEAN).
    """

    query: str = ""
    sources: tuple = ()
    choices: dict = field(default_factory=dict)
    sorting: str = ""
    size: int = 10
    page: int = 1
    search_after: list | None = None
    filters: list = field(default_factory=list)


def encode_cursor(values) -> str:
    raw = json.dumps(values, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str):
    """The ``search_after`` of a ``next``, or ValueError."""
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        values = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (binascii.Error, ValueError, UnicodeDecodeError) as error:
        raise ValueError("Not a cursor this search gave out.") from error
    if not isinstance(values, list):
        raise ValueError("Not a cursor this search gave out.")
    return values


def _filter_of(facet, choice) -> dict | None:
    """The engine's filter for a facet's choice, or None for no choice."""
    target = facet.field
    if facet.kind == TERMS:
        values = [value for value in (choice or []) if value not in (None, "")]
        return {"terms": {target: values}} if values else None
    if facet.kind == BOOLEAN_FACET:
        return None if choice is None else {"term": {target: bool(choice)}}
    if facet.kind == RANGE:
        least, most = choice if choice else (None, None)
        bounds = {}
        if least is not None:
            bounds["gte"] = least
        if most is not None:
            bounds["lte"] = most
        return {"range": {target: bounds}} if bounds else None
    if facet.kind == LOG_RANGE:
        picked = [d for d in DECADES if d[0] in set(choice or [])]
        if not picked:
            return None
        return {
            "bool": {
                "should": [_decade_range(target, d) for d in picked],
                "minimum_should_match": 1,
            }
        }
    if facet.kind == DATE_FACET:
        if isinstance(choice, tuple):
            least, most = choice
            bounds = {}
            if least:
                bounds["gte"] = least
            if most:
                bounds["lte"] = most
            return {"range": {target: bounds}} if bounds else None
        years = [int(year) for year in (choice or [])]
        if not years:
            return None
        return {
            "bool": {
                "should": [
                    {"range": {target: {"gte": f"{y}-01-01", "lt": f"{y + 1}-01-01"}}}
                    for y in years
                ],
                "minimum_should_match": 1,
            }
        }
    return None


def _decade_range(target: str, decade) -> dict:
    _, least, most = decade
    bounds = {}
    if least is not None:
        bounds["gte"] = least
    if most is not None:
        bounds["lt"] = most
    return {"range": {target: bounds}}


def _count_of(facet) -> dict:
    """The aggregation that counts a facet's values."""
    target = facet.field
    if facet.kind in (TERMS, BOOLEAN_FACET):
        return {
            "terms": {"field": target, "size": facet.size if facet.kind == TERMS else 2}
        }
    if facet.kind == RANGE:
        return {"stats": {"field": target}}
    if facet.kind == LOG_RANGE:
        return {
            "range": {
                "field": target,
                "ranges": [
                    {
                        "key": key,
                        **({"from": least} if least is not None else {}),
                        **({"to": most} if most is not None else {}),
                    }
                    for key, least, most in DECADES
                ],
            }
        }
    return {
        "date_histogram": {
            "field": target,
            "calendar_interval": "year",
            "format": "yyyy",
            "min_doc_count": 1,
            "order": {"_key": "desc"},
        }
    }


def _kind_of(field_name: str, sources: list) -> str:
    """The engine type of a field, for a sort over sources that lack it."""
    for source in sources:
        field_ = get_search_fields(source).get(field_name)
        if field_ is not None and field_.kind in _TYPES:
            return _TYPES[field_.kind]
    return "keyword"


def sort_clauses(sorting: str, has_words: bool, sources: list) -> list:
    """The engine's sort of a request: a registered order, else the best
    match with words and the newest first without, then the document's
    key."""
    sort = get_search_sort(sorting) if sorting and sorting != RELEVANCE else None
    clauses = []
    if sort is not None:
        for name, direction in sort.clauses:
            clauses.append(
                {
                    name: {
                        "order": direction,
                        "missing": "_last",
                        "unmapped_type": _kind_of(name, sources),
                    }
                }
            )
    elif has_words:
        clauses.append("_score")
    clauses.append({KEY_FIELD: {"order": "asc"}})
    return clauses


# ── The engine ──────────────────────────────────────────────────────────


def public_sources() -> list[str]:
    return [source["key"] for source in get_search_sources() if source.get("public")]


class FacetedSearch:
    """Index and browse the public sources on an engine."""

    def __init__(self, engine):
        self.engine = engine

    # Indexing

    def ensure(self, source_key: str) -> bool:
        return self.engine.ensure_index(
            source_key, mappings=mapping(source_key), settings=SETTINGS
        )

    def _body(self, source_key: str, document: dict) -> dict:
        body = {key: value for key, value in document.items() if key != "id"}
        body[KEY_FIELD] = f"{source_key}:{document['id']}"
        body[SOURCE_FIELD] = source_key
        return body

    def reindex(self, source_key: str) -> dict:
        """Drop the source's index and build it again from all its items."""
        self.engine.delete_index(source_key)
        self.ensure(source_key)
        report = self.engine.bulk_index(
            source_key,
            (
                {"id": str(document["id"]), "body": self._body(source_key, document)}
                for document in search_documents(source_key)
            ),
        )
        self.engine.refresh_index(source_key)
        return report

    def index(self, source_key: str, item) -> bool:
        """Index one item again, or take it out when it has no document."""
        document = search_document(source_key, item)
        if document is None:
            return False
        self.ensure(source_key)
        self.engine.index_document(
            source_key, str(document["id"]), self._body(source_key, document)
        )
        return True

    def remove(self, source_key: str, doc_id) -> bool:
        return self.engine.delete_document(source_key, str(doc_id))

    def remove_matching(self, source_key: str, field_name: str, value) -> int:
        """Take out every document whose ``field_name`` is ``value`` (the
        files of a dataset that was deleted)."""
        return self.engine.delete_by_query(
            source_key, {"term": {field_name: value}}, refresh=True
        )

    # Browsing

    def body(self, request: Browse) -> tuple:
        sources = list(request.sources) or public_sources()
        facets = [
            facet
            for facet in get_search_facets()
            if not facet.sources or set(facet.sources) & set(sources)
        ]
        chosen = {}
        for facet in facets:
            condition = _filter_of(facet, request.choices.get(facet.key))
            if condition is not None:
                chosen[facet.key] = condition

        must = []
        if request.query:
            fields = {}
            for source in sources:
                fields.update(get_search_fields(source))
            must.append(text_query(request.query, fields))
        query = {
            "bool": {
                "must": must or [{"match_all": {}}],
                "filter": list(request.filters),
            }
        }

        aggregations = {
            "sources": {
                "filter": {"bool": {"filter": list(chosen.values())}},
                "aggs": {"values": {"terms": {"field": SOURCE_FIELD, "size": 20}}},
            }
        }
        for facet in facets:
            others = [c for key, c in chosen.items() if key != facet.key]
            # Counted among the documents of its own sources only (the files
            # carry their dataset's date too), and of the sources the reader
            # looks in, so the counts are of what the page lists.
            counted = set(facet.sources or sources)
            if request.sources:
                counted &= set(request.sources)
            if facet.sources or request.sources:
                others.append({"terms": {SOURCE_FIELD: sorted(counted)}})
            aggregations[f"facet_{facet.key}"] = {
                "filter": {"bool": {"filter": others}},
                "aggs": {"values": _count_of(facet)},
            }

        body = {
            "query": query,
            "aggs": aggregations,
            "size": max(1, min(request.size, MAX_SIZE)),
            "sort": sort_clauses(request.sorting, bool(request.query), sources),
            "track_total_hits": True,
        }
        post = list(chosen.values())
        if request.sources:
            post.append({"terms": {SOURCE_FIELD: list(request.sources)}})
        if post:
            body["post_filter"] = {"bool": {"filter": post}}
        if request.search_after:
            body["search_after"] = request.search_after
        else:
            start = (max(1, request.page) - 1) * body["size"]
            body["from"] = min(start, MAX_WINDOW - body["size"])
        return body, sources, facets

    def browse(self, request: Browse) -> dict:
        """``{"total", "results", "sources", "facets", "next"}``.

        Each result is ``{"source", "id", "score", "document"}``; ``sources``
        how many results each source has with the facets chosen; ``facets``
        per facet key, the values with their counts (TERMS, BOOLEAN,
        LOG_RANGE, DATE) or the least and most there are (RANGE); ``next``
        the cursor of the page after, None on the last.
        """
        body, sources, facets = self.body(request)
        all_sources = public_sources()
        try:
            answer = self.engine.search(all_sources, body, missing_ok=True)
        except Exception:
            current_app.logger.exception("the faceted search failed")
            raise
        hits = answer.get("hits", [])
        aggregations = answer.get("aggregations", {})
        results = [
            {
                "source": (hit.get("_source") or {}).get(SOURCE_FIELD)
                or self.engine.index_key(hit.get("_index", "")),
                "id": hit.get("_id"),
                "score": hit.get("_score"),
                "document": {
                    key: value
                    for key, value in (hit.get("_source") or {}).items()
                    if key not in (KEY_FIELD, SOURCE_FIELD)
                },
            }
            for hit in hits
        ]
        last = hits[-1].get("sort") if hits else None
        full = len(hits) == body["size"]
        return {
            "total": answer.get("total", 0),
            "results": results,
            "sources": {
                bucket["key"]: bucket["doc_count"]
                for bucket in aggregations.get("sources", {})
                .get("values", {})
                .get("buckets", [])
            },
            "facets": {
                facet.key: _read(facet, aggregations.get(f"facet_{facet.key}", {}))
                for facet in facets
            },
            "next": encode_cursor(last) if full and last else None,
        }


def _read(facet, aggregation: dict):
    values = aggregation.get("values", {})
    if facet.kind == RANGE:
        return {"min": values.get("min"), "max": values.get("max")}
    buckets = values.get("buckets", [])
    if isinstance(buckets, dict):
        buckets = [{"key": key, **bucket} for key, bucket in buckets.items()]
    read = []
    for bucket in buckets:
        key = bucket.get("key_as_string", bucket.get("key"))
        if facet.kind == BOOLEAN_FACET:
            key = bool(bucket.get("key"))
        if facet.kind == LOG_RANGE and not bucket.get("doc_count"):
            continue
        read.append(
            {
                "value": key,
                "label": _text(facet.label_of(key)),
                "count": bucket.get("doc_count", 0),
            }
        )
    return read


def _text(label):
    """A label in words: a lazy translation said now, in the request's
    language, so the answer can be JSON."""
    return label if isinstance(label, (bool, int, float)) else str(label)
