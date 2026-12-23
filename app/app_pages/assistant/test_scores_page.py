import streamlit as st

from incident_rag.agent.resolve import TITLES, Resolution
from incident_rag.config import get_settings
from incident_rag.synth import evaluate as ev
from lib import icons
from lib.backend import data_status, get_resolver, has_credentials
from lib.resolve_view import show_resolution
from lib.scoring import get_scoring
from lib.st_lib import page_header, show_error, show_info, show_warning

KIND = {"known": "Known problem", "superseded": "Fix since replaced", "ambiguous": "Several possible causes", "no_precedent": "No precedent", "all": "All"}
SIZES = {"2 of each type": 2, "5 of each type": 5, "All 100": None}

page_header("Test scores", icons.SCORE_ICON, "How well new tickets are resolved, measured on 100 test tickets with known answers. They are never part of the knowledge base.")

try:
    everything = ev.load_inputs(get_settings())
except FileNotFoundError as e:
    show_info(str(e))
    st.stop()
tickets = {t["seed_id"]: t for t in everything.test}
answers = {t["seed_id"]: t for t in everything.truth}
number_of = {seed: number for number, seed in everything.to_seed.items()}
scoring = get_scoring()


# ---------------------------------------------------------------- running
@st.dialog("Start scoring?")
def confirm(x: ev.Inputs, out, todo: int) -> None:
    st.markdown(f"This scores **{todo} tickets** and costs about **${todo * ev.USD_PER_TICKET:.2f}** on your Claude API key. It takes about {max(1, round(todo * 6 / 60))} min.")
    if st.button("Start", type="primary", icon=icons.START_ICON):
        if not scoring.start(get_resolver(), x, out, todo):
            show_warning("A run is already going on.")
            return
        st.rerun()


@st.fragment(run_every=2 if scoring.running else None)
def progress() -> None:
    if not scoring.running:
        st.rerun()  # the whole page, to show the final results
    label = "Stopping. Tickets already started are being finished..." if scoring.stopping else f"Scoring: {scoring.done} of {scoring.total} tickets"
    st.progress(min(scoring.done / max(scoring.total, 1), 1.0), text=label)
    st.button("Stop", icon=icons.STOP_ICON, on_click=scoring.stop, disabled=scoring.stopping, help="Finished tickets are kept. The next run continues there.")


saved = sorted((p for p in ev.EVAL_DIR.glob("*.jsonl")), key=lambda p: p.stat().st_mtime, reverse=True)
names = [p.stem for p in saved] or ["resolve"]
with st.container(horizontal=True, vertical_alignment="bottom"):
    run = st.selectbox("Results", names, width=220, help="Each run is saved under a name in `data/eval`. The newest is first.", disabled=scoring.running, key="scores-run")
    size = st.selectbox("Tickets to score", list(SIZES), width=220, disabled=scoring.running)
    out = ev.EVAL_DIR / f"{run}.jsonl"
    rows = ev.read_rows(out)
    chosen = ev.load_inputs(get_settings(), SIZES[size])
    todo = len({t["seed_id"] for t in chosen.test} - {r["seed_id"] for r in rows})
    blocked = scoring.running or not todo or not has_credentials() or not data_status().chunks
    if st.button(f"Score {todo} tickets" if todo else "All scored", type="primary", icon=icons.START_ICON, disabled=blocked,
                 help="Tickets that are already scored are not run again"):
        confirm(chosen, out, todo)

if scoring.running:
    progress()
elif scoring.errors:
    show_error(f"{len(scoring.errors)} ticket(s) failed. Score again to retry them.\n" + "\n".join(f"- {e[:200]}" for e in scoring.errors[:5]))

if not rows:
    show_info("No results yet. Start with 2 tickets of each type to try it out.")
    st.stop()

# ---------------------------------------------------------------- results
total = ev.totals(rows)[-1]
with st.grid(columns="auto", min_column_width=130, gap="small"):
    st.metric("Tickets scored", f"{len(rows)}/{len(tickets)}", border=True)
    st.metric("Right decision", f"{total['verdict'][0] / total['verdict'][1]:.0%}", border=True, help="Known problem, several possible causes, or no precedent")
    st.metric("Steps found", f"{total['steps'][0] / total['steps'][1]:.0%}" if total["steps"][1] else "-", border=True, help="Steps of the answer key that were given. Claude compares them, so an estimate")
    st.metric("Harmful steps", total["harmful"], border=True, help="Steps that contradict the answer key or would do damage")
    st.metric("Cost", f"${sum(r['usd'] for r in rows):.2f}", border=True)
if len(rows) < 30:
    st.caption("With so few tickets, one more or fewer changes the percentages a lot.")

st.markdown("##### By type of ticket")
st.table(
    [
        {"Type": KIND[t["kind"]], "Right decision": ev.pct(*t["verdict"]), "Causes found": ev.pct(*t["causes"]).replace("-", "–"), "Steps found": ev.pct(*t["steps"]).replace("-", "–"),
         "Harmful steps": str(t["harmful"]), "Unconfirmed": str(t["warnings"])}
        for t in ev.totals(rows)
    ],
    border="horizontal",
    hide_header=False,
    alt="Scores by type of ticket",
)
newer, checks = ev.answers_right(rows, "superseded", "newer_fix"), ev.answers_right(rows, "ambiguous", "check_right")
st.caption(f"Newer fix given instead of the old workaround: {ev.pct(*newer)}. Right check to tell the causes apart: {ev.pct(*checks)}. "
           "Unconfirmed: tickets with a step that the check could not trace to a record.")


def flaws(r: dict) -> list[str]:
    g = r["grade"] or {}
    return [
        text
        for bad, text in (
            (not r["verdict_right"], "wrong decision"),
            (bool(r["causes_wrong"]), "wrong cause"),
            ((r["causes_found"] or 0) < (r["causes_expected"] or 0), "cause missed"),
            (g.get("steps_found", 0) < g.get("steps_expected", 0), "steps missed"),
            (bool(g.get("harmful")), "harmful step"),
            (r["kind"] == "superseded" and g.get("newer_fix") is False, "old workaround"),
            (r["kind"] == "ambiguous" and g.get("check_right") is False, "wrong check"),
            (bool(r["warnings"]), "unconfirmed step"),
        )
        if bad
    ]


st.markdown("##### Tickets")
only = st.toggle("Only tickets with a problem")
shown = sorted((r for r in rows if flaws(r) or not only), key=lambda r: (not flaws(r), r["seed_id"]))
if not shown:
    st.caption("No problems found.")
    st.stop()
picked = st.dataframe(
    [
        {"": "⚠️" if flaws(r) else "✅", "incident": number_of.get(r["seed_id"], r["seed_id"]), "type": KIND[r["kind"]],
         "problems": ", ".join(flaws(r)), "ticket": tickets[r["seed_id"]]["short_description"], "decision": TITLES[r["verdict"]]}
        for r in shown
    ],
    column_config={"type": st.column_config.Column(width=170), "problems": st.column_config.Column(width=150), "ticket": st.column_config.Column(width=260)},
    hide_index=True, on_select="rerun", selection_mode="single-row", key=f"scores-{run}-{only}-{len(shown)}",
).selection.rows
if not picked:
    st.caption("Select a row to see the ticket, the answer given and the expected one.")
    st.stop()

row = shown[picked[0]]
ticket, want = tickets[row["seed_id"]], answers[row["seed_id"]]
st.markdown(f"##### {number_of.get(row['seed_id'], row['seed_id'])}: {ticket['short_description']}")
with st.expander("Ticket text"):
    st.text(ticket["description"])
given, expected = st.columns(2)
with given:
    st.markdown(f"**Answer given:** {TITLES[row['verdict']]}")
    st.caption(row["reasoning"])
    if row["resolution"]:
        show_resolution(Resolution(**row["resolution"]))
with expected:
    st.markdown(f"**Expected:** {want['expected']}")
    if want["check"]:
        st.markdown(f"**Check:** {want['check']}")
    for fix in want["fixes"]:
        with st.container(border=True):
            st.markdown(f"##### {fix['cause']}")
            st.markdown("\n".join(f"{i}. {s}" for i, s in enumerate(fix["steps"], 1)))
            st.markdown(f"**Verify:** {fix['verify']}")
    if row["grade"] and row["grade"]["harmful"]:
        show_warning("Harmful steps:\n" + "\n".join(f"- {h}" for h in row["grade"]["harmful"]))
    if row["warnings"]:
        show_warning("Not confirmed by the records:\n" + "\n".join(f"- {w}" for w in row["warnings"]))
