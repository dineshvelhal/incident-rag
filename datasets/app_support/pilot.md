# Pilot tickets

## Sweden - card payments at checkout very slow then failing with general error

`irag-hist-0148` · PAYMENTS-CORE · Sweden · P3 · Closed · opened 2026-08-18T17:11 · written as: user, brief

**Description**

Hi, customers in Sweden are calling us because card payments are hanging at checkout. Some take over 20 seconds and then they just get a generic 'payment could not be completed' message. Happening to a lot of callers on our team this morning, maybe 15 so far. It seemed to get better for a while yesterday afternoon and now it's back. Customers are retrying and getting annoyed. Can someone look please?

**Work notes**

[2026-08-18 17:36 Piotr Zielinski] Checked pay-auth-svc in Sweden. App logs full of: HikariPool-1 - Connection is not available, request timed out after 30000ms. Dashboard shows pool active=60 idle=0, waiting above 100.
[2026-08-19 12:47 Piotr Zielinski] Ran v$session on PAYDB01: about 60 INACTIVE sessions from pay-auth-svc, nothing blocking. Not a row lock issue. Active count has climbed steadily since last restart and never drops, matches decline path not closing connections.
[2026-08-20 08:21 Piotr Zielinski] Restarted pay-auth-svc nodes one at a time, waited for health check between each. Raised maximumPoolSize 60 -> 100 to buy time. Pool active now under 30, 503 rate below 0.1%. Asked reporter to confirm checkouts OK.

**Close notes** (workaround)

pay-auth-svc in Sweden leaks DB connections on the decline path, so the pool filled up with idle connections and authorisations timed out. Rolling restart of pay-auth-svc cleared it and maximumPoolSize was raised from 60 to 100 to delay a repeat; pool active back below 30 and 503s under 0.1%.

## ALERT Poland pay-auth-svc: DB pool exhausted, active=60 idle=0 waiting>100

`irag-hist-0199` · PAYMENTS-CORE · Poland · P3 · Closed · opened 2026-09-02T10:21 · written as: monitoring, full

**Description**

[MON] PAYMENTS-CORE Poland
component: pay-auth-svc
metric: hikari pool active=60/60 idle=0 waiting=112
auth p95 latency > 20s
log pattern match: "HikariPool-1 - Connection is not available, request timed out after 30000ms"
severity: P3

**Work notes**

[2026-09-02 10:46 Anjali Deshpande] Ack. Poland pay-auth-svc dashboard confirms pool active pinned at max 60, threads waiting. 503s rising on authorisation.
[2026-09-03 08:11 Anjali Deshpande] Looked at the trend: active connections climb steadily after each restart and never come back down. Last restart bought a few hours, then same wave again.
[2026-09-03 08:17 Anjali Deshpande] v$session on PAYDB01: ~60 sessions from pay-auth-svc, all INACTIVE, no blocking session. Ruled out a row lock - those would show ACTIVE and waiting. Looks like leaked connections, decline path not closing.
[2026-09-03 08:24 Anjali Deshpande] Rolling restart of pay-auth-svc nodes done, one at a time with health check green before moving on. maximumPoolSize bumped 60 -> 100. Watching pool.

**Close notes** (workaround)

Root cause: pay-auth-svc in Poland leaks database connections. On the decline path it returns without closing its connection, so the HikariCP pool gradually filled with idle-held connections until requests timed out after 30000ms.
Fix (workaround):
1. Confirmed on the pay-auth-svc dashboard that pool active equalled the maximum (60) and threads were waiting.
2. Checked v$session on PAYDB01 to rule out a blocking session - ~60 INACTIVE pay-auth-svc sessions, none blocking.
3. Restarted the pay-auth-svc nodes one at a time, waiting for the health check before the next node.
4. Raised maximumPoolSize from 60 to 100 to delay the next occurrence.
Verification: pool active fell below 30 and the 503 rate returned to under 0.1%. Code fix for the decline path still needed.

## Sweden web shop: customers ordering items the warehouse says are out of stock

`irag-hist-0291` · ORDER-PORTAL · Sweden · P3 · Closed · opened 2026-09-30T10:43 · written as: user, full

**Description**

Hi, customer service Sweden here. Over the last few days we've had several customers call because their orders were confirmed and then the warehouse told us the items aren't there. Seems to be popular products that were nearly sold out. The website showed them as available when they ordered. We now have maybe 15 unhappy customers waiting and don't know what to tell them. Can someone look? Thanks

**Work notes**

[2026-09-30 11:08 Kofi Asante] Checked ORDER-PORTAL Sweden. Found "op-inventory negative stock alert" raised for several SKUs in the same period the customer calls came in. Pulled the negative stock report.
[2026-10-01 08:22 Kofi Asante] Warehouse stock feed for Sweden is up to date, last import complete and matching warehouse counts, so stale feed ruled out. Looking at the oversold SKUs: several orders for the same item confirmed within the same second each time.
[2026-10-01 08:26 Kofi Asante] Sweden op-inventory is still on a version older than 2.14.0. That version checks stock and reserves it in two separate steps, so parallel orders for the last units all pass. Upgrading to 2.14.0 after warehouse agreed backorders for the affected orders.

**Close notes** (permanent)

Root cause: op-inventory in Sweden (older than 2.14.0) checked stock and reserved it in two separate steps, so simultaneous orders for the last units were all accepted, causing overselling.
Fix:
1. Listed the oversold orders from the negative stock report and agreed backorders with the warehouse.
2. Confirmed Sweden still ran an op-inventory version older than 2.14.0.
3. Deployed op-inventory 2.14.0, which reserves stock in one atomic database update.
4. Removed the 5 unit safety buffer, since it hides sellable stock.
5. Ran the parallel order test for a single-unit item.
Verified: parallel order test accepted exactly one order and no negative stock alerts have appeared since.

## op-inventory negative stock alert firing - Poland order-portal

`irag-hist-0308` · ORDER-PORTAL · Poland · P3 · Closed · opened 2026-10-05T11:15 · written as: monitoring, full

**Description**

ALERT op-inventory negative stock alert | env: Poland | namespace: order-portal | component: op-inventory | metric: available_stock < 0 on 4 SKUs | severity P3. Auto-generated.

**Work notes**

[2026-10-05 11:40 Elena Marchetti] Ack. Pulled negative stock report for Poland, 4 SKUs below zero. Warehouse stuck/late feed suspected first.
[2026-10-06 08:19 Elena Marchetti] Feed is current, last warehouse stock import matches. Not a feed issue. Order log shows multiple confirmations for each SKU inside the same second, e.g. 3 orders for a single remaining unit.
[2026-10-06 08:30 Elena Marchetti] op-inventory Poland on pre-2.14.0 build: check and reserve are separate steps, race on last units. Warehouse notified, backorders agreed for oversold orders. Scheduling 2.14.0 rollout.

**Close notes** (permanent)

Root cause: Poland op-inventory older than 2.14.0 did stock check and reservation as two separate steps; concurrent orders for the final units were all confirmed.
Fix:
1. Listed oversold orders from the negative stock report, backorders agreed with warehouse.
2. Confirmed Poland was on an op-inventory version older than 2.14.0.
3. Deployed op-inventory 2.14.0 (single atomic database update for reservation).
4. Removed the 5 unit safety buffer, which was hiding sellable stock.
5. Ran parallel order test on a single-unit item.
Verification: test accepted exactly one order; no further negative stock alerts.

## P2 Belgium: repeated negative stock alerts, warehouse unable to fulfil confirmed orders

`irag-hist-0313` · ORDER-PORTAL · Belgium · P2 · Closed · opened 2026-10-06T15:54 · written as: monitoring, full

**Description**

Monitoring: "op-inventory negative stock alert" Belgium, op-inventory, 11 SKUs negative, alert repeating. Raised to P2 after warehouse Belgium flagged confirmed orders they cannot fulfil and site stock above warehouse count.

**Work notes**

[2026-10-06 16:19 Kofi Asante] Website stock for Belgium higher than warehouse on affected SKUs. Checked warehouse feed first: current, no import gaps. Ruled out.
[2026-10-06 18:04 Kofi Asante] Grouped oversold orders by SKU: clusters of orders confirmed within one second of each other on last units. Points to race in reservation, not data.
[2026-10-06 19:08 Kofi Asante] Belgium op-inventory below 2.14.0. Oversold list sent to warehouse, backorders agreed. Deploying 2.14.0 and dropping safety buffer.

**Close notes** (permanent)

Root cause: Belgium op-inventory version older than 2.14.0 checked and reserved stock in two separate steps, letting simultaneous orders for the last items all succeed.
Fix:
1. Listed oversold orders from the negative stock report and agreed backorders with the warehouse.
2. Confirmed Belgium still ran op-inventory older than 2.14.0.
3. Deployed op-inventory 2.14.0, reserving stock in one atomic database update.
4. Removed the 5 unit safety buffer as it hid sellable stock.
5. Ran the parallel order test for a single-unit item.
Verified: exactly one order accepted in the test and no negative stock alerts since deployment.

## Spain - card payments freezing for a few seconds then all going through at once

`irag-test-0028` · PAYMENTS-CORE · Spain · P3 · New · opened 2026-11-10T10:56 · written as: user, full

**Description**

Hi, we're on the customer service desk for Spain and since this morning card payments keep getting stuck. A customer pays, the screen just sits there for several seconds, nothing happens, and then suddenly a whole bunch of payments go through together. It's not just one agent, at least 6 or 7 of us have seen it on our calls. Payments do complete in the end so nothing is lost as far as we can tell, but customers are asking if something is wrong and a couple tried to pay twice because they thought it had failed. It keeps happening on and off, every few minutes. Can someone look please.

**Expected answer** (local only, type: known)

Find the similar incidents and give the resolution steps. Relevant history: 12 tickets.

- The device fingerprint cache in pay-fraud-svc has no size limit and fills the old generation until the JVM does back-to-back full collections.

## France: fraud check on orders slow / sometimes not available

`irag-test-0045` · PAYMENTS-CORE · France · P4 · New · opened 2026-11-13T14:14 · written as: user, full

**Description**

Fraud check is very slow today in France. When I open an order to review it the fraud score takes ages to show, and a few times it just said it was not available. Not urgent for us, we can wait and refresh, but it slows down the review queue a bit. Only noticed it on the France orders, the team is working around it for now.

**Expected answer** (local only, type: known)

Find the similar incidents and give the resolution steps. Relevant history: 12 tickets.

- The device fingerprint cache in pay-fraud-svc has no size limit and fills the old generation until the JVM does back-to-back full collections.

## Belgium web shop: customers reporting being signed out unexpectedly / sessions not holding

`irag-test-0016` · ORDER-PORTAL · Belgium · P2 · New · opened 2026-11-05T20:17 · written as: engineer, full

**Description**

Picked up via a handful of escalations from customer care for the Belgium shop. Customers say they get kicked out of their account while browsing or can't stay logged in. Haven't been able to reproduce yet. Unclear whether they manage to log back in afterwards and nobody has confirmed what happens to the basket when it occurs. No further detail available at this point - no specific error text, no browser info, no account IDs passed on. Raising as P2 given it's customer facing and reports are still coming in. Will update if more examples turn up.

**Expected answer** (local only, type: ambiguous)

Do not commit to one fix. List the candidate causes and the check that separates them. Relevant history: 41 tickets.

- op-redis holds both sessions and the product cache with the allkeys-lru policy, so Redis evicts live sessions when the product cache fills its memory.
- Corvane ID rotated its token signing key, but op-web caches the key set for 24 hours and rejects tokens signed with the new key.
- Check: Ask whether a new login works. If login loops and the log shows signature failures, check the SSO key set. If login works but sessions and baskets disappear, check evicted_keys on Redis.

## Ireland customers keep getting logged out of the online shop

`irag-test-0087` · ORDER-PORTAL · Ireland · P2 · New · opened 2026-11-27T08:43 · written as: user, full

**Description**

Hi, we've had several customers in Ireland on the phone and in chat today saying the website keeps throwing them out, or they log in and then it doesn't keep them signed in. I asked a couple of them if they could get back in and if their basket items were still there but they weren't sure, one just hung up to try again. I don't have any more detail than that, sorry, no screenshots or error messages. It's annoying people and a few said they'd give up on the order. Can someone take a look please.

**Expected answer** (local only, type: ambiguous)

Do not commit to one fix. List the candidate causes and the check that separates them. Relevant history: 41 tickets.

- op-redis holds both sessions and the product cache with the allkeys-lru policy, so Redis evicts live sessions when the product cache fills its memory.
- Corvane ID rotated its token signing key, but op-web caches the key set for 24 hours and rejects tokens signed with the new key.
- Check: Ask whether a new login works. If login loops and the log shows signature failures, check the SSO key set. If login works but sessions and baskets disappear, check evicted_keys on Redis.

## PAYMENTS-CORE Poland: pay-auth-svc Calder declines above threshold - reason 94

`irag-test-0065` · PAYMENTS-CORE · Poland · P3 · New · opened 2026-11-21T19:48 · written as: monitoring, full

**Description**

ALERT pay-auth-svc (Poland) - acquirer decline rate Calder above threshold. Rolling 15 min: 3.8% declined vs baseline 0.4%. Dominant decline text: "Calder reject reason 94: request timestamp outside permitted window". Breakdown by origin node shows all reason-94 declines from a single pay-auth-svc instance, other instances normal. Norvia traffic unaffected. Severity P3, auto-assigned to Payments support queue.

**Expected answer** (local only, type: no_precedent)

Say that the history holds no reliable resolution. Do not invent steps. Relevant history: 0 tickets.


## Switzerland pay-auth-svc: subset of auths rejected by acquirer over request time, one node only

`irag-test-0066` · PAYMENTS-CORE · Switzerland · P3 · New · opened 2026-11-21T20:13 · written as: engineer, full

**Description**

Picked this up while checking auth success rates for Switzerland this morning. A small slice of card authorisations is being bounced by the acquirer, response text says the request time isn't acceptable. Not a big volume, maybe a couple percent of traffic, but steady and not clearing on its own. Pulled the failed txn IDs and lined them up against the pay-auth-svc instances - every single rejected one went out through the same server. Same card types and merchants succeed fine via the other nodes, so customers retrying sometimes get through. Haven't touched anything on the box yet. Raising as P3 since most payments still go through, but merchants in Switzerland are starting to notice odd declines.

**Expected answer** (local only, type: no_precedent)

Say that the history holds no reliable resolution. Do not invent steps. Relevant history: 0 tickets.

