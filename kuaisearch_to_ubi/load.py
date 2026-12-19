"""Load converted KuaiSearch UBI documents (convert.py output) into OpenSearch.

    kuaisearch-to-ubi load --in-dir OUT --prefix kuaisearch --url http://127.0.0.1:9200 \
        [--version 2] [--aliases]

Creates <prefix>-ubi-queries-v<N>, <prefix>-ubi-events-v<N> and <prefix>-products-v<N> with
explicit mappings, refuses any that already exist, bulk-loads, then checks each count against
manifest.json. --aliases points <prefix>_queries / _events / _products, the names the plugin
reads, at the new indices, moving them off older ones; older indices are kept.
"""
import argparse
import json
import os
import sys

from opensearchpy import OpenSearch, helpers

KW = {"type": "keyword"}
INT = {"type": "integer"}
LONG = {"type": "long"}
BOOL = {"type": "boolean"}
DATE = {"type": "date", "format": "strict_date_optional_time||epoch_millis"}
TXT = {"type": "text", "fields": {"keyword": {"type": "keyword", "ignore_above": 512}}}


def obj(**props):
    return {"dynamic": "strict", "properties": props}


MAPPINGS = {
    "queries": obj(
        application=KW, session_id=KW, query_id=KW, timestamp=DATE, user_query=KW,
        object_id_field=KW, query_response_hit_ids=KW,
        query_attributes=obj(
            dataset=KW, source_session_id=LONG, user_id=KW, split=KW, time_index=LONG,
            timestamp_origin=KW, query_text_zh=KW, query_text_translated=BOOL,
            query_text_available=BOOL, query_vector_available=BOOL, result_list_available=BOOL,
            click_list_available=BOOL, returned_list_order=KW, result_count=INT,
            clicked_item_ids=KW, click_count=INT, purchase_count=INT)),
    "events": obj(
        application=KW, action_name=KW, query_id=KW, session_id=KW, timestamp=DATE,
        message_type=KW, message={"type": "keyword", "index": False, "doc_values": False},
        event_attributes=obj(
            object=obj(object_id=KW, object_id_field=KW), position=obj(ordinal=INT),
            timestamp_origin=KW, list_ordinal=INT, returned_list_position=INT,
            result_count=INT)),
    "products": obj(
        item_id=KW, sku=KW, title_zh=TXT, brand=KW, brand_id=LONG, seller_id=LONG,
        category_hash=KW, category_ancestors=KW, category_depth=INT, category_zh=KW,
        category_en=KW, price_bucket=INT),
}
FILES = {"queries": "queries.jsonl", "events": "events.jsonl", "products": "products.jsonl"}
EXPECTED = {"queries": lambda s: s["queries"], "products": lambda s: s["products"],
            "events": lambda s: sum(v for k, v in s.items() if k.startswith("event:"))}


def names(prefix, version=1):
    return {"queries": "%s-ubi-queries-v%d" % (prefix, version),
            "events": "%s-ubi-events-v%d" % (prefix, version),
            "products": "%s-products-v%d" % (prefix, version)}


def actions(path, index):
    with open(path) as f:
        for line in f:
            d = json.loads(line)
            yield {"_op_type": "index", "_index": index, "_id": d["_id"], "_source": d["_source"]}


def main(argv=None):
    a = argparse.ArgumentParser(prog="kuaisearch-to-ubi load")
    a.add_argument("--in-dir", required=True)
    a.add_argument("--prefix", required=True)
    a.add_argument("--url", default=os.environ.get("OPENSEARCH_URL"))
    a.add_argument("--version", type=int, default=1)
    a.add_argument("--aliases", action="store_true")
    o = a.parse_args(argv)
    if not o.url:
        raise SystemExit("set --url or OPENSEARCH_URL")
    src = os.path.expanduser(o.in_dir)
    manifest = json.load(open(os.path.join(src, "manifest.json")))
    client = OpenSearch(o.url, timeout=120, max_retries=5, retry_on_timeout=True)
    ix = names(o.prefix, o.version)
    aliases = {k: "%s_%s" % (o.prefix, k) for k in ix} if o.aliases else {}
    # an alias name held by a real index cannot be moved
    taken = [n for n in ix.values() if client.indices.exists(index=n)] + \
        [n for n in aliases.values() if client.indices.exists(index=n)
         and not client.indices.exists_alias(name=n)]
    if taken:
        raise SystemExit("already exist, refusing to write: %s" % ", ".join(taken))

    meta = {"dataset": manifest["dataset"], "gap_time_index_units": manifest["gap_time_index_units"],
            "english_only": manifest.get("english_only", False), "created": manifest["created"]}
    ok = True
    for key, index in ix.items():
        client.indices.create(index=index, body={
            "settings": {"index": {"number_of_shards": 1, "refresh_interval": "-1"}},
            "mappings": dict(MAPPINGS[key], _meta=meta)})
        failed = 0
        for n, (success, item) in enumerate(helpers.streaming_bulk(
                client, actions(os.path.join(src, FILES[key]), index), chunk_size=2000,
                raise_on_error=False, max_retries=5, initial_backoff=2), 1):
            if not success:
                failed += 1
                if failed <= 5:
                    print("failed:", json.dumps(item)[:300], file=sys.stderr)
            if n % 200000 == 0:
                print("%s: %d" % (index, n), flush=True)
        client.indices.put_settings(index=index, body={"index": {"refresh_interval": "1s"}})
        client.indices.refresh(index=index)
        got = client.count(index=index)["count"]
        want = EXPECTED[key](manifest["stats"])
        ok &= got == want and failed == 0
        print("%s: %d docs (manifest %d), %d failed" % (index, got, want, failed))
    if aliases and ok:
        moves = []
        for k in ix:
            old = list(client.indices.get_alias(name=aliases[k])) \
                if client.indices.exists_alias(name=aliases[k]) else []
            moves += [{"remove": {"index": i, "alias": aliases[k]}} for i in old if i != ix[k]]
            moves.append({"add": {"index": ix[k], "alias": aliases[k]}})
        client.indices.update_aliases(body={"actions": moves})
        print("aliases:", ", ".join(aliases.values()))
    if not ok:
        raise SystemExit("counts do not match the manifest; no aliases added")


if __name__ == "__main__":
    main()
