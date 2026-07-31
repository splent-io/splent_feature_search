from splent_framework.blueprints.base_blueprint import create_blueprint
from splent_framework.services.service_locator import register_service

from splent_io.splent_feature_search.services import SearchService

search_bp = create_blueprint(__name__)


def init_feature(app):
    from splent_framework.assets.asset_registry import register_asset

    register_service(app, "SearchService", SearchService)

    # Order 100, so a skin at 200 cascades after these and recolours them.
    # Neither file carries a colour of its own; the stylesheet reads the
    # theme's tokens.
    register_asset(
        "css", "search.assets", order=100, subfolder="css", filename="search.css"
    )
    # A plain script, served as it is written. It enhances a form that
    # already works without it, so it is loaded with the rest of the public
    # assets and never gated on anything.
    register_asset(
        "js", "search.assets", order=100, subfolder="js", filename="search.js"
    )

    # What can be changed without a deployment. These are editorial
    # decisions: what the box invites a reader to do, whether it is in the
    # header at all, how much a search brings back. Whoever runs the site
    # should be able to try a different wording without asking anybody.
    #
    # SEARCH_PATH is deliberately absent. It is the URL the feature's rules
    # are built from at startup, so a value typed here would change nothing
    # until a restart and would look broken in the meantime.
    from splent_framework.settings.settings_schema import register_settings

    register_settings(
        "search",
        "Search",
        [
            {
                "key": "placeholder",
                "env": "SEARCH_PLACEHOLDER",
                "type": "text",
                "default": "",
                "label": "Placeholder",
                "help": (
                    "What the empty box says. Leave it empty for the "
                    "translated default. For a site in more than one "
                    "language, write a variant each: "
                    "es:Buscar en esta wiki|en:Search this wiki"
                ),
            },
            {
                "key": "nav",
                "env": "SEARCH_NAV",
                "type": "bool",
                "default": "1",
                "label": "Show the box in the header",
                "help": "The search page stays where it is either way.",
            },
            {
                "key": "min_chars",
                "env": "SEARCH_MIN_CHARS",
                "type": "int",
                "default": "2",
                "label": "Shortest term accepted",
            },
            {
                "key": "limit",
                "env": "SEARCH_LIMIT",
                "type": "int",
                "default": "20",
                "label": "Results per source",
                "help": (
                    "Counted per source rather than in total, so one "
                    "feature with a lot of material cannot crowd out the "
                    "rest."
                ),
            },
        ],
        icon="search",
    )


def inject_context_vars(app):
    return {}
