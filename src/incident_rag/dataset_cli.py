"""`incident-rag dataset <command>`: build the dataset, load it into ServiceNow, pull the history back.

    generate    write the tickets with Claude (--pilot for about ten)
    validate    check the dataset files
    preflight   read-only check of the ServiceNow instance
    load        create the tickets in ServiceNow (--canary for three)
    verify      compare the tickets in ServiceNow with the dataset
    pull        history tickets from ServiceNow -> landing -> bronze -> silver -> gold
    baseline    measure search on the 100 test tickets (--local needs no ServiceNow)
    evaluate    score the resolution workflow on the test tickets (costs money)
    unload      delete the dataset tickets from ServiceNow
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from incident_rag.config import PROJECT_ROOT, Settings, get_settings

CACHE_DIR = PROJECT_ROOT / "data" / "synth_cache"
PILOT_FILE = PROJECT_ROOT / "datasets" / "app_support" / "pilot.md"


def _manifest_path(s: Settings) -> Path:
    return s.data_dir / "servicenow_manifest.jsonl"


def _loader(s: Settings):
    from incident_rag.servicenow.client import ServiceNowClient
    from incident_rag.servicenow.loader import Loader

    return Loader(ServiceNowClient.from_settings(s), _manifest_path(s))


def _confirm(question: str, word: str) -> None:
    if input(f"{question} Type {word} to continue: ").strip() != word:
        sys.exit("Cancelled.")


def cmd_generate(args) -> None:
    from incident_rag.synth.catalogue import load_catalogues
    from incident_rag.synth.dataset import save_dataset, ticket, truth
    from incident_rag.synth.schedule import build_schedule
    from incident_rag.synth.writer import CostLimit, Writer, make_groups, pilot_groups

    logging.getLogger("incident_rag").setLevel(logging.INFO)
    get_settings()  # loads .env
    cats = load_catalogues()
    slots = build_schedule(cats)
    groups = make_groups(slots, cats)
    chosen = pilot_groups(groups) if args.pilot else groups
    writer = Writer(CACHE_DIR, batch=not args.no_batch, max_usd=args.max_usd)
    try:
        texts, failed = writer.write(chosen)
    except CostLimit as e:
        sys.exit(f"Stopped: {e}")
    rest = writer.projected(groups)
    print(f"{len(texts)} tickets written, {len(failed)} rejected. Spent so far ${writer.spent():.2f}.")
    if rest:
        print(f"Estimated cost of the remaining tickets at batch price: ${rest:.2f}")
    for sid, why in failed.items():
        print(f"  {sid}: {'; '.join(why)}")
    if args.pilot:
        by_ci = {c.ci: c for c in cats}
        history = [s for s in slots if s.split == "history"]
        pairs = [(s, ticket(s, texts[s.seed_id], by_ci[s.ci])) for g in chosen for s in g.slots if s.seed_id in texts]
        PILOT_FILE.parent.mkdir(parents=True, exist_ok=True)
        PILOT_FILE.write_text(_pilot_markdown(pairs, lambda s: truth(s, by_ci[s.ci], history)), encoding="utf-8", newline="\n")
        print(f"Review: {PILOT_FILE}")
    elif failed:
        sys.exit("Dataset not saved, because some tickets were rejected. Run the command again after adjusting the catalogue.")
    else:
        save_dataset(slots, texts, cats)
        cmd_validate(args)


def _pilot_markdown(pairs, truth) -> str:
    out = ["# Pilot tickets", ""]
    for s, t in pairs:
        out += [f"## {t['short_description']}", "", f"`{s.seed_id}` · {s.ci} · {s.site} · P{s.priority} · {t['state']} · opened {t['opened_at'][:16]} · written as: {s.persona}, {s.detail}", "",
                "**Description**", "", t["description"], ""]
        if s.split == "history":
            out += ["**Work notes**", "", t["work_notes"], "", f"**Close notes** ({t['outcome']})", "", t["close_notes"], ""]
        else:
            g = truth(s)
            out += [f"**Expected answer** (local only, type: {s.kind})", "", f"{g['expected']} Relevant history: {len(g['relevant_history'])} tickets.", ""]
            out += [f"- {f['cause']}" for f in g["fixes"]] + ([f"- Check: {g['check']}"] if g["check"] else []) + [""]
    return "\n".join(out)


def cmd_validate(args) -> None:
    from incident_rag.synth.dataset import load_dataset
    from incident_rag.synth.validate import validate_dataset

    problems = validate_dataset(*load_dataset())
    print("\n".join(problems) if problems else "Dataset is valid: 400 history and 100 test tickets.")
    if problems:
        sys.exit(1)


def _preflight(loader):
    r = loader.preflight()
    print(f"Instance:        {r.instance}")
    print(f"Close codes:     {r.close_codes}")
    print(f"Outbound email:  {r.email_sending}")
    print(f"Already loaded:  {r.already_loaded} dataset tickets")
    print(f"To be created:   {len(r.to_create)} reference records")
    for x in r.to_create:
        print(f"  {x}")
    for x in r.problems:
        print(f"PROBLEM: {x}")
    return r


def cmd_preflight(args) -> None:
    if _preflight(_loader(get_settings())).problems:
        sys.exit(1)


def cmd_load(args) -> None:
    from incident_rag.servicenow.loader import canary_tickets
    from incident_rag.synth.dataset import load_dataset

    history, test, _ = load_dataset()
    cmd_validate(args)
    tickets = canary_tickets(history, test) if args.canary else history + test
    loader = _loader(get_settings())
    pre = _preflight(loader)
    if pre.problems:
        sys.exit("Nothing was loaded.")
    if not args.yes:
        _confirm(f"Create up to {len(tickets)} incidents on {pre.instance}?", "load")

    def progress(done: int, total: int) -> None:
        if done % 25 == 0 or done == total:
            print(f"  {done}/{total}", flush=True)

    print(f"Created {loader.load(tickets, pre.close_codes, progress)} incidents.")
    _report(loader.verify(tickets, pre.close_codes), len(tickets))


def _report(problems: list[str], n: int) -> None:
    print("\n".join(problems) if problems else f"All {n} tickets on the instance match the dataset.")
    if problems:
        sys.exit(1)


def cmd_verify(args) -> None:
    from incident_rag.synth.dataset import load_dataset

    history, test, _ = load_dataset()
    loader = _loader(get_settings())
    _report(loader.verify(history + test, loader.preflight().close_codes), 500)


def cmd_pull(args) -> None:
    from incident_rag.pipeline import run_pipeline
    from incident_rag.rag.embeddings import get_embedder
    from incident_rag.servicenow.client import ServiceNowClient
    from incident_rag.servicenow.pull import pull_history

    s = get_settings()
    if not (s.kb_opened_before and s.kb_closed_only):
        sys.exit("Set INCIDENT_RAG_KB_OPENED_BEFORE=2026-11-01 and INCIDENT_RAG_KB_CLOSED_ONLY=true in .env first, so that test tickets stay out.")
    path, n = pull_history(ServiceNowClient.from_settings(s), s)
    print(f"pull     {n} incidents -> {path.name}")
    print("\n".join(run_pipeline(s, get_embedder(s.embedding_model)).summary_lines()))


def cmd_baseline(args) -> None:
    import tempfile

    from incident_rag.pipeline import run_pipeline
    from incident_rag.rag.embeddings import get_embedder
    from incident_rag.rag.retriever import IncidentSearch
    from incident_rag.synth.baseline import local_csv, run_baseline, summarise
    from incident_rag.synth.dataset import load_dataset

    s = get_settings()
    history, test, truth = load_dataset()
    emb = get_embedder(s.embedding_model)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        to_seed = None
        if args.local:
            s = s.model_copy(update={"data_dir": Path(tmp)})
            local_csv(history, s.landing_dir / "history.csv")
            run_pipeline(s, emb)
        else:
            from incident_rag.synth.dataset import read_jsonl

            to_seed = {r["number"]: r["seed_id"] for r in read_jsonl(_manifest_path(s))}
        rows = run_baseline(IncidentSearch(s, emb), test, truth, to_seed)
    print("\n".join(summarise(rows)))
    if args.misses:
        for r in rows:
            if r["kind"] != "no_precedent" and not r["hit"]:
                print(f"  miss: {r['seed_id']} ({r['kind']}) found {r['found']}")


def cmd_evaluate(args) -> None:
    from incident_rag.agent.resolve import Resolver
    from incident_rag.lake.store import IncidentStore
    from incident_rag.rag.embeddings import get_embedder
    from incident_rag.rag.retriever import IncidentSearch
    from incident_rag.synth.evaluate import EVAL_DIR, evaluate, load_inputs, summarise

    s = get_settings()
    x = load_inputs(s, args.per_type)
    out = EVAL_DIR / f"{args.run}.jsonl"
    resolver = Resolver(s, IncidentStore(s), IncidentSearch(s, get_embedder(s.embedding_model)))

    def progress(r: dict) -> None:
        print(f"  {r['seed_id']} " + (f"FAILED {r['error']}" if "error" in r else f"{r['kind']:<13} {r['verdict']:<15} {'ok' if r['verdict_right'] else 'WRONG'}"), flush=True)

    rows = evaluate(resolver, x.test, x.truth, x.labels, x.to_seed, out, progress)
    print("\n".join(summarise(rows)))
    print(f"Details: {out}")
    if len(rows) < len(x.test):
        sys.exit(f"{len(x.test) - len(rows)} tickets failed. Run the command again to retry them.")


def cmd_unload(args) -> None:
    loader = _loader(get_settings())
    n = len(set(loader.manifest()) & set(loader.loaded()))
    _confirm(f"Permanently delete {n} incidents from {loader.client.url}? This cannot be undone.", "delete")
    print(f"Deleted {loader.unload()} incidents.")


def add_parser(sub) -> None:
    p = sub.add_parser("dataset", help="build the test dataset and load it into ServiceNow", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    d = p.add_subparsers(dest="dataset_command", required=True)

    g = d.add_parser("generate", help="write the tickets with Claude (costs money)")
    g.add_argument("--pilot", action="store_true", help="only about ten tickets, for review")
    g.add_argument("--no-batch", action="store_true", help="answer at once, at twice the price")
    g.add_argument("--max-usd", type=float, default=10.0, help="stop before total spending passes this")
    g.set_defaults(func=cmd_generate)

    d.add_parser("validate", help="check the dataset files").set_defaults(func=cmd_validate)
    d.add_parser("preflight", help="read-only check of the instance").set_defaults(func=cmd_preflight)

    ld = d.add_parser("load", help="create the tickets in ServiceNow")
    ld.add_argument("--canary", action="store_true", help="only three tickets")
    ld.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    ld.set_defaults(func=cmd_load)

    d.add_parser("verify", help="compare ServiceNow with the dataset").set_defaults(func=cmd_verify)
    d.add_parser("pull", help="history from ServiceNow into the knowledge base").set_defaults(func=cmd_pull)

    b = d.add_parser("baseline", help="measure search on the test tickets")
    b.add_argument("--local", action="store_true", help="use the dataset files instead of the knowledge base")
    b.add_argument("--misses", action="store_true", help="list test tickets with no relevant result")
    b.set_defaults(func=cmd_baseline)

    e = d.add_parser("evaluate", help="score the resolution workflow on the test tickets (costs money)")
    e.add_argument("--per-type", type=int, help="only this many tickets of each type")
    e.add_argument("--run", default="resolve", help="name of the results file; a finished ticket is not run again under the same name")
    e.set_defaults(func=cmd_evaluate)

    d.add_parser("unload", help="delete the dataset tickets from ServiceNow").set_defaults(func=cmd_unload)
