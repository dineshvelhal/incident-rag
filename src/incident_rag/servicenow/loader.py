"""Loads the dataset into ServiceNow: preflight, reference data, canary, full load, read-back, unload."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from incident_rag.servicenow.client import ServiceNowClient, ServiceNowError
from incident_rag.synth.schedule import CALLERS, MONITORING_USER, SUPPORT_STAFF

log = logging.getLogger(__name__)

TAG = "incident-rag-dataset-v1"  # correlation_display of every ticket we create
PREFIX = "irag-"
HISTORY_PREFIX = "irag-hist-"
STATE_CODES = {"New": "1", "Resolved": "6", "Closed": "7"}
# Close codes differ between ServiceNow releases. The first one the instance offers is used.
CLOSE_CODES = {
    "permanent": ["Solution provided", "Solved (Permanently)", "Resolved – Permanent Fix Applied"],
    "workaround": ["Workaround provided", "Solved (Work Around)", "Resolved – Workaround Applied"],
}
DATE_FIELDS = ["opened_at", "resolved_at", "closed_at"]
CI_DESCRIPTIONS = {"PAYMENTS-CORE": "Card payment processing platform", "ORDER-PORTAL": "Customer web shop and order portal"}
SERVICES = ["Payment Processing", "Online Ordering"]


class DatesNotKept(ServiceNowError):
    pass


def sn_time(iso: str | None) -> str:
    """ISO time -> the UTC format that the Table API stores as-is."""
    return datetime.fromisoformat(iso).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if iso else ""


@dataclass
class Preflight:
    instance: str
    close_codes: dict[str, str] = field(default_factory=dict)  # our outcome -> value on this instance
    email_sending: str = "unknown"
    already_loaded: int = 0
    to_create: list[str] = field(default_factory=list)  # reference records that do not exist yet
    problems: list[str] = field(default_factory=list)


def _reference_records() -> list[tuple[str, str, dict]]:
    """(table, unique query, record) for everything the tickets refer to."""
    out: list[tuple[str, str, dict]] = []
    for name, text in CI_DESCRIPTIONS.items():
        out.append(("cmdb_ci_appl", f"name={name}", {"name": name, "short_description": text}))
    for name in SERVICES:
        out.append(("cmdb_ci_service", f"name={name}", {"name": name}))
    for name in SUPPORT_STAFF:
        out.append(("sys_user_group", f"name={name}", {"name": name, "description": f"Created by {TAG}"}))
    people = [p for staff in SUPPORT_STAFF.values() for p in staff] + [p for c in CALLERS.values() for p in c] + [MONITORING_USER]
    for person in people:
        first, last = person.split(" ", 1)
        login = f"irag.{first}.{last}".lower()
        # No email address and no password: these users get no notifications and cannot log in.
        out.append(("sys_user", f"user_name={login}", {"user_name": login, "first_name": first, "last_name": last}))
    return out


class Loader:
    def __init__(self, client: ServiceNowClient, manifest: Path):
        self.client = client
        self.manifest_path = manifest
        self._refs: dict[tuple[str, str], str] = {}

    # -- checks ------------------------------------------------------------------------------------
    def preflight(self) -> Preflight:
        """Read-only. Says what the load would do and whether anything stands in its way."""
        c = self.client
        r = Preflight(instance=c.url)
        choices: dict[str, dict[str, str]] = {"close_code": {}, "state": {}, "category": {}}
        for row in c.query("sys_choice", "nameINincident,task^elementINclose_code,state,category^inactive=false", ["element", "value", "label"]):
            choices[row["element"]][row["value"]] = row["label"]
        for outcome, wanted in CLOSE_CODES.items():
            match = next((v for w in wanted for v, label in choices["close_code"].items() if w.lower() in (v.lower(), label.lower())), None)
            if match is None:
                r.problems.append(f"no close code for '{outcome}'. The instance offers: {sorted(choices['close_code'].values())}")
            else:
                r.close_codes[outcome] = match
        for name, code in STATE_CODES.items():
            if code not in choices["state"]:
                r.problems.append(f"state {code} ({name}) does not exist on the instance")
        if missing := {"software", "hardware", "network", "database", "inquiry"} - set(choices["category"]):
            r.problems.append(f"categories missing on the instance: {sorted(missing)}")
        prop = c.first("sys_properties", "name=glide.email.smtp.active", ["value"])
        r.email_sending = {"true": "on", "false": "off"}.get((prop or {}).get("value", ""), "unknown")
        r.already_loaded = len(self.loaded())
        for table, query, record in _reference_records():
            if c.first(table, query, ["sys_id"]) is None:
                r.to_create.append(f"{table}: {record.get('name') or record['user_name']}")
        for group, staff in SUPPORT_STAFF.items():
            for person in staff:
                login = f"irag.{person.replace(' ', '.')}".lower()
                if c.first("sys_user_grmember", f"group.name={group}^user.user_name={login}", ["sys_id"]) is None:
                    r.to_create.append(f"sys_user_grmember: {login} in {group}")
        return r

    def loaded(self) -> dict[str, dict]:
        """Dataset tickets that are on the instance: {correlation_id: {number, sys_id}}."""
        out: dict[str, dict] = {}
        for row in self.client.query("incident", f"correlation_idSTARTSWITH{PREFIX}^correlation_display={TAG}", ["sys_id", "number", "correlation_id"]):
            if row["correlation_id"] in out:
                raise ServiceNowError(f"{row['correlation_id']} exists twice: {out[row['correlation_id']]['number']} and {row['number']}")
            out[row["correlation_id"]] = {"number": row["number"], "sys_id": row["sys_id"]}
        return out

    # -- writing -----------------------------------------------------------------------------------
    def ensure_reference_data(self) -> None:
        for table, query, record in _reference_records():
            def find(table=table, query=query):
                return self.client.first(table, query, ["sys_id"])

            row = find() or self.client.create(table, record, find=find)
            name = record.get("name") or f"{record['first_name']} {record['last_name']}"
            self._refs[(table, name)] = row["sys_id"]
        # ServiceNow refuses a ticket whose assignee is not a member of its assignment group.
        for group, staff in SUPPORT_STAFF.items():
            for person in staff:
                link = {"group": self._refs[("sys_user_group", group)], "user": self._refs[("sys_user", person)]}

                def find(link=link):
                    return self.client.first("sys_user_grmember", f"group={link['group']}^user={link['user']}", ["sys_id"])

                if find() is None:
                    self.client.create("sys_user_grmember", link, find=find)

    def payload(self, t: dict, close_codes: dict[str, str]) -> dict:
        """The incident record for one dataset ticket. Nothing in it reveals the expected answer."""
        rec = {
            "correlation_id": t["seed_id"],
            "correlation_display": TAG,
            "state": STATE_CODES[t["state"]],
            "impact": str(t["impact"]),
            "urgency": str(t["urgency"]),
            "category": t["category"],
            "short_description": t["short_description"],
            "description": t["description"],
            "opened_at": sn_time(t["opened_at"]),
            "cmdb_ci": self._refs[("cmdb_ci_appl", t["cmdb_ci"])],
            "business_service": self._refs[("cmdb_ci_service", t["business_service"])],
            "caller_id": self._refs[("sys_user", t["caller"])],
        }
        if t["state"] != "New":
            rec |= {
                "assignment_group": self._refs[("sys_user_group", t["assignment_group"])],
                "assigned_to": self._refs[("sys_user", t["assigned_to"])],
                "resolved_at": sn_time(t["resolved_at"]),
                "closed_at": sn_time(t["closed_at"]),
                "close_code": close_codes[t["outcome"]],
                "close_notes": t["close_notes"],
                "work_notes": t["work_notes"],
            }
        return rec

    def load(self, tickets: list[dict], close_codes: dict[str, str], progress: Callable[[int, int], None] = lambda done, total: None) -> int:
        """Create the tickets that are not on the instance yet, in the given order. Returns how many were created."""
        self.ensure_reference_data()
        have = self.loaded()
        created = 0
        for n, t in enumerate(tickets, 1):
            sid = t["seed_id"]
            if sid not in have:
                rec = self.payload(t, close_codes)
                row = self.client.create("incident", rec, find=lambda sid=sid: self.client.first("incident", f"correlation_id={sid}"))
                self._record(sid, row)
                self._fix_dates(row, rec)
                created += 1
            progress(n, len(tickets))
        return created

    def _fix_dates(self, row: dict, rec: dict) -> None:
        """Business rules may overwrite the historical dates on insert. Set them again, and stop if that fails."""
        def wrong(r: dict) -> list[str]:
            return [f for f in DATE_FIELDS if r.get(f, "") != rec.get(f, "")]

        if wrong(row):
            row = self.client.update("incident", row["sys_id"], {f: rec.get(f, "") for f in wrong(row)})
            if bad := wrong(row):
                got = {f: row.get(f) for f in bad}
                raise DatesNotKept(f"{row['number']}: the instance replaced {got}. Stopped so that no more tickets get wrong dates.")

    def _record(self, seed_id: str, row: dict) -> None:
        self.manifest_path.parent.mkdir(parents=True, exist_ok=True)
        with self.manifest_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"seed_id": seed_id, "number": row["number"], "sys_id": row["sys_id"], "instance": self.client.url}) + "\n")

    def manifest(self) -> dict[str, dict]:
        if not self.manifest_path.exists():
            return {}
        rows = [json.loads(x) for x in self.manifest_path.read_text(encoding="utf-8").splitlines() if x]
        return {r["seed_id"]: r for r in rows if r["instance"] == self.client.url}

    # -- read-back and clean-up --------------------------------------------------------------------
    def verify(self, tickets: list[dict], close_codes: dict[str, str]) -> list[str]:
        """Compare every ticket on the instance with the dataset, field by field. Returns differences."""
        self.ensure_reference_data()
        fields = ["number", "priority", "correlation_id", "correlation_display", "state", "impact", "urgency", "category", "short_description", "description",
                  "opened_at", "resolved_at", "closed_at", "cmdb_ci", "business_service", "caller_id", "assignment_group", "assigned_to", "close_code", "close_notes"]
        rows = {r["correlation_id"]: r for r in self.client.query("incident", f"correlation_idSTARTSWITH{PREFIX}^correlation_display={TAG}", fields)}
        # ServiceNow works out the priority itself, and its rules differ between instances.
        rules = {(r["impact"], r["urgency"]): r["priority"] for r in self.client.query("dl_u_priority", "active=true", ["impact", "urgency", "priority"])}
        problems = []
        for t in tickets:
            row = rows.get(t["seed_id"])
            if row is None:
                problems.append(f"{t['seed_id']}: not on the instance")
                continue
            want = self.payload(t, close_codes) | {"priority": rules.get((str(t["impact"]), str(t["urgency"])), str(t["priority"]))}
            want.pop("work_notes", None)  # journal text is not returned as a plain field
            for k in ("resolved_at", "closed_at", "close_code", "close_notes"):
                want.setdefault(k, "")
            for k, v in want.items():
                if _norm(row.get(k)) != _norm(v):
                    problems.append(f"{row['number']} ({t['seed_id']}) {k}: expected {v[:80]!r}, found {(row.get(k) or '')[:80]!r}")
        return problems

    def unload(self) -> int:
        """Delete dataset tickets. Only those that are both in the manifest and tagged on the instance."""
        mine, live = self.manifest(), self.loaded()
        deleted = 0
        for sid, row in live.items():
            if sid in mine and mine[sid]["sys_id"] == row["sys_id"]:
                self.client.delete("incident", row["sys_id"])
                deleted += 1
        return deleted


def _norm(v: str | None) -> str:
    return (v or "").replace("\r\n", "\n").strip()


def canary_tickets(history: list[dict], test: list[dict]) -> list[dict]:
    """One closed, one resolved and one new ticket."""
    return [next(t for t in history if t["state"] == "Closed"), next(t for t in history if t["state"] == "Resolved"), test[0]]
