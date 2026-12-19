"""How well does the existing search find the right history for each test ticket? No LLM involved."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from statistics import mean

import pandas as pd

from incident_rag.config import Settings
from incident_rag.rag.retriever import IncidentSearch, SearchFilters


def local_csv(history: list[dict], path: Path) -> Path:
    """The history as a CSV export with dataset ids as incident numbers, to measure without ServiceNow."""
    codes = {"permanent": "Solution provided", "workaround": "Workaround provided"}
    rows = [{("number" if k == "seed_id" else k): v for k, v in t.items() if k != "outcome"} | {"close_code": codes[t["outcome"]]} for t in history]
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False, encoding="utf-8-sig")
    return path


def run_baseline(search: IncidentSearch, test: list[dict], truth: list[dict], to_seed: dict[str, str] | None = None, k: int = 5) -> list[dict]:
    """One row per test ticket. `to_seed` maps incident numbers to dataset ids when the data came from ServiceNow."""
    expected = {t["seed_id"]: t for t in truth}
    rows = []
    for t in test:
        want = expected[t["seed_id"]]
        relevant = set(want["relevant_history"])
        hits = search.search(f"{t['short_description']}\n{t['description']}", SearchFilters(ci=t["cmdb_ci"]), k)
        ids = [(to_seed or {}).get(h.incident_id, h.incident_id) for h in hits]
        good = [i in relevant for i in ids]
        rows.append({
            "seed_id": t["seed_id"],
            "kind": want["kind"],
            "hit": any(good),
            # Recall, capped at k because some problems have far more than k relevant tickets.
            "recall": sum(good) / min(k, len(relevant)) if relevant else None,
            "rr": next((1 / (n + 1) for n, g in enumerate(good) if g), 0.0),
            "similarity": max((h.similarity for h in hits if h.similarity is not None), default=0.0),
            "found": ids,
        })
    return rows


def summarise(rows: list[dict], k: int = 5) -> list[str]:
    by_kind = defaultdict(list)
    for r in rows:
        by_kind[r["kind"]].append(r)
    out = [f"{'ticket type':<14}{'n':>4}{f'hit@{k}':>9}{f'recall@{k}':>11}{'MRR':>7}{'top similarity':>16}"]
    for kind in ("known", "superseded", "ambiguous", "no_precedent"):
        g = by_kind[kind]
        if not g:
            continue
        sim = f"{mean(r['similarity'] for r in g):>16.2f}"
        if kind == "no_precedent":  # nothing is relevant, so only the similarity says something
            out.append(f"{kind:<14}{len(g):>4}{'-':>9}{'-':>11}{'-':>7}{sim}")
        else:
            out.append(f"{kind:<14}{len(g):>4}{mean(r['hit'] for r in g):>9.0%}{mean(r['recall'] for r in g):>11.0%}{mean(r['rr'] for r in g):>7.2f}{sim}")
    return out
