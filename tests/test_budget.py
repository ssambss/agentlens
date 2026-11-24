import json
from datetime import datetime, timezone

from agentlens import budget, usage


def line(msg_id, when, model="claude-sonnet-5-5", **tokens):
    return json.dumps({"type": "assistant", "timestamp": when,
                       "message": {"id": msg_id, "model": model, "usage": tokens}})


def test_cost_of_prices_each_kind_of_token():
    cost = budget.cost_of("claude-sonnet-5-5", {
        "input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000,
        "cache_creation_input_tokens": 2_000_000,
        "cache_creation": {"ephemeral_5m_input_tokens": 1_000_000, "ephemeral_1h_input_tokens": 1_000_000}})
    assert cost == 2 + 10 + 0.2 + 2 * 1.25 + 2 * 2
    assert budget.cost_of("<synthetic>", {"output_tokens": 5}) == 0


def test_spend_sums_the_month_once_per_reply(tmp_path):
    now = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
    project = tmp_path / "proj"
    (project / "s1" / "subagents").mkdir(parents=True)
    # The same reply twice while it streams (last copy counts), a reply from last month, and a subagent's.
    (project / "s1.jsonl").write_text("\n".join([
        line("a", "2026-11-20T10:00:00Z", output_tokens=1_000_000),
        line("a", "2026-11-20T10:00:01Z", output_tokens=2_000_000),
        line("old", "2026-10-02T10:00:00Z", output_tokens=1_000_000),
    ]), encoding="utf-8")
    (project / "s1" / "subagents" / "agent-1.jsonl").write_text(
        line("b", "2026-11-21T10:00:00Z", input_tokens=1_000_000), encoding="utf-8")
    spend = budget.Spend()
    assert round(spend.month(tmp_path, now), 6) == 20 + 2
    assert round(spend.month(tmp_path, now), 6) == 22  # from what it kept


def test_window_shows_dollars_of_the_limit():
    now = datetime(2026, 12, 15, tzinfo=timezone.utc)
    w = budget.window(37, 100, now)
    assert (w.title, w.used, w.detail) == ("Budget (this PC)", 0.37, "$37/$100")
    assert w.resets_at.month in (12, 1) and w.resets_at > now
    assert budget.window(150, 100, now).status == "rejected"


def test_meter_has_budget_last():
    u = usage.Usage()
    now = datetime(2026, 11, 24, tzinfo=timezone.utc)
    u.merge([budget.window(37, 100, now), usage.Window("five_hour", 0.5)])
    assert [w.key for w in u.ordered()] == ["five_hour", "budget"]
    assert "$37/$100" in usage.meter(u, now, ("green", "yellow", "red")).plain


def test_counting_starts_at_the_since_date_when_it_is_in_the_month(tmp_path):
    now = datetime(2026, 11, 24, 12, tzinfo=timezone.utc)
    (tmp_path / "proj").mkdir()
    (tmp_path / "proj" / "s.jsonl").write_text("\n".join([
        line("a", "2026-11-10T10:00:00Z", output_tokens=1_000_000),
        line("b", "2026-11-23T10:00:00Z", output_tokens=1_000_000),
    ]), encoding="utf-8")
    assert round(budget.Spend().month(tmp_path, now, "2026-11-22"), 6) == 10
    assert round(budget.Spend().month(tmp_path, now, ""), 6) == 20
    assert round(budget.Spend().month(tmp_path, now, "garbage"), 6) == 20
    assert round(budget.Spend().month(tmp_path, now, "2026-10-05"), 6) == 20  # an earlier month changes nothing
