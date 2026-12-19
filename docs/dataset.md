# How the UBI dataset is built from KuaiSearch Lite

This page explains the decisions behind the dataset, the numbers we measured, and its limits.

## Source

KuaiSearch (Hugging Face `benchen4395/KuaiSearch`, MIT licence) is a search log from the
Kuaishou shopping app. It has plain-text queries, impressed, clicked and purchased item ids,
users, and a catalogue. Queries and catalogue are in Chinese.

We use the Lite release:

- `recall_lite` (258 MB)
- `items_lite` (2.79 GB)
- `users_lite` (13 MB)

`rank_lite` (16.7 GB) holds ranking features. It is not needed, because UBI needs only the
lists that were shown.

What Lite contains (profiled 2026-12-18):

- A `recall_lite` row has `user_id`, `session_id`, `query`, `impressed_item_ids`,
  `clicked_item_ids`, `purchased_item_ids`, `time_index` and `split`.
- There are 555,553 searches by 102,086 users; 48,927 searches have a purchase.
- **Every `session_id` holds exactly one search.** The dataset's sessions are search
  requests, not visits.
- `time_index` runs from 1 to 965,265, and its unit is not documented. Gaps between one
  user's searches are 13 at the 25th percentile, 58 at the median and 13,584 at the 75th
  percentile.
- There are 278,633 distinct queries and 7,004 category names: 285,009 strings, 2.1M
  characters.
- Queries repeat. Strings seen at least twice cover 62% of searches, at least three times
  49%, and at least five times 38%.
- An `items_lite` row has `item_id`, `item_title`, brand, seller and three category levels,
  each with an id and a name. An empty level is `UNKNOWN`. Every item that a search
  references is in the file.
- `users_lite` holds demographics. UBI has no place for them, so they are not used.

## 1. Translate

Queries and category names are translated to English. Product titles (5.5M) are not
translated.

The prompt asks for translations a shopper would write:

- queries in lowercase
- brands under their English name, or in pinyin
- codes and numbers kept as they are
- slang translated by meaning

The output must follow the JSON schema `{translations: [{id, en}]}`, with 25 strings per
request. A run can resume: it appends `{"zh", "en"}` lines to `translations.jsonl` and skips
strings that are already there. When a reply can't be parsed, its strings are left for the
next run. A last pass with `--chunk 1` translates the leftovers one at a time.

We compared two backends on the same 300 random strings:

| | Qwen3 8B, Ollama on a laptop | Qwen3.5 9B AWQ, vLLM server |
| --- | --- | --- |
| Time, 4 workers | 131 s | 40 s |
| Empty translations | 2 | 0 |
| Chinese left in | 6 | 2 |

The two backends disagreed on 246 of the 300 strings. The 9B model's translations were more
natural: "plaid shirt" where the 8B said "striped", "spam canned meat", "adidas shell toe".
Both models make up spellings for obscure brands. A check flagged 11 translations for
changed digits, and all 11 were correct conversions (前十名 → "top 10", 尼康24120 →
"nikon 24-120 lens").

The full run used the vLLM server at about 8–9 strings per second with 8 workers. All 285,009
strings were translated. 1,381 translations still contained Chinese and were translated
again one at a time; 288 still contained some afterwards. `--english-only` strips what is
left.

From reading random samples, most translations work as search queries. These errors are
typical:

- literal readings: 肠 "sausage" became "intestine"; 解压的神器 "stress-relief toy" became
  "miracle for stress relief"
- words with two meanings: 藏私 "secret" became "tibetan"
- brands read as ordinary words: 罗马诗章 became "roman epic"

Some errors only show in the context of the visit (see below).

## 2. Convert

The converter reads the original files and `translations.jsonl`. It writes `queries.jsonl`,
`events.jsonl`, `products.jsonl` and a `manifest.json` with the counts. It never touches
OpenSearch.

**Visits are rebuilt.** A user's searches are sorted by `time_index`. A new visit starts when
the gap to the previous search is more than `--gap` units (default 300). The visit id is
`u<user>-v<n>`. The original `session_id` is kept as `query_attributes.source_session_id`.

To choose the gap, we counted visits where a purchase follows a search other than the first:

| Gap | Such visits |
| ---: | ---: |
| 60 | 14,455 |
| 300 | 18,655 |
| 3,600 | 20,209 |

A gap of 300 gives 262,591 visits; 124,044 of them have two or more searches and 43,769 have
a purchase. With `--english-only`, those figures become 262,575, 124,023 and 43,764.

**Times are assumed.** `time_index` is read as seconds after 2025-01-01, so the order and the
gaps survive, but the absolute dates are not real (`timestamp_origin:
time_index_as_seconds`). The data then covers about 12 days. Clicks and purchases have no
time of their own. They are placed 1 ms and 2 ms after their search, so a purchase always
comes after the search that showed the item (`timestamp_origin: derived_after_search`).

**Query documents** carry:

- `user_query`, in English when translated, otherwise in Chinese
- `query_text_zh` and `query_text_translated` next to it, unless `--english-only`
- the impressed ids, as `query_response_hit_ids`
- click and purchase counts and lists, in `query_attributes`

**Events.** Each search gets a `search` event, one `click` event per clicked item and one
`purchase` event per purchased item. Each event carries the item, the visit id and, if the
item was shown, its position in the shown list.

**Products** include only the items that a search references. `category_hash` is the path of
category ids down to the first `UNKNOWN` level, for example `10/11`. English category names
and the brand are kept. The Chinese title and category names are kept too, unless
`--english-only`. There are no prices, so `price_bucket` is empty.

## 3. Load

The loader creates `<prefix>-ubi-queries-v<N>`, `<prefix>-ubi-events-v<N>` and
`<prefix>-products-v<N>` with strict mappings. It refuses to write to indices that already
exist, and it checks every count against `manifest.json`. With `--aliases`, it moves
`<prefix>_queries`, `_events` and `_products` to the new indices, but only if every count
matches. Older indices are kept.

## A visit, read closely

One visit, `u27397-v2`, in full:

| time_index | English | Chinese | results | clicks | purchases |
| ---: | --- | --- | ---: | ---: | ---: |
| 251174 | colored contact lenses | 美瞳 | 4 | 1 | 1 |
| 251267 | noodle slicer | 削面刀 | 4 | 0 | 0 |
| 251269 | eyebrow trimmer | 削眉刀 | 9 | 1 | 1 |
| 251278 | Gu Qian Qian recommended black pineapple beauty blender | 顾茜茜推荐黑凤梨粉扑 | 5 | 0 | 0 |
| 251280 | seamless push-up underwear | 无痕聚拢内衣 | 40 | 1 | 0 |

This is one rebuilt visit: a single shopping trip for beauty and personal-care products. It
shows three limits of this dataset:

1. **One visit can have several purchases.** The lenses were bought from the first search and
   the trimmer from the third. Any analysis that gives one conversion per visit has to decide
   how to share it between those searches.
2. **Some translations are wrong only in context.** 削面刀 literally means a noodle-cutting
   knife. Two seconds later the user searched 削眉刀, eyebrow razor, which differs by one
   character (面/眉). The first search was almost certainly for a face razor, or a typo. A
   check of each string on its own cannot catch this.
3. **The visit itself is an assumption.** 93 units passed between the first and second
   searches. With a 60-unit gap they would be two separate visits.

## Not done

- Checking translations with a second model, and translating flagged ones again with the
  visit as context.
- Query vectors from the English text.
- Translating product titles (5.5M) and using the demographics in `users_lite`.
- Choosing the gap from the data rather than by counting, since the unit of `time_index` is
  unknown.
