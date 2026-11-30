"""Offline checks of the reference parser on every test set: no lookups, no credits.

    python eval/check_parser.py score [--show SET|all]   titles (and first authors) read right, where the title is known
    python eval/check_parser.py save FILE                every reference's parsed title, first author and year
    python eval/check_parser.py score-sample FILE          score any JSONL sample by shape, script and deposited DOI
    python eval/check_parser.py diff BEFORE AFTER        what changed between two saves
    python eval/check_parser.py slow [START]             references that take over 0.2 s to parse
    python eval/check_parser.py growth [LIMIT]           how each pattern's, and the parser's, time grows with longer
                                                         author lists

After a parser change: save before and after (under eval/.cache/, which git leaves out) and diff the two, compare
the scores, and run slow and growth. A pattern whose time keeps growing with the list backtracks catastrophically:
one in which the optional space after each initial could be matched in two ways took minutes on 29 names, and one
that could read initials such as "HAB" in four ways took minutes on 14.
"""
import json
import re
import sys
import time
import unicodedata
from collections import defaultdict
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


def _reference_shape(reference):
    if re.search(r'"[^"]+"|“[^”]+”|«[^»]+»', reference):
        return "quoted fields"
    if re.search(r"\((?:19|20)\d{2}[a-z]?\)", reference):
        return "parenthesized year"
    if re.search(r"\bet\s+al\b", reference, re.IGNORECASE):
        return "et al."
    return "other"


def _scripts(reference):
    script_names = {"LATIN", "CYRILLIC", "ARMENIAN", "CJK", "HIRAGANA", "KATAKANA", "HANGUL", "GREEK", "ARABIC"}
    scripts = {unicodedata.name(char, "OTHER").split()[0] for char in reference if char.isalpha()} & script_names
    return "+".join(sorted(scripts)) or "other"


def sample_breakdown(rows, parse=parse_reference):
    """Score only titles with an answer key. Format and script are observable traits of the input."""
    buckets = defaultdict(lambda: {"rows": 0, "known_titles": 0, "right": 0})
    for row in rows:
        ref = row["reference"]
        known_title = row.get("title")
        correct = bool(known_title and right(parse(ref).title, known_title))
        groups = (("all", "all"), ("shape", _reference_shape(ref)), ("script", _scripts(ref)),
                  ("deposited_doi", "yes" if row.get("doi") else row.get("kind", "no")))
        for group, name in groups:
            bucket = buckets[group, name]
            bucket["rows"] += 1
            bucket["known_titles"] += bool(known_title)
            bucket["right"] += correct
    return dict(buckets)


def score_sample(path):
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    for (group, name), value in sorted(sample_breakdown(rows).items()):
        print(f"{group:14} {name:24} {value['right']:>3}/{value['known_titles']:<3} "
              f"titles right in {value['rows']} references")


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
        started = time.perf_counter()
        parse_reference(ref)
        took = time.perf_counter() - started
        if took > 0.2:
            print(f"\nSLOW {took:.1f}s [{name}] #{i}: {ref[:200]}", flush=True)
    print(f"\ndone: {len(refs) - start} references")


SURNAMES = ["Huang", "Wang", "Li", "Ren", "Zhao", "Hu", "Zhang", "Fan", "Xu", "Gu", "Cheng", "Yu", "Xia", "Wei", "Wu",
            "Xie", "Yin", "Liu", "Xiao", "Gao", "Guo", "Jiang", "Jin", "Cao", "Ma", "Sun", "Zhu", "He", "Lin", "Luo",
            "Song", "Tang", "Feng", "Deng", "Peng", "Lu", "Dong", "Yuan", "Pan", "Du"]
GIVEN = ["Hao", "Wei", "Lei", "Rui", "Zhen", "Hui", "Ying", "Fang", "Xin", "Gang"]
CAPS = "ABCDEFGHJKLMNPRSTWYZ"


def initials(k, width):
    """`width` capitals for the k-th name, different from one name to the next."""
    return "".join(CAPS[(k * (j + 1) + 3 * j) % len(CAPS)] for j in range(width))


def names(n, write, sep=", "):
    return sep.join(write(k, s) for k, s in enumerate(SURNAMES[:n]))


# n names as the styles write them. A pattern that can read the same names in several ways may be slow on a few of
# these shapes only: two or three initials without stops, two surnames, a particle.
SHAPES = {
    "vancouver": lambda n: names(n, lambda k, s: f"{s} {initials(k, 2)}"),
    "vancouver3": lambda n: names(n, lambda k, s: f"{s} {initials(k, 3)}"),
    "spaced": lambda n: names(n, lambda k, s: f"{s} {' '.join(initials(k, 2))}"),
    "jmir": lambda n: names(n, lambda k, s: f"{s} {initials(k, 2)}", " "),
    "jmir caps": lambda n: names(n, lambda k, s: f"{s.upper()} {initials(k, 2)} CD", " "),
    "particle": lambda n: names(n, lambda k, s: f"van der {s} {initials(k, 2)}"),
    "two surnames": lambda n: names(n, lambda k, s: f"{s} {SURNAMES[-1 - k]} {initials(k, 2)}"),
    "dotted": lambda n: names(n, lambda k, s: f"{s} {'.'.join(initials(k, 2))}."),
    "endnote": lambda n: names(n, lambda k, s: f"{s}, {'.'.join(initials(k, 2))}."),
    "apa": lambda n: names(n, lambda k, s: f"{s}, {'. '.join(initials(k, 2))}."),
    "science": lambda n: names(n, lambda k, s: f"{'. '.join(initials(k, 2))}. {s}"),
    "full": lambda n: names(n, lambda k, s: f"{GIVEN[k % len(GIVEN)]} {s}"),
    "full, and": lambda n: names(n - 1, lambda k, s: f"{GIVEN[k % len(GIVEN)]} {s}") + f", and Jian {SURNAMES[n - 1]}",
}
# What follows the names: a Vancouver title and journal, a title after a comma (Science, AMS), or nothing a style
# expects.
TAILS = {
    "vancouver": ". Clinical features of patients infected with 2019 novel coronavirus in Wuhan, China. Lancet. "
                 "2020;395:497-506.",
    "comma": ", Clinical features of patients infected with 2019 novel coronavirus in Wuhan, China, Lancet 395, 497 (2020).",
    "no end": " Clinical features of patients infected with novel coronavirus",
}
LENGTHS = tuple(range(4, 25)) + (30, 40)  # one name at a time, so a time that grows fast stops soon after LIMIT


def _timed(run, text):
    started = time.perf_counter()
    run(text)
    return time.perf_counter() - started


def growth(limit=0.5):
    """Time every compiled pattern in citefix.textutil, and parse_reference, on lists of 4 to 40 names in each shape
    and with each ending. Prints any that is slow, with its times as the list grows (cut off past LIMIT seconds)."""
    runs = {name: value.search for name, value in vars(textutil).items() if isinstance(value, re.Pattern)}
    runs["parse_reference"] = parse_reference
    flagged = 0
    for shape, make in SHAPES.items():
        for ending, tail in TAILS.items():
            for name, run in runs.items():
                times = []
                for n in LENGTHS:
                    times.append(_timed(run, make(n) + tail))
                    if times[-1] > limit:
                        break
                if max(times) > (0.05 if name == "parse_reference" else 0.01):
                    flagged += 1
                    print(f"{shape:<13} {ending:<10} {name:<28} " + " ".join(f"{x:.3f}" for x in times[-6:]),
                          flush=True)
    print(f"done: {len(runs) - 1} patterns and parse_reference, {len(SHAPES)} shapes, {len(TAILS)} endings: "
          f"{flagged} slow")


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else ""
    if mode == "score":
        score(sys.argv[3] if len(sys.argv) > 3 and sys.argv[2] == "--show" else None)
    elif mode == "score-sample":
        score_sample(sys.argv[2])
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
