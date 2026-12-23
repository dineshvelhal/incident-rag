"""Command line entry point: `incident-rag <command>`.

    convert   CSV files in data/landing -> bronze Parquet in data/raw
    ingest    bronze Parquet -> silver Delta table (upsert)
    index     silver -> gold chunks + embeddings (incremental; --full to rebuild)
    all       convert + ingest + index
    search    run a hybrid search from the terminal (no LLM)
    ask       ask the agent one question (needs ANTHROPIC_API_KEY)
    resolve   step-by-step resolution of a new ticket (needs ANTHROPIC_API_KEY)
    history   Delta commit history of both tables
    dataset   build the test dataset and load it into ServiceNow
"""

from __future__ import annotations

import argparse
import json
import logging
import sys

from incident_rag.config import get_settings
from incident_rag.dataset_cli import add_parser as add_dataset_parser
from incident_rag.servicenow.client import ServiceNowError


def _embedder():
    from incident_rag.rag.embeddings import get_embedder

    return get_embedder(get_settings().embedding_model)


def cmd_convert(args) -> None:
    from incident_rag.sources.servicenow_csv import convert_landing

    results = convert_landing(get_settings(), move_processed=not args.keep)
    if not results:
        print("No CSV files in", get_settings().landing_dir)
    for r in results:
        print(f"{r.source.name}: {r.rows} incidents -> {r.output}")
        if r.unmapped:
            print("  ignored columns:", ", ".join(r.unmapped))
        if r.missing:
            print("  fields not in export:", ", ".join(r.missing))


def cmd_ingest(args) -> None:
    from incident_rag.lake.ingest import ingest

    r = ingest(get_settings())
    print(f"{r.source_rows} incidents from {r.files} bronze file(s): {r.inserted} inserted, {r.updated} updated -> silver v{r.version}")
    if r.excluded:
        print(f"  kept out by knowledge base limits: {r.excluded}")


def cmd_index(args) -> None:
    from incident_rag.lake.index import build_index

    r = build_index(get_settings(), _embedder(), full=args.full)
    print(f"{r.embedded} of {r.incidents_total} incidents embedded ({r.chunks_written} chunks), {r.removed} removed -> gold v{r.version}")


def cmd_all(args) -> None:
    from incident_rag.pipeline import run_pipeline

    result = run_pipeline(get_settings(), _embedder(), full_reindex=args.full, move_processed=not args.keep)
    print("\n".join(result.summary_lines()))


def cmd_search(args) -> None:
    from incident_rag.rag.retriever import IncidentSearch, SearchFilters

    s = IncidentSearch(get_settings(), _embedder())
    hits = s.search(args.query, SearchFilters(ci=args.ci, priority=args.priority, state=args.state), args.k)
    for h in hits:
        print(f"{h.score:.4f}  cos={h.similarity:.2f}  {h.incident_id}  [vec#{h.vector_rank} kw#{h.keyword_rank}]  {h.metadata.get('short_description', '')}")


def cmd_ask(args) -> None:
    from incident_rag.agent.graph import build_agent

    bundle = build_agent(get_settings(), embedder=_embedder())
    out = bundle.agent.invoke({"messages": [{"role": "user", "content": args.question}]}, {"configurable": {"thread_id": "cli"}})
    print(out["messages"][-1].text)


def cmd_resolve(args) -> None:
    from incident_rag.agent.resolve import Resolver, Ticket, to_markdown
    from incident_rag.lake.store import IncidentStore
    from incident_rag.rag.retriever import IncidentSearch

    s = get_settings()
    if args.number:
        from incident_rag.servicenow.client import ServiceNowClient
        from incident_rag.servicenow.ticket import fetch_ticket

        ticket = fetch_ticket(ServiceNowClient.from_settings(s), args.number)
    else:
        ticket = Ticket(args.text, ci=args.ci)
    print(to_markdown(Resolver(s, IncidentStore(s), IncidentSearch(s, _embedder())).resolve(ticket)))


def cmd_history(args) -> None:
    from incident_rag.lake.store import table_history

    s = get_settings()
    for name, path in (("silver incidents", s.silver_path), ("gold incident_chunks", s.gold_path)):
        print(f"== {name} ({path})")
        for h in table_history(str(path), args.limit):
            print(f"  v{h['version']:<3} {h['timestamp']}  {h['operation']:<8} {json.dumps(h['metrics'])}")


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    p = argparse.ArgumentParser(prog="incident-rag", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    c = sub.add_parser("convert", help="CSV in data/landing -> bronze Parquet")
    c.add_argument("--keep", action="store_true", help="leave CSV files in data/landing instead of moving them to processed/")
    c.set_defaults(func=cmd_convert)

    sub.add_parser("ingest", help="bronze Parquet -> silver Delta").set_defaults(func=cmd_ingest)

    i = sub.add_parser("index", help="silver -> gold chunks + embeddings")
    i.add_argument("--full", action="store_true", help="re-embed everything")
    i.set_defaults(func=cmd_index)

    a = sub.add_parser("all", help="convert + ingest + index")
    a.add_argument("--full", action="store_true", help="re-embed everything")
    a.add_argument("--keep", action="store_true", help="leave CSV files in data/landing")
    a.set_defaults(func=cmd_all)

    s = sub.add_parser("search", help="hybrid search without the LLM")
    s.add_argument("query")
    s.add_argument("-k", type=int, default=5)
    s.add_argument("--ci")
    s.add_argument("--priority")
    s.add_argument("--state")
    s.set_defaults(func=cmd_search)

    q = sub.add_parser("ask", help="ask the agent one question")
    q.add_argument("question")
    q.set_defaults(func=cmd_ask)

    r = sub.add_parser("resolve", help="step-by-step resolution of a new ticket")
    what = r.add_mutually_exclusive_group(required=True)
    what.add_argument("number", nargs="?", help="incident number, read from ServiceNow")
    what.add_argument("--text", help="the problem, instead of a number")
    r.add_argument("--ci", help="configuration item, with --text")
    r.set_defaults(func=cmd_resolve)

    h = sub.add_parser("history", help="Delta commit history")
    h.add_argument("--limit", type=int, default=20)
    h.set_defaults(func=cmd_history)

    add_dataset_parser(sub)

    args = p.parse_args(argv)
    try:
        args.func(args)
    except (FileNotFoundError, ServiceNowError) as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
