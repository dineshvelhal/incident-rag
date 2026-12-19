"""Claude writes the wording of each ticket inside fixed facts.

Tickets are written in small groups that share a cause, so the model can make them differ from one
another. Test tickets are written from symptoms only: the model is never told their cause, so it
cannot give it away. Every response is cached on disk by request hash, so a rerun costs nothing.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path

from incident_rag.synth.catalogue import Catalogue
from incident_rag.synth.schedule import Slot
from incident_rag.synth.validate import check_ticket

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
USD_PER_TOKEN = (4e-6, 20e-6)  # input, output at the standard price; batches cost half
GROUP_SIZE = 5
MAX_ATTEMPTS = 3

SYSTEM = """\
You write realistic IT incident records for a dataset used to evaluate an incident search tool. \
All companies, people and systems are invented.

Rules for every ticket:
- Use only the facts you are given. Do not add other error messages, hosts, versions, commands, causes or fixes. \
Small neutral details are fine (which team noticed, roughly how many people are affected, what the reporter was doing).
- Copy every string listed under "quote exactly" character for character.
- Make the tickets in one request clearly different from each other: different opening, length, structure, vocabulary \
and level of detail. Do not reuse sentences between them.
- Each country has its own separate deployment of the application, with the same component names. A ticket and its fix concern the given country only. Name the country once or twice, spelled exactly as given, where it reads naturally.
- Write like a busy person at work: plain English, some fragments, uneven polish. No marketing tone, no headings, no markdown.
- persona "user" is a business user or customer service agent who describes what they see and knows nothing technical. \
persona "monitoring" is an automatic alert: terse, with metric and component. persona "engineer" is technical staff.
- short_description is one line of at most 120 characters that a service desk would recognise. Do not start them all the same way.
- Never include card numbers, real company names, phone numbers or email addresses. Do not mention dates, clock times or parts of the day such as "this morning" \
unless they are part of the facts.
- Never say or hint that a ticket is invented.
"""

HISTORY_TASK = """\
These are past incidents that support has already solved.
- description: what was reported at the start. It must not reveal the cause.
- "quote exactly" text goes in the description, except for persona "user": a business user would not see it, so put it in a work note.
- work_notes: 2 to 4 separate notes by the support engineer, in order: first checks, what was found, what was done. \
Include at least one item of evidence. Where it fits, say what was ruled out and how.
- close_notes: for detail "full", state the root cause, then the fix as numbered steps in the given order, with all commands, \
setting names and values, then how it was verified. For detail "brief", 2 or 3 sentences that still name the root cause and \
the decisive action.
"""

TEST_TASK = """\
These are brand new incidents that nobody has investigated.
- description: only what the reporter can see. Do not speculate about the cause and do not suggest a fix. \
Describe the symptoms in your own words rather than copying the phrases you are given.
- Do not add technical findings of your own: do not say that a component, partner, acquirer or other system was checked, is normal, or is the one affected, unless you were told so. Do not mention recent changes or releases unless you were told so.
"""

_STR = {"type": "string"}


def _schema(history: bool) -> dict:
    props: dict = {"n": {"type": "integer"}, "short_description": _STR, "description": _STR}
    if history:
        props |= {"work_notes": {"type": "array", "items": _STR}, "close_notes": _STR}
    item = {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}
    return {"type": "object", "properties": {"tickets": {"type": "array", "items": item}}, "required": ["tickets"], "additionalProperties": False}


@dataclass
class Group:
    slots: list[Slot]
    catalogue: Catalogue
    attempt: int = 0
    feedback: str = ""

    def params(self) -> dict:
        """The Messages API request for this group."""
        s0, cat = self.slots[0], self.catalogue
        history = s0.split == "history"
        lines = [f"Application: {cat.ci}. {cat.description}", f"Components: {cat.components}", ""]
        if s0.kind == "ambiguous":
            amb = next(a for a in cat.ambiguous if a.id == s0.family)
            lines += [f"What is known: {amb.symptom}", "Keep it vague. Say that no further detail is available, and do not name internal components.", ""]
        else:
            fam, cause = cat.causes()[s0.causes[0]]
            lines += ["Symptoms (choose one or two per ticket, not always the same):", *(f"- {x}" for x in fam.symptoms), ""]
            if s0.kind == "known" and cause.clue:
                lines += [f"Also known, include it in every ticket in your own words: {cause.clue}", ""]
            if history:
                fix = next(f for f in cause.fixes if f.id == s0.fix)
                lines += [
                    f"Root cause: {cause.cause}",
                    "Evidence support can find:",
                    *(f"- {x}" for x in cause.evidence),
                    f"How to tell it apart from similar problems: {cause.distinguish}",
                    f"Fix that was applied ({fix.outcome}):",
                    *(f"{i}. {x}" for i, x in enumerate(fix.steps, 1)),
                    f"Verified by: {fix.verify}",
                    "",
                ]
        lines.append("Write these tickets:")
        for n, s in enumerate(self.slots, 1):
            detail = f"; detail: {s.detail}" if history else ""
            quote = f"; quote exactly: {json.dumps(s.must_include[0])}" if s.must_include else ""
            lines.append(f"{n}. country: {s.site}; persona: {s.persona}; priority: P{s.priority}{detail}{quote}")
        if self.feedback:
            lines += ["", "An earlier draft was rejected. Avoid these problems:", self.feedback]
        return {
            "model": MODEL,
            "max_tokens": 16000,
            "system": SYSTEM + "\n" + (HISTORY_TASK if history else TEST_TASK),
            "messages": [{"role": "user", "content": "\n".join(lines)}],
            "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": _schema(history)}},
        }

    def key(self) -> str:
        # Two groups can ask for the same thing (same cause, personas, priorities), so the ids are part of the key.
        blob = json.dumps([self.params(), [s.seed_id for s in self.slots], self.attempt], sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:40]


def make_groups(slots: list[Slot], catalogues: list[Catalogue]) -> list[Group]:
    by_ci = {c.ci: c for c in catalogues}

    def same(s: Slot) -> tuple:
        return (s.split, s.ci, s.kind, s.family, s.causes[0], s.fix or "")

    groups = []
    for _, members in groupby(sorted(slots, key=lambda s: (*same(s), s.seed_id)), key=same):
        m = list(members)
        groups += [Group(m[i : i + GROUP_SIZE], by_ci[m[0].ci]) for i in range(0, len(m), GROUP_SIZE)]
    return groups


def pilot_groups(groups: list[Group]) -> list[Group]:
    """About ten tickets that show the range: both applications, old and new fix, test tickets of three kinds."""
    want = [("history", "pay-db-pool-restart", 3), ("history", "ord-oversell-atomic", 4), ("known", "pay-jvm-gc", 2),
            ("ambiguous", "ord-amb-login", 2), ("no_precedent", "pay-clock-drift", 2)]
    out = []
    for kind, ref, size in want:
        pool = [g for g in groups if g.slots[0].kind == kind and ref in (g.slots[0].fix, g.slots[0].family)]
        out.append(min(pool, key=lambda g: abs(len(g.slots) - size)))
    return out


class CostLimit(RuntimeError):
    pass


class Writer:
    def __init__(self, cache_dir: Path, client=None, *, batch: bool = True, max_usd: float = 10.0, poll_seconds: int = 30):
        self.cache_dir = cache_dir
        self.batch = batch
        self.max_usd = max_usd
        self.poll_seconds = poll_seconds
        self._client = client
        cache_dir.mkdir(parents=True, exist_ok=True)

    @property
    def client(self):
        if self._client is None:
            import anthropic

            self._client = anthropic.Anthropic()
        return self._client

    # -- cache and cost ----------------------------------------------------------------------------
    def _path(self, g: Group) -> Path:
        return self.cache_dir / f"{g.key()}.json"

    def _store(self, g: Group, message, *, batch: bool) -> None:
        rec = {
            "stop_reason": message.stop_reason,
            "text": next((b.text for b in message.content if b.type == "text"), ""),
            "batch": batch,
            "split": g.slots[0].split,
            "tickets": len(g.slots),
            "input_tokens": message.usage.input_tokens,
            "output_tokens": message.usage.output_tokens,
        }
        self._path(g).write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")

    def records(self) -> list[dict]:
        return [json.loads(p.read_text(encoding="utf-8")) for p in self.cache_dir.glob("*.json") if p.name != "pending.json"]

    def spent(self) -> float:
        return sum(_usd(r, batch=r["batch"]) for r in self.records())

    def projected(self, groups: list[Group]) -> float | None:
        """Batch price of the groups not written yet, from tokens measured so far. None if nothing was measured."""
        recs, total = self.records(), 0.0
        for split in ("history", "test"):
            todo = sum(len(g.slots) for g in groups if g.slots[0].split == split and not self._path(g).exists())
            seen = [r for r in recs if r["split"] == split]
            if todo and not seen:
                return None
            if todo:
                total += todo * sum(_usd(r, batch=True) for r in seen) / sum(r["tickets"] for r in seen)
        return total

    # -- requests ----------------------------------------------------------------------------------
    def _request(self, groups: list[Group]) -> None:
        todo = [g for g in groups if not self._path(g).exists()]
        if not todo:
            return
        estimate = self.projected(todo) or 0.0
        if self.spent() + estimate > self.max_usd:
            raise CostLimit(f"Spent ${self.spent():.2f}, next step about ${estimate:.2f}: over the ${self.max_usd:.2f} limit.")
        if self.batch:
            self._run_batch(todo)
        else:
            with ThreadPoolExecutor(max_workers=4) as pool:
                for g, message in zip(todo, pool.map(lambda g: self.client.messages.create(**g.params()), todo)):
                    self._store(g, message, batch=False)

    def _run_batch(self, groups: list[Group]) -> None:
        by_key = {g.key(): g for g in groups}
        pending = self.cache_dir / "pending.json"
        batch_id = None
        if pending.exists():  # an interrupted run: collect the batch that was already submitted
            saved = json.loads(pending.read_text(encoding="utf-8"))
            if set(saved["keys"]) == set(by_key):
                batch_id = saved["id"]
        if batch_id is None:
            batch_id = self.client.messages.batches.create(requests=[{"custom_id": k, "params": g.params()} for k, g in by_key.items()]).id
            pending.write_text(json.dumps({"id": batch_id, "keys": list(by_key)}), encoding="utf-8")
        while (b := self.client.messages.batches.retrieve(batch_id)).processing_status != "ended":
            log.info("batch %s: %s requests still processing", batch_id, b.request_counts.processing)
            time.sleep(self.poll_seconds)
        for r in self.client.messages.batches.results(batch_id):
            if r.result.type == "succeeded":
                self._store(by_key[r.custom_id], r.result.message, batch=True)
            else:
                log.warning("batch request %s: %s", r.custom_id, r.result.type)
        pending.unlink()

    def write(self, groups: list[Group]) -> tuple[dict[str, dict], dict[str, list[str]]]:
        """Returns ({seed_id: text}, {seed_id: unresolved problems}). Rejected tickets are rewritten."""
        texts: dict[str, dict] = {}
        failed: dict[str, list[str]] = {}
        current = groups
        for attempt in range(1, MAX_ATTEMPTS + 1):
            self._request(current)
            failed, again = {}, []
            for g in current:
                if problems := self._read(g, texts):
                    failed |= problems
                    notes = "\n".join(sorted({f"- {x}" for v in problems.values() for x in v}))
                    again.append(Group([s for s in g.slots if s.seed_id in problems], g.catalogue, attempt, notes))
            if not again:
                break
            log.info("attempt %d: %d tickets rejected: %s", attempt, len(failed), failed)
            current = again
        return texts, failed

    def _read(self, g: Group, texts: dict[str, dict]) -> dict[str, list[str]]:
        p = self._path(g)
        rec = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
        if rec is None or rec["stop_reason"] != "end_turn":
            why = "no response" if rec is None else f"response ended with {rec['stop_reason']}"
            return {s.seed_id: [why] for s in g.slots}
        by_n = {t["n"]: t for t in json.loads(rec["text"])["tickets"]}
        problems = {}
        for n, s in enumerate(g.slots, 1):
            t = by_n.get(n)
            found = ["ticket missing from the response"] if t is None else check_ticket(s, t, g.catalogue)
            if found:
                problems[s.seed_id] = found
            else:
                texts[s.seed_id] = {k: v for k, v in t.items() if k != "n"}
        return problems


def _usd(rec: dict, *, batch: bool) -> float:
    cost = rec["input_tokens"] * USD_PER_TOKEN[0] + rec["output_tokens"] * USD_PER_TOKEN[1]
    return cost / 2 if batch else cost
