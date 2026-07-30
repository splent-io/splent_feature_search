"""CLI commands contributed by the search feature.

Exposed under the ``feature:search`` group::

    splent feature:search reindex
    splent feature:search reindex --source courses
    splent feature:search status

They run inside the active product's Flask app context, so they see the
same registered sources and the same engine the web pages see and can never
disagree with them.

``status`` is the one to run when a search comes back thin. It answers, in
one screen, whether an engine is reachable at all, which features declared
anything searchable, and how much of it has actually been indexed, which is
the difference between a broken search and a search nobody has built yet.
"""

from __future__ import annotations

import click

from splent_framework.services.service_locator import service_proxy

from splent_io.splent_feature_search.services import ElasticsearchUnavailable

search_service = service_proxy("SearchService")

# Width of the name column, wide enough for a source key and its index
# name before the numbers are pushed to the right.
KEY_WIDTH = 18
INDEX_WIDTH = 34


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


@click.command("reindex")
@click.option(
    "--source",
    default=None,
    help="Rebuild only this source, by the key it registered under. "
    "Run status to see them.",
)
def reindex(source):
    """Copy every searchable document into the index again.

    Each index is dropped and built from scratch, so material a feature no
    longer holds stops being proposed instead of lingering for good. What
    goes in is what the owning feature yields, and nothing about who may
    read it: that question is asked again on every search, of the feature
    that owns the answer.

    Safe to run as often as you like. The window in which an index is
    incomplete costs results, never privacy.
    """
    rows = search_service.index_report()
    if not rows:
        click.echo()
        click.secho(
            "  No feature in this product has declared anything searchable.",
            fg="yellow",
        )
        click.echo()
        return

    keys = [row["key"] for row in rows]
    if source and source not in keys:
        raise click.ClickException(
            f"No search source called '{source}'. This product has {', '.join(keys)}."
        )

    click.echo()
    try:
        reports = search_service.reindex(source)
    except ElasticsearchUnavailable as error:
        click.secho(f"  {error}", fg="red")
        click.echo()
        raise SystemExit(1) from error

    indexed = 0
    failed = 0
    for key, report in reports.items():
        indexed += report["indexed"]
        failed += report["failed"]
        line = f"  {key:<{KEY_WIDTH}} " + _plural(
            report["indexed"], "document", "documents"
        )
        if report["failed"]:
            click.echo(line + click.style(f", {report['failed']} refused", fg="yellow"))
            for problem in report["errors"]:
                click.echo(f"  {'':<{KEY_WIDTH}} {problem['id']}  {problem['error']}")
        else:
            click.echo(line)

    click.echo()
    click.secho(
        f"  Indexed {_plural(indexed, 'document', 'documents')} from "
        f"{_plural(len(reports), 'source', 'sources')}.",
        fg="green",
    )
    if failed:
        # Not a failed run. The rest of the material is searchable, and the
        # documents the node refused are the ones worth looking at.
        click.secho(
            f"  {_plural(failed, 'document was', 'documents were')} refused by "
            "the engine and cannot be found until that is fixed.",
            fg="yellow",
        )
    click.echo()


@click.command("status")
def status():
    """Say whether search works right now, and how much of it is built.

    Three separate questions, answered in order: is an engine reachable,
    what did the features declare, and how many documents does each index
    hold. A source with no documents and no fallback is a source nobody can
    find anything in, which is worth seeing before a reader reports it.
    """
    rows = search_service.index_report()
    reachable = search_service.available()

    click.echo()
    if reachable:
        click.secho("  Engine   available", fg="green")
    else:
        click.secho("  Engine   unreachable", fg="yellow")
        click.echo(
            "           Searches are answered by the features themselves, "
            "which is slower and less complete."
        )

    if not rows:
        click.echo()
        click.secho(
            "  No feature in this product has declared anything searchable.",
            fg="yellow",
        )
        click.echo()
        return

    click.echo()
    for row in rows:
        if row["documents"] is None:
            state, colour = "not built", "yellow" if reachable else "bright_black"
        else:
            state, colour = _plural(row["documents"], "document", "documents"), "green"
        line = f"  {row['key']:<{KEY_WIDTH}} {row['index']:<{INDEX_WIDTH}} "
        click.echo(line + click.style(state, fg=colour))
        if not row["find"] and not reachable:
            click.secho(
                f"  {'':<{KEY_WIDTH}} nothing of this is findable while the "
                "engine is down, it registered no fallback.",
                fg="yellow",
            )

    click.echo()
    if reachable and any(row["documents"] is None for row in rows):
        click.echo("  Build the missing indices with")
        click.echo("      splent feature:search reindex")
        click.echo()


cli_commands = [reindex, status]
