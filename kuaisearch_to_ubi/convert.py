"""Convert KuaiSearch Lite (plus translations) into UBI documents on disk. No OpenSearch here.

    kuaisearch-to-ubi convert --data-dir DATA --out-dir OUT [--english-only]

Reads recall_lite.jsonl (one search per row), items_lite.jsonl and translations.jsonl, and
writes queries.jsonl, events.jsonl, products.jsonl and manifest.json. Each output line is
{"_id": ..., "_source": ...}; `kuaisearch-to-ubi load` loads them.

Decisions the source does not settle, recorded in every document that depends on them:
- KuaiSearch's session_id holds exactly one search. Visits are rebuilt per user: a new visit
  starts when the gap to the user's previous search exceeds --gap time_index units.
- time_index has no documented unit. It is mapped to seconds after BASE so the order and the
  gaps survive; absolute times are not real (timestamp_origin "time_index_as_seconds").
- Clicks and purchases have no own time. They are placed 1 ms and 2 ms after their search so a
  purchase is strictly later than the search that showed the item (timestamp_origin
  "derived_after_search").
- user_query is the English translation when there is one, else the Chinese original; the
  original is always in query_attributes.query_text_zh.
- --english-only drops every Chinese field (query_text_zh, title_zh, category_zh, Chinese brand
  names), strips Chinese left inside translations, and drops searches with no English text
  left, with their events.
"""
import argparse
import datetime
import json
import os
import re
from collections import Counter

DATASET = "kuaisearch-lite"
APP = "kuaisearch"
BASE = datetime.datetime(2025, 1, 1)
OBJECT_ID_FIELD = "item_id"
# CJK ideographs, CJK punctuation, kana and full-width forms
CJK = re.compile(r"[\u2e80-\u303f\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\uff00-\uffef]+")


def english(text):
    """Text with Chinese removed and spaces collapsed; "" when nothing is left."""
    return " ".join(CJK.sub(" ", text or "").split())


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + "%03dZ" % (t.microsecond // 1000)


def load_translations(path):
    out = {}
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                r = json.loads(line)
                if r.get("en"):
                    out[r["zh"]] = r["en"]
    return out


def visits(rows, gap):
    """rows: one user's searches. Yields (visit number, rows in order)."""
    rows = sorted(rows, key=lambda r: (r["time_index"], r["session_id"]))
    n, cur = 0, [rows[0]]
    for prev, r in zip(rows, rows[1:]):
        if r["time_index"] - prev["time_index"] > gap:
            yield n, cur
            n, cur = n + 1, [r]
        else:
            cur.append(r)
    yield n, cur


def search_docs(r, session, tr, english_only=False):
    """One source search -> (query doc, [event docs]); docs are (_id, source).
    None when english_only and the query has no English text."""
    qid = "ks-%d" % r["session_id"]
    t = BASE + datetime.timedelta(seconds=r["time_index"])
    ts, ts_click, ts_buy = (iso(t + datetime.timedelta(milliseconds=k)) for k in (0, 1, 2))
    shown = [str(i) for i in r["impressed_item_ids"]]
    clicked = [str(i) for i in r["clicked_item_ids"]]
    bought = [str(i) for i in r["purchased_item_ids"]]
    en = tr.get(r["query"])
    if english_only:
        en = english(en)
        if not en:
            return None
    query = {
        "application": APP, "session_id": session, "query_id": qid, "timestamp": ts,
        "user_query": en or r["query"], "object_id_field": OBJECT_ID_FIELD,
        "query_response_hit_ids": shown,
        "query_attributes": {
            "dataset": DATASET, "source_session_id": r["session_id"],
            "user_id": str(r["user_id"]), "split": r["split"], "time_index": r["time_index"],
            "timestamp_origin": "time_index_as_seconds",
            "query_text_zh": r["query"], "query_text_translated": en is not None,
            "query_text_available": True, "query_vector_available": False,
            "result_list_available": True, "click_list_available": True,
            "returned_list_order": "source_order", "result_count": len(shown),
            "clicked_item_ids": clicked, "click_count": len(clicked),
            "purchase_count": len(bought)}}
    if english_only:
        del query["query_attributes"]["query_text_zh"]
    events = [("%s-search" % qid, {
        "application": APP, "action_name": "search", "query_id": qid, "session_id": session,
        "timestamp": ts, "message_type": "DERIVED",
        "message": "mirror of the recorded search; do not add to query counts",
        "event_attributes": {"timestamp_origin": "time_index_as_seconds",
                             "result_count": len(shown)}})]
    for action, items, when in (("click", clicked, ts_click), ("purchase", bought, ts_buy)):
        for k, item in enumerate(items, 1):
            ea = {"object": {"object_id": item, "object_id_field": OBJECT_ID_FIELD},
                  "timestamp_origin": "derived_after_search", "list_ordinal": k}
            if item in shown:  # list position, not a verified rank
                ea["returned_list_position"] = shown.index(item) + 1
            events.append(("%s-%s-%d" % (qid, action, k), {
                "application": APP, "action_name": action, "query_id": qid,
                "session_id": session, "timestamp": when, "event_attributes": ea}))
    return (qid, query), events


def product_doc(r, tr, english_only=False):
    names = [r["category_level%d_name" % k] for k in (1, 2, 3)]
    ids = [r["category_level%d_id" % k] for k in (1, 2, 3)]
    depth = next((k for k, n in enumerate(names) if not n or n == "UNKNOWN"), 3)
    path = [str(i) for i in ids[:depth]]
    doc = {
        "item_id": str(r["item_id"]), "sku": str(r["item_id"]),
        "title_zh": r["item_title"], "brand": r["brand_name"], "brand_id": r["brand_id"],
        "seller_id": r["seller_id"],
        "category_hash": "/".join(path) or None,  # path of category ids, one string per product
        "category_ancestors": ["/".join(path[:i]) for i in range(1, depth + 1)],
        "category_depth": depth,
        "category_zh": names[:depth], "category_en": [tr.get(n, n) for n in names[:depth]],
        "price_bucket": None}
    if english_only:
        for k in ("title_zh", "category_zh"):
            del doc[k]
        doc["category_en"] = [english(tr.get(n)) or None for n in names[:depth]]
        doc["brand"] = r["brand_name"] if r["brand_name"] and not CJK.search(r["brand_name"]) else None
    return str(r["item_id"]), doc


def write(path, docs):
    n = 0
    with open(path, "w") as f:
        for _id, src in docs:
            f.write(json.dumps({"_id": _id, "_source": src}, ensure_ascii=False) + "\n")
            n += 1
    return n


def main(argv=None):
    a = argparse.ArgumentParser(prog="kuaisearch-to-ubi convert")
    a.add_argument("--data-dir", required=True)
    a.add_argument("--out-dir", required=True)
    a.add_argument("--gap", type=int, default=300,
                   help="time_index units between a user's searches that start a new visit")
    a.add_argument("--english-only", action="store_true", help="drop all Chinese text")
    o = a.parse_args(argv)
    data, out = os.path.expanduser(o.data_dir), os.path.expanduser(o.out_dir)
    os.makedirs(out, exist_ok=True)
    tr = load_translations(os.path.join(data, "translations.jsonl"))

    by_user = {}
    with open(os.path.join(data, "recall_lite.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            by_user.setdefault(r["user_id"], []).append(r)

    stats, referenced = Counter(), set()
    with open(os.path.join(out, "queries.jsonl"), "w") as fq, \
            open(os.path.join(out, "events.jsonl"), "w") as fe:
        for user, rows in by_user.items():
            for n, visit in visits(rows, o.gap):
                session = "u%d-v%d" % (user, n)
                docs = [(r, search_docs(r, session, tr, o.english_only)) for r in visit]
                stats["searches_dropped_no_english"] += sum(d is None for _, d in docs)
                docs = [(r, d) for r, d in docs if d]
                if not docs:
                    continue
                stats["sessions"] += 1
                stats["sessions_multi_search"] += len(docs) > 1
                stats["sessions_with_purchase"] += any(r["purchased_item_ids"] for r, _ in docs)
                for r, ((qid, q), events) in docs:
                    fq.write(json.dumps({"_id": qid, "_source": q}, ensure_ascii=False) + "\n")
                    stats["queries"] += 1
                    stats["queries_translated"] += q["query_attributes"]["query_text_translated"]
                    for _id, e in events:
                        fe.write(json.dumps({"_id": _id, "_source": e}, ensure_ascii=False) + "\n")
                        stats["event:" + e["action_name"]] += 1
                    referenced.update(q["query_response_hit_ids"])
                    referenced.update(map(str, r["clicked_item_ids"]))
                    referenced.update(map(str, r["purchased_item_ids"]))

    def products():
        with open(os.path.join(data, "items_lite.jsonl")) as f:
            for line in f:
                r = json.loads(line)
                if str(r["item_id"]) in referenced:
                    yield product_doc(r, tr, o.english_only)

    stats["products"] = write(os.path.join(out, "products.jsonl"), products())
    stats["products_referenced_missing"] = len(referenced) - stats["products"]
    manifest = {"dataset": DATASET, "gap_time_index_units": o.gap, "english_only": o.english_only, "base_time": iso(BASE),
                "translations_available": len(tr), "stats": dict(stats),
                "created": iso(datetime.datetime.now(datetime.timezone.utc))}
    with open(os.path.join(out, "manifest.json"), "w") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    print(json.dumps(manifest, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
