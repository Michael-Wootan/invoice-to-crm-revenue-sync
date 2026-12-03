"""HubSpot and Instantly helpers shared by the invoice sync.

Small on purpose: a retrying request, contact find and upsert, and the two
Instantly lookups used to attribute an invoice to a cold campaign.
"""
import json
import os
import time

import requests

HS = "https://api.hubapi.com"
IN = "https://api.instantly.ai/api/v2"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_DIR = os.environ.get("CONFIG_DIR") or os.path.join(ROOT, "config")
STATE_DIR = os.environ.get("STATE_DIR") or os.path.join(ROOT, "state")


def load_config():
    """config/revenue.json, falling back to the example file so a dry run works on a fresh copy."""
    for name in ("revenue.json", "revenue.example.json"):
        path = os.path.join(CONFIG_DIR, name)
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
    raise SystemExit("No config/revenue.json (copy config/revenue.example.json)")


CFG = load_config()
_HS = CFG.get("hubspot") or {}
OWNER_ID = os.environ.get("HUBSPOT_OWNER_ID") or _HS.get("owner_id") or ""
SALES_PIPELINE = os.environ.get("HUBSPOT_PIPELINE_ID") or _HS.get("pipeline_id") or ""
STAGE_WON = _HS.get("stage_closed_won") or ""
STAGE_LOST = _HS.get("stage_closed_lost") or ""


def owner():
    return {"hubspot_owner_id": OWNER_ID} if OWNER_ID else {}


def req(method, url, token, **kw):
    for attempt in range(4):
        try:
            r = requests.request(method, url, timeout=45, headers={
                "Authorization": f"Bearer {token}", "Content-Type": "application/json",
                "Accept": "application/json"}, **kw)
        except Exception:
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code in (429, 500, 502, 503):
            time.sleep(3 * (attempt + 1))
            continue
        return r
    return None


def jbody(r):
    try:
        return r.json()
    except Exception:
        return {}


def campaigns(token):
    r = req("GET", f"{IN}/campaigns?limit=100", token)
    return {c["id"]: c.get("name", "") for c in (jbody(r).get("items") or [])} if r is not None and r.ok else {}


def lead_record(token, email):
    r = req("POST", f"{IN}/leads/list", token, json={"search": email, "limit": 1})
    items = (jbody(r).get("items") or []) if r is not None and r.ok else []
    for l in items:
        if (l.get("email") or "").lower() == email:
            return l
    return {}


class HubSpot:
    def __init__(self, token):
        self.t = token
        r = req("GET", f"{HS}/crm/v3/properties/contacts", token)
        self.props = {p["name"]: p for p in (jbody(r).get("results") or [])} if r is not None and r.ok else {}

    def fit(self, name, value):
        """Return a value this property will accept, or None."""
        p = self.props.get(name)
        if not p or not value:
            return None
        opts = p.get("options") or []
        if not opts:
            return str(value)[:500]
        for o in opts:
            if str(value).lower() in (o["value"].lower(), (o.get("label") or "").lower()):
                return o["value"]
        return None

    def find(self, email):
        r = req("POST", f"{HS}/crm/v3/objects/contacts/search", self.t, json={
            "filterGroups": [{"filters": [{"propertyName": "email", "operator": "EQ", "value": email}]}],
            "properties": ["email", "hs_lead_status", "lifecyclestage", "lead_source", "next_step",
                           "firstname", "lastname", "company", "num_associated_deals"], "limit": 1})
        res = (jbody(r).get("results") or []) if r is not None and r.ok else []
        return res[0] if res else None

    def upsert(self, email, props):
        props = {k: v for k, v in props.items() if v not in (None, "")}
        ex = self.find(email)
        if ex:
            keep = ex.get("properties") or {}
            patch = {k: v for k, v in props.items()
                     if k in ("hs_lead_status", "next_step") or not keep.get(k)}
            patch.pop("email", None)
            r = req("PATCH", f"{HS}/crm/v3/objects/contacts/{ex['id']}", self.t, json={"properties": patch})
            return ex["id"], "updated", r is not None and r.ok
        r = req("POST", f"{HS}/crm/v3/objects/contacts", self.t, json={
            "properties": dict(props, email=email, **owner())})
        return (jbody(r).get("id") if r is not None else None), "created", r is not None and r.ok
