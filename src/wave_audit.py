"""Wave audit (READ ONLY): what invoices exist in Wave and can we match them to leads?

First step of the Wave -> HubSpot sync. Reads businesses, customers and invoices
from Wave's GraphQL API and writes nothing anywhere. Prints counts to the log
(no customer addresses) and saves wave_invoices.csv as a run artifact (contains
names, addresses and amounts).

Env: WAVE_TOKEN (Wave full access token), WAVE_BUSINESS (optional business name
filter), FIND (optional comma-separated words to look for in customer names).
"""
import collections
import csv
import json
import os
import sys

import requests

URL = "https://gql.waveapps.com/graphql/public"
TOKEN = "".join((os.environ.get("WAVE_TOKEN") or "").split())  # tolerate a secret saved with stray whitespace


def gql(query, variables=None):
    r = requests.post(URL, timeout=60, json={"query": query, "variables": variables or {}},
                      headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    try:
        body = r.json()
    except Exception:
        print(f"Wave returned HTTP {r.status_code}, not JSON: {r.text[:300]}")
        sys.exit(1)
    if r.status_code != 200 or body.get("errors"):
        print(f"Wave HTTP {r.status_code}; errors: {json.dumps(body.get('errors'))[:1500]}")
    return body.get("data") or {}


INVOICES = """
query($id: ID!, $page: Int!) {
  business(id: $id) {
    invoices(page: $page, pageSize: 50) {
      pageInfo { currentPage totalPages totalCount }
      edges { node {
        id invoiceNumber invoiceDate createdAt status
        total { value currency { code } }
        amountDue { value }
        amountPaid { value }
        customer { id name email }
      } }
    }
  }
}"""


def num(v):
    try:
        return float(str(v or 0).replace(",", ""))
    except ValueError:
        return 0.0


def main():
    data = gql("{ businesses(page: 1, pageSize: 20) { edges { node { id name isArchived } } } }")
    biz = [e["node"] for e in ((data.get("businesses") or {}).get("edges") or [])]
    print(f"Businesses visible to this token: {len(biz)}")
    for b in biz:
        print(f"  - {b['name']}{' (archived)' if b.get('isArchived') else ''}")
    want = (os.environ.get("WAVE_BUSINESS") or "").lower()
    find = [w.strip().lower() for w in (os.environ.get("FIND") or "").split(",") if w.strip()]
    rows = []
    for b in biz:
        if b.get("isArchived") or (want and want not in b["name"].lower()):
            continue
        page, pages = 1, 1
        while page <= pages and page <= 40:
            d = gql(INVOICES, {"id": b["id"], "page": page})
            inv = ((d.get("business") or {}).get("invoices") or {})
            if not inv:
                break
            pages = (inv.get("pageInfo") or {}).get("totalPages") or 1
            if page == 1:
                print(f"\n{b['name']}: {(inv.get('pageInfo') or {}).get('totalCount')} invoices")
            for e in inv.get("edges") or []:
                n = e["node"]
                c = n.get("customer") or {}
                rows.append({"business": b["name"], "number": n.get("invoiceNumber"),
                             "date": n.get("invoiceDate"), "created": n.get("createdAt"),
                             "status": n.get("status"),
                             "total": num((n.get("total") or {}).get("value")),
                             "paid": num((n.get("amountPaid") or {}).get("value")),
                             "due": num((n.get("amountDue") or {}).get("value")),
                             "currency": (((n.get("total") or {}).get("currency")) or {}).get("code"),
                             "customer": c.get("name"), "email": c.get("email"), "wave_id": n.get("id")})
            page += 1
    if not rows:
        print("No invoices read.")
        return
    with open("wave_invoices.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print(f"\nInvoices read: {len(rows)}; with a customer email: {sum(1 for r in rows if r['email'])}")
    by_status = collections.Counter(r["status"] for r in rows)
    print("By status: " + ", ".join(f"{k} {v}" for k, v in by_status.most_common()))
    by_month = collections.defaultdict(lambda: [0, 0.0, 0.0])
    for r in rows:
        m = (r["date"] or "")[:7]
        by_month[m][0] += 1
        by_month[m][1] += r["total"]
        by_month[m][2] += r["paid"]
    print("\nMonth     invoices   invoiced       paid")
    for m in sorted(by_month, reverse=True)[:8]:
        n, t, p = by_month[m]
        print(f"{m}   {n:8d}   {t:10,.2f}   {p:10,.2f}")
    for word in find:
        hits = [r for r in rows if word in (r["customer"] or "").lower()]
        print(f"\nCustomer name contains '{word}': {len(hits)} invoice(s)")
        for r in hits[:10]:
            print(f"  #{r['number']} {r['date']} {r['status']} total {r['total']:,.2f} paid {r['paid']:,.2f}")


if __name__ == "__main__":
    main()
