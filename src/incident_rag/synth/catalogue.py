"""Loads and checks the scenario catalogue in config/scenarios/*.yaml.

The catalogue is the only source of facts. Root causes, fix steps and error strings are written by
hand there, so the ground truth does not depend on what an LLM happened to generate.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from incident_rag.config import PROJECT_ROOT

SCENARIO_DIR = PROJECT_ROOT / "config" / "scenarios"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Fix(_Strict):
    id: str
    from_: date = Field(alias="from")
    until: date | None = None
    outcome: Literal["permanent", "workaround"]
    steps: list[str] = Field(min_length=3)
    verify: str


class Cause(_Strict):
    id: str
    weight: int = 1
    cause: str
    evidence: list[str] = Field(min_length=1)
    distinguish: str
    clue: str | None = None  # visible fact that separates it from causes with the same symptoms; given to test tickets
    signals: list[str] | None = None  # the family's signals that fit this cause; None = all
    leak: list[str] = Field(min_length=1)
    fixes: list[Fix] = []

    def fix_on(self, day: date) -> Fix:
        for f in self.fixes:
            if f.from_ <= day and (f.until is None or day <= f.until):
                return f
        raise ValueError(f"{self.id}: no fix covers {day}")

    @property
    def current_fix(self) -> Fix | None:
        return self.fixes[-1] if self.fixes else None


class Family(_Strict):
    id: str
    title: str
    count: int  # tickets in the history; 0 = unseen family, used for test tickets only
    category: str
    group: str
    levels: list[tuple[int, int]]  # (impact, urgency)
    peak: Literal["business", "month_end", "release", "anytime"]
    sites: list[str] | None = None  # countries it can happen in; None = any
    symptoms: list[str] = Field(min_length=2)
    signals: list[str] = Field(min_length=1)
    causes: list[Cause] = Field(min_length=1)


class Ambiguous(_Strict):
    id: str
    symptom: str
    causes: list[str] = Field(min_length=2)
    check: str
    category: str
    levels: list[tuple[int, int]]


class Catalogue(_Strict):
    ci: str
    code: str
    description: str
    business_service: str
    components: str
    families: list[Family]
    ambiguous: list[Ambiguous]

    @model_validator(mode="after")
    def _check(self):
        causes = self.causes()
        if len(causes) != sum(len(f.causes) for f in self.families):
            raise ValueError("duplicate cause id")
        for f in self.families:
            for c in f.causes:
                if bool(c.fixes) != (f.count > 0):
                    raise ValueError(f"{c.id}: families in the history need fixes, unseen families must have none")
                if hits := find_terms(" ".join(f.symptoms + f.signals), c.leak):
                    raise ValueError(f"{c.id}: symptoms or signals contain leak terms {hits}")
        for f in self.families:
            for c in f.causes:
                if len(f.causes) > 1 and not c.clue:
                    raise ValueError(f"{c.id}: shares its symptoms with another cause, so it needs a clue")
                if c.clue and (hits := find_terms(c.clue, c.leak)):
                    raise ValueError(f"{c.id}: clue contains leak terms {hits}")
                if not set(c.signals or []) <= set(f.signals):
                    raise ValueError(f"{c.id}: signals must be taken from the family")
        for a in self.ambiguous:
            for cid in a.causes:
                if cid not in causes:
                    raise ValueError(f"{a.id}: unknown cause {cid}")
                if hits := find_terms(a.symptom, causes[cid][1].leak):
                    raise ValueError(f"{a.id}: symptom contains leak terms {hits}")
        return self

    def causes(self) -> dict[str, tuple[Family, Cause]]:
        return {c.id: (f, c) for f in self.families for c in f.causes}


def find_terms(text: str, terms: list[str]) -> list[str]:
    """Terms that occur in `text` as whole words, ignoring case."""
    return [t for t in terms if re.search(rf"(?<!\w){re.escape(t)}(?!\w)", text, re.IGNORECASE)]


def load_catalogues(directory: Path = SCENARIO_DIR) -> list[Catalogue]:
    files = sorted(directory.glob("*.yaml"), reverse=True)  # payments first
    if not files:
        raise FileNotFoundError(f"No scenario files in {directory}")
    return [Catalogue.model_validate(yaml.safe_load(p.read_text(encoding="utf-8"))) for p in files]
