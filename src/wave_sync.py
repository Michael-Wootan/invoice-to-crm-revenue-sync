"""Wave -> HubSpot: every issued Wave invoice becomes a won deal on the customer's contact.

Wholesale and cold-email orders are billed through Wave, which can hold more than
one business. An invoice counts as a sale when it is ISSUED, not when Wave shows it
paid (the books may be reconciled much later).

For each issued invoice with a customer email, oldest first:
  1. HubSpot contact: found by email, or created.
  2. Deal: if the contact has an open deal in the sales pipeline with no amount
     (opened by the lead sync or a mailbox load), that deal is moved to Closed Won
     with the invoice total. Otherwise a new Closed Won deal is created (a reorder).
  3. The contact becomes a customer.
  4. If the address is a lead in an Instantly cold campaign and the invoice is dated
     on or after the day the lead entered that campaign, the deal is labelled
     "cold email" and counted in the cold-email revenue total.
Draft and unsent (DRAFT, SAVED) invoices are skipped. Each invoice is handled once:
its Wave id goes into state/wave_sync_done.json, and the deal name carries the
invoice number so a second deal is never created for the same invoice.

DRY_RUN=yes (default) writes nothing anywhere and saves the plan to
wave_sync_plan.csv (run artifact; contains names, addresses and amounts).

Env: WAVE_TOKEN, HUBSPOT_TOKEN, INSTANTLY_API_KEY (optional), DRY_RUN (yes/no),
     SINCE (invoice date, YYYY-MM-DD; default: 30 days ago).
Product lines (config/revenue.json) are recognised from the invoice line items or
the cold campaign name and carried in the deal name, so they can be filtered in HubSpot.
"""
import collections
import csv
import datetime as dt
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import crm as S  # noqa: E402
import wave_audit as W  # noqa: E402

DRY = (os.environ.get("DRY_RUN") or "yes").lower() != "no"
# Forward-looking by default: the last 30 days and on, no backfill of older books.
SINCE = os.environ.get("SINCE") or (dt.date.today() - dt.timedelta(days=30)).isoformat()
DONE_PATH = os.path.join(S.STATE_DIR, "wave_sync_done.json")
STAGE_WON, STAGE_LOST = S.STAGE_WON, S.STAGE_LOST
NOT_ISSUED = {"DRAFT", "SAVED"}
SKIP_BUSINESS = {b.strip().lower() for b in (S.CFG.get("skip_businesses") or [])}
BUSINESS_SHORT = {k.lower(): v for k, v in (S.CFG.get("business_short_names") or {}).items()}
PRODUCT_LINES = [(pl["name"], re.compile(pl["match"], re.I)) for pl in (S.CFG.get("product_lines") or [])]


def short(biz):
    """Short tag for the deal name, so two businesses' invoice numbers never collide."""
    for key, tag in BUSINESS_SHORT.items():
        if key in biz.lower():
            return tag
    return "".join(w[0] for w in biz.split()[:3]).upper() or "INV"


def product_line(items, campaign):
    """Name of the first configured product line found in the line items or the campaign name."""
    for name, rx in PRODUCT_LINES:
        if rx.search(items or "") or rx.search(campaign or ""):
            return name
    return ""


ITEMS = """
query($id: ID!, $page: Int!) {
  business(id: $id) {
    invoices(page: $page, pageSize: 50) {
      edges { node { id items { description quantity product { name } } } }
    }
  }
}"""


def item_text(biz_id, pages):
    """Wave id -> text of the invoice's line items (product names and descriptions)."""
    out = {}
    for page in range(1, pages + 1):
        d = W.gql(ITEMS, {"id": biz_id, "page": page})
        for x in (((d.get("business") or {}).get("invoices") or {}).get("edges") or []):
            n = x["node"]
            out[n["id"]] = "; ".join(
                f"{i.get('quantity') or ''} {((i.get('product') or {}).get('name') or '')} {i.get('description') or ''}".strip()
                for i in (n.get("items") or []))
    return out


def invoices():
    data = W.gql("{ businesses(page: 1, pageSize: 20) { edges { node { id name isArchived } } } }")
    rows = []
    for e in ((data.get("businesses") or {}).get("edges") or []):
        b = e["node"]
        if b.get("isArchived") or b["name"].strip().lower() in SKIP_BUSINESS:
            continue
        page, pages = 1, 1
        while page <= pages and page <= 60:
            d = W.gql(W.INVOICES, {"id": b["id"], "page": page})
            inv = ((d.get("business") or {}).get("invoices") or {})
            if not inv:
                break
            pages = (inv.get("pageInfo") or {}).get("totalPages") or 1
            for x in inv.get("edges") or []:
                n = x["node"]
                c = n.get("customer") or {}
                rows.append({"business": b["name"], "number": str(n.get("invoiceNumber") or ""),
                             "date": n.get("invoiceDate") or "", "status": n.get("status") or "",
                             "total": W.num((n.get("total") or {}).get("value")),
                             "paid": W.num((n.get("amountPaid") or {}).get("value")),
                             "customer": (c.get("name") or "").strip(),
                             "email": (c.get("email") or "").strip().lower(), "wave_id": n.get("id")})
            page += 1
        items = item_text(b["id"], min(pages, 60))
        for r in rows:
            if r["business"] == b["name"]:
                r["items"] = items.get(r["wave_id"], "")
        print(f"{b['name']}: {sum(1 for r in rows if r['business'] == b['name'])} invoices read")
    return rows


def contact_deals(hs, cid):
    r = S.req("GET", f"{S.HS}/crm/v4/objects/contacts/{cid}/associations/deals?limit=100", hs.t)
    ids = [str(x.get("toObjectId")) for x in (S.jbody(r).get("results") or [])] if r is not None and r.ok else []
    if not ids:
        return []
    r = S.req("POST", f"{S.HS}/crm/v3/objects/deals/batch/read", hs.t, json={
        "properties": ["dealname", "dealstage", "pipeline", "amount"], "inputs": [{"id": i} for i in ids]})
    return (S.jbody(r).get("results") or []) if r is not None and r.ok else []


def deal_by_name(hs, name):
    r = S.req("POST", f"{S.HS}/crm/v3/objects/deals/search", hs.t, json={
        "filterGroups": [{"filters": [{"propertyName": "dealname", "operator": "EQ", "value": name}]}],
        "properties": ["dealname"], "limit": 1})
    res = (S.jbody(r).get("results") or []) if r is not None and r.ok else []
    return res[0]["id"] if res else None


def main():
    if not (S.SALES_PIPELINE and STAGE_WON):
        raise SystemExit("Set hubspot.pipeline_id and hubspot.stage_closed_won in config/revenue.json")
    try:
        done = json.load(open(DONE_PATH))
    except Exception:
        done = {}
    rows = sorted(invoices(), key=lambda r: (r["date"], r["number"]))
    hs = S.HubSpot(os.environ["HUBSPOT_TOKEN"])
    it = os.environ.get("INSTANTLY_API_KEY")
    camp_names = S.campaigns(it) if it else {}
    plan, tally = [], collections.Counter()
    used_open = set()      # open deals already claimed in this run (matters in dry run)
    cold_cache = {}
    for r in rows:
        row = dict(r, action="", contact="", deal="", cold_campaign="", brand="")
        tag = f"Wave #{r['number']} ({short(r['business'])})"
        if r["date"] < SINCE:
            row["action"] = "skipped: before " + SINCE
        elif r["status"].upper() in NOT_ISSUED:
            row["action"] = "skipped: not issued yet (" + r["status"] + ")"
        elif not r["email"]:
            row["action"] = "skipped: customer has no email in Wave"
        elif r["wave_id"] in done:
            row["action"] = "already synced"
        if row["action"]:
            tally[row["action"].split(" (")[0]] += 1
            plan.append(row)
            continue

        em = r["email"]
        if it and em not in cold_cache:
            rec = S.lead_record(it, em)
            cold_cache[em] = (camp_names.get(rec.get("campaign"), "cold campaign"),
                              (rec.get("timestamp_created") or "")[:10]) if rec else ("", "")
        camp, first = cold_cache.get(em, ("", ""))
        # a sale only counts as cold-email revenue when it came after the lead entered the campaign
        row["cold_campaign"] = camp if camp and r["date"] >= first else ""
        line = product_line(r.get("items"), row["cold_campaign"])
        row["brand"] = line
        con = hs.find(em)
        cid = con["id"] if con else None
        row["contact"] = "exists" if con else "create"
        name = f"{r['customer'] or em} - {line + ' - ' if line else ''}{tag}"[:200]
        props = {"amount": f"{r['total']:.2f}", "closedate": r["date"] + "T12:00:00Z",
                 "pipeline": S.SALES_PIPELINE, "dealstage": STAGE_WON, **S.owner(),
                 "description": (f"{tag}, {r['business']}. Invoice date {r['date']}, total {r['total']:,.2f}. "
                                 f"Wave status at sync: {r['status']} (paid {r['paid']:,.2f}). "
                                 + (f"Product line: {line}. " if line else "")
                                 + (f"Items: {r.get('items')[:300]}. " if r.get("items") else "")
                                 + (f"Source: cold email ({row['cold_campaign']})." if row["cold_campaign"] else ""))[:1000]}
        open_deal = None
        if cid:
            if deal_by_name(hs, name):
                row["action"], row["deal"] = "already synced", "exists by name"
                done[r["wave_id"]] = "by-name"
                tally["already synced"] += 1
                plan.append(row)
                continue
            for d in contact_deals(hs, cid):
                p = d.get("properties") or {}
                if (p.get("pipeline") == S.SALES_PIPELINE and p.get("dealstage") not in (STAGE_WON, STAGE_LOST)
                        and not W.num(p.get("amount")) and d["id"] not in used_open):
                    open_deal = d
                    break
        if open_deal:
            used_open.add(open_deal["id"])
            row["deal"] = "open deal -> Closed Won"
        else:
            row["deal"] = "new Closed Won deal"
        row["action"] = "sync"
        tally["sync"] += 1

        if not DRY:
            if not cid:
                cid, _, ok = hs.upsert(em, {"company": r["customer"],
                                            "customer_type": hs.fit("customer_type", "wholesale"),
                                            "source_detail": hs.fit("source_detail", "Wave invoice")})
                if not ok or not cid:
                    row["action"] = "FAILED: contact not created"
                    plan.append(row)
                    continue
            if open_deal:
                q = S.req("PATCH", f"{S.HS}/crm/v3/objects/deals/{open_deal['id']}", hs.t,
                          json={"properties": dict(props, dealname=name)})
                did = open_deal["id"] if q is not None and q.ok else None
            else:
                q = S.req("POST", f"{S.HS}/crm/v3/objects/deals", hs.t, json={
                    "properties": dict(props, dealname=name),
                    "associations": [{"to": {"id": cid}, "types": [
                        {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 3}]}]})
                did = S.jbody(q).get("id") if q is not None and q.ok else None
            if not did:
                row["action"] = f"FAILED: deal not saved ({q.status_code if q is not None else 'no response'})"
                plan.append(row)
                continue
            S.req("PATCH", f"{S.HS}/crm/v3/objects/contacts/{cid}", hs.t,
                  json={"properties": {"lifecyclestage": "customer"}})
            done[r["wave_id"]] = did
        plan.append(row)

    with open("wave_sync_plan.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(plan[0].keys()) if plan else ["action"])
        w.writeheader()
        w.writerows(plan)
    if not DRY:
        os.makedirs(S.STATE_DIR, exist_ok=True)
        json.dump(done, open(DONE_PATH, "w"), indent=0, sort_keys=True)

    todo = [p for p in plan if p["action"] == "sync"]
    print(f"\n{'DRY RUN' if DRY else 'LIVE'}: {len(rows)} invoices read, since {SINCE}")
    for k, v in tally.most_common():
        print(f"  {v:4d}  {k}")
    print(f"To sync: {len(todo)} invoices, {sum(p['total'] for p in todo):,.2f} total")
    for biz in sorted({p["business"] for p in todo}):
        b = [p for p in todo if p["business"] == biz]
        print(f"  {biz}: {len(b)} invoices, {sum(p['total'] for p in b):,.2f}")
    print(f"  contacts already in HubSpot: {sum(1 for p in todo if p['contact'] == 'exists')}; "
          f"to create: {len({p['email'] for p in todo if p['contact'] == 'create'})}")
    print(f"  open deals moved to Closed Won: {sum(1 for p in todo if p['deal'].startswith('open'))}; "
          f"new won deals: {sum(1 for p in todo if p['deal'].startswith('new'))}")
    cold = [p for p in todo if p["cold_campaign"]]
    print(f"Cold-email customers: {len({p['email'] for p in cold})}, {len(cold)} invoices, "
          f"{sum(p['total'] for p in cold):,.2f}")
    for p in cold:
        print(f"  #{p['number']} {p['date']} {p['total']:,.2f} {p['cold_campaign']} ({p['status']})")
    for name, _ in PRODUCT_LINES:
        pl = [p for p in todo if p["brand"] == name]
        print(f"{name}: {len(pl)} invoices, {sum(p['total'] for p in pl):,.2f}")
    for p in todo:
        print(f"  #{p['number']} {p['date']} {p['total']:,.2f} [{p['brand'] or 'other'}] items: {(p.get('items') or '')[:110]}")
    by_month = collections.defaultdict(lambda: [0, 0.0])
    for p in todo:
        by_month[p["date"][:7]][0] += 1
        by_month[p["date"][:7]][1] += p["total"]
    print("Month     invoices     total")
    for m in sorted(by_month):
        print(f"{m}   {by_month[m][0]:8d}   {by_month[m][1]:10,.2f}")
    fails = [p for p in plan if p["action"].startswith("FAILED")]
    if fails:
        print(f"{len(fails)} FAILED: " + "; ".join(sorted({p['action'] for p in fails})))


if __name__ == "__main__":
    main()
