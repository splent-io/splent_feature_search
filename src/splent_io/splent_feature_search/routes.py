"""The two ways a reader asks a question of the whole product.

A page, and the same answer as JSON. The page is the real one: it is a
plain GET form that renders its results server side, so it works with
JavaScript switched off, on a phone on a bad connection, and in whatever a
reader has pinned in their bookmarks. The JSON exists so the script can
make that page feel immediate, not so the page can depend on it.

Both hand the answer to the same service, so they can never disagree about
what a reader may see. Neither of them decides that: the service asks the
feature that owns each candidate, one at a time.
"""

from __future__ import annotations

from flask import current_app, jsonify, render_template, request
from flask_login import current_user

from splent_framework.services.service_locator import service_proxy

from splent_io.splent_feature_search import search_bp

search_service = service_proxy("SearchService")

DEFAULT_PATH = "search"


def reader():
    """Who is asking, as far as this product knows.

    A product with no accounts installs no login manager, and touching
    flask_login's proxy there raises rather than answering "nobody". Search
    has to work in such a product, so the failure is read as an anonymous
    reader, which is the direction that shows less rather than more.
    """
    try:
        return current_user._get_current_object()
    except Exception:
        return None


def _answer() -> tuple[str, dict]:
    term = (request.args.get("q") or "").strip()
    return term, search_service.query(term, reader())


def _private(response):
    """Mark an answer as one reader's.

    Two readers searching the same word are answered differently, because
    what they may see differs, so anything caching this in between would
    hand one of them the other's results. The same reason keeps it out of
    search engines: a crawler indexing a results page would publish a
    listing of whatever the crawler happened to be allowed to see.
    """
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["X-Robots-Tag"] = "noindex"
    return response


def search_page():
    """The search screen, rendered whole.

    A term shorter than SEARCH_MIN_CHARS is not an error and not a search;
    it renders the same empty state as arriving here with nothing typed,
    because somebody who has typed one letter is not asking anything yet.
    """
    term, answer = _answer()
    response = current_app.make_response(
        render_template(
            "search/results.html",
            term=term,
            answer=answer,
            min_chars=search_service.min_chars,
        )
    )
    return _private(response)


def search_results():
    """The same answer, for the script that enhances the page."""
    _, answer = _answer()
    return _private(jsonify(answer))


def register_search_routes(state):
    """Build the two rules out of the product's configured word.

    Done here rather than with decorators because the word is a product's
    decision and is only known once the app exists and this feature's
    config has been injected, which is what record_once waits for. It is
    the same move splent_feature_courses makes for its reading URLs.

    The JSON rule is a static path under the same word, so a product that
    serves its search at /buscar gets /buscar/results.json and one file of
    script has nothing to guess.
    """
    path = (state.app.config.get("SEARCH_PATH") or DEFAULT_PATH).strip("/")

    state.add_url_rule(f"/{path}", endpoint="index", view_func=search_page)
    state.add_url_rule(
        f"/{path}/results.json", endpoint="results", view_func=search_results
    )


search_bp.record_once(register_search_routes)
