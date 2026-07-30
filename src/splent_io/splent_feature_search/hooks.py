"""A search box in the public header.

A search that has to be found from a menu is a search nobody uses, so the
box goes where every screen carries it. It is a plain GET form pointing at
the search page, which means it works before any script has loaded and
keeps working if none ever does.

SEARCH_NAV=false takes it out again, for a product whose material is read
from a menu and whose header has no room to spare. The page itself stays
where it is, reachable from whatever links to it.
"""

from flask import current_app, url_for
from flask_babel import gettext as _
from markupsafe import escape
from werkzeug.routing import BuildError

from splent_framework.hooks.template_hooks import register_template_hook


def search_nav_form():
    if not current_app.config.get("SEARCH_NAV", True):
        return ""
    try:
        action = url_for("search.index")
    except BuildError:
        # The rules are built from configuration during blueprint
        # registration. If that has not happened, drop the box rather than
        # taking the whole header down with it.
        return ""

    label = escape(_("Search"))
    placeholder = escape(_("Search this site"))
    # The label is there for a screen reader and hidden with CSS rather
    # than dropped, because a box whose only name is its placeholder has no
    # name at all once somebody starts typing in it.
    return (
        f'<form class="search-nav" method="get" action="{action}" role="search">'
        f'<label class="search-nav__label" for="search-nav-q">{label}</label>'
        f'<input class="search-nav__input" id="search-nav-q" type="search" '
        f'name="q" placeholder="{placeholder}" autocomplete="off">'
        f'<button class="search-nav__submit" type="submit">{label}</button>'
        "</form>"
    )


register_template_hook("layout.nav", search_nav_form)
