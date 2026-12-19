"""Download KuaiSearch Lite from Hugging Face and check each file's SHA-256.

    kuaisearch-to-ubi fetch --data-dir DATA

Writes recall_lite.jsonl, items_lite.jsonl and users_lite.jsonl (about 3.1 GB) into DATA. The
expected size and SHA-256 come from the Hugging Face API, so a changed upstream file is noticed.
A file already there with the right hash is skipped; a partial one is resumed.
"""
import argparse
import hashlib
import json
import os
import urllib.request

REPO = "benchen4395/KuaiSearch"
API = "https://huggingface.co/api/datasets/%s/tree/main?recursive=true" % REPO
FILE = "https://huggingface.co/datasets/%s/resolve/main/%s"
LITE = {"recall_lite/train.jsonl": "recall_lite.jsonl",
        "items_lite/train.jsonl": "items_lite.jsonl",
        "users_lite/train.jsonl": "users_lite.jsonl"}


def expected(tree):
    """Hugging Face tree listing -> {remote path: (size, sha256)} for the Lite files."""
    out = {}
    for e in tree:
        if e.get("path") in LITE:
            out[e["path"]] = (e["size"], (e.get("lfs") or {}).get("oid"))
    missing = set(LITE) - set(out)
    if missing:
        raise SystemExit("not in %s: %s" % (REPO, ", ".join(sorted(missing))))
    return out


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(url, dest, size):
    have = os.path.getsize(dest) if os.path.exists(dest) else 0
    if have > size:
        os.remove(dest)
        have = 0
    req = urllib.request.Request(url, headers={"Range": "bytes=%d-" % have} if have else {})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "ab" if have else "wb") as f:
        if have and r.status != 206:  # server ignored the range: start over
            f.truncate(0)
        done = have if r.status == 206 else 0
        for block in iter(lambda: r.read(1 << 20), b""):
            f.write(block)
            done += len(block)
            if done % (256 << 20) < (1 << 20):
                print("  %s: %d of %d MB" % (os.path.basename(dest), done >> 20, size >> 20),
                      flush=True)


def main(argv=None):
    a = argparse.ArgumentParser(prog="kuaisearch-to-ubi fetch")
    a.add_argument("--data-dir", required=True)
    o = a.parse_args(argv)
    data = os.path.expanduser(o.data_dir)
    os.makedirs(data, exist_ok=True)
    with urllib.request.urlopen(API, timeout=60) as r:
        want = expected(json.load(r))
    for remote, name in LITE.items():
        size, digest = want[remote]
        dest = os.path.join(data, name)
        if os.path.exists(dest) and os.path.getsize(dest) == size and sha256(dest) == digest:
            print("%s: present, hash ok" % name)
            continue
        print("%s: downloading %d MB" % (name, size >> 20), flush=True)
        download(FILE % (REPO, remote), dest, size)
        if os.path.getsize(dest) != size or (digest and sha256(dest) != digest):
            raise SystemExit("%s: size or SHA-256 does not match Hugging Face; delete it and retry"
                             % name)
        print("%s: hash ok" % name)


if __name__ == "__main__":
    main()
