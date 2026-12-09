"""Tests for scripts/drop_ci_datasets.py: it must delete only one PR's ci_pr_* datasets."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "drop_ci_datasets.py"
_spec = importlib.util.spec_from_file_location("drop_ci_datasets", SCRIPT)
drop = importlib.util.module_from_spec(_spec)
sys.modules["drop_ci_datasets"] = drop
_spec.loader.exec_module(drop)

ALL = [
    "ci_pr_42",
    "ci_pr_42_staging",
    "ci_pr_42_gold",
    "ci_pr_42_semantic",
    "ci_pr_42_restricted_pii",
    "ci_pr_4",
    "ci_pr_4_gold",
    "ci_pr_420_gold",
    "ci_pr_42x",
    "ci_pr_42_",
    "ci_pr_42_Gold",
    "ccl_gold",
    "ccl_restricted_pii",
    "xci_pr_42",
]


def test_select_only_this_prs_datasets():
    assert drop.select_datasets(ALL, 42) == [
        "ci_pr_42",
        "ci_pr_42_gold",
        "ci_pr_42_restricted_pii",
        "ci_pr_42_semantic",
        "ci_pr_42_staging",
    ]
    assert drop.select_datasets(ALL, 4) == ["ci_pr_4", "ci_pr_4_gold"]
    assert drop.select_datasets(ALL, 7) == []


@pytest.mark.parametrize("bad", ["0", "-1", "abc", "42; x"])
def test_rejects_bad_pr_numbers(bad):
    with pytest.raises(SystemExit):
        drop.parse_args([bad])


def _client(ids):
    client = MagicMock()
    client.list_datasets.return_value = [SimpleNamespace(dataset_id=d) for d in ids]
    return client


def test_main_deletes_matches_only(capsys):
    client = _client(ALL)
    assert drop.main(["42"], client=client) == 0
    deleted = [c.args[0] for c in client.delete_dataset.call_args_list]
    assert deleted == [
        "ccl-surendrathota-01.ci_pr_42",
        "ccl-surendrathota-01.ci_pr_42_gold",
        "ccl-surendrathota-01.ci_pr_42_restricted_pii",
        "ccl-surendrathota-01.ci_pr_42_semantic",
        "ccl-surendrathota-01.ci_pr_42_staging",
    ]
    for c in client.delete_dataset.call_args_list:
        assert c.kwargs == {"delete_contents": True, "not_found_ok": True}


def test_dry_run_deletes_nothing(capsys):
    client = _client(ALL)
    assert drop.main(["42", "--dry-run"], client=client) == 0
    client.delete_dataset.assert_not_called()
    assert "Would drop ccl-surendrathota-01.ci_pr_42_gold" in capsys.readouterr().out


def test_nothing_to_drop_is_success(capsys):
    client = _client(["ccl_gold"])
    assert drop.main(["42"], client=client) == 0
    client.delete_dataset.assert_not_called()
    assert "No datasets to drop" in capsys.readouterr().out
