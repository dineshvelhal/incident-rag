"""Checks on generated tickets, one at a time (used to trigger a rewrite) and as a whole set."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime

from incident_rag.synth.catalogue import Catalogue, Fix, find_terms
from incident_rag.synth.schedule import TESTS_PER_CI, Slot

_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@(?:[\w-]+\.)+[\w-]+")
# Identifiers in a fix step: setting names, commands, versions, object names, numbers of 2+ digits.
_IDENT = re.compile(r"[A-Za-z0-9]+(?:[._/-][A-Za-z0-9]+)+|\b[A-Z][A-Z0-9]{2,}\b|\b[a-z]+[A-Z]\w+|\b\d{2,}\b")
SYNTH_WORDS = ["synthetic ticket", "test ticket", "fictional", "as an AI"]


def key_terms(fix: Fix) -> list[str]:
    return sorted({m.group(0) for step in fix.steps for m in _IDENT.finditer(step)})


def _squash(s: str) -> str:
    return re.sub(r"\s+", " ", s).lower()


def check_ticket(slot: Slot, text: dict, catalogue: Catalogue) -> list[str]:
    """Problems with one written ticket; empty means it is fine."""
    problems: list[str] = []
    everything = "\n".join([text["short_description"], text["description"], text.get("close_notes") or "", *text.get("work_notes", [])])

    if not 10 <= len(text["short_description"]) <= 160:
        problems.append("short_description must be 10 to 160 characters")
    if not 40 <= len(text["description"]) <= 3500:
        problems.append("description must be 40 to 3500 characters")
    if len(text.get("close_notes") or "") > 3500:
        problems.append("close_notes must be under 3500 characters")
    for s in slot.must_include:
        if _squash(s) not in _squash(everything):
            problems.append(f"missing the exact text: {s}")
    if _CARD.search(everything):
        problems.append("contains a long digit sequence that looks like a card number")
    for m in _EMAIL.finditer(everything):
        if not m.group(0).endswith(".example"):
            problems.append("contains an email address")
    if hits := find_terms(everything, SYNTH_WORDS):
        problems.append(f"mentions that it is not a real ticket: {hits}")

    if slot.split == "history" and slot.site not in everything:
        problems.append(f"does not name the country: {slot.site}")

    causes = catalogue.causes()
    if slot.split == "history":
        cause = causes[slot.causes[0]][1]
        fix = next(f for f in cause.fixes if f.id == slot.fix)
        notes = text.get("close_notes") or ""
        if len(notes) < 60:
            problems.append("close_notes are too short")
        if not text.get("work_notes"):
            problems.append("work_notes are missing")
        terms = key_terms(fix)
        missing = [t for t in terms if t.lower() not in notes.lower()]
        need = 0.6 if slot.detail == "full" else 0.2
        if len(terms) - len(missing) < need * len(terms):
            problems.append(f"close_notes must name more of the fix details: {missing}")
        for later in cause.fixes:
            if later.from_ > fix.from_:
                versions = [t for t in key_terms(later) if re.fullmatch(r"\d+\.\d+\.\d+", t)]
                if hits := find_terms(everything, versions):
                    problems.append(f"mentions a release that did not exist yet: {hits}")
    else:
        if text.get("close_notes") or text.get("work_notes"):
            problems.append("a new ticket cannot have closure or work notes")
        for cid in slot.causes:
            if hits := find_terms(everything, causes[cid][1].leak):
                problems.append(f"gives too much away, do not use the words: {hits}")
    return problems


def _shingles(s: str) -> set[str]:
    words = re.findall(r"\w+", s.lower())
    return {" ".join(words[i : i + 4]) for i in range(max(1, len(words) - 3))}


def near_duplicates(tickets: list[dict], threshold: float = 0.7) -> list[tuple[str, str, float]]:
    """Pairs whose descriptions share most of their four-word sequences. Automated alerts of one type
    are alike in real life, so some overlap is expected."""
    sh = [(t["seed_id"], _shingles(t["description"])) for t in tickets]
    out = []
    for i, (a, sa) in enumerate(sh):
        for b, sb in sh[i + 1 :]:
            j = len(sa & sb) / len(sa | sb)
            if j >= threshold:
                out.append((a, b, round(j, 2)))
    return out


def validate_dataset(history: list[dict], test: list[dict], truth: list[dict]) -> list[str]:
    """Whole-set checks on the files that will be loaded. Returns problems."""
    p: list[str] = []

    def expect(name: str, got, want) -> None:
        if got != want:
            p.append(f"{name}: expected {want}, got {got}")

    expect("history count", len(history), 400)
    expect("test count", len(test), 100)
    expect("history per CI", dict(Counter(t["cmdb_ci"] for t in history)), {"PAYMENTS-CORE": 200, "ORDER-PORTAL": 200})
    expect("test per CI", dict(Counter(t["cmdb_ci"] for t in test)), {"PAYMENTS-CORE": 50, "ORDER-PORTAL": 50})
    expect("test mix", dict(Counter(t["kind"] for t in truth)), {k: 2 * v for k, v in TESTS_PER_CI.items()})
    ids = [t["seed_id"] for t in history + test]
    expect("number of different ids", len(set(ids)), len(ids))
    if {t["seed_id"] for t in truth} != {t["seed_id"] for t in test}:
        p.append("ground truth does not cover exactly the test tickets")

    for t in history:
        opened, resolved = datetime.fromisoformat(t["opened_at"]), datetime.fromisoformat(t["resolved_at"])
        closed = datetime.fromisoformat(t["closed_at"]) if t["closed_at"] else None
        if not (opened < resolved and (closed is None or resolved <= closed)):
            p.append(f"{t['seed_id']}: dates out of order")
        if t["opened_at"] < "2026-07-01" or max(t["resolved_at"], t["closed_at"] or "") >= "2026-11-01":
            p.append(f"{t['seed_id']}: date outside the history window")
        if (t["state"], closed is not None) not in {("Closed", True), ("Resolved", False)}:
            p.append(f"{t['seed_id']}: state {t['state']} does not fit closed_at")
        if not t["close_notes"] or t["outcome"] not in ("permanent", "workaround"):
            p.append(f"{t['seed_id']}: closure details missing")
    for t in test:
        if t["state"] != "New" or any(t.get(k) for k in ("resolved_at", "closed_at", "close_notes", "work_notes", "outcome")):
            p.append(f"{t['seed_id']}: a test ticket must be New with no closure details")
        if not "2026-11-01" <= t["opened_at"] < "2026-12-01":
            p.append(f"{t['seed_id']}: opened outside November 2026")
    known = {t["seed_id"] for t in history}
    for t in truth:
        if bool(t["relevant_history"]) == (t["kind"] == "no_precedent") or not set(t["relevant_history"]) <= known:
            p.append(f"{t['seed_id']}: relevant_history is wrong for kind {t['kind']}")
    p += [f"near-duplicate descriptions: {a} and {b} ({j})" for a, b, j in near_duplicates(history + test)]
    return p
