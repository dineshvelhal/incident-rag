"""ServiceNow client, loader and pull against an in-memory instance. Offline."""

import json
import re

import httpx
import pytest

from incident_rag.servicenow.client import ServiceNowClient, ServiceNowError
from incident_rag.servicenow.loader import DatesNotKept, Loader, sn_time
from incident_rag.servicenow.pull import pull_history, to_row
from incident_rag.synth.schedule import PRIORITY

URL = "https://dev00000.service-now.com"


def history_ticket(n: int, **changes) -> dict:
    return {
        "seed_id": f"irag-hist-{n:04d}", "state": "Closed", "opened_at": "2026-07-03T09:15:00+00:00", "resolved_at": "2026-07-03T12:00:00+00:00",
        "closed_at": "2026-07-05T12:00:00+00:00", "impact": 2, "urgency": 2, "priority": 3, "category": "software", "cmdb_ci": "PAYMENTS-CORE",
        "business_service": "Payment Processing", "assignment_group": "Payments Support", "assigned_to": "Priya Nambiar", "caller": "Hannah Osei",
        "short_description": f"Payments slow {n}", "description": "Payments are slow for all merchants.", "outcome": "permanent",
        "close_notes": "Fixed the queue.", "work_notes": "[2026-07-03 09:40 Priya Nambiar] Checked the queue.\n[2026-07-03 11:00 Priya Nambiar] Fixed it.",
    } | changes


def new_ticket(n: int) -> dict:
    empty = dict.fromkeys(["resolved_at", "closed_at", "assignment_group", "assigned_to", "outcome", "close_notes", "work_notes"])
    return history_ticket(n, seed_id=f"irag-test-{n:04d}", state="New", opened_at="2026-11-04T10:00:00+00:00", **empty)


class FakeInstance:
    """Enough of the Table API for the loader: simple encoded queries, create, update, delete."""

    def __init__(self, close_codes=("Solution provided", "Workaround provided")):
        self.tables: dict[str, dict[str, dict]] = {"sys_choice": {}, "sys_properties": {"p": {"name": "glide.email.smtp.active", "value": "false"}}}
        choices = [("close_code", c, c) for c in close_codes] + [("state", v, v) for v in ("1", "2", "6", "7")]
        choices += [("category", c, c) for c in ("software", "hardware", "network", "database", "inquiry")]
        for i, (e, v, label) in enumerate(choices):
            self.tables["sys_choice"][str(i)] = {"element": e, "value": v, "label": label}
        self.stamp_on_insert = self.stamp_on_update = False  # business rules that overwrite dates
        self.fail_next_posts: list[str] = []  # "timeout_after_save" or "429"
        self.posts = 0

    def __call__(self, req: httpx.Request) -> httpx.Response:
        parts = req.url.path.split("/")
        table, sys_id = self.tables.setdefault(parts[4], {}), parts[5] if len(parts) > 5 else None
        if req.method == "GET":
            return httpx.Response(200, json={"result": self._query(table, req.url.params)})
        if req.method == "DELETE":
            del table[sys_id]
            return httpx.Response(204)
        body = json.loads(req.content)
        if req.method == "PATCH":
            table[sys_id].update(body)
            if self.stamp_on_update:
                table[sys_id]["opened_at"] = "2026-12-19 10:00:00"
            return httpx.Response(200, json={"result": table[sys_id]})
        fail = self.fail_next_posts.pop(0) if self.fail_next_posts else None
        if fail == "429":
            return httpx.Response(429, headers={"Retry-After": "7"})
        if parts[4] == "incident" and body.get("assigned_to"):  # standard rule "Abort changes on group"
            link = (body["assignment_group"], body["assigned_to"])
            if link not in {(m["group"], m["user"]) for m in self.tables.get("sys_user_grmember", {}).values()}:
                return httpx.Response(403, json={"error": {"message": "Operation Failed", "detail": "aborted by Business Rule"}})
        self.posts += 1
        sid = f"id{sum(len(t) for t in self.tables.values())}"
        row = body | {"sys_id": sid}
        if parts[4] == "incident":
            row |= {"number": f"INC{len(table) + 1:07d}", "sys_updated_on": "2026-12-19 10:00:00", "priority": str(PRIORITY[(int(body["impact"]), int(body["urgency"]))])}
            if self.stamp_on_insert:
                row["opened_at"] = "2026-12-19 10:00:00"
        table[sid] = row
        if fail == "timeout_after_save":
            raise httpx.ReadTimeout("slow", request=req)
        return httpx.Response(201, json={"result": row})

    def _query(self, table, params):
        rows = list(table.values())
        for cond in params["sysparm_query"].split("^"):
            if cond.startswith(("ORDERBY", "nameIN", "elementIN", "inactive=")):
                continue
            f, op, v = re.match(r"([a-z_.]+?)(STARTSWITH|IN|=)(.*)", cond).groups()
            if "." in f:  # group.name, user.user_name
                ref, f2 = f.split(".")
                other = self.tables.get({"group": "sys_user_group", "user": "sys_user"}[ref], {})
                rows = [r for r in rows if other.get(r.get(ref), {}).get(f2) == v]
                continue
            rows = [r for r in rows if (r.get(f, "").startswith(v) if op == "STARTSWITH" else r.get(f) in v.split(",") if op == "IN" else r.get(f) == v)]
        start = int(params["sysparm_offset"])
        rows = rows[start : start + int(params["sysparm_limit"])]
        if params["sysparm_display_value"] != "all":
            return rows
        return [{f: {"value": r.get(f, ""), "display_value": self._display(f, r.get(f, ""))} for f in params["sysparm_fields"].split(",")} for r in rows]

    def _display(self, field, v):
        if field == "work_notes" and v:
            return f"2026-12-19 10:00:00 - System Administrator (Work notes)\n{v}\n\n"
        for t in ("cmdb_ci_appl", "cmdb_ci_service", "sys_user_group", "sys_user"):
            if v in self.tables.get(t, {}):
                r = self.tables[t][v]
                return r.get("name") or f"{r['first_name']} {r['last_name']}"
        return v


@pytest.fixture
def instance():
    return FakeInstance()


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def client(instance, sleeps):
    return ServiceNowClient(URL, "u", "p", transport=httpx.MockTransport(instance), sleep=sleeps.append)


@pytest.fixture
def loader(client, tmp_path):
    return Loader(client, tmp_path / "manifest.jsonl")


@pytest.mark.parametrize("url", ["http://dev1.service-now.com", "https://evil.example", "https://service-now.com.evil.example", "https://x@dev1.service-now.com"])
def test_password_is_only_sent_to_an_instance_over_tls(url):
    with pytest.raises(ServiceNowError):
        ServiceNowClient(url, "u", "p")


def test_preflight_reads_only_and_maps_close_codes(loader, instance):
    r = loader.preflight()
    assert r.close_codes == {"permanent": "Solution provided", "workaround": "Workaround provided"}
    assert (r.email_sending, r.already_loaded, r.problems) == ("off", 0, [])
    assert len(r.to_create) == 2 + 2 + 5 + 15 + 10  # the last ten put the support staff in their groups
    assert instance.posts == 0


def test_preflight_handles_older_codes_and_reports_missing_ones(tmp_path):
    def run(codes):
        c = ServiceNowClient(URL, "u", "p", transport=httpx.MockTransport(FakeInstance(codes)))
        return Loader(c, tmp_path / "m").preflight()

    assert run(["Solved (Permanently)", "Solved (Work Around)"]).close_codes["workaround"] == "Solved (Work Around)"
    newer = run(["Resolved – Permanent Fix Applied", "Workaround provided"]).close_codes
    assert newer == {"permanent": "Resolved – Permanent Fix Applied", "workaround": "Workaround provided"}
    assert "no close code" in run(["Other"]).problems[0]


def test_load_is_repeatable_and_verifies(loader, instance):
    codes = loader.preflight().close_codes
    tickets = [history_ticket(1), history_ticket(2, state="Resolved", closed_at=None), new_ticket(1)]
    assert loader.load(tickets, codes) == 3
    assert loader.load(tickets, codes) == 0
    assert len(instance.tables["sys_user_grmember"]) == 10 and loader.preflight().to_create == []
    assert loader.verify(tickets, codes) == []
    assert set(loader.manifest()) == {t["seed_id"] for t in tickets}
    row = next(r for r in instance.tables["incident"].values() if r["correlation_id"] == "irag-test-0001")
    assert row["state"] == "1" and not any(k in row for k in ("close_notes", "work_notes", "resolved_at"))
    row["category"] = "network"
    assert "category" in loader.verify(tickets, codes)[0]


def test_priority_is_compared_with_the_rules_of_the_instance(loader, instance):
    codes = loader.preflight().close_codes
    ticket = history_ticket(1)
    loader.load([ticket], codes)
    row = next(iter(instance.tables["incident"].values()))
    row["priority"] = "4"
    assert "priority" in loader.verify([ticket], codes)[0]
    rule = {"impact": str(ticket["impact"]), "urgency": str(ticket["urgency"]), "priority": "4", "active": "true"}
    instance.tables["dl_u_priority"] = {"r": rule}
    assert loader.verify([ticket], codes) == []


def test_timeout_after_the_record_was_saved_does_not_duplicate(loader, instance):
    codes = loader.preflight().close_codes
    loader.ensure_reference_data()
    instance.fail_next_posts = ["timeout_after_save"]
    loader.load([history_ticket(1)], codes)
    assert len(instance.tables["incident"]) == 1


def test_rate_limit_waits_as_told(loader, instance, sleeps):
    codes = loader.preflight().close_codes
    loader.ensure_reference_data()
    instance.fail_next_posts = ["429"]
    loader.load([history_ticket(1)], codes)
    assert sleeps == [7] and len(instance.tables["incident"]) == 1


def test_overwritten_dates_are_repaired_or_stop_the_load(loader, instance):
    codes = loader.preflight().close_codes
    instance.stamp_on_insert = True
    loader.load([history_ticket(1)], codes)
    assert loader.verify([history_ticket(1)], codes) == []

    instance.stamp_on_update = True
    with pytest.raises(DatesNotKept):
        loader.load([history_ticket(2), history_ticket(3)], codes)
    assert len(instance.tables["incident"]) == 2  # the third ticket was never sent


def test_hibernating_instance_gives_a_clear_message():
    c = ServiceNowClient(URL, "u", "p", transport=httpx.MockTransport(lambda r: httpx.Response(200, html="<html>Hibernating</html>")))
    with pytest.raises(ServiceNowError, match="hibernating"):
        list(c.query("incident"))


def test_unload_leaves_other_tickets_alone(loader, instance):
    loader.load([history_ticket(1), history_ticket(2)], loader.preflight().close_codes)
    instance.tables["incident"]["other"] = {"sys_id": "other", "number": "INC1", "correlation_id": ""}
    # Tagged like ours, but not created from this machine
    instance.tables["incident"]["foreign"] = {"sys_id": "foreign", "number": "INC2", "correlation_id": "irag-hist-0099", "correlation_display": "incident-rag-dataset-v1"}
    assert loader.unload() == 2
    assert set(instance.tables["incident"]) == {"other", "foreign"}


def test_pull_brings_history_only_into_silver(loader, client, settings):
    from deltalake import DeltaTable

    from incident_rag.lake.ingest import ingest
    from incident_rag.sources.servicenow_csv import convert_landing

    loader.load([history_ticket(1), history_ticket(2, state="Resolved", closed_at=None), new_ticket(1)], loader.preflight().close_codes)
    settings.source_timezone = "Asia/Kolkata"  # API dates are UTC and must not be shifted
    _, n = pull_history(client, settings)
    assert n == 2
    convert_landing(settings)
    ingest(settings)
    df = DeltaTable(str(settings.silver_path)).to_pandas(engine="datafusion").sort_values("short_description").reset_index(drop=True)
    assert list(df["state"]) == ["Closed", "Resolved"]
    assert df.loc[0, "opened_at"].isoformat() == "2026-07-03T09:15:00+00:00"
    assert (df.loc[0, "cmdb_ci"], df.loc[0, "priority"], df.loc[0, "assigned_to"]) == ("PAYMENTS-CORE", "P3", "Priya Nambiar")
    assert "System Administrator" not in df.loc[0, "work_notes"] and df.loc[0, "work_notes"].startswith("[2026-07-03 09:40")


def test_empty_dates_and_notes_stay_empty():
    rec = {f: {"value": "", "display_value": ""} for f in (
        "number opened_at resolved_at closed_at sys_updated_on priority impact urgency state category subcategory cmdb_ci business_service "
        "assignment_group assigned_to caller_id short_description description close_code close_notes work_notes").split()}
    assert set(to_row(rec).values()) == {""}
    assert sn_time(None) == ""
