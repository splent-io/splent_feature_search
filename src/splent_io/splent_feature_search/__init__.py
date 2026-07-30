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


def inject_context_vars(app):
    return {}
