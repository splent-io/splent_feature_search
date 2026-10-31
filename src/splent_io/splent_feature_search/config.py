"""
search feature configuration.

Injects environment variables into Flask app.config.

The word the search lives under is here rather than in the code because it
ends up in links people send each other, and a product replacing an older
site serves it wherever that one did. The two numbers are here because how
many results a page shows and how short a term may be are judgements about
a particular site, not about searching.

Nothing about the engine is configured here. The connection and the index
prefix belong to splent_feature_elasticsearch, which is what names every
index a product owns; this feature only reads the prefix when it derives an
index name.

To regenerate from source code: splent feature:inject-config splent_feature_search
"""

import os


def _as_int(value: str, default: int) -> int:
    """A number a product typed, or the default when it typed nonsense.

    A misspelled limit is worth a default and not a product that refuses to
    start: the search still works, it just works with the ordinary numbers.
    """
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def inject_config(app):
    # The word the search is served under.
    path = os.getenv("SEARCH_PATH", "search")
    # How many candidates are taken from each source. Per source rather
    # than in total, so a product with six searchable features does not
    # spend its whole budget on whichever one happens to sort first.
    limit = os.getenv("SEARCH_LIMIT", "20")
    # How short a term may be before it stops being a question. One letter
    # matches most of a site, which is the same as matching nothing.
    min_chars = os.getenv("SEARCH_MIN_CHARS", "2")
    # Whether the header carries a search box. A product whose material is
    # read from a menu may want the search reachable without advertising it
    # on every screen.
    nav = os.getenv("SEARCH_NAV", "")
    # What the empty box invites a reader to do. A product knows what it is
    # better than this feature does: a course wiki is a wiki, a marketplace
    # is a catalogue, and "Search this site" is what you write when you do
    # not know which.
    #
    # One string applies to every language, which is right for a name and
    # wrong for a sentence, so a product with more than one language writes
    # a variant per language and the framework picks:
    #
    #     SEARCH_PLACEHOLDER=es:Buscar en esta wiki|en:Search this wiki
    #
    # Left empty, the feature's own translated default is used.
    placeholder = os.getenv("SEARCH_PLACEHOLDER", "").strip()
    # Whether the feature serves its own search page and box at all. A hub
    # whose explore feature draws the search uses this one as its engine
    # only, and the page would sit beside explore's under the same word.
    page = os.getenv("SEARCH_PAGE", "")

    app.config.update(
        {
            "SEARCH_PATH": path.strip("/") or "search",
            "SEARCH_LIMIT": _as_int(limit, 20),
            "SEARCH_MIN_CHARS": _as_int(min_chars, 2),
            "SEARCH_NAV": nav.strip().lower() not in ("0", "false", "no", "off"),
            "SEARCH_PLACEHOLDER": placeholder,
            "SEARCH_PAGE": page.strip().lower() not in ("0", "false", "no", "off"),
        }
    )
