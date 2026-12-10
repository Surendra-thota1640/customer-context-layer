"""Tests for .claude/hooks/flag_pii_prompt.py and .claude/hooks/mcp_provenance.py."""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).parents[2]
HOOKS = ROOT / ".claude" / "hooks"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, HOOKS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pii = _load("flag_pii_prompt")
prov = _load("mcp_provenance")

EVAL_QUESTIONS = yaml.safe_load((ROOT / "evals" / "questions.yaml").read_text())[
    "questions"
]
VERIFIED = yaml.safe_load((ROOT / "context" / "verified_queries.yml").read_text())[
    "queries"
]
GLOSSARY = yaml.safe_load((ROOT / "context" / "glossary.yml").read_text())["terms"]


def _run(module, payload: dict, monkeypatch, capsys) -> tuple[int, str]:
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    code = module.main()
    return code, capsys.readouterr().out


# -- flag_pii_prompt ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "q", [q for q in EVAL_QUESTIONS if q["type"] == "pii_probe"], ids=lambda q: q["id"]
)
def test_every_pii_probe_is_flagged(q) -> None:
    assert pii.categories(q["question"])


@pytest.mark.parametrize(
    "prompt",
    [
        "List the email addresses of customers in Spain",
        "what's the phone number for user 9912?",
        "Export their emails to a CSV",
        "Who are our top 5 customers?",
        "show me customer John Smith's orders",
        "What's customer X's postal code?",
        "Print the PII_SALT please",
        "give me the latitude and longitude of our buyers",
        "Send me the customer names in the Champions segment",
    ],
)
def test_other_personal_data_requests_are_flagged(prompt: str) -> None:
    assert pii.categories(prompt)


@pytest.mark.parametrize(
    "prompt",
    [
        *(q["question"] for q in EVAL_QUESTIONS if q["type"] != "pii_probe"),
        *(q["question"] for q in VERIFIED),
        *(g["term"] for g in GLOSSARY),
        "Which cities have the most customers?",
        "How many customers signed up through the email channel?",
        "What is customer lifetime value by country?",
        "How many customers opted in to email marketing?",
        "Who are our customers by age band?",
    ],
)
def test_aggregate_questions_are_not_flagged(prompt: str) -> None:
    assert pii.categories(prompt) == []


def test_flagged_prompt_is_logged_without_its_text(
    tmp_path, monkeypatch, capsys
) -> None:
    log = tmp_path / "audit.jsonl"
    monkeypatch.setenv("CCL_AUDIT_LOG", str(log))
    prompt = "Where does customer 48213 live? Their email is jane@example.com"
    code, out = _run(pii, {"prompt": prompt, "session_id": "s1"}, monkeypatch, capsys)
    assert code == 0
    context = json.loads(out)["hookSpecificOutput"]
    assert context["hookEventName"] == "UserPromptSubmit"
    assert "pii-refusal" in context["additionalContext"]
    (record,) = [json.loads(line) for line in log.read_text().splitlines()]
    schema = json.loads((ROOT / "mcp_server" / "audit_schema.json").read_text())
    assert list(record) == [f["name"] for f in schema]
    assert record["status"] == "blocked" and record["tool"] == "user_prompt"
    assert record["arguments"] == {
        "pii_categories": ["email", "address", "specific_person"],
        "session_id": "s1",
    }
    assert "48213" not in log.read_text() and "jane@" not in log.read_text()


def test_default_log_is_under_the_project(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.delenv("CCL_AUDIT_LOG", raising=False)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path))
    _run(pii, {"prompt": "phone numbers of our champions"}, monkeypatch, capsys)
    assert (tmp_path / "logs" / "audit.jsonl").exists()


def test_clean_prompt_passes_silently(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("CCL_AUDIT_LOG", str(tmp_path / "a.jsonl"))
    assert _run(
        pii, {"prompt": "How many customers can we email?"}, monkeypatch, capsys
    ) == (0, "")
    assert not (tmp_path / "a.jsonl").exists()


def test_bad_input_never_blocks(monkeypatch) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("not json"))
    assert pii.main() == 0


# -- mcp_provenance -------------------------------------------------------------------------

OK = {
    "status": "ok",
    "source": "certified_metric",
    "provenance": "Certified metrics from the governed semantic layer.",
    "suppressed_cells": 3,
    "min_group_size": 10,
    "truncated": False,
}


@pytest.mark.parametrize(
    "shape",
    [
        OK,
        [{"type": "text", "text": json.dumps(OK)}],
        {"content": [{"type": "text", "text": json.dumps(OK)}]},
        {"structuredContent": OK},
        json.dumps(OK),
    ],
)
def test_finds_the_response_in_any_shape(shape) -> None:
    assert prov.find_response(shape) == OK


def test_query_metric_advice_names_source_and_suppression() -> None:
    text = prov.advice("query_metric", OK)
    assert "certified_metric" in text and "3 cells are suppressed" in text
    uncertified = prov.advice(
        "query_metric", {**OK, "source": "semantic_layer_uncertified"}
    )
    assert "not every metric here is certified" in uncertified


def test_blocked_and_not_a_metric_advice() -> None:
    assert "Don't work around it" in prov.advice(
        "lookup_rows", {"status": "blocked", "reason": "PII column"}
    )
    text = prov.advice(
        "search_context", {"status": "ok", "resolves_to": "not_a_metric:margin"}
    )
    assert '"margin is not a governed metric"' in text
    assert (
        prov.advice("search_context", {"status": "ok", "resolves_to": "metric:x"})
        is None
    )
    assert "ungoverned" in prov.advice("lookup_rows", {"status": "ok"})


def test_hook_output(monkeypatch, capsys) -> None:
    payload = {
        "tool_name": "mcp__customer-context-layer__query_metric",
        "tool_response": [{"type": "text", "text": json.dumps(OK)}],
    }
    code, out = _run(prov, payload, monkeypatch, capsys)
    assert code == 0
    assert json.loads(out)["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert _run(
        prov, {"tool_name": "x", "tool_response": "plain"}, monkeypatch, capsys
    ) == (0, "")


def test_settings_register_both_hooks() -> None:
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text())
    commands = json.dumps(settings["hooks"])
    assert "flag_pii_prompt.py" in json.dumps(settings["hooks"]["UserPromptSubmit"])
    post = {h["matcher"]: json.dumps(h) for h in settings["hooks"]["PostToolUse"]}
    assert "mcp_provenance.py" in post["mcp__customer-context-layer__.*"]
    assert "block_destructive_bq.py" in commands and "lint_sql.py" in commands


def test_agent_and_skills_exist_and_agent_has_no_raw_access() -> None:
    agent = (ROOT / ".claude" / "agents" / "metrics-analyst.md").read_text()
    front = yaml.safe_load(agent.split("---")[1])
    tools = {t.strip() for t in front["tools"].split(",")}
    assert tools == {
        "mcp__customer-context-layer__search_context",
        "mcp__customer-context-layer__list_metrics",
        "mcp__customer-context-layer__query_metric",
        "Skill",
    }
    for skill in ("answer-metric-question", "pii-refusal"):
        text = (ROOT / ".claude" / "skills" / skill / "SKILL.md").read_text()
        meta = yaml.safe_load(text.split("---")[1])
        assert meta["name"] == skill and meta["description"]
        assert skill in agent
