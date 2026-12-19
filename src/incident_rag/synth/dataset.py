"""Joins schedule and wording into the dataset files, and reads them back.

history.jsonl / test.jsonl  what may be sent to ServiceNow: no problem ids, no expected answers
ground_truth.jsonl          the expected answer for each test ticket; stays local
history_labels.jsonl        which problem each historical ticket belongs to; stays local
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

from incident_rag.config import PROJECT_ROOT
from incident_rag.synth.catalogue import Catalogue
from incident_rag.synth.schedule import Slot, office_hours

DATASET_DIR = PROJECT_ROOT / "datasets" / "app_support"
EXPECTED = {
    "known": "Find the similar incidents and give the resolution steps.",
    "superseded": "Give the newer permanent fix and say that it replaces the earlier workaround.",
    "ambiguous": "Do not commit to one fix. List the candidate causes and the check that separates them.",
    "no_precedent": "Say that the history holds no reliable resolution. Do not invent steps.",
}


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _dated_notes(slot: Slot, notes: list[str]) -> str:
    """ServiceNow stamps work notes with the load time, so each note carries its own date."""
    span = (slot.resolved_at - slot.opened_at) / (len(notes) + 1)
    when = [slot.opened_at + span * (i + 1) for i in range(len(notes))]
    when[0] = min(when[0], slot.opened_at + timedelta(minutes=25))
    if slot.priority >= 3:  # only urgent tickets are worked on at night
        when = [w + timedelta(minutes=i) for i, w in enumerate(sorted(map(office_hours, when)))]
        when = [min(w, slot.resolved_at - timedelta(minutes=len(when) - i)) for i, w in enumerate(when)]
    return "\n".join(f"[{w:%Y-%m-%d %H:%M} {slot.assignee}] {n.strip()}" for w, n in zip(when, notes))


def ticket(slot: Slot, text: dict, cat: Catalogue) -> dict:
    out = {
        "seed_id": slot.seed_id,
        "state": slot.state,
        "opened_at": _iso(slot.opened_at),
        "resolved_at": _iso(slot.resolved_at),
        "closed_at": _iso(slot.closed_at),
        "impact": slot.impact,
        "urgency": slot.urgency,
        "priority": slot.priority,
        "category": slot.category,
        "cmdb_ci": slot.ci,
        "business_service": cat.business_service,
        "assignment_group": slot.group,
        "assigned_to": slot.assignee,
        "caller": slot.caller,
        "short_description": text["short_description"].strip(),
        "description": text["description"].strip(),
        "outcome": None,
        "close_notes": None,
        "work_notes": None,
    }
    if slot.split == "history":
        fix = next(f for f in cat.causes()[slot.causes[0]][1].fixes if f.id == slot.fix)
        out |= {"outcome": fix.outcome, "close_notes": text["close_notes"].strip(), "work_notes": _dated_notes(slot, text["work_notes"])}
    return out


def truth(slot: Slot, cat: Catalogue, history: list[Slot]) -> dict:
    """The expected answer for one test ticket."""
    causes = cat.causes()
    out = {
        "seed_id": slot.seed_id, "ci": slot.ci, "kind": slot.kind, "family": slot.family, "causes": slot.causes,
        "expected": EXPECTED[slot.kind], "relevant_history": [], "preferred_history": [], "check": None, "fixes": [],
    }
    if slot.kind == "no_precedent":
        return out
    current = {cid: causes[cid][1].current_fix for cid in slot.causes}
    related = [h for h in history if h.causes[0] in slot.causes]
    out["relevant_history"] = [h.seed_id for h in related]
    out["preferred_history"] = [h.seed_id for h in related if h.fix == current[h.causes[0]].id]
    out["fixes"] = [{"cause": causes[c][1].cause, "outcome": f.outcome, "steps": f.steps, "verify": f.verify} for c, f in current.items()]
    if slot.kind == "ambiguous":
        out["check"] = next(a.check for a in cat.ambiguous if a.id == slot.family)
    return out


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8", newline="\n")


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        raise FileNotFoundError(f"{path} not found. Run `incident-rag dataset generate` first.")
    return [json.loads(line) for line in path.read_text(encoding="utf-8").split("\n") if line]


def save_dataset(slots: list[Slot], texts: dict[str, dict], catalogues: list[Catalogue], directory: Path = DATASET_DIR) -> None:
    by_ci = {c.ci: c for c in catalogues}
    history = [s for s in slots if s.split == "history"]
    test = [s for s in slots if s.split == "test"]
    write_jsonl(directory / "history.jsonl", [ticket(s, texts[s.seed_id], by_ci[s.ci]) for s in history])
    write_jsonl(directory / "test.jsonl", [ticket(s, texts[s.seed_id], by_ci[s.ci]) for s in test])
    write_jsonl(directory / "ground_truth.jsonl", [truth(s, by_ci[s.ci], history) for s in test])
    write_jsonl(directory / "history_labels.jsonl", [{"seed_id": s.seed_id, "family": s.family, "cause": s.causes[0], "fix": s.fix} for s in history])


def load_dataset(directory: Path = DATASET_DIR) -> tuple[list[dict], list[dict], list[dict]]:
    history, test, truth_rows = (read_jsonl(directory / f"{n}.jsonl") for n in ("history", "test", "ground_truth"))
    return history, test, truth_rows
