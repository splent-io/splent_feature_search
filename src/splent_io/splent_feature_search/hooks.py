"""A search box in the public header.

A search that has to be found from a menu is a search nobody uses, so the
box goes where every screen carries it. It is a plain GET form pointing at
the search page, which means it works before any script has loaded and
keeps working if none ever does.

Two things are read here that the box cannot work out for itself. Where the
reader is standing, which is what the scope defaults to and which only the
feature owning that URL can say, and what the reader may narrow to at all,
which is the same question asked of every source. Both come through the
framework's registry, so this hook renders the same box in a product with
fourteen courses and in one with nothing to narrow to.

SEARCH_NAV=false takes it out again, for a product whose material is read
from a menu and whose header has no room to spare. The page itself stays
where it is, reachable from whatever links to it.
"""

from flask import g, render_template, url_for
from markupsafe import Markup
from werkzeug.routing import BuildError

from splent_framework.hooks.template_hooks import register_template_hook
from splent_framework.search.search_registry import get_current_scope
from splent_framework.services.service_locator import service_proxy

from splent_io.splent_feature_search.routes import reader

search_service = service_proxy("SearchService")


def _current_scope() -> str | None:
    """The scope the box opens on.

    The search page has already decided this by the time the header is
    drawn, and left the answer behind, because there the reader may have
    switched to something other than where they came from and a header
    disagreeing with the page they are looking at is worse than no header
    control at all. Everywhere else, the sources are asked.
    """
    if "search_scope" in g:
        return g.search_scope
    return get_current_scope()


def search_nav_box():
    # Through the resolver, so turning the box off in the admin panel takes
    # effect on the next page rather than on the next deployment.
    from splent_framework.settings.settings_schema import setting_value

    if not setting_value("search", "nav"):
        return ""
    try:
        action = url_for("search.index")
        endpoint = url_for("search.results")
    except BuildError:
        # The rules are built from configuration during blueprint
        # registration. If that has not happened, drop the box rather than
        # taking the whole header down with it.
        return ""

    return Markup(
        render_template(
            "search/nav_box.html",
            action=action,
            endpoint=endpoint,
            min_chars=search_service.min_chars,
            term=g.get("search_term", ""),
            scopes=search_service.scopes(reader()),
            current=_current_scope(),
        )
    )


# Ahead of whatever else a product puts in the bar. The box is the widest
# thing in there and a reader hunting for it should not have to read past
# other controls first.
register_template_hook("layout.nav", search_nav_box, order=50)
