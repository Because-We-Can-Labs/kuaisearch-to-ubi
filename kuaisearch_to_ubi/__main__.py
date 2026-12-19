"""kuaisearch-to-ubi: KuaiSearch Lite -> UBI indices in OpenSearch.

    kuaisearch-to-ubi fetch     --data-dir DATA
    kuaisearch-to-ubi translate {strings,sample,run,submit,collect} --data-dir DATA ...
    kuaisearch-to-ubi convert   --data-dir DATA --out-dir OUT [--english-only]
    kuaisearch-to-ubi load      --in-dir OUT --prefix kuaisearch --url URL [--aliases]
    kuaisearch-to-ubi all       --data-dir DATA --out-dir OUT --url URL --backend vllm ...

`all` runs every step with a local model (Ollama or vLLM). Each step skips work already done,
so rerunning `all` after a failure resumes it. The Claude backend is asynchronous (batches):
run its translate steps by hand, then `all --backend none`.
"""
import argparse
import sys

from . import convert, fetch, load, translate

STEPS = {"fetch": fetch.main, "translate": translate.main, "convert": convert.main,
         "load": load.main}


def pipeline(argv):
    a = argparse.ArgumentParser(prog="kuaisearch-to-ubi all")
    a.add_argument("--data-dir", required=True)
    a.add_argument("--out-dir", required=True)
    a.add_argument("--url", help="OpenSearch (env OPENSEARCH_URL)")
    a.add_argument("--prefix", default="kuaisearch")
    a.add_argument("--version", default="1")
    a.add_argument("--backend", choices=["vllm", "ollama", "none"], default="vllm",
                   help="none: use translations.jsonl as it is")
    a.add_argument("--english-only", action="store_true")
    a.add_argument("--skip-load", action="store_true")
    o, passthrough = a.parse_known_args(argv)  # rest goes to translate: --model, --workers, ...
    fetch.main(["--data-dir", o.data_dir])
    translate.main(["strings", "--data-dir", o.data_dir])
    if o.backend != "none":
        common = ["run", "--data-dir", o.data_dir, "--backend", o.backend] + passthrough
        translate.main(common)
        translate.main(common + ["--chunk", "1"])  # strings a batch reply dropped, one by one
    convert.main(["--data-dir", o.data_dir, "--out-dir", o.out_dir]
                 + (["--english-only"] if o.english_only else []))
    if not o.skip_load:
        load.main(["--in-dir", o.out_dir, "--prefix", o.prefix, "--version", o.version,
                   "--aliases"] + (["--url", o.url] if o.url else []))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in list(STEPS) + ["all"]:
        raise SystemExit(__doc__)
    step, rest = argv[0], argv[1:]
    (pipeline if step == "all" else STEPS[step])(rest)


if __name__ == "__main__":
    main()
