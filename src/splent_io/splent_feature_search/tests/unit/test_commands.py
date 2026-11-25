"""feature:search reindex and status: what an operator reads when a search
comes back thin, and what reindex reports of each source."""

from unittest.mock import MagicMock

import pytest
from click.testing import CliRunner

from splent_io.splent_feature_search import commands
from splent_io.splent_feature_search.services import ElasticsearchUnavailable

ROWS = [
    {"key": "pages", "index": "hub_pages", "documents": 12, "find": object()},
    {"key": "notes", "index": "hub_notes", "documents": None, "find": None},
]


@pytest.fixture
def service(monkeypatch):
    fake = MagicMock()
    monkeypatch.setattr(commands, "search_service", fake)
    return fake


def _run(command, *args):
    return CliRunner().invoke(command, list(args))


def test_reindex_in_a_product_with_nothing_searchable(service):
    service.index_report.return_value = []

    result = _run(commands.reindex)

    assert result.exit_code == 0
    assert (
        "No feature in this product has declared anything searchable." in result.output
    )
    service.reindex.assert_not_called()


def test_reindex_of_a_source_nobody_registered_names_the_ones_there_are(service):
    service.index_report.return_value = ROWS

    result = _run(commands.reindex, "--source", "posts")

    assert result.exit_code != 0
    assert "No search source called 'posts'. This product has pages, notes." in (
        result.output
    )
    service.reindex.assert_not_called()


def test_reindex_without_an_engine_fails_saying_why(service):
    service.index_report.return_value = ROWS
    service.reindex.side_effect = ElasticsearchUnavailable("No engine answers.")

    result = _run(commands.reindex)

    assert result.exit_code == 1
    assert "No engine answers." in result.output


def test_reindex_reports_each_source_and_what_the_engine_refused(service):
    service.index_report.return_value = ROWS
    service.reindex.return_value = {
        "pages": {"indexed": 1, "failed": 0, "errors": []},
        "notes": {
            "indexed": 3,
            "failed": 1,
            "errors": [{"id": "n7", "error": "mapping refused"}],
        },
    }

    result = _run(commands.reindex)

    assert result.exit_code == 0
    assert "pages              1 document\n" in result.output
    assert "notes              3 documents, 1 refused" in result.output
    assert "n7  mapping refused" in result.output
    assert "Indexed 4 documents from 2 sources." in result.output
    assert "1 document was refused by the engine" in result.output


def test_reindex_of_one_source(service):
    service.index_report.return_value = ROWS
    service.reindex.return_value = {"pages": {"indexed": 2, "failed": 0, "errors": []}}

    result = _run(commands.reindex, "--source", "pages")

    service.reindex.assert_called_once_with("pages")
    assert "Indexed 2 documents from 1 source." in result.output
    assert "refused" not in result.output


def test_status_with_an_engine_says_what_is_built_and_how_to_build_the_rest(service):
    service.index_report.return_value = ROWS
    service.available.return_value = True

    result = _run(commands.status)

    assert "Engine   available" in result.output
    assert "hub_pages" in result.output and "12 documents" in result.output
    assert "not built" in result.output
    assert "splent feature:search reindex" in result.output


def test_status_without_an_engine_says_what_cannot_be_found(service):
    service.index_report.return_value = ROWS
    service.available.return_value = False

    result = _run(commands.status)

    assert "Engine   unreachable" in result.output
    # notes registered no fallback; pages did.
    assert result.output.count("nothing of this is findable") == 1
    assert "splent feature:search reindex" not in result.output


def test_status_in_a_product_with_nothing_searchable(service):
    service.index_report.return_value = []
    service.available.return_value = True

    result = _run(commands.status)

    assert (
        "No feature in this product has declared anything searchable." in result.output
    )
