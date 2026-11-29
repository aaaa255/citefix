"""Before and after check of step 1 on every test set, from cached lookups and the rules alone (no model).

OpenAlex searches (10 credits each) that are not in the eval cache are refused, so a run spends no OpenAlex
credits. Lookups by identifier and the other sources (Crossref, arXiv, Open Library) cost nothing and may still be
asked. Cached lookups last a week, so run before and after on the same day. A changed parser can ask new searches,
which are refused: each set prints how many were.

    python eval/regress.py eval/.cache/before.json        before a change (on main)
    python eval/regress.py eval/.cache/after.json         after it
    python eval/regress.py --compare eval/.cache/before.json eval/.cache/after.json

--sets runs some of the sets (default: all), for example --sets existence,books. Files under eval/.cache/ stay
out of git.
"""
import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from citefix import sources  # noqa: E402
from citefix.existence import check_many  # noqa: E402
from citefix.review import split_passage  # noqa: E402

DATA = ROOT / "eval" / "data"
refused: list[str] = []
_original_get = sources._get


def _guarded(url, source, *args, **kwargs):
    if source == "openalex" and ("search=" in url or "filter=" in url) and not sources._cached(url)[0]:
        refused.append(url)
        raise sources.SourceError("not in the eval cache")
    return _original_get(url, source, *args, **kwargs)


sources._get = _guarded


def jsonl(name):
    return [json.loads(line) for line in (DATA / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def passages(name):
    out = []
    for p in json.loads((DATA / name).read_text(encoding="utf-8"))["passages"]:
        refs = split_passage(p["text"])[1]
        labels = [r.get("label") for r in p.get("references") or []]
        out += [(ref, labels[i] if i < len(labels) else None) for i, ref in enumerate(refs)]
    return out


SETS = {
    "existence": lambda: [(r["reference"], r["label"]) for r in jsonl("existence_sample.jsonl")],
    "llm_passages": lambda: passages("llm_passages.json"),
    "llm_passages_2": lambda: passages("llm_passages_2.json"),
    "oa_passages": lambda: passages("oa_passages.json"),
    "books": lambda: [(r["reference"], "book") for r in jsonl("books_sample.jsonl")],
    "real_refs": lambda: [(r["reference"], "real") for r in jsonl("real_refs.jsonl")],
    "random": lambda: [(r["reference"], r["kind"]) for r in jsonl("random_refs.jsonl")],
    "styles": lambda: [(r["reference"], "real") for r in jsonl("styles_sample.jsonl")],
}


def run(out, names, cache):
    sources.use_disk_cache(cache)
    report = {}
    for name in names:
        items = SETS[name]()
        before = len(refused)
        started = time.monotonic()
        results = check_many([ref for ref, _ in items], workers=3, include_abstract=False)
        report[name] = [{"reference": ref, "label": label, "verdict": r.evaluation_verdict, "reason": r.reason,
                         "via": r.match.via if r.match else None,
                         "match": r.match.cand.title if r.match else None,
                         "doi": r.match.cand.doi if r.match else None}
                        for (ref, label), r in zip(items, results)]
        counts = Counter((row["label"], row["verdict"]) for row in report[name])
        print(f"{name}: {len(items)} in {time.monotonic() - started:.0f} s, {len(refused) - before} OpenAlex "
              f"searches refused | " + ", ".join(f"{k[0]}/{k[1]} {v}" for k, v in sorted(counts.items(), key=str)),
              flush=True)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(json.dumps(report, ensure_ascii=False, indent=0), encoding="utf-8")


def compare(before_path, after_path):
    before, after = (json.loads(Path(p).read_text(encoding="utf-8")) for p in (before_path, after_path))
    for name in after:
        if name not in before:
            continue
        rows = list(zip(before[name], after[name]))
        changed = [(b, a) for b, a in rows
                   if b["verdict"] != a["verdict"] or (b["doi"], b["match"]) != (a["doi"], a["match"])]
        tally = Counter((b["label"], b["verdict"], a["verdict"]) for b, a in changed)
        print(f"\n=== {name}: {len(changed)} of {len(rows)} changed | " +
              ", ".join(f"{k[0]}: {k[1]}->{k[2]} x{v}" for k, v in sorted(tally.items(), key=str)))
        for b, a in changed:
            print(f"  [{b['label']}] {b['verdict']} -> {a['verdict']}: {b['reference'][:150]}\n"
                  f"      before: {str(b['match'])[:70]!r} via {b['via']}\n      after:  {a['reason'][:230]}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", nargs="?")
    parser.add_argument("--sets", default=",".join(SETS))
    parser.add_argument("--cache", default=str(ROOT / "eval" / ".cache" / "lookups.jsonl"))
    parser.add_argument("--compare", nargs=2)
    args = parser.parse_args()
    if args.compare:
        compare(*args.compare)
    elif args.out:
        run(args.out, args.sets.split(","), args.cache)
    else:
        parser.error("give an output file, or --compare BEFORE AFTER")
