"""Step 1: does each reference point to a paper that exists?

Existence is decided only from records that scholarly indexes return, never from a
language model's memory: made-up references are exactly what language models produce.
A model may help read a reference the rules cannot (check_reference's model option), but only
by copying parts of it, which then serve as search queries.
"""

from __future__ import annotations

import dataclasses
import html
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from functools import lru_cache, partial

from . import llm, sources
from .sources import Candidate
from .textutil import (ParsedRef, looks_like_book, main_title, normalize, parse_reference, partial_similarity,
                       plausible_abstract, title_similarity, volume_and_page)

VERIFIED = "verified"
SUSPICIOUS = "suspicious"
NOT_FOUND = "not_found"
UNAVAILABLE = "lookup_unavailable"

SAME_PAPER = 0.90  # title similarity at or above this counts as the same paper
RELATED = 0.75  # below this, the closest record is a different paper
DIFFERENT_TITLE = 0.50  # below this, the titles are too different for the volume and page to settle the match

_CJK = re.compile(r"[一-鿿]+")
_PREPRINT = re.compile(r"\b(?:arxiv|biorxiv|medrxiv|chemrxiv|ssrn|corr|preprint)\b", re.IGNORECASE)


@dataclass
class Scored:
    cand: Candidate
    score: float
    via: str  # "title": compared with the parsed title; "text": found inside the raw reference;
    # "fields": the record's author, year and title or volume and page are in the reference (_fields_agree);
    # "details": its author, year, volume and page are, but the reference gives another title (_cites_other_title);
    # "venue": its author, year, volume and page are, but not its journal's name
    year_ok: bool | None
    author_ok: bool | None
    doi_match: bool | None = None  # the reference's DOI or arXiv id names this record; None when either has none


@dataclass
class Lookup:
    source: str
    query: str
    results: int = 0
    best_title: str | None = None
    best_score: float | None = None
    error: str | None = None
    ms: int = 0


@dataclass
class ExistenceResult:
    reference: str
    parsed: ParsedRef
    verdict: str
    reason: str
    match: Scored | None
    trace: list[Lookup] = field(default_factory=list)
    seconds: float = 0.0
    abstract: str | None = None  # of the matched paper, for step 2
    abstract_source: str | None = None
    identity_confirmed: bool = False  # a known paper can still have incorrect citation details
    lookup_unavailable: bool = False

    @property
    def can_judge(self) -> bool:
        return self.match is not None and (self.verdict == VERIFIED or self.identity_confirmed)

    @property
    def evaluation_verdict(self) -> str:
        return UNAVAILABLE if self.lookup_unavailable else self.verdict

    def to_dict(self) -> dict:
        return asdict(self)


def author_matches(surname: str, names: list[str]) -> bool:
    """Is the cited first author among these names? Sources write names in different orders
    ("Tom B. Brown", "Brown, Tom B.", "志华 周"), so any word of a name may be the surname."""
    if _CJK.fullmatch(surname):
        return any(sorted(name.replace(" ", "")) == sorted(surname) for name in names)
    wanted = normalize(surname).split()
    if not wanted:
        return False
    words = [word for name in names for word in normalize(name).split()]
    # A long surname one letter off is the same person misspelt, more often by the index than by the reference
    # (Crossref has "Mihály Hujtera" for Hujter). Short ones differ by one letter too often (Zhang, Zhong).
    return wanted[-1] in words or (len(wanted[-1]) >= 6 and any(len(word) >= 6 and _one_letter_off(wanted[-1], word)
                                                                for word in words))


def _one_letter_off(a: str, b: str) -> bool:
    """a and b differ by one letter added, dropped or changed."""
    if len(a) > len(b):
        a, b = b, a
    if len(b) - len(a) > 1 or a == b:
        return False
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return a[i + 1:] == b[i + 1:] if len(a) == len(b) else a[i:] == b[i + 1:]
    return True  # b is a with one more letter at the end


def _cut_short(ref: ParsedRef, cand: Candidate) -> bool:
    """The parser can stop a title at a question mark that a subtitle follows ("...for weight loss?
    A systematic review..."). Then the record's full title starts with the parsed one and appears
    whole in the reference."""
    parsed, full = normalize(ref.title or ""), normalize(cand.title)
    return (len(full.split()) > len(parsed.split()) >= 4 and full.startswith(parsed + " ")
            and f" {full} " in f" {normalize(ref.text)} ")


_WHOLE_NUMBER = re.compile(r"(?<!\d)\d+(?!\d)")


def _numbers_in(ref: ParsedRef) -> set[str]:
    """The whole numbers a reference gives (year, volume, issue, pages), leaving out those inside identifiers."""
    text = ref.text
    for ident in filter(None, (ref.doi, ref.arxiv_id, *ref.other_ids)):
        text = text.replace(ident.split(":", 1)[-1], " ")
    return {n.lstrip("0") or "0" for n in _WHOLE_NUMBER.findall(text)}


def _first_number(value: str | None) -> str | None:
    found = _WHOLE_NUMBER.search(value or "")
    return (found.group(0).lstrip("0") or "0") if found else None


_VENUE_STOP_WORDS = {"a", "and", "at", "de", "for", "in", "of", "on", "the"}


def _venue_words(text: str) -> list[str]:
    return [word for word in normalize(html.unescape(text)).split() if word not in _VENUE_STOP_WORDS]


def _same_venue_word(a: str, b: str) -> bool:
    short, long = sorted((a, b), key=len)
    return a == b or ((len(short) >= 2 or short == "j") and long.startswith(short))


# Words a journal's name loses when it is abbreviated: articles and prepositions (English, French, German, Italian).
_JOURNAL_STOP_WORDS = {"and", "at", "de", "der", "des", "di", "du", "et", "for", "fur", "il", "in", "la", "le", "of",
                       "on", "the", "und"}
# Words of a journal's name that a reference may leave out before a series letter: "Nucl. Instrum. Methods Phys.
# Res. A" for "... Physics Research Section A". A reference that keeps them abbreviates them like any other word.
_OPTIONAL_WORDS = {"part", "section", "series"}
# What follows a journal's name in a reference: its volume, or a word that comes before the volume.
_VOLUME_WORDS = {"band", "bd", "issue", "no", "nr", "p", "pp", "t", "tom", "v", "vol", "volume"}


def _journal_words(text: str) -> list[str]:
    # A volume printed against the journal's name ("Opt. Express28") is a word of its own.
    text = re.sub(r"(?<=[a-z])(?=[0-9])", " ", normalize(html.unescape(text)))
    return [word for word in text.split() if word not in _JOURNAL_STOP_WORDS]


def _abbreviates(short: str, word: str) -> bool:
    """Is a cited word this word of a journal's name, or an abbreviation of it: its start ("Phys" for Physics),
    a contraction that keeps its first letter ("Natl" for National, the "Ap" of "ApJ" for Astrophysical) or its
    initial ("R." for Royal)?"""
    if short == word:
        return True
    if not short or short[0] != word[0] or len(short) >= len(word) or short.isdigit():
        return False
    rest = iter(word[1:])
    return all(char in rest for char in short[1:])


@lru_cache(maxsize=4096)
def _spells(token: str, words: tuple[str, ...]) -> bool:
    """Does one cited word abbreviate several words of a journal's name, a part for each ("ApJ", "MNRAS", "JHEP")?"""
    if not words:
        return not token
    return any(_abbreviates(token[:n], words[0]) and _spells(token[n:], words[1:])
               for n in range(1, len(token) - len(words) + 2))


def _names_journal(cited: list[str], name: list[str]) -> bool:
    """Do consecutive cited words write this journal's name, in full or abbreviated? They must give the whole name,
    or its first words (two at least) right before the volume: "Phil. Trans. R. Soc. A 374" for "Philosophical
    Transactions of the Royal Society A: Mathematical, Physical and Engineering Sciences". Initials alone must also
    come right before the volume ("A&A, 594"), so that authors' initials ("A. A. Smith") do not pass for a journal."""
    def at_volume(i: int) -> bool:
        return i == len(cited) or cited[i][0].isdigit() or cited[i] in _VOLUME_WORDS

    # A state (i, j, worded): the cited words before i wrote name[:j], with a word of two letters or more if worded.
    # What can follow a state does not depend on where its run started, so states are visited once in all.
    stack, seen = [(start, 0, False) for start in range(len(cited))], set()
    while stack:
        i, j, worded = stack.pop()
        if (j == len(name) and (worded or at_volume(i))) or (j >= 2 and at_volume(i)):
            return True
        if i == len(cited) or j == len(name) or (i, j, worded) in seen:
            continue
        seen.add((i, j, worded))
        if name[j] in _OPTIONAL_WORDS:
            stack.append((i, j + 1, worded))
        token = cited[i]
        if _abbreviates(token, name[j]):
            stack.append((i + 1, j + 1, worded or len(token) > 1))
        if len(token) <= 8:  # an acronym
            stack.extend((i + 1, j + k, True) for k in range(2, min(len(token), len(name) - j) + 1)
                         if _spells(token, tuple(name[j:j + k])))
    return False


def _venue_in_reference(ref: ParsedRef, cand: Candidate) -> bool:
    """Is the record's journal named in the reference, in full or abbreviated? Then its volume and page can vouch
    for the reference (_fields_agree)."""
    venue = cand.venue or ""
    # OpenAlex gives some journals two names joined by "/": "Physical review. B./Physical review. B".
    parts = venue.split("/")
    names = parts if len(parts) > 1 and all(len(normalize(part).split()) >= 2 for part in parts) else [venue]
    # A catalogue may put the abbreviation and full name in the same field: "RöFo - Fortschritte …",
    # "EPL (Europhysics Letters)". Treat the two forms as alternatives when the prefix is an acronym.
    expanded = re.fullmatch(r"(\w{2,8})(?:\s+[-–—]\s+(.+)|\s+\(([^()]+)\))", venue)
    if expanded and any(char.isupper() for char in expanded[1][1:]):
        names.extend((expanded[1], expanded[2] or expanded[3]))
    text = normalize(ref.text)
    if ref.title and not _venue_fragment(ref, venue):
        parsed, indexed = normalize(ref.title), normalize(cand.title)
        # When the parser kept the venue in the title, remove just the indexed title.
        title = indexed if indexed and parsed.startswith(indexed + " ") else parsed
        text = f" {text} ".replace(f" {title} ", " ", 1)
    cited = _journal_words(text)
    return any(_names_journal(cited, words) for words in map(_journal_words, names) if words)


def _venue_fragment(ref: ParsedRef, venue: str) -> bool:
    """The parser can mistake the first abbreviation in a titleless reference for a title."""
    title = ref.title or ""
    words, journal = _venue_words(title), _venue_words(venue)
    quoted = any(f"{left}{title}{right}" in ref.text for left, right in (('"', '"'), ("“", "”"), ("«", "»"),
                                                                            ("‘", "’")))
    return (not quoted and 0 < len(words) < len(journal) and len(words) <= 3
            and all(len(word) <= 4 and _same_venue_word(word, full) for word, full in zip(words, journal)))


def _title_first_book(text: str, title: str, author: str, cand: Candidate) -> bool:
    """Some institutional books are cited with the title first and the full corporate author after it."""
    group = normalize(author)
    return (cand.venue_type == "book" and bool(title) and text.startswith(title + " ")
            and len(group.split()) >= 3 and f" {group} " in f" {text[len(title):]} ")


def _fields_agree(ref: ParsedRef, cand: Candidate) -> str | None:
    """Crossref's way of confirming a match without parsing the reference: the record's details are in it.
    The record's first author must be the reference's (or, when none was read, open it), and its year must be
    there, with either most of its title ("title") or its journal, volume and first page ("numbers"). This finds
    references in styles that leave the title out (AIP: "Y. LeCun, Y. Bengio, and G. Hinton, Nature 521, 436
    (2015).") and ones whose title the parser could not tell apart. "venue" when the volume and page agree but
    the record's journal is not written in the reference; None when the details do not agree."""
    if not cand.authors or not cand.year:
        return None
    first = cand.authors[0]
    surname = normalize(first.split(",")[0] if "," in first else (first.split() or [""])[-1])
    if ref.first_author:
        if not author_matches(ref.first_author, [first]):
            return None
    else:
        text = normalize(ref.text)
        title = normalize(cand.title)
        before_title = text.partition(title)[0] if title else text
        if (len(surname) < 2 or surname not in before_title.split()[:3]) and not _title_first_book(
                text, title, first, cand):
            return None
    numbers = _numbers_in(ref)
    if not {str(cand.year - 1), str(cand.year), str(cand.year + 1)} & numbers:
        return None
    whole, cited = normalize(cand.title), normalize(ref.title or "")
    # Most of the title: but a record whose title is only the start of the cited one is another paper.
    if partial_similarity(cand.title, ref.text) >= 0.75 and not (cited and whole != cited and whole in cited):
        return "title"
    volume, page = _first_number(cand.volume), _first_number(cand.pages)
    if volume and page and volume != page and {volume, page} <= numbers:
        return "numbers" if _venue_in_reference(ref, cand) else "venue"
    return None


def _cites_other_title(ref: ParsedRef, cand: Candidate) -> bool:
    """Does the reference give a title of its own that is clearly not the record's? Made-up references are often
    a real paper's author, year, journal, volume and pages under another paper's title, and a real paper is
    sometimes cited under the title of another. An abbreviation from the matched journal is not a title,
    and a title in another script cannot be compared this way."""
    if not ref.title or not _same_script(ref, cand) or _venue_fragment(ref, cand.venue or ""):
        return False
    return max(title_similarity(ref.title, cand.title),
               title_similarity(main_title(ref.title), main_title(cand.title))) < DIFFERENT_TITLE


def _identifiers(doi: str | None, arxiv_id: str | None) -> set[str]:
    """A paper's DOI and its arXiv id, the latter in the DOI form arXiv gives it (10.48550/arxiv.<id>)."""
    found = {doi.lower()} if doi else set()
    if arxiv_id:
        found.add(f"10.48550/arxiv.{arxiv_id.lower()}")
    return found


# IEEE's DOIs carry the year the paper went online, as early access ("10.1109/tdsc.2018.2876831"), while Crossref
# gives only the year of the printed issue, often two years later (2020), and references cite either.
_IEEE_DOI_YEAR = re.compile(r"10\.1109/[a-z0-9-]+\.((?:19|20)\d\d)\.\d+")


def _online_year(cand: Candidate) -> int | None:
    """The year a paper went online, when the record names only a later one."""
    match = _IEEE_DOI_YEAR.fullmatch((cand.doi or "").lower())
    year = int(match[1]) if match else None
    return year if year is not None and cand.year is not None and year < cand.year else None


def score(ref: ParsedRef, cand: Candidate, named: bool = False) -> Scored:
    """named: the record came from looking up an identifier the reference gives (its DOI, arXiv id or PubMed id),
    so the reference names it, even when the index filed it under its published version's DOI."""
    # A year off by one, or cited up to two years after the record's: journals put papers online a year or two
    # before the printed issue that references give. A year before the record's cannot be that, unless the record
    # gives only the printed issue's year and the paper was online before it (see _online_year).
    online = _online_year(cand)
    year_ok = None if ref.year is None or cand.year is None else (
        -1 <= ref.year - cand.year <= 2 or (online is not None and online <= ref.year < cand.year))
    author_ok = None
    if ref.first_author and cand.authors:
        author_ok = author_matches(ref.first_author, cand.authors[:3])
    cited, held = _identifiers(ref.doi, ref.arxiv_id), _identifiers(cand.doi, cand.arxiv_id)
    doi_match = True if named else (bool(cited & held) if cited and held else None)
    if ref.title:
        value, via = title_similarity(ref.title, cand.title), "title"
        if value < 1.0 and _cut_short(ref, cand):
            value = 1.0
        # The parser can take the wrong part of a reference for its title, such as a note after the year. A record
        # that the reference's DOI or arXiv id leads to, or that has its first author, is the same paper when the
        # reference spells out the record's whole title. Not when that title is only the start of the cited one:
        # "Attention is all you need" is another paper than "Attention is all you need for graph reasoning".
        if value < SAME_PAPER and (doi_match or author_ok) and normalize(cand.title) not in normalize(ref.title):
            loose = partial_similarity(cand.title, ref.text)
            if loose >= SAME_PAPER:
                value, via = loose, "text"
    else:
        value, via = partial_similarity(cand.title, ref.text), "text"
    # A catalogue often keeps a book under its main title alone: "Computational electrodynamics" for "Computational
    # Electrodynamics: The Finite-Difference Time-Domain Method". With the author confirmed, that is the book.
    if (value < SAME_PAPER and cand.venue_type == "book" and author_ok and ref.title
            and normalize(cand.title) == normalize(main_title(ref.title))):
        value, via = SAME_PAPER, "title"
    if value < SAME_PAPER or (not ref.title and author_ok is None):
        agreed = _fields_agree(ref, cand)
        # The record's volume and page vouch for the reference only when it does not name another paper, and the
        # reference names the record's journal; otherwise decide() says whose details they are.
        other_title = agreed in ("numbers", "venue") and _cites_other_title(ref, cand)
        if agreed == "title" or (agreed == "numbers" and not other_title):
            value, via = max(value, SAME_PAPER), "fields"
        elif other_title:
            via = "details"
        elif agreed == "venue":
            via = "venue"
    return Scored(cand, value, via, year_ok, author_ok, doi_match)


def _same_script(ref: ParsedRef, cand: Candidate) -> bool:
    """Can the titles be compared? Indexes often hold a Chinese paper under its English title."""
    return not ref.title or bool(_CJK.search(ref.title)) == bool(_CJK.search(cand.title))


def _doi_elsewhere(ref: ParsedRef, scored: list[Scored]) -> str | None:
    """Says so when the reference's DOI or arXiv id leads to a clearly different paper: made-up references
    often pair a real title with some other paper's DOI."""
    other = next((s.cand for s in scored
                  if s.doi_match and s.via == "title" and s.score < RELATED and _same_script(ref, s.cand)), None)
    if other is None:
        return None
    if ref.doi and (not ref.arxiv_id or (other.doi or "").lower() == ref.doi.lower()):
        named = f"the DOI {ref.doi}"
    elif ref.arxiv_id:
        named = f"the arXiv id {ref.arxiv_id}"
    else:
        named = f"the id {ref.other_ids[0]}" if ref.other_ids else "the identifier"
    return f"{named} leads to a different paper, “{other.title}”" + (f" ({other.year})" if other.year else "")


def _ranking(ref: ParsedRef):
    """How decide() picks a record: the same paper first, then the version of it that the reference cites.
    A preprint and its published version share a title, and indexes list them in no fixed order."""
    wants_preprint = bool(_PREPRINT.search(ref.text))
    book = looks_like_book(ref.text)

    def rank(s: Scored) -> tuple:
        same = s.score >= SAME_PAPER  # the version preferences only choose among records of the same paper
        return (same,
                same and s.doi_match is True,  # the version with the cited DOI
                s.year_ok is not False,
                s.author_ok is not False,
                same and s.author_ok is True,  # a record that names the cited author over one with no authors
                same and (s.cand.venue_type == "book") == book,  # a book for a book, not a chapter of its authors'
                same and s.cand.year == ref.year,  # the version from the cited year
                same and (s.cand.venue_type == "repository") == wants_preprint,  # a preprint only when one is cited
                s.score)
    return rank


UNREGISTERED = "unregistered"  # no DOI agency registered the cited DOI
OTHER_TITLE = "other_title"  # the agency's page for the DOI shows another title
REGISTERED = "registered"  # registered, but no index or agency page to compare the title with


def _doi_problem(ref: ParsedRef, doi_state: str | None) -> str | None:
    if doi_state == UNREGISTERED:
        return f"the DOI {ref.doi} is not registered with any DOI agency"
    if doi_state == OTHER_TITLE:
        return f"the page the DOI {ref.doi} leads to does not show this title"
    return None


def decide(ref: ParsedRef, scored: list[Scored], doi_state: str | None = None) -> tuple[str, str, Scored | None]:
    """doi_state: what the DOI system said about a DOI that no index holds (see _ask_doi_system)."""
    verdict, reason, match = _decide(ref, scored, doi_state)
    details = [s for s in scored if s.via == "details"] if verdict != VERIFIED else []
    titled = match if match is not None and match.score >= SAME_PAPER else None
    venue = [s for s in scored if s.via == "venue"] if verdict != VERIFIED and titled is None else []
    if venue and not details:
        # A real paper's first author, year, volume and page, with its journal written in a way not recognised
        # (or another journal): too close to call it not found, not enough to call it verified.
        real = max(venue, key=lambda s: (s.cand.doi is not None, s.year_ok is True))
        where = f"DOI {real.cand.doi}" if real.cand.doi else (real.cand.url or real.cand.source)
        return (SUSPICIOUS, f"The first author, year, volume and page are those of “{real.cand.title}” "
                            f"({real.cand.venue or 'journal unknown'}, {real.cand.year}, {where}), but that journal's "
                            "name could not be matched in this reference.", real)
    if not details or (titled is not None and titled.author_ok is not False):
        return verdict, reason, match
    # A real paper's first author, year, volume and page, under the title of another paper or of none in any index:
    # how made-up references are often built. Saying which paper the details belong to shows it.
    real = max(details, key=lambda s: (s.cand.doi is not None, s.author_ok is True, s.year_ok is True))
    where = f"DOI {real.cand.doi}" if real.cand.doi else (real.cand.url or real.cand.source)
    said = f"The first author, year, volume and page are those of “{real.cand.title}” ({real.cand.year}, {where})"
    if titled is not None:
        others = ", ".join(titled.cand.authors[:2]) or "other authors"
        return (SUSPICIOUS, f"{said}, but the title is that of a paper by {others} ({titled.cand.year}): "
                            "the details of two papers are mixed.", titled)
    return SUSPICIOUS, f"{said}, which has another title.", real


def _decide(ref: ParsedRef, scored: list[Scored], doi_state: str | None = None) -> tuple[str, str, Scored | None]:
    wrong_doi = _doi_elsewhere(ref, scored) or _doi_problem(ref, doi_state)
    if not scored:
        if doi_state == REGISTERED:
            return (SUSPICIOUS, f"The DOI {ref.doi} is registered, but no index holds its record, "
                                "so its title could not be compared.", None)
        tail = f"; {wrong_doi}." if wrong_doi else "."
        return NOT_FOUND, "No index returned any record for this reference" + tail, None
    best = max(scored, key=_ranking(ref))
    if best.score >= SAME_PAPER and best.year_ok is False and best.author_ok is False and best.doi_match is not True:
        # Neither the year nor the author: most likely another work with the same title, which short titles often
        # share ("机器学习"), and the cited one is in no index. Suspicious, not "not found": it may well exist.
        others = ", ".join(best.cand.authors[:2]) or "other authors"
        return (SUSPICIOUS, f"No index has this work as cited: the one record with this title is by {others} "
                            f"({best.cand.year}, {best.cand.source}), probably another work with the same title.", best)
    if best.score >= SAME_PAPER:
        problems = [wrong_doi] if wrong_doi else []
        if best.year_ok is False:
            problems.append(f"the year is {ref.year} here but {best.cand.year} in {best.cand.source}")
        if best.author_ok is False:
            problems.append(f"first author {ref.first_author} is not among {', '.join(best.cand.authors[:3])}")
        if best.via == "text" and best.author_ok is not True and best.doi_match is not True:
            problems.append("the title was only found loosely and the authors could not be confirmed")
        if best.cand.retracted:
            problems.append("the paper is marked as retracted")
        if problems:
            return SUSPICIOUS, "Paper found, but " + "; ".join(problems) + ".", best
        where = f"DOI {best.cand.doi}" if best.cand.doi else (best.cand.url or "no link")
        return VERIFIED, f"Found in {best.cand.source} ({where}).", best
    translated = next((s for s in scored if s.doi_match and not _same_script(ref, s.cand)), None)
    if translated:
        return (SUSPICIOUS, f"Found by its DOI in {translated.cand.source}, which gives the title in another language "
                            f"(“{translated.cand.title}”), so the titles could not be compared.", translated)
    tail = f"; {wrong_doi}." if wrong_doi else "."
    if best.score >= RELATED:
        return SUSPICIOUS, f"The closest record only partly matches the title (similarity {best.score:.2f}){tail}", best
    if doi_state == REGISTERED:
        return (SUSPICIOUS, f"The DOI {ref.doi} is registered, but no index holds its record, "
                            "so its title could not be compared.", None)
    return NOT_FOUND, f"No record with a matching title (closest similarity {best.score:.2f}){tail}", best


def _lookup(ref: ParsedRef, label: str, fn, query: str, named: bool = False) -> tuple[Lookup, list[Scored]]:
    step = Lookup(source=label, query=query)
    started = time.monotonic()
    try:
        found = fn(query)
    except Exception as err:  # one failing index must not sink the whole check
        step.error, found = str(err) or type(err).__name__, []
    step.ms = int((time.monotonic() - started) * 1000)
    scored = [score(ref, c, named) for c in found]
    step.results = len(scored)
    if scored:
        top = max(scored, key=lambda s: s.score)
        step.best_title, step.best_score = top.cand.title, round(top.score, 3)
    return step, scored


def _run(ref: ParsedRef, tasks: list, trace: list[Lookup], scored: list[Scored]) -> None:
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        for step, found in pool.map(lambda task: _lookup(ref, *task), tasks):
            trace.append(step)
            scored.extend(found)


def check_reference(raw: str, model: bool = False, *, include_abstract: bool = True) -> ExistenceResult:
    """model: when the rules find no record, let a language model read the reference (_reread_with_model)."""
    started = time.monotonic()
    ref = parse_reference(raw)
    trace: list[Lookup] = []
    scored: list[Scored] = []
    doi_state = None

    # Round 1: OpenAlex (and Semantic Scholar, with a key) by title, and OpenAlex by DOI when the reference
    # gives one, which costs no credits. Crossref allows only one request per second, so it joins round 1
    # only when no title could be parsed and the whole string is needed.
    if ref.title:
        first = [("openalex", sources.openalex, ref.title)]
        if sources.has_semantic_scholar_key():
            first.append(("semantic_scholar", sources.semantic_scholar, ref.title))
    else:
        first = [("crossref", sources.crossref, ref.text), ("openalex", sources.openalex, ref.text[:200])]
    # Lookups by an identifier the reference gives cost no OpenAlex credits, and their record is the one it names.
    if ref.doi:
        first.append(("openalex-doi", sources.openalex_doi, ref.doi, True))
    # OpenAlex holds arXiv's papers under the DOI arXiv gives them.
    arxiv_doi = f"10.48550/arXiv.{ref.arxiv_id}" if ref.arxiv_id else None
    if arxiv_doi and (ref.doi or "").lower() != arxiv_doi.lower():
        first.append(("openalex-arxiv", sources.openalex_doi, arxiv_doi, True))
    for key in ref.other_ids:  # PubMed ids, an ACL Anthology address, an ISBN
        if key.startswith("isbn:"):
            first.append(("openlibrary-isbn", partial(sources.openlibrary_isbn, year=ref.year), key[5:], True))
        else:
            first.append((f"openalex-{key.split(':')[0]}", sources.openalex_by_id, key, True))
    # A book: Open Library too, by the main title and the first author, from the start.
    book = bool(ref.title) and looks_like_book(ref.text)
    # Catalogues find a book by its main title and author; without an author the whole title is safer.
    book_title = (main_title(ref.title) if ref.first_author else ref.title) if ref.title else None
    if book:
        first.append(("openlibrary", partial(sources.openlibrary, author=ref.first_author, year=ref.year), book_title))
    _run(ref, first, trace, scored)
    verdict, reason, match = decide(ref, scored)

    # Round 2, only without a clean match: Crossref with the whole reference, arXiv, and OpenAlex
    # limited to the cited year, which surfaces the right paper when a later one shares its title;
    # and arXiv by the cited id when OpenAlex does not have that paper yet.
    if verdict != VERIFIED:
        second = []
        if ref.title:
            second = [("crossref", sources.crossref, ref.text), ("arxiv", sources.arxiv, ref.title)]
            if ref.year:
                span = (ref.year - 1, ref.year + 1)
                second.append(("openalex-year", partial(sources.openalex, years=span), ref.title))
            words = ref.title.split()
            if len(words) > 8:
                second.append(("openalex-short", sources.openalex, " ".join(words[:8])))
        if ref.arxiv_id and not any(s.doi_match for s in scored):
            second.append(("arxiv-id", sources.arxiv_by_id, ref.arxiv_id, True))
        # A reference without a title, as physics journals write them, still gives its year, volume and first
        # page, which together pick out one paper.
        numbers = volume_and_page(ref.text) if ref.year and not ref.title else None
        if numbers:
            second.append(("openalex-numbers", partial(sources.openalex_by_numbers, ref.year, numbers[0]), numbers[1]))
        if ref.title and not book:  # perhaps a book after all, written without a publisher
            second.append(("openlibrary", partial(sources.openlibrary, author=ref.first_author, year=ref.year),
                           book_title))
        if second:
            _run(ref, second, trace, scored)
            verdict, reason, match = decide(ref, scored)

    # Last, a DOI that no index holds, or holds under a title in another language: the DOI system knows
    # whether any agency registered it, and China's agency shows the paper's own title.
    if verdict != VERIFIED and ref.doi and not any(s.doi_match and _same_script(ref, s.cand) for s in scored):
        doi_state = _ask_doi_system(ref, trace, scored)
        verdict, reason, match = decide(ref, scored, doi_state)

    # A reference written in no style the rules know: a language model reads it, copying its parts, and the
    # title it copied is searched for. Records are scored against the reference as always.
    if verdict != VERIFIED and model:
        reread = _reread_with_model(ref, trace)
        if reread:
            query = " ".join(str(part) for part in (reread.first_author, reread.title, reread.year) if part)
            _run(ref, [("openalex", sources.openalex, reread.title), ("crossref", sources.crossref, query)],
                 trace, scored)
            verdict, reason, match = decide(ref, scored, doi_state)

    primary = [step for step in trace if step.source.startswith(("openalex", "crossref", "semantic_scholar"))]
    unavailable = verdict == NOT_FOUND and doi_state != UNREGISTERED and bool(primary) and all(
        step.error is not None for step in primary)
    if unavailable:
        verdict = SUSPICIOUS
        reason = "The main scholarly indexes were unavailable. This reference could not be checked. Try again later."

    # A wrong year does not block support checking if the cited DOI, title and authors agree.
    identity_confirmed = verdict == VERIFIED or (
        match is not None and verdict == SUSPICIOUS and not unavailable and match.score >= SAME_PAPER
        and bool(ref.doi) and (match.cand.doi or "").lower() == ref.doi.lower()
        and match.author_ok is True and match.year_ok is False and not match.cand.retracted
        and not _doi_elsewhere(ref, scored) and not _doi_problem(ref, doi_state)
    )
    abstract, abstract_source = (_pick_abstract(match, scored, trace)
                                 if identity_confirmed and include_abstract else (None, None))
    return ExistenceResult(raw, ref, verdict, reason, match, trace, round(time.monotonic() - started, 2),
                           abstract, abstract_source, identity_confirmed, unavailable)


READ_SYSTEM = """You read one bibliographic reference, which may be badly formatted, and copy out its parts.
Copy each part exactly as the reference writes it. Do not correct, complete, translate or guess anything;
leave a part empty when the reference does not give it.
Answer in json, for example:
{"title": "Deep learning", "first_author_surname": "LeCun", "year": "2015"}"""


def _reread_with_model(ref: ParsedRef, trace: list[Lookup]) -> ParsedRef | None:
    """A language model's reading of a reference the rules found no record for. Only parts it copied from the
    reference are kept, so it can steer the search but never supply a title, author or year of its own.
    None when it read nothing new."""
    step = Lookup(source="model-reading", query=ref.text[:200])
    started = time.monotonic()
    try:
        answer = llm.ask_json(READ_SYSTEM, f"Reference: {ref.text}", effort="none", max_tokens=600)
    except llm.LLMError as err:
        step.error, answer = str(err), {}
    step.ms = int((time.monotonic() - started) * 1000)
    trace.append(step)
    within = normalize(ref.text)

    def copied(value) -> str | None:
        if not isinstance(value, str):
            return None
        value = value.strip()
        normalized = normalize(value)
        return value if normalized and f" {normalized} " in f" {within} " else None

    title = copied(answer.get("title"))
    if not title or len(normalize(title)) < 6 or normalize(title) == normalize(ref.title or ""):
        return None
    step.results, step.best_title = 1, title
    surname = copied(answer.get("first_author_surname"))
    year = copied(answer.get("year"))
    return dataclasses.replace(ref, title=title, first_author=surname or ref.first_author,
                               year=int(year) if year and re.fullmatch(r"[0-9]{4}", year) else ref.year)


def _ask_doi_system(ref: ParsedRef, trace: list[Lookup], scored: list[Scored]) -> str | None:
    """Asks the DOI system about a DOI that no index holds. An agency's own page that shows the cited title
    confirms the paper (China's DOI agency, whose records the indexes lack); a DOI that no agency registered
    is a mistake. Returns a doi_state for decide(), or None when the page confirmed the title."""
    step = Lookup(source="doi.org", query=ref.doi)
    started = time.monotonic()
    state = page = None
    try:
        registered, url = sources.doi_registration(ref.doi)
    except Exception as err:  # the DOI system being unreachable only means no answer from it
        step.error, registered, url = str(err) or type(err).__name__, None, None
    if registered:
        try:
            page = sources.doi_record_page(url)
        except Exception as err:  # nor does an agency page that cannot be read
            step.error = str(err) or type(err).__name__
    if registered is False:
        state = UNREGISTERED
    elif registered and page is not None:
        title = ref.title if ref.title and len(normalize(ref.title)) >= 6 else None
        wanted, text = (normalize(title), normalize(page)) if title else ("", "")
        # Chinese is written without spaces, so a Chinese title is looked for anywhere in the page.
        if title and (wanted in text if _CJK.search(title) else f" {wanted} " in f" {text} "):
            found = score(ref, Candidate("doi.org", title, ref.year, [], doi=ref.doi, url=url))
            scored.append(found)
            step.results, step.best_title, step.best_score = 1, title, round(found.score, 3)
        else:
            state = OTHER_TITLE if title else REGISTERED
    elif registered:
        state = REGISTERED
    step.ms = int((time.monotonic() - started) * 1000)
    trace.append(step)
    return state


def _indexed_abstract(doi: str, title: str, trace: list[Lookup], source: str, lookup) -> str | None:
    """Use an abstract from a DOI lookup only when the source's title matches the selected work."""
    step = Lookup(source=source, query=doi)
    started = time.monotonic()
    try:
        found = lookup(doi)
    except Exception as err:  # a failing lookup only means no abstract from here
        step.error, found = str(err) or type(err).__name__, None
    step.ms = int((time.monotonic() - started) * 1000)
    if found:
        step.results, step.best_title = 1, found[0]
        step.best_score = round(title_similarity(found[0], title), 3)
    trace.append(step)
    return found[1] if found and step.best_score >= SAME_PAPER and plausible_abstract(found[0], found[1]) else None


def _pick_abstract(match: Scored | None, scored: list[Scored], trace: list[Lookup]) -> tuple[str | None, str | None]:
    """The matched paper's abstract from its index, PubMed, OpenAIRE or arXiv."""
    if not match or match.score < SAME_PAPER or match.cand.source == "openlibrary":
        return None, None  # a catalogue's book has no abstract to find
    year = match.cand.year
    versions = [s for s in (match, *scored) if s.score >= SAME_PAPER and sources.same_work(match.cand, s.cand)
                and (year is None or s.cand.year is None or abs(s.cand.year - year) <= 1)]
    # An index sometimes holds a README or the acknowledgments as the abstract; skip those.
    same = [s for s in versions if plausible_abstract(s.cand.title, s.cand.abstract)]
    if same:
        best = max(same, key=lambda s: s.score)
        return best.cand.abstract, best.cand.source
    title = match.cand.title
    # PubMed has no arXiv DOIs (10.48550/...), so those are not worth asking about.
    dois = [s.cand.doi for s in versions if s.cand.doi and not s.cand.doi.lower().startswith("10.48550/")]
    for doi in list(dict.fromkeys(d.lower() for d in dois))[:2]:
        abstract = _indexed_abstract(doi, title, trace, "pubmed", sources.pubmed_abstract)
        if abstract:
            return abstract, "pubmed"
    doi = (match.cand.doi or "").lower()
    if doi and not doi.startswith("10.48550/"):
        abstract = _indexed_abstract(doi, title, trace, "openaire", sources.openaire_abstract)
        if abstract:
            return abstract, "openaire"
    if any(step.source == "arxiv" and normalize(step.query) == normalize(title) for step in trace):
        return None, None  # already asked arXiv for exactly this title
    try:
        for cand in sources.arxiv(title):
            if sources.same_work(match.cand, cand) and plausible_abstract(cand.title, cand.abstract):
                return cand.abstract, "arxiv"
    except Exception:
        pass
    return None, None


def check_many(references: list[str], workers: int = 3, model: bool = False, *,
               include_abstract: bool = True) -> list[ExistenceResult]:
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        return list(pool.map(partial(check_reference, model=model, include_abstract=include_abstract), references))
