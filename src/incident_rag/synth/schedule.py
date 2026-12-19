"""Decides everything about each ticket except its wording: problem, dates, priority, people.

Deterministic for a given seed. Ticket ids are assigned in date order, so they say nothing about
the underlying problem.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from incident_rag.synth.catalogue import Catalogue, Cause, Family

SEED = 20260701
HISTORY_START, HISTORY_END = date(2026, 7, 1), date(2026, 10, 31)
TEST_START, TEST_END = date(2026, 11, 1), date(2026, 11, 30)
N_RESOLVED_NOT_CLOSED = 40
TESTS_PER_CI = {"known": 30, "ambiguous": 8, "superseded": 4, "no_precedent": 8}

# ServiceNow's default priority matrix (impact, urgency) -> priority
PRIORITY = {(1, 1): 1, (1, 2): 2, (2, 1): 2, (1, 3): 3, (2, 2): 3, (3, 1): 3, (2, 3): 4, (3, 2): 4, (3, 3): 5}
HOURS_TO_RESOLVE = {1: (1, 5), 2: (2, 12), 3: (5, 48), 4: (20, 96), 5: (40, 140)}

SUPPORT_STAFF = {
    "Payments Support": ["Priya Nambiar", "Tomas Lindqvist"],
    "Order Portal Support": ["Elena Marchetti", "Kofi Asante"],
    "Integration Support": ["Yuki Tanabe", "Rafael Dominguez"],
    "Platform Operations": ["Ingrid Solheim", "Marcus Bellweather"],
    "Database Operations": ["Anjali Deshpande", "Piotr Zielinski"],
}
CALLERS = {
    "PAYMENTS-CORE": ["Hannah Osei", "Lucas Ferreira"],
    "ORDER-PORTAL": ["Mei Castellano", "Daniel Okafor"],
}
MONITORING_USER = "Monitoring Alerts"
# Each country runs its own copy of both applications. A permanent fix in one country therefore does not
# stop the same problem from appearing in another, which is why solved problems can come back.
SITES = ["United Kingdom", "Germany", "France", "Spain", "Italy", "Netherlands", "Sweden", "Poland", "Belgium", "Austria",
         "Ireland", "Portugal", "Denmark", "Norway", "Finland", "Switzerland"]


@dataclass
class Slot:
    split: str  # history | test
    kind: str  # history | known | ambiguous | superseded | no_precedent
    ci: str
    family: str
    causes: list[str]
    fix: str | None
    opened_at: datetime
    impact: int
    urgency: int
    category: str
    persona: str  # user | monitoring | engineer
    detail: str  # full | brief
    caller: str
    site: str = ""
    group: str | None = None
    assignee: str | None = None
    resolved_at: datetime | None = None
    closed_at: datetime | None = None
    state: str = "New"
    must_include: list[str] = field(default_factory=list)
    seed_id: str = ""

    @property
    def priority(self) -> int:
        return PRIORITY[(self.impact, self.urgency)]


def _is_release_day(d: date) -> bool:
    """Releases go out every second Wednesday; problems show up that day and the next."""
    return (d - date(2026, 7, 8)).days % 14 in (0, 1)


def _day_weight(d: date, peak: str) -> float:
    if peak == "anytime":
        return 1.0
    w = 1.0 if d.weekday() >= 5 else 3.0
    if peak == "month_end" and (d.day >= 28 or d.day <= 3):
        return w * 6
    if peak == "release" and _is_release_day(d):
        return w * 7
    return w


def _pick_opened(rng: random.Random, first: date, last: date, peak: str, family: str) -> datetime:
    days = [first + timedelta(n) for n in range((last - first).days + 1)]
    day = rng.choices(days, [_day_weight(d, peak) for d in days])[0]
    if family == "pay-settle-fail":  # an overnight job
        hour = rng.choice([2, 2, 3, 5, 7, 8])
    elif peak == "anytime":
        hour = rng.randrange(24)
    else:
        hour = rng.choices(range(24), [1] * 7 + [4, 8, 10, 10, 9, 8, 9, 9, 8, 7, 6, 5, 4, 3, 2, 1, 1])[0]
    return datetime(day.year, day.month, day.day, hour, rng.randrange(60), rng.randrange(60), tzinfo=timezone.utc)


def office_hours(t: datetime) -> datetime:
    """Moves a time outside 08:00-18:00 to the next morning."""
    if 8 <= t.hour < 18:
        return t
    day = t if t.hour < 8 else t + timedelta(days=1)
    return day.replace(hour=8, minute=10 + t.minute // 2)


def _base(rng: random.Random, cat: Catalogue, category: str, levels: list[tuple[int, int]]) -> dict:
    # Lower priorities are more common than critical ones.
    impact, urgency = rng.choices(levels, [PRIORITY[lv] ** 1.5 for lv in levels])[0]
    persona = rng.choices(["user", "monitoring", "engineer"], [45, 30, 25])[0]
    caller = MONITORING_USER if persona == "monitoring" else rng.choice(CALLERS[cat.ci])
    return {"impact": impact, "urgency": urgency, "persona": persona, "caller": caller, "category": category, "ci": cat.ci}


def _signal(rng: random.Random, fam: Family, cause: Cause) -> str:
    pick = rng.choice(fam.signals)
    return pick if not cause.signals or pick in cause.signals else cause.signals[0]


def _split_by_weight(n: int, causes: list[Cause]) -> list[Cause]:
    total = sum(c.weight for c in causes)
    out = [c for c in causes for _ in range(n * c.weight // total)]
    return out + [causes[i % len(causes)] for i in range(n - len(out))]


def _history(rng: random.Random, cat: Catalogue) -> list[Slot]:
    slots = []
    for fam in cat.families:
        for i, cause in enumerate(_split_by_weight(fam.count, fam.causes)):
            base = _base(rng, cat, fam.category, fam.levels)
            lo, hi = HOURS_TO_RESOLVE[PRIORITY[(base["impact"], base["urgency"])]]
            while True:
                opened = _pick_opened(rng, HISTORY_START, HISTORY_END, fam.peak, fam.id)
                resolved = opened + timedelta(minutes=round(60 * (lo + (hi - lo) * rng.betavariate(1.6, 3))))
                if PRIORITY[(base["impact"], base["urgency"])] >= 3:
                    resolved = office_hours(resolved)
                if resolved < datetime(2026, 10, 31, 20, tzinfo=timezone.utc):
                    break
            slots.append(
                Slot(
                    split="history", kind="history", family=fam.id, causes=[cause.id], fix=cause.fix_on(opened.date()).id,
                    opened_at=opened, resolved_at=resolved, state="Closed", detail="brief" if i % 4 == 3 else "full",
                    group=fam.group, assignee=rng.choice(SUPPORT_STAFF[fam.group]),
                    must_include=[_signal(rng, fam, cause)], **base,
                )
            )
    return slots


def _test(rng: random.Random, cat: Catalogue) -> list[Slot]:
    seen = sorted((f for f in cat.families if f.count), key=lambda f: -f.count)
    unseen = [f for f in cat.families if not f.count]
    by_cause = cat.causes()
    slots: list[Slot] = []

    def add(kind: str, fam: Family, causes: list[str], *, signal: bool, name: str | None = None, category: str | None = None, levels=None) -> None:
        base = _base(rng, cat, category or fam.category, levels or fam.levels)
        opened = _pick_opened(rng, TEST_START, TEST_END, fam.peak, fam.id)
        slots.append(
            Slot(split="test", kind=kind, family=name or fam.id, causes=causes, fix=None, opened_at=opened, detail="full",
                 must_include=[_signal(rng, fam, by_cause[causes[0]][1])] if signal and base["persona"] != "user" else [], **base)
        )

        if kind == "known" and by_cause[causes[0]][1].clue and base["persona"] == "user":
            slots[-1].persona = "engineer"  # a business user could not see the clue

    # Known problems: 3 tickets for each of the 4 frequent families, 2 for medium, 1 for rare.
    # Error text is quoted in some tickets only, because it makes the match much easier, and never by business users.
    for rank, fam in enumerate(seen):
        for i in range(3 if rank < 4 else 2 if rank < 10 else 1):
            add("known", fam, [fam.causes[i % len(fam.causes)].id], signal=rng.random() < 0.6)
    for fam in seen:
        for cause in fam.causes:
            if len(cause.fixes) > 1:
                for _ in range(2):
                    add("superseded", fam, [cause.id], signal=rng.random() < 0.6)
    for amb in cat.ambiguous:
        for _ in range(2):
            add("ambiguous", by_cause[amb.causes[0]][0], list(amb.causes), signal=False, name=amb.id, category=amb.category, levels=amb.levels)
    for fam in unseen:
        for i in range(2):
            add("no_precedent", fam, [fam.causes[0].id], signal=i == 0)
    return slots


def build_schedule(catalogues: list[Catalogue], seed: int = SEED) -> list[Slot]:
    rng = random.Random(seed)
    history = sorted((s for c in catalogues for s in _history(rng, c)), key=lambda s: s.opened_at)
    test = sorted((s for c in catalogues for s in _test(rng, c)), key=lambda s: s.opened_at)

    families = {f.id: f for c in catalogues for f in c.families}
    turn: dict[tuple, int] = {}
    for s in history:  # in date order, so that one fix visits every country before any country sees it again
        sites = families[s.family].sites or SITES
        n = turn[(s.causes[0], s.fix)] = turn.get((s.causes[0], s.fix), rng.randrange(len(sites))) + 1
        s.site = sites[n % len(sites)]
    for s in test:
        s.site = rng.choice(families[s.family].sites or SITES if s.family in families else SITES)

    # The most recently resolved tickets are still waiting for automatic closure.
    still_resolved = set(sorted(range(len(history)), key=lambda i: history[i].resolved_at)[-N_RESOLVED_NOT_CLOSED:])
    limit = datetime(2026, 10, 31, 23, 30, tzinfo=timezone.utc)
    for i, s in enumerate(history):
        if i in still_resolved:
            s.state = "Resolved"
        else:
            s.closed_at = min(s.resolved_at + timedelta(minutes=rng.randrange(24 * 60, 5 * 24 * 60)), limit)
    for prefix, split in (("hist", history), ("test", test)):
        for n, s in enumerate(split, 1):
            s.seed_id = f"irag-{prefix}-{n:04d}"
    return history + test
