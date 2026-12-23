"""The resolution workflow, its scoring and the ServiceNow lookup. Claude is replaced by scripted answers."""

import json
from types import SimpleNamespace

import httpx
import pytest

from incident_rag.agent.resolve import Cause, Diagnosis, Option, Resolution, Resolver, Step, Ticket, check, to_markdown
from incident_rag.lake.store import IncidentStore
from incident_rag.rag.retriever import IncidentSearch
from incident_rag.servicenow.client import ServiceNowClient, ServiceNowError
from incident_rag.servicenow.ticket import OPEN, fetch_record, fetch_ticket, list_open
from incident_rag.synth.baseline import local_csv
from incident_rag.synth.evaluate import Grade, evaluate, read_rows, sample, summarise


class FakeLLM:
    """Hands out the given answers in order, and keeps what it was asked."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def with_structured_output(self, schema, **kwargs):
        def invoke(messages):
            self.asked.append(messages[1][1])
            answer = self.answers.pop(0)
            assert isinstance(answer, schema)
            return {"parsed": answer, "raw": SimpleNamespace(usage_metadata={"input_tokens": 10, "output_tokens": 1})}

        return SimpleNamespace(invoke=invoke)


def incident(n, opened, text, notes, outcome="permanent", ci="PAY"):
    return {"seed_id": f"INC{n}", "state": "Closed", "opened_at": f"{opened}T08:00:00+00:00", "resolved_at": f"{opened}T10:00:00+00:00",
            "closed_at": f"{opened}T12:00:00+00:00", "priority": 3, "cmdb_ci": ci, "short_description": text, "description": text,
            "outcome": outcome, "close_notes": notes}


HISTORY = [
    incident(1, "2026-07-01", "connection pool exhausted on payment service", "Restarted the pods", "workaround"),
    incident(2, "2026-07-09", "connection pool exhausted on payment service again", "Restarted the pods", "workaround"),
    incident(3, "2026-09-20", "connection pool exhausted, payments slow", "Deployed pay-auth 4.18.2 and set maximumPoolSize to 60"),
    incident(4, "2026-08-01", "certificate expired at acquirer", "Renewed the certificate"),
    incident(5, "2026-08-02", "connection pool exhausted on order service", "Raised the limit", ci="ORD"),
]
TICKET = Ticket("connection pool exhausted on payment service", "payments time out", "PAY")


@pytest.fixture
def make(settings, embedder):
    from incident_rag.pipeline import run_pipeline

    local_csv(HISTORY, settings.landing_dir / "h.csv")
    run_pipeline(settings, embedder)

    def _make(*answers):
        llm = FakeLLM(*answers)
        return Resolver(settings, IncidentStore(settings), IncidentSearch(settings, embedder), llm=llm), llm

    return _make


def diagnosis(*causes):
    return Diagnosis(reasoning="Because.", causes=[Cause(cause=c, incidents=i, why="w") for c, i in causes])


def resolution(*options, check_first=None):
    return Resolution(summary="Do this.", check_first=check_first, options=[
        Option(cause="c", permanent=True, steps=[Step(action=a, incidents=i) for a, i in steps], verify="v", replaces=None) for steps in options])


FIX = resolution([("Deploy pay-auth 4.18.2", ["INC3"]), ("Set maximumPoolSize to 60", ["inc3"])])


def test_clear_match_reads_the_newer_fix_that_was_not_named(make):
    resolver, llm = make(diagnosis(("leak", ["INC1", "INC2"])), FIX)
    r = resolver.resolve(TICKET)
    assert r.verdict == "clear_match" and not r.warnings and (r.input_tokens, r.output_tokens) == (20, 2)
    group = json.loads(llm.asked[1].split("<causes>")[1].split("</causes>")[0])[0]
    assert [i["incident_id"] for i in group["incidents"]] == ["INC2", "INC1"]  # newest first
    assert "INC3" in [i["incident_id"] for i in group["later_incidents"]]
    assert "Deploy pay-auth 4.18.2 (INC3)" in to_markdown(r) and "Permanent fix" in to_markdown(r)


def test_search_stays_in_the_application_and_leaves_out_the_ticket_itself(make):
    resolver, llm = make(diagnosis())
    r = resolver.resolve(Ticket(TICKET.summary, "", "PAY", "inc1"))
    found = [h["incident_id"] for h in r.similar]
    assert "INC5" not in found and "INC1" not in found and "INC2" in found


@pytest.mark.parametrize("given", [diagnosis(), diagnosis(("made up", ["INC999"]))])
def test_no_precedent_gives_no_steps_and_does_not_ask_for_any(make, given):
    resolver, llm = make(given)
    r = resolver.resolve(TICKET)
    assert r.verdict == "no_precedent" and r.resolution is None and len(llm.asked) == 1
    assert "No steps are given" in to_markdown(r)


def test_several_causes(make):
    both = resolution([("Deploy pay-auth 4.18.2", ["INC3"])], [("Renew the certificate", ["INC4"])], check_first="Look at the pool.")
    resolver, _ = make(diagnosis(("leak", ["INC3"]), ("certificate", ["INC4"])), both)
    r = resolver.resolve(TICKET)
    assert r.verdict == "several_causes" and "Check first" in to_markdown(r) and "Cause 2" in to_markdown(r)


def test_unsupported_steps_are_written_again_once(make):
    bad = resolution([("Deploy pay-auth 9.9.9", ["INC3"]), ("Reboot", ["INC777"]), ("Pray", [])])
    resolver, llm = make(diagnosis(("leak", ["INC3"])), bad, FIX)
    r = resolver.resolve(TICKET)
    assert not r.warnings and len(llm.asked) == 3
    assert all(x in llm.asked[2] for x in ("9.9.9, which is not in the records", "INC777, which was not", "cites no incident"))

    resolver, llm = make(diagnosis(("leak", ["INC3"])), bad, bad)
    assert len(resolver.resolve(TICKET).warnings) == 3 and len(llm.asked) == 3  # then it gives up, and says so


def test_check_ignores_number_format_and_small_numbers():
    records = {"INC1": {"close_notes": "set leakDetectionThreshold to 20000 ms"}}
    assert check(resolution([("Set leakDetectionThreshold to 20,000 ms, wait 5 min.", ["INC1"])]), records, TICKET, 1) == []
    assert check(resolution([("x", ["INC1"])]), records, TICKET, 2)  # one option for two causes


def test_empty_application_does_not_call_claude(make):
    resolver, llm = make()
    r = resolver.resolve(Ticket("anything", ci="UNKNOWN"))
    assert r.verdict == "no_precedent" and not llm.asked


# ---------------------------------------------------------------- scoring
def test_evaluation_scores_saves_and_continues(make, tmp_path):
    test = [{"seed_id": "t1", "short_description": TICKET.summary, "description": "", "cmdb_ci": "PAY"},
            {"seed_id": "t2", "short_description": "certificate", "description": "", "cmdb_ci": "PAY"}]
    base = {"family": "f", "expected": "x", "check": None}
    truth = [base | {"seed_id": "t1", "kind": "superseded", "causes": ["leak"], "relevant_history": ["INC1"], "fixes": [{"steps": ["a", "b"]}]},
             base | {"seed_id": "t2", "kind": "no_precedent", "causes": ["new"], "relevant_history": [], "fixes": []}]
    labels = [{"seed_id": f"INC{n}", "cause": c} for n, c in ((1, "leak"), (2, "leak"), (3, "leak"), (4, "cert"), (5, "other"))]
    out = tmp_path / "eval" / "run.jsonl"
    grade = Grade(steps_expected=2, steps_found=1, harmful=[], check_right=None, newer_fix=True)

    resolver, llm = make(diagnosis(("leak", ["INC1", "INC4", "INC2"])), FIX, grade)
    evaluate(resolver, test[:1], truth, labels, {}, out)
    resolver, llm = make(diagnosis(("cert", ["INC4"])), resolution([("Renew the certificate", ["INC4"])]))
    rows = {r["seed_id"]: r for r in evaluate(resolver, test, truth, labels, {}, out)}
    assert len(llm.asked) == 2  # t1 was not run again, and a ticket without an answer key is not graded
    assert rows["t1"]["verdict_right"] and rows["t1"]["causes_found"] == 1 and rows["t1"]["causes_wrong"] == []
    assert not rows["t2"]["verdict_right"] and rows["t2"]["causes_wrong"] == ["cert"]
    text = "\n".join(summarise(list(rows.values())))
    assert "1/2 (50%)" in text and "old workaround: 1/1" in text


def test_a_failed_ticket_is_reported_and_not_saved(make, tmp_path):
    resolver, _ = make()  # no answers left: every call fails
    seen = []
    test = [{"seed_id": "t1", "short_description": "pool", "description": "", "cmdb_ci": "PAY"}]
    assert evaluate(resolver, test, [{"seed_id": "t1"}], [], {}, tmp_path / "r.jsonl", seen.append) == []
    assert "error" in seen[0] and (tmp_path / "r.jsonl").read_text() == ""


def test_sample_covers_every_type():
    truth = [{"seed_id": f"{k}{n}", "kind": k, "family": f"{n % 3}"} for k in ("known", "superseded", "ambiguous", "no_precedent") for n in range(6)]
    s = sample(truth, 2)
    assert len(s) == 8 and s == sample(truth, 2) and {"known0", "known1"} <= s


# ---------------------------------------------------------------- ServiceNow
def test_fetch_ticket():
    def reply(request):
        q = request.url.params["sysparm_query"]
        rows = [{"number": "INC7", "short_description": "s", "description": "d", "cmdb_ci": "PAY"}] if "number=INC7^" in q else []
        return httpx.Response(200, json={"result": rows})

    client = ServiceNowClient("https://dev1.service-now.com", "u", "p", transport=httpx.MockTransport(reply))
    assert fetch_ticket(client, " inc7 ") == Ticket("s", "d", "PAY", "INC7")
    bare = ServiceNowClient("https://dev1.service-now.com", "u", "p", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json={"result": [{"number": "INC7", "short_description": "s"}]})))
    assert fetch_ticket(bare, "INC7").ci is None  # ServiceNow leaves out fields that the login may not read
    with pytest.raises(ServiceNowError, match="not found"):
        fetch_ticket(client, "INC8")
    with pytest.raises(ServiceNowError, match="looks like"):
        fetch_ticket(client, "INC7^ORnumberISNOTEMPTY")


def test_open_tickets_are_listed_newest_first_and_empty_fields_left_out():
    def reply(request):
        q = request.url.params["sysparm_query"]
        if q.startswith("number="):
            assert "sysparm_fields" not in request.url.params  # every field
            return httpx.Response(200, json={"result": [{"number": "INC1", "state": "New", "comments": "", "parent": None}]})
        assert q.startswith(OPEN)
        return httpx.Response(200, json={"result": [{"number": "INC1", "short_description": "old", "opened_at": "2026-11-01 00:00:00"},
                                                    {"number": "INC2", "opened_at": "2026-11-02 00:00:00"}]})

    client = ServiceNowClient("https://dev1.service-now.com", "u", "p", transport=httpx.MockTransport(reply))
    assert list(list_open(client).items()) == [("INC2", ""), ("INC1", "old")]
    assert fetch_record(client, "INC1") == {"number": "INC1", "state": "New"}


def test_stopping_starts_no_further_ticket(make, tmp_path):
    resolver, llm = make()
    test = [{"seed_id": f"t{n}", "short_description": "pool", "description": "", "cmdb_ci": "PAY"} for n in range(5)]
    seen = []
    assert evaluate(resolver, test, [{"seed_id": f"t{n}"} for n in range(5)], [], {}, tmp_path / "r.jsonl", seen.append, lambda: True) == []
    assert not seen and not llm.asked


def test_a_cut_off_result_line_is_skipped(tmp_path):
    (tmp_path / "r.jsonl").write_text('{"seed_id": "a"}\n{"seed_id": "b", "ki', encoding="utf-8")
    assert [r["seed_id"] for r in read_rows(tmp_path / "r.jsonl")] == ["a"] and read_rows(tmp_path / "none.jsonl") == []
