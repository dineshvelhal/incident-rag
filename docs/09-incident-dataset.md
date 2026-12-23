# 9. Incident dataset

500 invented incidents for two applications, made to build and test two features: finding similar
past incidents, and giving a step-by-step resolution when the history supports one.

| | History | Test |
|---|---|---|
| Tickets | 400 (200 per application) | 100 (50 per application) |
| Opened | July to October 2026 | November 2026 |
| State | Closed (360) or Resolved (40) | New |
| In the knowledge base | yes | **never** |

Applications (configuration items): `PAYMENTS-CORE` and `ORDER-PORTAL`. Sixteen countries each run their own copy,
so a problem fixed for good in one country can still appear in another.

## Test ticket types

| Type | Count | What a good answer does |
|---|---|---|
| `known` | 60 | finds the similar incidents and gives the steps |
| `ambiguous` | 16 | lists the candidate causes and the check that separates them |
| `superseded` | 8 | gives the newer permanent fix, not the earlier workaround |
| `no_precedent` | 16 | says there is no reliable resolution |

## How it is made

1. **Catalogue** (`config/scenarios/*.yaml`): 40 problem families written by hand, with causes, evidence, fix steps and the dates each fix was in use. Every fact comes from here.
2. **Schedule** (`synth/schedule.py`): picks problem, dates, priority and people for each ticket. Repeatable for a given seed.
3. **Wording** (`synth/writer.py`): Claude phrases each ticket. For test tickets it is given the symptoms only, never the cause.
4. **Checks** (`synth/validate.py`): rejected tickets are rewritten, up to three attempts.

Claude's answers are cached in `data/synth_cache/`, so running `generate` again costs nothing unless the catalogue changed.

## Files in `datasets/app_support/`

| File | Contents | Sent to ServiceNow |
|---|---|---|
| `history.jsonl`, `test.jsonl` | the tickets | yes |
| `ground_truth.jsonl` | expected answer and relevant history per test ticket | **no** |
| `history_labels.jsonl` | which problem each historical ticket belongs to | **no** |

Tickets carry a neutral id such as `irag-hist-0001` in the ServiceNow field `correlation_id`, and
`incident-rag-dataset-v1` in `correlation_display`.

## Commands

| Command | What it does |
|---|---|
| `incident-rag dataset generate --pilot` | writes about ten tickets to `pilot.md` for review |
| `incident-rag dataset generate` | writes all 500 (paid; stops at `--max-usd`, default 10) |
| `incident-rag dataset validate` | checks the files |
| `incident-rag dataset baseline --local` | measures search on the test tickets without ServiceNow |
| `incident-rag dataset preflight` | read-only check of the instance |
| `incident-rag dataset load --canary` | creates three tickets and compares them with the dataset |
| `incident-rag dataset load` | creates the rest. Can be interrupted and run again. |
| `incident-rag dataset verify` | compares all 500 tickets with the dataset |
| `incident-rag dataset pull` | history from ServiceNow into bronze, silver and gold |
| `incident-rag dataset baseline` | measures search on the real knowledge base |
| `incident-rag dataset evaluate [--per-type N] [--run NAME]` | scores the resolution workflow on the test tickets (paid, about 8 cents a ticket). Saves each result in `data/eval/NAME.jsonl` and continues there if stopped. The **Test scores** page (not in the menu, open `/test-scores`) does the same and shows the results |
| `incident-rag dataset unload` | **permanently deletes** the dataset tickets that this machine created |

## Settings

Put these in `.env`:

```
INCIDENT_RAG_DATA_DIR=./data/app_support
INCIDENT_RAG_KB_OPENED_BEFORE=2026-11-01
INCIDENT_RAG_KB_CLOSED_ONLY=true
INCIDENT_RAG_SN_INSTANCE_URL=https://<instance>.service-now.com
INCIDENT_RAG_SN_USERNAME=...
INCIDENT_RAG_SN_PASSWORD=...
```

The separate data folder leaves an existing knowledge base untouched.

## How test tickets are kept out

1. `pull` asks ServiceNow for `irag-hist-` tickets in Resolved or Closed only, and stops if anything else comes back.
2. `ingest` drops every incident that breaks the two `KB_` limits. This covers CSV uploads, and test tickets that someone closes later.

## What ServiceNow changes

- **Created**, **Updated** and the time above each work note show the day of the load. The real date is written inside each work note.
- Business rules may replace the opened, resolved and closed dates. The loader sets them again, and stops if the instance does not keep them.
- Close codes have different names in different releases. `preflight` picks the matching ones.

## ServiceNow user for the load

Newer instances refuse API logins with a user name and password (401) for normal accounts, `admin` included.
Create a separate user for the load, with **Identity type** Machine or **Web service access only** ticked, or
with the role `snc_basic_auth_api_access`. It needs the `admin` role to create the users, groups and
applications. Deactivate it when you no longer need to load or pull.

ServiceNow sets the priority from impact and urgency. If its rules differ from the dataset's, `verify` follows
the instance. A few ticket texts mention "P5" where the instance shows priority 4.
