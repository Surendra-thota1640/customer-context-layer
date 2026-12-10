"""Tests for scripts/check_docs_site.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location(
    "check_docs_site", Path(__file__).parents[1] / "check_docs_site.py"
)
cds = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cds)

SALT = "s" * 40


@pytest.fixture
def build(tmp_path: Path):
    def make(compiled: str | None = None, page: str = "<html>docs</html>"):
        manifest = tmp_path / "manifest.json"
        manifest.write_text(
            json.dumps(
                {
                    "nodes": {
                        "model.x.dim_customers": {
                            "raw_code": "select {{ hash_pii('user_id') }}",
                            "compiled_code": compiled,
                        }
                    }
                }
            )
        )
        site = tmp_path / "site"
        site.mkdir(exist_ok=True)
        (site / "index.html").write_text(page)
        return ["--manifest", str(manifest), "--site", str(site)]

    return make


def test_clean_site_passes(build, monkeypatch, capsys) -> None:
    monkeypatch.setenv("PII_SALT", SALT)
    assert cds.main(build()) == 0
    assert "no PII_SALT" in capsys.readouterr().out


def test_compiled_sql_fails(build, monkeypatch) -> None:
    monkeypatch.delenv("PII_SALT", raising=False)
    assert cds.main(build(compiled="select to_hex(sha256(concat('x', 1)))")) == 1


def test_salt_in_site_fails_without_printing_it(build, monkeypatch, capsys) -> None:
    monkeypatch.setenv("PII_SALT", SALT)
    assert cds.main(build(page=f"<script>var m = '{SALT}'</script>")) == 1
    out = capsys.readouterr()
    assert "PII_SALT found in index.html" in out.err
    assert SALT not in out.out + out.err


def test_bad_paths(tmp_path: Path) -> None:
    assert (
        cds.main(["--manifest", str(tmp_path / "x.json"), "--site", str(tmp_path)]) == 2
    )
