"""Translate KuaiSearch query texts and category names from Chinese to English.

Each unique string is translated once; the result is a lookup (Chinese -> English) used by the
converter, which keeps the original next to it. Data and translations stay in --data-dir.
Three backends: Claude (Batches API), Ollama, or an OpenAI-compatible vLLM server.

    kuaisearch-to-ubi translate strings --data-dir DATA
    kuaisearch-to-ubi translate sample  --data-dir DATA --n 300 [--backend vllm]
    kuaisearch-to-ubi translate submit  --data-dir DATA   # Claude batch
    kuaisearch-to-ubi translate collect --data-dir DATA   # Claude batch
    kuaisearch-to-ubi translate run     --data-dir DATA --backend vllm

`sample` translates N random strings, measures tokens and time, and prints the estimate for the
full run (cost for Claude, hours for a local model) before anything big is started. `run` is
resumable: it appends to translations.jsonl and skips strings already there.
"""
import argparse
import json
import os
import random
import time
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

MODEL = "claude-opus-5-5"
PRICE = {"input": 4.00, "output": 20.00}  # $ per million tokens, standard; batches cost half
CHUNK = 100  # strings per request
SYSTEM = """You translate Chinese text from a Chinese short-video shopping app (Kuaishou) into \
English, for analysts who read search logs.

You get numbered strings. Each is either a shopper's search query or a product category name.
Translate each one as an English-speaking shopper or merchandiser would write it: short, \
lowercase for queries, no explanations. Keep brand names as the brand's usual English name if \
it has one, otherwise in pinyin. Keep model numbers, sizes and codes unchanged. Translate \
platform slang by meaning (同款 -> "same item as in the video", 直播间 -> "livestream"). If a \
string is not translatable (only digits, emoji, a product code), return it unchanged."""
SCHEMA = {
    "type": "object",
    "properties": {"translations": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "en": {"type": "string"}},
        "required": ["id", "en"], "additionalProperties": False}}},
    "required": ["translations"], "additionalProperties": False,
}


def path(o, name):
    return os.path.join(o.data_dir, name)


def strings(o):
    """Unique query texts and category names -> strings.json (sorted, so ids are stable)."""
    seen = set()
    with open(path(o, "recall_lite.jsonl")) as f:
        for line in f:
            seen.add(json.loads(line)["query"])
    with open(path(o, "items_lite.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            for k in ("category_level1_name", "category_level2_name", "category_level3_name"):
                if r[k] and r[k] != "UNKNOWN":
                    seen.add(r[k])
    out = sorted(s for s in seen if s.strip())
    with open(path(o, "strings.json"), "w") as f:
        json.dump(out, f, ensure_ascii=False)
    print("%d unique strings, %d characters" % (len(out), sum(map(len, out))))


def user_text(items):
    lines = "\n".join("%d\t%s" % (i, s.replace("\n", " ")) for i, s in items)
    return "Translate each line (id<TAB>text):\n" + lines


def params(items):
    """One Claude request: [(id, text)] -> Messages API params."""
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    return MessageCreateParamsNonStreaming(
        model=MODEL, max_tokens=16000, system=SYSTEM,
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": user_text(items)}])


def parse_json(text, items):
    got = {t["id"]: t["en"].strip() for t in json.loads(text)["translations"]}
    return {i: got[i] for i, _ in items if got.get(i)}


def parse(message, items):
    return parse_json(next(b.text for b in message.content if b.type == "text"), items)


def ollama(o, items):
    """One local request -> (translations, input tokens, output tokens)."""
    body = {"model": o.model, "stream": False, "think": False, "format": SCHEMA,
            "options": {"temperature": 0, "num_ctx": 8192},
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": user_text(items)}]}
    req = urllib.request.Request(o.ollama_url.rstrip("/") + "/api/chat", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    r = json.load(urllib.request.urlopen(req, timeout=600))
    try:
        out = parse_json(r["message"]["content"], items)
    except (ValueError, KeyError, TypeError):
        out = {}  # a broken reply leaves these strings untranslated; `run` retries them next time
    return out, r.get("prompt_eval_count", 0), r.get("eval_count", 0)


def vllm(o, items):
    """One request to an OpenAI-compatible vLLM server -> (translations, in tokens, out tokens)."""
    body = {"model": o.model, "temperature": 0, "max_tokens": 4096,
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "translations", "schema": SCHEMA}},
            "messages": [{"role": "system", "content": SYSTEM},
                         {"role": "user", "content": user_text(items)}]}
    headers = {"Content-Type": "application/json"}
    key = os.environ.get("VLLM_API_KEY")
    if not key and o.key_file:
        with open(os.path.expanduser(o.key_file)) as f:
            key = f.read().strip()
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(o.url.rstrip("/") + "/v1/chat/completions",
                                 json.dumps(body).encode(), headers)
    r = json.load(urllib.request.urlopen(req, timeout=600))
    try:
        out = parse_json(r["choices"][0]["message"]["content"], items)
    except (ValueError, KeyError, TypeError, IndexError):
        out = {}
    u = r.get("usage") or {}
    return out, u.get("prompt_tokens", 0), u.get("completion_tokens", 0)


def local(o, items):
    return vllm(o, items) if o.backend == "vllm" else ollama(o, items)


def chunks(all_items, size=CHUNK):
    return [all_items[k:k + size] for k in range(0, len(all_items), size)]


def cost(usage_in, usage_out, factor=1.0):
    return (usage_in * PRICE["input"] + usage_out * PRICE["output"]) / 1e6 * factor


def sample(o):
    texts = json.load(open(path(o, "strings.json")))
    rnd = random.Random(o.seed)
    picked = sorted(rnd.sample(range(len(texts)), o.n))
    items = [(i, texts[i]) for i in picked]
    tin = tout = 0
    out, started = {}, time.time()
    if o.backend in ("ollama", "vllm"):
        with ThreadPoolExecutor(o.workers) as pool:
            for got, a, b in pool.map(lambda p: local(o, p), chunks(items, o.chunk)):
                out.update(got)
                tin += a
                tout += b
    else:
        import anthropic
        client = anthropic.Anthropic()
        for part in chunks(items):
            m = client.messages.create(**params(part))
            tin += m.usage.input_tokens
            tout += m.usage.output_tokens
            out.update(parse(m, part))
    secs = time.time() - started
    rows = [{"id": i, "zh": t, "en": out.get(i)} for i, t in items]
    with open(path(o, "sample-%s.jsonl" % o.backend), "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    scale = len(texts) / len(items)
    report = {"backend": o.backend, "model": MODEL if o.backend == "claude" else o.model,
              "sample_strings": len(items), "translated": len(out),
              "sample_tokens": {"input": tin, "output": tout},
              "sample_seconds": round(secs, 1), "full_strings": len(texts),
              "full_estimate_hours": round(secs * scale / 3600, 1),
              "review": path(o, "sample-%s.jsonl" % o.backend)}
    if o.backend == "claude":
        report["sample_cost_usd"] = round(cost(tin, tout), 4)
        report["full_estimate_usd_batch"] = round(cost(tin * scale, tout * scale, 0.5), 2)
    print(json.dumps(report, indent=2))


def run(o):
    """Local backend, whole set, resumable: one JSON line per translated string."""
    texts = json.load(open(path(o, "strings.json")))
    out_path = path(o, "translations.jsonl")
    done = set()
    if os.path.exists(out_path):
        with open(out_path) as f:
            done = {json.loads(line)["zh"] for line in f}
    seen = Counter()
    if o.min_count > 1:
        with open(path(o, "recall_lite.jsonl")) as f:
            for line in f:
                seen[json.loads(line)["query"]] += 1
    # a string never seen as a query is a category name: always keep those
    todo = [(i, t) for i, t in enumerate(texts)
            if t not in done and (o.min_count <= 1 or seen[t] == 0 or seen[t] >= o.min_count)]
    print("%d to do, %d already done" % (len(todo), len(done)), flush=True)
    started, n = time.time(), 0
    parts = chunks(todo, o.chunk)
    with open(out_path, "a") as f, ThreadPoolExecutor(o.workers) as pool:
        for part, (got, _, _) in zip(parts, pool.map(lambda p: local(o, p), parts)):
            for i, en in got.items():
                f.write(json.dumps({"zh": texts[i], "en": en}, ensure_ascii=False) + "\n")
            f.flush()
            n += len(part)
            if n % (o.chunk * 40) < o.chunk:
                rate = n / (time.time() - started)
                print("%d/%d, %.1f strings/s, ~%.1f h left" % (
                    n, len(todo), rate, (len(todo) - n) / rate / 3600), flush=True)


def submit(o):
    import anthropic
    from anthropic.types.messages.batch_create_params import Request
    texts = json.load(open(path(o, "strings.json")))
    done = load_done(o)
    todo = [(i, t) for i, t in enumerate(texts) if t not in done]
    client = anthropic.Anthropic()
    ids = []
    parts = chunks(todo)
    for k in range(0, len(parts), 10000):  # at most 100k requests per batch; stay well below
        batch = client.messages.batches.create(requests=[
            Request(custom_id="c%d" % (k + j), params=params(p))
            for j, p in enumerate(parts[k:k + 10000])])
        ids.append(batch.id)
    state = {"batches": ids, "chunks": {"c%d" % j: [i for i, _ in p] for j, p in enumerate(parts)}}
    with open(path(o, "translate-state.json"), "w") as f:
        json.dump(state, f)
    print("submitted %d requests in %d batches: %s" % (len(parts), len(ids), ids))


def load_done(o):
    p = path(o, "translations.jsonl")
    if not os.path.exists(p):
        return set()
    with open(p) as f:
        return {json.loads(line)["zh"] for line in f}


def collect(o):
    import anthropic
    texts = json.load(open(path(o, "strings.json")))
    state = json.load(open(path(o, "translate-state.json")))
    client = anthropic.Anthropic()
    for bid in state["batches"]:
        b = client.messages.batches.retrieve(bid)
        if b.processing_status != "ended":
            print("%s still %s: %s" % (bid, b.processing_status, b.request_counts))
            return
    done = load_done(o)
    tin = tout = failed = added = 0
    out = open(path(o, "translations.jsonl"), "a")
    for bid in state["batches"]:
        for r in client.messages.batches.results(bid):
            items = [(i, texts[i]) for i in state["chunks"][r.custom_id]]
            if r.result.type != "succeeded":
                failed += 1
                continue
            m = r.result.message
            tin += m.usage.input_tokens
            tout += m.usage.output_tokens
            for i, en in parse(m, items).items():
                if texts[i] not in done:
                    done.add(texts[i])
                    added += 1
                    out.write(json.dumps({"zh": texts[i], "en": en}, ensure_ascii=False) + "\n")
    out.close()
    print(json.dumps({"added": added, "translated": len(done), "of": len(texts),
                      "failed_requests": failed,
                      "tokens": {"input": tin, "output": tout},
                      "cost_usd_batch": round(cost(tin, tout, 0.5), 2)}))


def main(argv=None):
    a = argparse.ArgumentParser(prog="kuaisearch-to-ubi translate")
    a.add_argument("cmd", choices=["strings", "sample", "submit", "collect", "run"])
    a.add_argument("--data-dir", required=True)
    a.add_argument("--n", type=int, default=300)
    a.add_argument("--seed", type=int, default=7)
    a.add_argument("--backend", choices=["claude", "ollama", "vllm"], default="claude")
    a.add_argument("--model", default=os.environ.get("TRANSLATE_MODEL", "qwen3:8b"),
                   help="model name on the Ollama or vLLM server")
    a.add_argument("--chunk", type=int, default=25, help="strings per local request")
    a.add_argument("--workers", type=int, default=1,
                   help="parallel local requests; match OLLAMA_NUM_PARALLEL")
    a.add_argument("--url", default=os.environ.get("VLLM_URL", "http://127.0.0.1:8000"),
                   help="vLLM server (env VLLM_URL)")
    a.add_argument("--ollama-url", default=os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434"),
                   help="Ollama server (env OLLAMA_URL)")
    a.add_argument("--key-file", default=None,
                   help="file holding the vLLM API key; env VLLM_API_KEY wins; none = no auth")
    a.add_argument("--min-count", type=int, default=1,
                   help="run: only queries searched at least this often (category names always)")
    o = a.parse_args(argv)
    o.data_dir = os.path.expanduser(o.data_dir)
    {"strings": strings, "sample": sample, "submit": submit, "collect": collect,
     "run": run}[o.cmd](o)


if __name__ == "__main__":
    main()
