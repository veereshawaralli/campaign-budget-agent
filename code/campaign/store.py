"""Explicit source boundaries. No result file access."""
import csv
import re
import sqlite3
from pathlib import Path
from .schema import Request

TABLES = ("case_scopes", "delivery_report", "ads", "ad_limits", "outcome_reports",
          "secondary_reports", "ab_tests", "video_segment_metrics")
KEYS = dict(zip(TABLES, ("scope_id", "delivery_id", "ad_id", "limit_id", "report_id",
                         "report_id", "comparison_id", "segment_report_id")))


def requests(root, samples):
    name = "sample_marketing_requests.csv" if samples else "marketing_requests.csv"
    with (Path(root)/name).open(encoding="utf-8-sig", newline="") as file:
        rows = [Request.parse(row) for row in csv.DictReader(file)]
    if len({x.case_id for x in rows}) != len(rows):
        raise ValueError("Duplicate requests")
    return rows


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.db = sqlite3.connect(":memory:", uri=True)
        self.db.row_factory = sqlite3.Row
        for table in TABLES:
            url = (self.root/(table+".sqlite")).as_uri() + "?mode=ro&immutable=1"
            self.db.execute("ATTACH ? AS db_"+table, (url,))
        self.db.execute("PRAGMA query_only=ON")
        self.briefs = {}
        for path in sorted((self.root/"campaign_briefs").glob("*.md")):
            brief = path.read_text(encoding="utf-8")
            campaign = re.search(r"Campaign ID\*\*\s+" + chr(96) + r"([^" + chr(96) + "]+)", brief)[1]
            if campaign in self.briefs:
                raise ValueError("Duplicate campaign brief")
            self.briefs[campaign] = brief

    def close(self):
        self.db.close()

    def load(self, req):
        cutoff = req.as_of.isoformat()
        logs = []

        def fetch(table, field, ids, dated=None):
            ids = sorted(set(ids))
            if not ids:
                return []
            sql = f"SELECT * FROM {table} WHERE {field} IN ({','.join('?' for _ in ids)})"
            if dated:
                sql += f" AND {dated} <= ?"
            rows = [dict(r) for r in self.db.execute(sql+" ORDER BY "+KEYS[table]+", 1, 2, 3",
                                                    ids+([cutoff] if dated else []))]
            logs.append(dict(tool=table, field=field, ids=ids, cutoff=cutoff if dated else None,
                             returned=[r[KEYS[table]] for r in rows]))
            return rows

        scopes = fetch("case_scopes", "case_id", [req.case_id])
        scope_ids = [x["scope_id"] for x in scopes]
        flights = fetch("delivery_report", "scope_id", scope_ids, "delivery_date")
        named = set(re.findall(r"\bdelivery_\w+", req.question))
        external = fetch("delivery_report", "delivery_id",
                         named-{x["delivery_id"] for x in flights}, "delivery_date")
        peers = fetch("case_scopes", "scope_id", [x["scope_id"] for x in external])
        external = [x for x in external if any(y["case_id"] is None and
                    y["scope_id"] == x["scope_id"] for y in peers)]
        ads = fetch("ads", "ad_id", [x["ad_id"] for x in flights+external])
        catalog = {x["ad_id"]: x for x in ads if x["campaign_id"] == req.campaign_id}
        if any(catalog[x["ad_id"]]["ad_source"] != "campaign" for x in flights):
            raise ValueError("Client ownership mismatch")
        external = [x for x in external if catalog.get(x["ad_id"], {}).get("ad_source") == "peer"]
        if re.search(r"\bpeer\b", req.question, re.I):
            for ad in fetch("ads", "campaign_id", [req.campaign_id]):
                if ad["ad_source"] == "peer":
                    catalog[ad["ad_id"]] = ad
            if not named:
                ids = [i for i,a in catalog.items() if a["ad_source"]=="peer"]
                candidates = fetch("delivery_report","ad_id",ids,"delivery_date")
                peers = [s for s in fetch("case_scopes","scope_id",[f["scope_id"] for f in candidates])
                         if s["case_id"] is None and s["region"] in {v["region"] for v in scopes if v["eligible"]}]
                external = [f for f in candidates if f["scope_id"] in {s["scope_id"] for s in peers}]
        ids = [x["delivery_id"] for x in flights+external]
        data = dict(brief=self.briefs[req.campaign_id], case_scopes=scopes,
                    delivery_report=flights, ads=list(catalog.values()),
                    peer_deliveries=external, peer_scopes=[s for s in peers if s["case_id"] is None],
                    ad_limits=fetch("ad_limits", "scope_id", scope_ids, "reported_on"),
                    calls=logs)
        for table in TABLES[4:]:
            data[table] = fetch(table, "delivery_id", ids, "reported_on")
        return data
