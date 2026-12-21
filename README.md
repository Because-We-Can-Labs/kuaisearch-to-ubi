# kuaisearch-to-ubi

Turns [KuaiSearch Lite](https://huggingface.co/datasets/benchen4395/KuaiSearch), a real
e-commerce search log from the Kuaishou shopping app, into
[User Behavior Insights (UBI)](https://docs.opensearch.org/latest/search-plugins/ubi/) indices
in OpenSearch. You get queries, search, click and purchase events, and a product catalogue.

It runs end to end:

1. **fetch** downloads the Lite files from Hugging Face and checks their SHA-256.
2. **translate** translates the Chinese queries and category names to English, with a local
   model (Ollama or vLLM) or with Claude.
3. **convert** rebuilds visits and writes UBI documents to disk as JSON lines.
4. **load** creates the indices with strict mappings, bulk-loads them, checks every count,
   and points the aliases at the new indices.

The data never enters this repository. It stays in the directories you pass.

## What you get

From the full Lite release, English-only:

| | |
| --- | ---: |
| Visits (rebuilt) | 262,575 |
| Visits with two or more searches | 124,023 |
| Visits with a purchase | 43,764 |
| Queries | 555,481 |
| Click events | 680,707 |
| Purchase events | 50,911 |
| Products | 5,548,488 |

## Index names

Each load creates three versioned indices and, with `--aliases` (always on in `all`), points
one alias at each:

| Index | Alias | Holds |
| --- | --- | --- |
| `<prefix>-ubi-queries-v<N>` | `<prefix>_queries` | one document per search (UBI query store) |
| `<prefix>-ubi-events-v<N>` | `<prefix>_events` | `search`, `click` and `purchase` events (UBI event store) |
| `<prefix>-products-v<N>` | `<prefix>_products` | the product catalogue, not part of UBI |

`<prefix>` is `--prefix` (default `kuaisearch`) and `<N>` is `--version` (default 1). With the
defaults you get `kuaisearch-ubi-queries-v1` behind the alias `kuaisearch_queries`, and so on.

Query through the aliases, not the versioned names. A new version is loaded next to the old
one, and the aliases move only after every count matches the manifest, so readers never see
a half-loaded index. `load` refuses to overwrite an index that already exists.

UBI Visualiser and the UBI plugin default to the prefix `ubi` (`ubi_queries`, `ubi_events`).
Load with `--prefix ubi` to match that default, or keep `kuaisearch` and set the prefix in the
visualiser (see [Viewing the data with UBI Visualiser](#viewing-the-data-with-ubi-visualiser)).

[docs/dataset.md](docs/dataset.md) explains how the dataset is built and what it assumes:
rebuilt visits, made-up absolute times and imperfect translations. Read it before drawing
conclusions from the data.

## Quick start with Docker

You need Docker, about 15 GB of disk, and a model server for translation (Ollama or vLLM)
that you run yourself.

```sh
docker compose up -d opensearch dashboards
docker compose run --rm kuaisearch-to-ubi all \
    --data-dir /data/lite --out-dir /data/ubi --backend ollama --english-only
```

Data goes to `./data`; set `DATA_DIR` to change it. OpenSearch listens on `127.0.0.1:9200` and
Dashboards on `127.0.0.1:5601`. Security is disabled, so this setup is for local use only.

The container finds the model server through these variables:

- `OLLAMA_URL`, default `http://host.docker.internal:11434`
- `VLLM_URL`, default `http://host.docker.internal:8000`
- `VLLM_API_KEY`, if your server needs one
- `TRANSLATE_MODEL`, the model name

Put them in a `.env` file next to `compose.yaml`. Git ignores that file.

## Without Docker

You need Python 3.10 or newer:

```sh
pip install .            # or ".[claude]" for the Claude backend
VLLM_URL=http://my-vllm:8000 kuaisearch-to-ubi all \
    --data-dir ~/data/kuaisearch/lite --out-dir ~/data/kuaisearch/ubi \
    --url http://127.0.0.1:9200 --backend vllm --model <model> --workers 8 --english-only
```

In `all`, `--url` is the OpenSearch address. `all` passes other options, such as `--model`,
`--workers` and `--chunk`, on to the translate step. Each step skips work it has already
done, so rerunning `all` after a failure resumes it.

## Step by step

```sh
kuaisearch-to-ubi fetch --data-dir DATA
kuaisearch-to-ubi translate strings --data-dir DATA            # unique strings -> strings.json
kuaisearch-to-ubi translate sample  --data-dir DATA --n 300 --backend vllm   # time and cost estimate
kuaisearch-to-ubi translate run     --data-dir DATA --backend vllm --workers 8
kuaisearch-to-ubi translate run     --data-dir DATA --backend vllm --chunk 1  # leftovers
kuaisearch-to-ubi convert --data-dir DATA --out-dir OUT --english-only
kuaisearch-to-ubi load --in-dir OUT --prefix kuaisearch --url http://127.0.0.1:9200 --aliases
```

Run `sample` first. It translates 300 random strings and prints an estimate for all 285,009
strings: hours for a local model, dollars for Claude. That lets you decide before starting
the long run.

How good the translations are depends on the model. On the same 300 strings, Qwen3 8B made
more mistakes than Qwen3.5 9B: it left more strings empty or partly in Chinese, and its
translations read less naturally ("striped shirt" where Qwen3.5 9B said "plaid shirt").
Read a sample of the output before the full run. A stronger model gives a dataset that
reads better. See [docs/dataset.md](docs/dataset.md#1-translate) for the comparison.

With Claude, translation runs as a batch:

1. Run `translate submit`.
2. Wait for the batch to finish, then run `translate collect`. Both steps need
   `ANTHROPIC_API_KEY` or `ant auth login`.
3. Run `all --backend none` to convert and load.

To load a second version next to the first, use `load --version 2 --aliases`. The aliases
move to the new indices, and the old indices are kept.

### Measured time and size

| Step | Time | Disk |
| --- | --- | --- |
| fetch | depends on your connection | 3.1 GB |
| translate, vLLM, 9B model, 8 workers | about 9 h for all strings | 20 MB |
| translate, Qwen3 8B on a laptop (Ollama) | about 3× slower than the vLLM server | |
| convert | about 1 min, 2.3 GB memory | 2.7 GB |
| load | about 3–8 min | 3.4 GB in OpenSearch |

## Viewing the data with UBI Visualiser

[UBI Visualiser](https://github.com/Because-We-Can-Labs/dashboards-ubi-visualiser) is an
OpenSearch Dashboards plugin that shows the search log, the sessions, and the diversity of
results across a session. It also scores searches with nDCG against judgements. To install it
into the Dashboards container from `compose.yaml`:

```sh
docker compose up -d opensearch dashboards
docker compose exec dashboards bin/opensearch-dashboards-plugin install \
    https://github.com/Because-We-Can-Labs/dashboards-ubi-visualiser/releases/download/v1.4.2/ubiVisualiser-1.4.2-osd-3.10.0.zip
docker compose restart dashboards
```

A plugin loads only on the Dashboards version it was built for. Pick the zip that matches the
`opensearch-dashboards` image tag in `compose.yaml` (3.10.0). The plugin is installed inside
the container, so `docker compose down` or a new image removes it. Run the install again
after either.

Then open http://127.0.0.1:5601, go to UBI Visualiser, and set it up:

1. **Settings → Indices**: set the UBI data prefix to your `--prefix` (`kuaisearch` by
   default). The plugin then reads `kuaisearch_queries` and `kuaisearch_events`, the aliases
   the load created. If you loaded with `--prefix ubi`, the plugin's default already fits.
2. For the LLM judge, also set the documents index to `<prefix>_products` with id field
   `item_id`. With `--english-only` the products have no title, so `category_en` is the only
   English text field the judge can read.
3. Set the time range to 2025-01-01 through 2025-01-13. The timestamps are made up from
   `time_index` (see [docs/dataset.md](docs/dataset.md)), so a range relative to today shows
   nothing.

Judgements go to `<prefix>_judgments`. This tool does not create that index. Until it exists,
the nDCG columns stay blank.
[ubi-search-attribution](https://github.com/Because-We-Can-Labs/ubi-search-attribution) fills
`<prefix>_attribution` for the plugin's Attribution tab.

## Options worth knowing

- `convert --english-only` drops every Chinese field and strips any Chinese left in the
  translations. Searches with no English left are dropped (72 in the full run). Products then
  have no title. Without this option, the Chinese original is kept next to the English.
- `convert --gap N` sets how many `time_index` units must pass between a user's searches to
  start a new visit (default 300). See [docs/dataset.md](docs/dataset.md).
- `translate run --min-count N` translates only the queries seen at least N times (category
  names are always included). Use it to get the most frequent queries done first.

## Tests

```sh
python -m unittest discover -s tests
```

The tests use synthetic rows only.

## Licence

The code is MIT-licensed. The KuaiSearch authors publish the dataset on Hugging Face under
the MIT licence. This tool downloads it from there and does not redistribute it.
