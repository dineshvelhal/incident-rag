"""Catalogue, schedule, writer (with a fake Claude client) and dataset validation. Offline."""

import json
import re
from collections import Counter
from types import SimpleNamespace

import pytest

from incident_rag.synth.baseline import local_csv, run_baseline, summarise
from incident_rag.synth.catalogue import load_catalogues
from incident_rag.synth.dataset import load_dataset, save_dataset, ticket
from incident_rag.synth.schedule import build_schedule
from incident_rag.synth.validate import check_ticket, near_duplicates, validate_dataset
from incident_rag.synth.writer import CostLimit, Writer, make_groups, pilot_groups


@pytest.fixture(scope="module")
def cats():
    return load_catalogues()


@pytest.fixture(scope="module")
def slots(cats):
    return build_schedule(cats)


def fake_text(slot, cat) -> dict:
    """A ticket that passes every check, built from the catalogue without an LLM."""
    uid = " ".join(f"{slot.seed_id}-{w}" for w in "abcdefghijkl")  # keeps descriptions from looking like duplicates
    quote = " ".join(slot.must_include)
    if slot.split == "test":
        return {"short_description": f"Problem with {slot.ci} {slot.seed_id}", "description": f"{uid} users report trouble. {quote}"}
    fam, cause = cat.causes()[slot.causes[0]]
    fix = next(f for f in cause.fixes if f.id == slot.fix)
    return {
        "short_description": f"{fam.title} {slot.seed_id}", "description": f"{uid} {slot.site}: {' '.join(fam.symptoms)}. {quote}",
        "work_notes": cause.evidence[:2], "close_notes": f"{cause.cause} " + " ".join(fix.steps),
    }


class FakeClaude:
    """Answers messages.create from the schedule. `spoil` damages the first answer for a ticket."""

    def __init__(self, groups, spoil=()):
        self.by_prompt = {}
        self.groups, self.spoil, self.calls = groups, set(spoil), 0
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **params):
        self.calls += 1
        prompt = params["messages"][0]["content"]
        base = prompt.split("Write these tickets:")[0]
        rejected = "An earlier draft was rejected" in prompt
        group = next(g for g in self.groups if g.params()["messages"][0]["content"] == prompt) if not rejected else None
        if group is None:
            group = next(g for g in self.groups if g.params()["messages"][0]["content"].startswith(base) and any(s.seed_id in self.spoil for s in g.slots))
            members = [s for s in group.slots if s.seed_id in self.spoil]
        else:
            members = group.slots
        tickets = []
        for n, s in enumerate(members, 1):
            t = fake_text(s, group.catalogue)
            if s.seed_id in self.spoil and not rejected:
                t["short_description"] = "bad"
            tickets.append({"n": n} | t)
        return SimpleNamespace(
            stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps({"tickets": tickets}))],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=2000),
        )


def test_schedule_has_the_agreed_shape_and_is_repeatable(cats, slots):
    assert build_schedule(cats) == slots
    history = [s for s in slots if s.split == "history"]
    assert Counter(s.ci for s in history) == {"PAYMENTS-CORE": 200, "ORDER-PORTAL": 200}
    assert Counter(s.state for s in history) == {"Closed": 360, "Resolved": 40}
    assert {s.opened_at.month for s in history} == {7, 8, 9, 10}
    assert {s.opened_at.month for s in slots if s.split == "test"} == {11}


def test_fix_in_use_depends_on_the_date(slots):
    for s in slots:
        if s.fix in ("pay-db-pool-restart", "pay-db-pool-release"):
            assert (s.opened_at.isoformat() < "2026-09-10") == (s.fix == "pay-db-pool-restart")


def test_permanent_fix_does_not_repeat_soon_in_the_same_country(slots):
    seen = Counter((s.causes[0], s.fix, s.site) for s in slots if s.split == "history" and s.family != "ord-address")
    assert max(seen.values()) == 1


def test_routine_tickets_are_worked_on_in_office_hours(slots, cats):
    by_ci = {c.ci: c for c in cats}
    for s in slots:
        if s.split == "history" and s.priority >= 3:
            assert 8 <= s.resolved_at.hour < 18
            notes = ticket(s, fake_text(s, by_ci[s.ci]), by_ci[s.ci])["work_notes"]
            times = re.findall(r"^\[(\d{4}-\d\d-\d\d \d\d:\d\d)", notes, re.MULTILINE)
            assert len(times) == 2 and times == sorted(times) and times[-1] <= s.resolved_at.strftime("%Y-%m-%d %H:%M")


def test_quoted_errors_fit_the_cause_and_known_tickets_can_be_told_apart(slots, cats):
    by_cause = {cid: fc for c in cats for cid, fc in c.causes().items()}
    for s in slots:
        fam, cause = by_cause[s.causes[0]]
        assert set(s.must_include) <= set(cause.signals or fam.signals)
    for g in make_groups([s for s in slots if s.kind == "known"], cats):
        fam, cause = by_cause[g.slots[0].causes[0]]
        if len(fam.causes) > 1:
            assert cause.clue in g.params()["messages"][0]["content"]
            assert all(s.persona != "user" for s in g.slots)


def test_prompt_for_a_test_ticket_never_contains_the_cause(slots, cats):
    causes = {cid: c for cat in cats for cid, (_, c) in cat.causes().items()}
    for g in make_groups([s for s in slots if s.split == "test"], cats):
        prompt = g.params()["messages"][0]["content"]
        for cid in g.slots[0].causes:
            assert causes[cid].cause not in prompt
            assert not any(e in prompt for e in causes[cid].evidence)


def test_check_ticket_finds_leaks_missing_quotes_and_card_numbers(slots, cats):
    cat = cats[0]
    slot = next(s for s in slots if s.split == "test" and s.causes == ["pay-duplicate-retry"])
    good = fake_text(slot, cat)
    assert check_ticket(slot, good, cat) == []
    assert "gives too much away" in check_ticket(slot, good | {"description": good["description"] + " No idempotency key."}, cat)[0]
    assert "card number" in check_ticket(slot, good | {"description": good["description"] + " 4111 1111 1111 1111"}, cat)[0]
    hist = next(s for s in slots if s.split == "history" and s.ci == cat.ci)
    text = fake_text(hist, cat)
    text["description"] = text["description"].replace(hist.must_include[0], "")
    assert any("missing the exact text" in p for p in check_ticket(hist, text, cat))


def test_generate_save_validate_and_rerun_from_cache(slots, cats, tmp_path):
    groups = make_groups(slots, cats)
    client = FakeClaude(groups)
    texts, failed = Writer(tmp_path / "cache", client, batch=False).write(groups)
    assert not failed and len(texts) == 500
    save_dataset(slots, texts, cats, tmp_path)
    history, test, truth = load_dataset(tmp_path)
    assert validate_dataset(history, test, truth) == []

    # What goes to ServiceNow must not say which problem it is or what the answer is.
    allowed = set(history[0])
    assert not allowed & {"family", "cause", "causes", "kind", "expected"} and set(test[0]) == allowed

    calls = client.calls
    Writer(tmp_path / "cache", client, batch=False).write(groups)
    assert client.calls == calls

    broken = [test[0] | {"close_notes": "fixed"}] + test[1:]
    assert any("no closure details" in p for p in validate_dataset(history, broken, truth))


def test_rejected_ticket_is_rewritten_alone(slots, cats, tmp_path):
    groups = pilot_groups(make_groups(slots, cats))
    bad = groups[1].slots[0].seed_id
    client = FakeClaude(groups, spoil=[bad])
    texts, failed = Writer(tmp_path, client, batch=False).write(groups)
    assert not failed and bad in texts
    assert client.calls == len(groups) + 1


def test_spending_limit_stops_before_the_request(slots, cats, tmp_path):
    groups = make_groups(slots, cats)
    w = Writer(tmp_path, FakeClaude(groups), batch=False, max_usd=0.5)
    w.write(pilot_groups(groups))
    with pytest.raises(CostLimit):
        w.write(groups)


def test_near_duplicates():
    a = {"seed_id": "a", "description": "the checkout page spins and then shows an error to the customer"}
    b = {"seed_id": "b", "description": "the checkout page spins and then shows an error to the customer again"}
    c = {"seed_id": "c", "description": "invoice download gives an empty file for large orders since this morning"}
    assert [(x, y) for x, y, _ in near_duplicates([a, b, c])] == [("a", "b")]


def test_baseline_scores_search_against_ground_truth(slots, cats, tmp_path, settings, embedder):
    from incident_rag.pipeline import run_pipeline
    from incident_rag.rag.retriever import IncidentSearch

    groups = make_groups(slots, cats)
    texts, _ = Writer(tmp_path / "cache", FakeClaude(groups), batch=False).write(groups)
    save_dataset(slots, texts, cats, tmp_path)
    history, test, truth = load_dataset(tmp_path)
    local_csv(history, settings.landing_dir / "history.csv")
    result = run_pipeline(settings, embedder)
    assert result.ingested.inserted == 400
    rows = run_baseline(IncidentSearch(settings, embedder), test, truth)
    assert len(rows) == 100 and all(len(r["found"]) == 5 for r in rows)
    assert len(summarise(rows)) == 5
