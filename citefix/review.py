"""The whole check for a passage: find its citations, then run steps 1 to 3 on each one.

review_passage() can report progress through an emit(kind, data) callback; the web app streams
those events to the browser as they happen.
"""

from __future__ import annotations

import dataclasses
import difflib
import re
import unicodedata
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field

from . import llm
from .citation_coverage import unchecked_numbers
from .existence import NOT_FOUND, SAME_PAPER, ExistenceResult, check_reference
from .repair import RepairResult, find_support
from .sources import Candidate
from .support import SUPPORTED, SupportResult, judge_support
from .textutil import join_wrapped, normalize, parse_reference

Emit = Callable[[str, dict], None]

# A thesis template's heading can carry a note in brackets, which the student leaves in:
# "References (a list of sources cited within the thesis, ...):" or "参考文献（按 GB/T 7714 著录）".
# Each "\s*" stands before a character it needs, so a long run of spaces is read in one way only.
_HEADING = re.compile(r"^\s*(references|bibliography|works cited|参考文献)(?:\s*[:：])?(?:\s*[(（][^()（）]*[)）])?"
                      r"(?:\s*[:：])?\s*$", re.IGNORECASE)
# The same heading run onto the end of the last sentence, as chat answers sometimes have it:
# "...remains an open research challenge [5]. References"
_TRAILING_HEADING = re.compile(r"^(.*[.!?。)\]])\s*(?:references|bibliography|works cited|参考文献)\s*[:：]?\s*$",
                               re.IGNORECASE)
_LIST_NUMBER = re.compile(r"^\s*(?:\[(\d{1,3})\]|\((\d{1,3})\)|(\d{1,3})[.)])\s+")
# What a thesis or paper puts after its reference list: the list ends at the first such heading.
_AFTER_REFERENCES = re.compile(
    r"^\s*(?=.{0,80}$)(?:(?:appendix|appendices|acknowledge?ments?|supplementary\s+(?:materials?|information))\b"
    r"|(?:附录|致谢)(?:[一二三四五六七八九十甲乙丙丁]+|[A-Z0-9]+)?(?=$|[\s.、:：]))", re.IGNORECASE)

EXTRACT_SYSTEM = """You find the citations in a passage from a manuscript.
You are given the passage and its numbered reference list. For every place where the passage cites
references, give the sentence exactly as it appears in the passage, the specific claim those references
are cited for, and the numbers of those references in the list. Map author-year citations such as
(Vaswani et al., 2017) to their numbers. Write each claim as a standalone statement without citation markers.
Answer in json, for example:
{"citations": [{"sentence": "Transformers rely only on attention [1].", "claim": "Transformers rely only on attention.", "refs": [1]}]}"""


@dataclass
class ClaimCheck:
    sentence: str
    claim: str
    ref_number: int
    reference: str
    existence: str  # step 1 verdict for the cited reference
    support: SupportResult | None = None
    repair: RepairResult | None = None
    note: str = ""
    skip_reason: str = ""


@dataclass
class Review:
    references: list[ExistenceResult]
    claims: list[ClaimCheck]
    notices: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def _starts_a_list(line: str) -> bool:
    """Does this line look like the first entry of a reference list?"""
    ref = parse_reference(line)
    return bool(_LIST_NUMBER.match(line) or (ref.first_author and ref.year))


def split_passage(text: str) -> tuple[str, list[str]]:
    """Split at a "References" (or "参考文献") line: body above, one reference per line below, with
    references that a PDF or a word processor wrapped onto several lines joined back up.
    A heading at the end of the last sentence counts too, when a reference list follows it.
    The list ends at an appendix or acknowledgments heading."""
    lines = text.splitlines()

    def reference_lines(rest: list[str]) -> list[str]:
        end = next((n for n, line in enumerate(rest) if _AFTER_REFERENCES.match(line)), len(rest))
        return join_wrapped(rest[:end])

    for i, line in enumerate(lines):
        if _HEADING.match(line):
            return "\n".join(lines[:i]).strip(), reference_lines(lines[i + 1:])
    for i, line in enumerate(lines):
        trailing = _TRAILING_HEADING.match(line)
        if not trailing:
            continue
        rest = reference_lines(lines[i + 1:])
        if rest and _starts_a_list(rest[0]):
            return "\n".join([*lines[:i], trailing.group(1)]).strip(), rest
    return text.strip(), []


_NUMBER_PART = r"\d{1,3}(?:\s*[-‐‑–—−－]\s*\d{1,3})?"
_NUMBER_MARKER = re.compile(rf"[\[［]\s*({_NUMBER_PART}(?:\s*[,;，；、]\s*{_NUMBER_PART})*)\s*[\]］]")
_PAREN_YEAR = re.compile(r"[(（][^()（）\n]*\b(?:18|19|20)\d{2}[a-z]?\b[^()（）\n]*[)）]", re.IGNORECASE)
_SUPERSCRIPT = re.compile(r"[⁰¹²³⁴⁵⁶⁷⁸⁹]")
_CLAIM_DETAILS = re.compile(r"\b(?:no|not|never|neither|nor|without)\b|n['’]t\b|[-−+]?\d+(?:[.,]\d+)*%?",
                            re.IGNORECASE)


_CJK_CHAR = re.compile(r"[㐀-鿿]")
_OPENING = "([（［【\"'“‘«"
_CLOSING = ")]）］】\"'”’».!?。！？"
# Where a sentence ends: its stops, then closing quotes or brackets, or citation numbers set after the stop;
# but not the stop of "et al.", "e.g.", "Fig." or an initial.
_SENTENCE_END = re.compile(r"[.!?。！？]+(?:[\]］)）\"'”’]|\s?[\[［][^\]］\n]{1,40}[\]］])*(?=\s|$)|[。！？]")
_ABBREVIATION = re.compile(r"(?:\b(?:[Ee]t\s+al|e\.g|i\.e|[Cc]f|vs|[Ff]igs?|[Ee]qs?|[Rr]efs?|[Nn]os?|approx|ca|[Dd]r"
                           r"|Prof|[Vv]ol|pp)|\b[A-Z])$")


def _skeleton(text: str) -> tuple[str, list[int]]:
    """The letters and digits of a text, folded for case and width, with each one's position in the text."""
    letters, positions = [], []
    for index, char in enumerate(text):
        for folded in unicodedata.normalize("NFKC", char).casefold():
            if folded.isalnum():
                letters.append(folded)
                positions.append(index)
    return "".join(letters), positions


def _at_edge(body: str, index: int, step: int) -> bool:
    """Does a match that starts (step -1) or ends (step +1) at this letter stop at a word's edge? Chinese has none."""
    neighbour = index + step
    return bool(_CJK_CHAR.match(body[index])) or not 0 <= neighbour < len(body) or not body[neighbour].isalnum()


class _Passage:
    """The passage's letters, for finding the sentences a model proposes (_source_span). Built when first needed."""

    def __init__(self, body: str):
        self.body = body
        self._letters: tuple[str, list[int]] | None = None
        self._sentences: list[tuple[int, int, str]] | None = None

    @property
    def letters(self) -> tuple[str, list[int]]:
        if self._letters is None:
            self._letters = _skeleton(self.body)
        return self._letters

    @property
    def sentences(self) -> list[tuple[int, int, str]]:
        """Rough spans of single sentences and of two in a row, with their letters."""
        if self._sentences is None:
            ends = [match.end() for match in _SENTENCE_END.finditer(self.body)
                    if not _ABBREVIATION.search(self.body, 0, match.start())] + [len(self.body)]
            single = [(a + len(text) - len(text.lstrip()), b) for a, b in zip([0, *ends], ends)
                      if (text := self.body[a:b]).strip()]
            spans = single + [(a, d) for (a, _), (_, d) in zip(single, single[1:])]
            self._sentences = [(a, b, _skeleton(self.body[a:b])[0]) for a, b in spans]
        return self._sentences


def _source_span(passage: _Passage, proposed: str) -> tuple[int, int] | None:
    """Where the proposed sentence is in the passage. A model copying a sentence may change its spacing, quotes,
    dashes, hyphens and full-width punctuation, join a word that a PDF broke across lines, fix a slip, or leave out a
    citation number printed right after the full stop. The passage's own words are what get checked."""
    body, parts = passage.body, proposed.split()
    if not parts:
        return None
    start = r"(?<!\w)" if re.match(r"\w", parts[0]) else ""
    end = r"(?!\w)" if re.search(r"\w$", parts[-1]) else ""
    exact = re.search(start + r"\s+".join(re.escape(part) for part in parts) + end, body, re.IGNORECASE)
    span = (exact.start(), exact.end()) if exact else None
    wanted = _skeleton(proposed)[0]
    if span is None and len(wanted) >= 12:  # a shorter one is too short to find by its letters alone
        letters, positions = passage.letters
        found = letters.find(wanted)
        while found >= 0 and span is None:
            first, last = positions[found], positions[found + len(wanted) - 1]
            if _at_edge(body, first, -1) and _at_edge(body, last, 1):
                span = first, last + 1
            found = letters.find(wanted, found + 1)
        if span is None:  # a word changed: the passage's sentence with nearly the same letters
            best = 0.9
            for a, b, sentence in passage.sentences:
                if 0.8 * len(wanted) <= len(sentence) <= 1.25 * len(wanted):
                    matcher = difflib.SequenceMatcher(None, wanted, sentence, autojunk=False)
                    if matcher.quick_ratio() >= best and (ratio := matcher.ratio()) >= best:
                        span, best = (a, b), ratio
    if span is None:
        return None
    first, last = span
    while first > 0 and body[first - 1] in _OPENING:
        first -= 1
    while last < len(body) and body[last] in _CLOSING:
        last += 1
    # A citation number printed straight after the full stop belongs to the sentence: "...in vision.[3]"
    if not _NUMBER_MARKER.search(body, first, last):
        while marker := _NUMBER_MARKER.match(body, last):
            last = marker.end()
    return first, last


def _reference_positions(references: list[str]) -> dict[int, int]:
    """A printed reference label points to its position in the list returned by the API."""
    positions: dict[int, int] = {}
    ambiguous = set()
    for position, raw in enumerate(references, 1):
        match = _LIST_NUMBER.match(unicodedata.normalize("NFKC", raw))
        label = int(next(group for group in match.groups() if group)) if match else position
        if label in positions:
            ambiguous.add(label)
        positions[label] = position
    return {label: position for label, position in positions.items() if label not in ambiguous}


def _numbered_references(markers: list[re.Match], positions: dict[int, int]) -> set[int]:
    visible = set()
    for marker in markers:
        for part in re.split(r"[,;、]", unicodedata.normalize("NFKC", marker[1])):
            ends = [int(number) for number in re.findall(r"\d+", part)]
            visible.update(position for label, position in positions.items() if ends[0] <= label <= ends[-1])
    return visible


def _preserve_claim_details(claim: str, sentence: str, marker: re.Match) -> str:
    """An isolated end citation covers the preceding text. Keep its quantities and qualifications."""
    if not re.fullmatch(r"\s*[.!?。！？]*", sentence[marker.end():]):
        return claim
    original = (sentence[:marker.start()].rstrip() + sentence[marker.end():].strip()).strip()
    source_details = _CLAIM_DETAILS.findall(unicodedata.normalize("NFKC", original).casefold())
    claim_details = _CLAIM_DETAILS.findall(unicodedata.normalize("NFKC", claim).casefold())
    return original if source_details != claim_details else claim


def find_citations(body: str, references: list[str], unplaced: list[str] | None = None) -> list[dict]:
    """The citations in the passage, each with its sentence as the passage words it. unplaced, when given, collects
    the sentences the model proposed that are not in the passage, so that they can be reported."""
    numbered = "\n".join(f"[{i}] {ref}" for i, ref in enumerate(references, 1))
    answer = llm.ask_json(EXTRACT_SYSTEM, f"Passage:\n{body}\n\nReference list:\n{numbered}", max_tokens=8000)
    items = answer.get("citations")
    if not isinstance(items, list):
        return []
    positions = _reference_positions(references)
    numbered_body = bool(_NUMBER_MARKER.search(body))
    passage = _Passage(body)
    citations = []
    for item in items:
        if not isinstance(item, dict):
            continue
        proposed, claim, refs = (item.get(key) for key in ("sentence", "claim", "refs"))
        if not isinstance(proposed, str) or not isinstance(claim, str) or not isinstance(refs, list):
            continue
        refs = list(dict.fromkeys(r for r in refs if type(r) is int and 1 <= r <= len(references)))
        claim = claim.strip()
        span = _source_span(passage, proposed) if refs and claim else None
        if span is None:
            if refs and claim and unplaced is not None:
                unplaced.append(proposed)
            continue
        sentence = body[span[0]:span[1]]
        markers = list(_NUMBER_MARKER.finditer(sentence))
        if not (_PAREN_YEAR.search(unicodedata.normalize("NFKC", sentence)) or _SUPERSCRIPT.search(sentence)):
            if markers:
                visible = _numbered_references(markers, positions)
                # A range or a group may include several sources. Only a single visible work resolves a swap.
                refs = list(visible) if len(visible) == 1 else [r for r in refs if r in visible]
                if len(markers) == len(visible) == 1:
                    claim = _preserve_claim_details(claim, sentence, markers[0])
            elif numbered_body:
                continue
        if refs:
            citations.append((span[0], {"sentence": sentence, "claim": claim, "refs": refs}))
    citations.sort(key=lambda citation: citation[0])
    return [citation for _, citation in citations]


# --- formatting papers for people -------------------------------------------------------------

def _surname(name: str) -> str:
    return name.split(",")[0].strip() if "," in name else (name.split() or [""])[-1]


def _initials(name: str) -> str:
    """"Hu, Edward J." gives "E. J."; a hyphenated given name keeps its hyphen, "Ming-Wei" giving "M.-W."."""
    given = name.split(",", 1)[1] if "," in name else " ".join(name.split()[:-1])
    initials = []
    for part in given.replace(".-", "-").replace(".", " ").split():
        letters = [f"{piece[0]}." for piece in part.split("-") if piece and piece[0].isalpha()]
        if letters:
            initials.append("-".join(letters))
    return " ".join(initials)


def short_cite(authors: list[str], year: int | None) -> str:
    """In-text form, e.g. (Ioffe & Szegedy, 2015) or (Lewis et al., 2020)."""
    names = [_surname(a) for a in authors if a.strip()]
    if not names:
        lead = "Unknown"
    elif len(names) == 1:
        lead = names[0]
    elif len(names) == 2:
        lead = f"{names[0]} & {names[1]}"
    else:
        lead = f"{names[0]} et al."
    return f"({lead}, {year})" if year else f"({lead})"


_VENUE_FILLER = {"the", "proceedings", "print", "online"}


def _venue_key(name: str) -> list[str]:
    return [word for word in normalize(name).split() if word not in _VENUE_FILLER]


def _venue_name(venue: str) -> str:
    """The venue's name, once. OpenAlex sometimes joins two forms of one name with "/" or " - " ("Journal of sport
    and health science/Journal of Sport and Health Science"); of the two, the one with fewer words, then the one
    with more capitals, stays. A slash inside a name ("IEEE/ACM Transactions on Networking") is kept."""
    for sep in ("/", " - "):
        at = venue.find(sep)
        while at != -1:
            left, right = venue[:at].strip(), venue[at + len(sep):].strip()
            key = _venue_key(left)
            if len(key) >= 2 and key == _venue_key(right):
                best = min((left, right), key=lambda s: (len(normalize(s).split()), -sum(c.isupper() for c in s)))
                return _venue_name(best)
            at = venue.find(sep, at + 1)
    return venue


def _published_in(cand: Candidate) -> str | None:
    """Where the paper appeared, with volume, issue and pages when the index has them:
    "Journal of Machine Learning Research, 15(1), 1929–1958." or "In <proceedings> (pp. 4171–4186)."."""
    if not cand.venue:
        return None
    venue = _venue_name(cand.venue).rstrip(".")
    if cand.venue_type == "conference":  # a proceedings "volume" is often just the year, so leave it out
        pages = f" ({'pp.' if '–' in cand.pages else 'p.'} {cand.pages})" if cand.pages else ""
        return f"In {venue}{pages}."
    volume = f"{cand.volume}({cand.issue})" if cand.volume and cand.issue else cand.volume
    return ", ".join(part for part in (venue, volume, cand.pages) if part) + "."


def apa_reference(cand: Candidate) -> str:
    """The paper as an APA 7 reference. Up to 20 authors are all listed; with more, the first 19, ". . ." and the
    last, as APA asks."""
    people = [f"{_surname(a)}, {_initials(a)}".rstrip(", ") for a in cand.authors if a.strip()]
    if len(people) > 20:
        authors = ", ".join(people[:19]) + ", . . . " + people[-1]
    elif len(people) > 1:
        authors = ", ".join(people[:-1]) + ", & " + people[-1]
    else:
        authors = people[0] if people else "Unknown author"
    parts = [f"{authors} ({cand.year or 'n.d.'}). {cand.title.rstrip('.')}."]
    published_in = _published_in(cand)
    if published_in:
        parts.append(published_in)
    if cand.doi:
        parts.append(f"https://doi.org/{cand.doi}")
    elif cand.url:
        parts.append(cand.url)
    return " ".join(parts)


def paper_info(cand: Candidate | None) -> dict | None:
    if cand is None:
        return None
    return {
        "title": cand.title, "year": cand.year, "authors": cand.authors[:6], "venue": cand.venue,
        "source": cand.source, "doi": cand.doi,
        "url": f"https://doi.org/{cand.doi}" if cand.doi else cand.url,
        "short": short_cite(cand.authors, cand.year), "apa": apa_reference(cand),
    }


# --- the check ---------------------------------------------------------------------------------

_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n")
CONTEXT_CHARS = 1500  # of the paragraph around a sentence, given to the agent and its checks


def _around(body: str, sentence: str, limit: int = CONTEXT_CHARS) -> str:
    """The paragraph a sentence stands in, which says what the sentence is about when the sentence leaves it out
    (a battery paragraph whose sentence speaks only of "temperature and ageing"). A long paragraph keeps the
    sentence and the text before it, where a paragraph usually sets its topic. Empty when it adds nothing."""
    if not sentence:
        return ""
    start = body.find(sentence)
    if start < 0:
        return ""
    end = start + len(sentence)
    first = max((m.end() for m in _PARAGRAPH_BREAK.finditer(body, 0, start)), default=0)
    last = next((m.start() for m in _PARAGRAPH_BREAK.finditer(body, end)), len(body))
    stop = min(last, end + 200)
    begin = min(start, max(first, stop - limit))
    text = " ".join(body[begin:stop].split())
    if text == " ".join(sentence.split()):
        return ""
    return ("…" if begin > first else "") + text + ("…" if stop < last else "")


def _check_claim(index: int, cite: dict, number: int, ref: ExistenceResult, repair: bool, emit: Emit,
                 context: str = "") -> ClaimCheck:
    key = {"index": index, "ref": number}
    result = ClaimCheck(cite["sentence"], cite["claim"], number, ref.reference, ref.verdict)
    try:
        problem = None
        if ref.verdict == NOT_FOUND:
            problem = "The cited reference was not found in any scholarly index; it may not exist."
            emit("note", {**key, "kind": "reference_not_found",
                          "text": "This reference was not found in OpenAlex, Crossref or arXiv, so it may not exist."})
        elif ref.lookup_unavailable:
            result.skip_reason, result.note = "lookup_unavailable", ref.reason
            emit("note", {**key, "kind": result.skip_reason, "text": result.note})
        elif (not ref.can_judge and ref.match is not None and ref.match.score >= SAME_PAPER
              and ref.match.cand.retracted):
            # The right paper, but retracted: whatever its abstract says, it is not one to cite.
            result.skip_reason = "retracted"
            result.note = "The cited paper is marked as retracted, so it was not checked against the sentence."
            problem = "The cited paper is marked as retracted."
            emit("note", {**key, "kind": result.skip_reason, "text": result.note})
        elif not ref.can_judge:
            # No abstract can be trusted to be the cited paper's, but the agent can still look for one that supports
            # the sentence, as for a reference that was not found.
            result.skip_reason = "identity_unconfirmed"
            result.note = ("This reference could not be matched to one paper with confidence, so no abstract was used "
                           "to check the sentence.")
            problem = f"The cited reference could not be matched to one paper with confidence: {ref.reason}"
            emit("note", {**key, "kind": result.skip_reason, "text": result.note})
        elif not ref.abstract:
            result.skip_reason = "no_abstract"
            result.note = "No abstract is available for the cited paper, so support could not be checked."
            emit("note", {**key, "kind": result.skip_reason, "text": result.note})
        else:
            paper = ref.match.cand
            result.support = judge_support(cite["claim"], paper.title, ref.abstract, paper.year)
            emit("support", {**key, "verdict": result.support.verdict, "quote": result.support.quote,
                             "quote_found": result.support.quote_found,
                             "explanation": result.support.explanation,
                             "paper": paper_info(paper), "abstract_source": ref.abstract_source})
            if result.support.verdict != SUPPORTED:
                problem = (f"The cited paper's abstract does not clearly support the claim "
                           f"({result.support.verdict}): {result.support.explanation}")
        if problem and repair:
            emit("agent_start", key)
            # The agent may rewrite the claim to fit the cited paper, so it gets that paper when an index has it.
            cited_paper = None
            if ref.can_judge:
                cited_paper = dataclasses.replace(ref.match.cand, abstract=ref.abstract)
            fix = find_support(cite["claim"], ref.reference, problem, cited_paper=cited_paper,
                               original_sentence=cite["sentence"], context=context or None, on_step=lambda step: emit(
                "agent_step", {**key, "action": step.action, "detail": step.detail, "results": step.results,
                               "errors": step.errors}))
            result.repair = fix
            emit("repair", {**key, "decision": fix.decision, "paper": paper_info(fix.paper), "quote": fix.quote,
                            "explanation": fix.explanation, "revised_claim": fix.revised_claim, "check": fix.check,
                            "keeps_citation": fix.keeps_citation})
    except llm.LLMError as err:
        emit("claim_error", {**key, "message": str(err)})
    return result


def _reference_event(number: int, ref: ExistenceResult) -> dict:
    # "unavailable": the indexes could not be asked, so the page says the reference could not be checked rather
    # than that its details differ (its verdict stays "suspicious" for pages that do not know this field).
    # "cited_year": the year the reference gives. An index often dates a paper by when it went online, a year or
    # two before the journal issue a reference list gives, so the page says why the two years differ.
    return {"number": number, "verdict": ref.verdict, "reason": ref.reason, "unavailable": ref.lookup_unavailable,
            "paper": paper_info(ref.match.cand if ref.match else None), "has_abstract": bool(ref.abstract),
            "cited_year": ref.parsed.year}


def review_passage(text: str, repair: bool = True, emit: Emit | None = None,
                   max_references: int = 60, max_checks: int = 40) -> Review:
    emit = emit or (lambda kind, data: None)
    body, references = split_passage(text)
    if not references:
        raise ValueError("No reference list found. Put the references after a line that says "
                         "References (or 参考文献), one per line.")
    if len(references) > max_references:
        raise ValueError(f"This check takes at most {max_references} references at a time; "
                         f"the text has {len(references)}.")
    emit("start", {"body": body, "references": references})
    if not body:  # only a reference list: say at once that there are no citations, so the page can say why
        emit("citations", {"items": []})

    existence: list[ExistenceResult | None] = [None] * len(references)
    citations: list[dict] = []
    unplaced: list[str] = []
    reading = llm.available()  # a reference the rules cannot read is read by the model, when there is one
    with ThreadPoolExecutor(max_workers=6) as pool:
        pending = {pool.submit(check_reference, ref, reading): i for i, ref in enumerate(references)}
        if body:
            pending[pool.submit(find_citations, body, references, unplaced)] = "citations"
        for future in as_completed(pending):
            tag = pending[future]
            if tag == "citations":
                citations = future.result()
                emit("citations", {"items": [{"index": n, **c} for n, c in enumerate(citations)]})
            else:
                existence[tag] = future.result()
                emit("reference", _reference_event(tag + 1, existence[tag]))

    # A citation number left unchecked shows in the passage; a citation by author and year does not, so say so.
    if unplaced and not _NUMBER_MARKER.search(body):
        emit("notice", {"text": f"The model found {len(unplaced)} more citation(s) in sentences that are not "
                                "worded as in the passage, so they were not checked."})
    pairs = [(n, cite, number) for n, cite in enumerate(citations) for number in cite["refs"]]
    notices = []
    if len(pairs) > max_checks:
        notices.append(f"Only the first {max_checks} of {len(pairs)} citation checks were run.")
        pairs = pairs[:max_checks]
    missed = unchecked_numbers(body, references, pairs)
    if missed:
        numbers = ", ".join(f"[{number}]" for number in dict.fromkeys(missed))
        notices.append(f"Explicit citations left unchecked ({len(missed)}): {numbers}.")
    for notice in notices:
        emit("notice", {"text": notice})
    with ThreadPoolExecutor(max_workers=4) as pool:
        claims = list(pool.map(
            lambda p: _check_claim(p[0], p[1], p[2], existence[p[2] - 1], repair, emit,
                                   _around(body, p[1]["sentence"])), pairs))
    return Review(existence, claims, notices)
