# Invoice to CRM Revenue Sync: issued invoices become closed-won deals, with cold-email revenue attributed

A daily job that reads issued invoices from Wave accounting and records each one in HubSpot as a Closed Won deal on the customer's contact. When the customer was a lead in an Instantly cold campaign before the invoice date, the deal is marked as cold-email revenue.

## The problem

Wholesale orders were invoiced in Wave. Leads and deals lived in HubSpot. Cold email ran in Instantly. A deal could be opened when a lead asked for a quote, but nothing ever closed it, so the pipeline filled with open deals that had in fact been won, and the question "how much revenue did cold email produce?" had no answer short of matching invoices to campaigns by hand.

## What it does

`src/wave_audit.py` is the read-only first step. It lists the businesses the token can see, reads every invoice through Wave's GraphQL API, prints counts by status and by month (no customer addresses in the log), and saves the invoices as a CSV artifact. It writes nothing anywhere.

`src/wave_sync.py` runs daily. For each invoice, oldest first:

1. Skips it if it is dated before `SINCE`, is still a draft, has no customer email, or was already synced.
2. Finds the HubSpot contact by email, or creates it.
3. If the contact has an open deal in the sales pipeline with no amount, moves that deal to Closed Won with the invoice total. Otherwise creates a new Closed Won deal, which is how a reorder is recorded.
4. Sets the contact's lifecycle stage to customer.
5. Looks the address up in Instantly. If the lead entered a cold campaign on or before the invoice date, the deal description names the campaign and the invoice is counted in the cold-email revenue total.
6. Tags the deal with a product line when the invoice line items or the campaign name match one configured in `config/revenue.json`.

The run log ends with totals: invoices and revenue to sync by business, contacts found and created, open deals closed and new deals made, cold-email customers and revenue, each product line, and a month-by-month table.

## Architecture

```mermaid
flowchart TD
  W[(Wave GraphQL API<br/>businesses, invoices, line items)] --> F{Issued, has email,<br/>on or after SINCE,<br/>not synced yet?}
  F -- no --> SK[Skipped, with the reason<br/>in the plan]
  F -- yes --> C[HubSpot contact<br/>find by email or create]
  C --> D{Open deal with no amount<br/>in the sales pipeline?}
  D -- yes --> WON1[Move it to Closed Won<br/>with the invoice total]
  D -- no --> WON2[New Closed Won deal<br/>a reorder]
  I[(Instantly<br/>lead record + campaign)] --> A{Lead entered the campaign<br/>on or before the invoice date?}
  A -- yes --> COLD[Marked cold email<br/>counted in the revenue total]
  WON1 --> ST[(state/wave_sync_done.json)]
  WON2 --> ST
  WON1 --> P[wave_sync_plan.csv<br/>run artifact]
  WON2 --> P
  COLD --> P
```

## Key design decisions

**Audit before sync.** The read-only audit was built and run first, to see what Wave actually returned (statuses, missing emails, amounts with thousands separators) before any code was allowed to write to the CRM.

**Issued means sold.** An invoice counts when it is issued, not when the accounting tool shows it paid, because payments are reconciled long after the sale. The paid amount at sync time is kept in the deal description.

**Attribution needs the right order of events.** An invoice only counts as cold-email revenue when it is dated on or after the day the lead entered the campaign. A long-standing customer who was later added to a campaign does not turn their old orders into cold-email wins.

**Close the open deal before making a new one.** The lead sync opens a deal with no amount when a lead asks for a quote. The first invoice closes that deal, so the pipeline shows the path from inquiry to sale. Later invoices become new won deals.

**Idempotent at two levels.** Each synced Wave invoice id is stored with its deal id. The deal name also carries the invoice number and a business tag, and the job searches for that name before creating anything, so a lost state file cannot produce duplicate deals.

**Dry run is the default.** With `DRY_RUN=yes` nothing is written to HubSpot or to state. The full plan is saved, including which open deals would be claimed, and a deal claimed once in a dry run is not offered to a second invoice.

**Forward-looking by default.** `SINCE` defaults to 30 days ago. Backfilling older books is a deliberate choice, made by passing an earlier date.

**More than one business.** A Wave login can hold several businesses. Each is read, archived and skipped ones are left out, and the business tag in the deal name keeps two businesses' invoice numbers from colliding.

## Repository layout

```
src/wave_audit.py             read-only: businesses, invoices, counts, CSV
src/wave_sync.py              invoices to won deals, attribution, plan and totals
src/crm.py                    HubSpot and Instantly helpers, config loading
config/revenue.example.json   pipeline ids, business tags, product lines
scripts/test_wave_sync.py     offline tests
.github/workflows/            daily sync and the audit by hand
```

## Setup

Requires Python 3.10+, a Wave full access token and a HubSpot private app token. Instantly is optional; without it no invoice is attributed to a campaign.

```bash
pip install -r requirements.txt
cp .env.example .env                                   # fill in values
cp config/revenue.example.json config/revenue.json     # your pipeline and stage ids
python scripts/test_wave_sync.py                       # offline
set -a; source .env; set +a
python src/wave_audit.py                               # read-only look at the invoices
python src/wave_sync.py                                # dry run: writes nothing, saves the plan
DRY_RUN=no python src/wave_sync.py
```

| Variable | Purpose |
|---|---|
| `WAVE_TOKEN` | Businesses, invoices and line items |
| `HUBSPOT_TOKEN` | Contacts and deals |
| `INSTANTLY_API_KEY` | Optional campaign attribution |
| `DRY_RUN`, `SINCE` | The write switch and the earliest invoice date |
| `WAVE_BUSINESS`, `FIND` | Audit filters |
| `HUBSPOT_OWNER_ID`, `HUBSPOT_PIPELINE_ID` | Optional overrides of `config/revenue.json` |
| `CONFIG_DIR`, `STATE_DIR` | Override the `config/` and `state/` locations |

Scheduled runs are off by default. Set the repository variable `ENABLE_SCHEDULE` to `true` to turn the schedule on; manual runs from the Actions tab always work.

Related: [instantly-hubspot-lead-sync](https://github.com/Michael-Wootan/instantly-hubspot-lead-sync) opens the deals this job closes.

---

Extracted from a production automation suite I built and ran for a live e-commerce and B2B wholesale business, 2026.

© Michael Wootan. Source shared for portfolio review; all rights reserved.
