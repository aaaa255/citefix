"""Offline checks of the reference parser on every test set: no lookups, no credits.

    python eval/check_parser.py score [--show SET|all]   titles (and first authors) read right, where the title is known
    python eval/check_parser.py save FILE                every reference's parsed title, first author and year
    python eval/check_parser.py diff BEFORE AFTER        what changed between two saves
    python eval/check_parser.py slow [START]             references that take over 0.2 s to parse
    python eval/check_parser.py growth [LIMIT]           how each pattern's time grows with a longer author list

After a parser change: save before and after (under eval/.cache/, which git leaves out) and diff the two, compare
the scores, and run slow and growth. A pattern whose time keeps growing with the list backtracks catastrophically:
one in which the optional space after each initial could be matched in two ways once took minutes on 29 names.
"""
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from citefix import textutil  # noqa: E402
from citefix.review import split_passage  # noqa: E402
from citefix.textutil import normalize, parse_reference, title_similarity  # noqa: E402

DATA = ROOT / "eval" / "data"


def jsonl(name):
    return [json.loads(line) for line in (DATA / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def passages(name):
    out = []
    for p in json.loads((DATA / name).read_text(encoding="utf-8"))["passages"]:
        out += split_passage(p["text"])[1]
    return out


def known():
    """(set, reference, title, first author or None) for references whose title is known."""
    rows = []
    rows += [("random", r["reference"], r["title"], None) for r in jsonl("random_refs.jsonl")
             if r["kind"] == "doi" and r["title"]]
    rows += [("real_refs", r["reference"], r["title"], None) for r in jsonl("real_refs.jsonl") if r["title"]]
    rows += [("styles", r["reference"], r["title"], r.get("first_author")) for r in jsonl("styles_sample.jsonl")
             if r.get("title") and r.get("variant") in ("as written", None)]
    rows += [("books", r["reference"], r["title"], r.get("first_author")) for r in jsonl("books_sample.jsonl")]
    return rows


def every():
    """(set, reference) for every reference in every test set."""
    refs = [("existence", r["reference"]) for r in jsonl("existence_sample.jsonl")]
    refs += [("llm_passages", ref) for ref in passages("llm_passages.json")]
    refs += [("llm_passages_2", ref) for ref in passages("llm_passages_2.json")]
    refs += [("oa_passages", ref) for ref in passages("oa_passages.json")]
    refs += [("books", r["reference"]) for r in jsonl("books_sample.jsonl")]
    refs += [("real_refs", r["reference"]) for r in jsonl("real_refs.jsonl")]
    refs += [("random", r["reference"]) for r in jsonl("random_refs.jsonl")]
    refs += [("styles", r["reference"]) for r in jsonl("styles_sample.jsonl")]
    return refs


def right(parsed, title):
    if not parsed:
        return False
    if title_similarity(parsed, title) >= 0.8:
        return True
    # cut short at a question mark or colon, as the scorer allows when the full title is in the reference
    p, t = normalize(parsed), normalize(title)
    return len(p.split()) >= 4 and t.startswith(p + " ")


def score(show=None):
    totals = {}
    for name, ref, title, author in known():
        p = parse_reference(ref)
        ok = right(p.title, title)
        a_ok = author is None or (p.first_author or "").lower() == author.lower()
        t = totals.setdefault(name, [0, 0, 0])
        t[0] += 1
        t[1] += ok
        t[2] += a_ok
        if show in (name, "all") and not ok:
            print(f"  [{name}] {ref[:150]}\n      read {str(p.title)[:80]!r}\n      want {title[:80]!r}")
    for name, (n, ok, a_ok) in totals.items():
        print(f"{name:<10} titles right {ok:>4}/{n:<4}"
              + (f"  first authors right {a_ok}/{n}" if name in ("styles", "books") else ""))


def save(out):
    rows = []
    for name, ref in every():
        p = parse_reference(ref)
        rows.append({"set": name, "reference": ref, "title": p.title, "author": p.first_author, "year": p.year})
    Path(out).write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    print(f"saved {len(rows)} parses")


def diff(a, b):
    before, after = (json.loads(Path(p).read_text(encoding="utf-8")) for p in (a, b))
    after_by_ref = {(row["set"], row["reference"]): row for row in after}
    changed = 0
    for x in before:
        y = after_by_ref.get((x["set"], x["reference"]))
        if y is None:
            continue
        for key in ("title", "author", "year"):
            if x[key] != y[key]:
                changed += 1
                print(f"[{x['set']}] {key}: {str(x[key])[:70]!r} -> {str(y[key])[:70]!r}\n    {x['reference'][:160]}")
    print(f"{changed} changes")


def slow(start=0):
    """Print each reference's index before parsing it, so a parse that never ends shows where it stuck."""
    refs = every()
    for i, (name, ref) in enumerate(refs[start:], start):
        print(f"@{i}", end=" ", flush=True)
        started = time.monotonic()
        parse_reference(ref)
        took = time.monotonic() - started
        if took > 0.2:
            print(f"\nSLOW {took:.1f}s [{name}] #{i}: {ref[:200]}", flush=True)
    print(f"\ndone: {len(refs) - start} references")


SURNAMES = ["Huang", "Wang", "Li", "Ren", "Zhao", "Hu", "Zhang", "Fan", "Xu", "Gu", "Cheng", "Yu", "Xia", "Wei", "Wu",
            "Xie", "Yin", "Liu", "Xiao", "Gao", "Guo", "Jiang", "Jin", "Cao", "Ma", "Sun", "Zhu", "He", "Lin", "Luo"]
TAIL = "Clinical features of patients infected with 2019 novel coronavirus in Wuhan, China. The Lancet 395, 497–506 (2020)."
SHAPES = {
    "science": lambda n: ", ".join(f"{s[0]}. {s}" for s in SURNAMES[:n]) + ", " + TAIL,
    "vancouver": lambda n: ", ".join(f"{s} {s[0]}H" for s in SURNAMES[:n]) + ", " + TAIL,
    "jmir": lambda n: " ".join(f"{s} {s[0]}H" for s in SURNAMES[:n]) + " " + TAIL,
    "apa": lambda n: ", ".join(f"{s}, {s[0]}." for s in SURNAMES[:n]) + " " + TAIL,
    "full": lambda n: ", ".join(f"Jian {s}" for s in SURNAMES[:n]) + ", " + TAIL,
}


def growth(limit=0.5):
    """Time every compiled pattern in citefix.textutil on author lists of 4 to 20 names in five shapes."""
    patterns = {name: value for name, value in vars(textutil).items() if isinstance(value, re.Pattern)}
    flagged = 0
    for shape, make in SHAPES.items():
        for name, pattern in patterns.items():
            times = []
            for n in (4, 8, 12, 16, 20):
                text = make(n)
                started = time.monotonic()
                pattern.search(text)
                times.append(time.monotonic() - started)
                if times[-1] > limit:
                    break
            if times[-1] > 0.01:
                flagged += 1
                print(f"{shape:<10} {name:<30} " + " ".join(f"{x:.3f}" for x in times), flush=True)
    print(f"done: {len(patterns)} patterns, {flagged} slow")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "score":
        score(sys.argv[3] if len(sys.argv) > 3 and sys.argv[2] == "--show" else None)
    elif mode == "save":
        save(sys.argv[2])
    elif mode == "diff":
        diff(sys.argv[2], sys.argv[3])
    elif mode == "slow":
        slow(int(sys.argv[2]) if len(sys.argv) > 2 else 0)
    elif mode == "growth":
        growth(float(sys.argv[2]) if len(sys.argv) > 2 else 0.5)
    else:
        print(__doc__)
        sys.exit(2)
