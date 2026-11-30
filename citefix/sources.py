"""Lookups against free scholarly indexes. Each function returns Candidate records."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from pathlib import Path

from .textutil import normalize, title_similarity

USER_AGENT = "citefix-prototype/0.1 (research prototype)"
TIMEOUT_S = {"crossref": 12, "openalex": 12, "semantic_scholar": 12, "arxiv": 10, "pubmed": 12, "doi": 12,
             "openlibrary": 15, "openaire": 8}

Years = tuple[int, int]  # inclusive range of publication years
_TAGS = re.compile(r"<[^>]+>")
_TITLE_TAGS = re.compile(r"</?[A-Za-z][\w:.-]*(?:\s[^<>]*)?/?>")
_TEX_COPY = re.compile(r"<tex-math\b[^>]*>.*?</tex-math>", re.DOTALL)


def _clean_title(title: str) -> str:
    """A record's title as readers see it. Some come with JATS or MathML markup, at times escaped
    ("&lt;inline-formula&gt;"); a formula's TeX copy is dropped so that it is not read twice."""
    if "<" not in title and "&" not in title:
        return title
    title = _TEX_COPY.sub(" ", html.unescape(title))
    return " ".join(html.unescape(_TITLE_TAGS.sub("", title)).split())


@dataclass
class Candidate:
    source: str
    title: str
    year: int | None = None
    authors: list[str] = field(default_factory=list)  # full names, written however the source writes them
    doi: str | None = None
    url: str | None = None  # the publisher's page when the source knows it, else the source's own record
    venue: str | None = None
    retracted: bool | None = None
    abstract: str | None = None
    venue_type: str | None = None  # "journal", "conference" or "repository", when the source says
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None  # "1929–1958", or one page or article number such as "e308"
    arxiv_id: str | None = None  # "2304.03442", for a record that came from arXiv


def _name_parts(name: str) -> tuple[str, str]:
    family, comma, given = name.partition(",")
    words = normalize(family).split()
    if not words:
        return "", ""
    given_words = normalize(given).split() if comma else words[:-1]
    return words[-1], given_words[0] if given_words else ""


def same_work(a: Candidate, b: Candidate) -> bool:
    """A shared identifier, or a matching title and first author, can link records across indexes."""
    if a is b or (a.doi and b.doi and a.doi.lower() == b.doi.lower()):
        return True
    if a.arxiv_id and b.arxiv_id and a.arxiv_id.lower() == b.arxiv_id.lower():
        return True
    if not a.authors or not b.authors or title_similarity(a.title, b.title) < 0.9:
        return False
    family_a, given_a = _name_parts(a.authors[0])
    family_b, given_b = _name_parts(b.authors[0])
    same_given = (not given_a or not given_b or given_a == given_b
                  or (min(len(given_a), len(given_b)) == 1 and given_a[0] == given_b[0]))
    return bool(family_a and family_a == family_b and same_given)


class SourceError(Exception):
    """A source could not be queried: network error, rate limit or unreadable reply."""


class _Gate:
    """Limits how fast, and how many at once, requests go to one source.

    After two rate-limit replies in a row the source is skipped for a minute, or for as long as
    its Retry-After header asks.
    """

    def __init__(self, min_interval_s: float, max_concurrent: int, requests_per_hour: int = 0):
        self.min_interval_s = min_interval_s
        self.requests_per_hour = requests_per_hour
        self._recent_starts: deque[float] = deque()
        self.slots = threading.BoundedSemaphore(max_concurrent)
        self._lock = threading.Lock()
        self._next_start = 0.0
        self._rate_limited = 0
        self._paused_until = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            if now < self._paused_until:
                raise SourceError("rate-limited, skipped for now")
            start = max(now, self._next_start)
            if self.requests_per_hour:
                while self._recent_starts and self._recent_starts[0] <= start - 3600:
                    self._recent_starts.popleft()
                if len(self._recent_starts) >= self.requests_per_hour:
                    raise SourceError("the source's hourly request allowance is exhausted")
                self._recent_starts.append(start)
            delay = start - now
            self._next_start = start + self.min_interval_s
        if delay > 0:
            time.sleep(delay)

    def note_rate_limit(self, retry_after_s: float | None = None) -> None:
        with self._lock:
            self._rate_limited += 1
            if retry_after_s and retry_after_s > 10:
                self._paused_until = time.monotonic() + retry_after_s
            elif self._rate_limited >= 2:
                self._paused_until = time.monotonic() + 60

    def note_success(self) -> None:
        with self._lock:
            self._rate_limited = 0

    def follow(self, headers) -> None:
        """Adopt the pace a source announces in X-Rate-Limit-* headers (Crossref sends them)."""
        try:
            limit = int(headers.get("x-rate-limit-limit", ""))
            interval = float(headers.get("x-rate-limit-interval", "").rstrip("s"))
        except ValueError:
            return
        if limit > 0 and interval > 0:
            with self._lock:
                self.min_interval_s = interval / limit * 1.05


# Crossref's public pool allows 1 request per second, 1 at a time (its X-Rate-Limit headers say so).
# CROSSREF_MAILTO moves requests to its "polite" pool; either way the pace follows those headers.
# arXiv asks for 3 s between calls. NCBI (PubMed) allows 3 requests a second without a key.
_CROSSREF_POLITE = bool(os.environ.get("CROSSREF_MAILTO"))
_GATES = {
    "crossref": _Gate(1.05, 1),
    "openalex": _Gate(0.1, 4),
    "semantic_scholar": _Gate(1.1, 1),
    "arxiv": _Gate(3.0, 1),
    "pubmed": _Gate(0.35, 1),
    "openaire": _Gate(0.5, 1, requests_per_hour=60),  # published unauthenticated hourly limit
    "doi": _Gate(0.2, 2),
    "openlibrary": _Gate(0.5, 2),  # no published limit; Open Library asks clients to keep the pace modest
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # a redirect becomes an HTTPError instead of a new request
        return None


_NO_REDIRECTS = urllib.request.build_opener(_NoRedirect)


# The same lookups come back again and again: visitors check the example passage, and the agent searches
# for the same papers. Replies are kept in memory for CITEFIX_CACHE_HOURS (default 6; 0 turns this off),
# at most _CACHE_SIZE of them, dropping the least recently used. Evaluation runs also keep them in a file
# (use_disk_cache), since they look up the same references run after run.
_CACHE_HOURS = float(os.environ.get("CITEFIX_CACHE_HOURS") or 6)
_CACHE_SIZE = 500
_cache: OrderedDict[str, tuple[float, bytes | None]] = OrderedDict()
_cache_lock = threading.Lock()
_cache_file: Path | None = None
_API_KEY = re.compile(r"(?<=[?&])api_key=[^&]*&?")


def _cache_key(url: str) -> str:
    """A hash of the request without its API key, so that no key reaches a cache file."""
    return hashlib.sha256(_API_KEY.sub("", url).encode("utf-8")).hexdigest()


def use_disk_cache(path: str | Path, hours: float = 24 * 7) -> None:
    """Keep replies in this file as well as in memory, for `hours`: for evaluation runs, which would
    otherwise spend the OpenAlex budget looking up the same references again in every run."""
    global _cache_file, _CACHE_HOURS, _CACHE_SIZE
    _cache_file, _CACHE_HOURS, _CACHE_SIZE = Path(path), hours, 1_000_000
    _cache_file.parent.mkdir(parents=True, exist_ok=True)
    if not _cache_file.exists():
        return
    with _cache_lock:
        for line in _cache_file.read_text(encoding="utf-8").splitlines():
            try:
                entry = json.loads(line)
                body = entry["body"].encode("utf-8") if entry["body"] is not None else None
                _cache[entry["key"]] = (entry["time"], body)
            except (ValueError, KeyError, AttributeError):
                continue


def _cached(url: str) -> tuple[bool, bytes | None]:
    """(True, reply) when a fresh reply to this URL is in memory, else (False, None)."""
    if _CACHE_HOURS <= 0:
        return False, None
    key = _cache_key(url)
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None:
            return False, None
        if time.time() - entry[0] > _CACHE_HOURS * 3600:
            del _cache[key]
            return False, None
        _cache.move_to_end(key)
        return True, entry[1]


def _remember(url: str, body: bytes | None) -> None:
    if _CACHE_HOURS <= 0:
        return
    key, now = _cache_key(url), time.time()
    with _cache_lock:
        _cache[key] = (now, body)
        _cache.move_to_end(key)
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
        if _cache_file is not None:
            try:
                text = body.decode("utf-8") if body is not None else None
            except UnicodeDecodeError:
                return
            with _cache_file.open("a", encoding="utf-8") as out:
                out.write(json.dumps({"key": key, "time": now, "body": text}) + "\n")


def _get(url: str, source: str, headers: dict[str, str] | None = None, follow_redirects: bool = True) -> bytes | None:
    """GET with one retry. Returns None on 404, which these APIs use for "no such record".
    Replies, a 404 included, are cached; errors are not."""
    hit, body = _cached(url)
    if hit:
        return body
    gate = _GATES[source]
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    opener = urllib.request.urlopen if follow_redirects else _NO_REDIRECTS.open
    for attempt in (1, 2):
        gate.wait()
        try:
            with gate.slots, opener(request, timeout=TIMEOUT_S[source]) as response:
                body = response.read()
                gate.follow(response.headers)
        except urllib.error.HTTPError as err:
            if err.code == 404:
                gate.note_success()
                _remember(url, None)
                return None
            if err.code == 429:
                retry_after = _seconds(err.headers.get("Retry-After"))
                gate.note_rate_limit(retry_after)
                if retry_after and retry_after > 10:
                    raise SourceError(f"rate-limited for the next {retry_after / 3600:.1f} h") from err
            if err.code in (429, 500, 502, 503, 504) and attempt == 1:
                time.sleep(2.0)
                continue
            raise SourceError(f"HTTP {err.code}") from err
        except OSError as err:  # URLError, timeouts, connection resets
            reason = getattr(err, "reason", err)
            if isinstance(err, TimeoutError) or isinstance(reason, TimeoutError):
                raise SourceError("timed out") from err  # a slow source stays slow; do not wait twice
            if attempt == 1:
                time.sleep(1.0)
                continue
            raise SourceError(str(reason)) from err
        gate.note_success()
        _remember(url, body)
        return body
    raise SourceError("no response")


def _seconds(value: str | None) -> float | None:
    try:
        return float(value) if value else None
    except ValueError:  # Retry-After may also be an HTTP date; treat that as unknown
        return None


def key_hint(failed_sources: set[str]) -> str | None:
    """Advice when lookups failed because a source wants an API key."""
    if any(name.startswith("openalex") for name in failed_sources) and not os.environ.get("OPENALEX_API_KEY"):
        return ("OpenAlex refused requests: without a key, everyone on your IP address shares one small "
                "free daily budget. Get a free key at https://help.openalex.org/api/authentication/ "
                "and set OPENALEX_API_KEY.")
    return None


def _json(body: bytes | None) -> dict:
    if body is None:
        return {}
    try:
        return json.loads(body)
    except ValueError as err:
        raise SourceError("unreadable reply") from err


def _clean_markup(text: str | None) -> str | None:
    """Crossref abstracts arrive as JATS XML; keep only the text."""
    if not text:
        return None
    text = " ".join(html.unescape(_TAGS.sub(" ", text)).split())
    if text.lower().startswith("abstract "):
        text = text[len("abstract "):]
    return text or None


def _inverted_to_text(index: dict | None) -> str | None:
    """OpenAlex stores abstracts as {word: [positions]}; rebuild the text."""
    if not index:
        return None
    placed = sorted((pos, word) for word, positions in index.items() for pos in positions)
    return " ".join(word for _, word in placed) or None


# Crossref record types that are containers (a whole journal or proceedings), not papers.
_CROSSREF_CONTAINERS = {
    "proceedings", "journal", "journal-issue", "journal-volume", "component",
    "proceedings-series", "book-series", "book-set", "report-series", "grant", "peer-review",
}
_CROSSREF_VENUE_TYPES = {"journal-article": "journal", "proceedings-article": "conference",
                         "posted-content": "repository", "book": "book", "monograph": "book", "edited-book": "book",
                         "reference-book": "book", "book-chapter": "chapter", "reference-entry": "chapter"}


def _pages(first: str | None, last: str | None) -> str | None:
    if first and last and last != first:
        return f"{first}–{last}"
    return first or last or None


def crossref(query: str, years: Years | None = None, rows: int = 5) -> list[Candidate]:
    """Crossref's bibliographic search takes a whole reference string or just a title."""
    params = {
        "query.bibliographic": query,
        "rows": rows,
        "select": "DOI,title,author,issued,container-title,type,URL,abstract,volume,issue,page,article-number",
    }
    if years:
        params["filter"] = f"from-pub-date:{years[0]},until-pub-date:{years[1]}"
    if _CROSSREF_POLITE:
        params["mailto"] = os.environ["CROSSREF_MAILTO"]
    data = _json(_get("https://api.crossref.org/works?" + urllib.parse.urlencode(params), "crossref"))
    found = []
    for item in data.get("message", {}).get("items", []):
        title = _clean_title((item.get("title") or [""])[0])
        if not title or item.get("type") in _CROSSREF_CONTAINERS:
            continue
        date_parts = (item.get("issued") or {}).get("date-parts") or [[None]]
        names = [" ".join(p for p in (a.get("given"), a.get("family")) if p) or a.get("name") or ""
                 for a in item.get("author", [])]
        page = item.get("page") or item.get("article-number") or ""  # Physical Review gives "042123" as the latter
        found.append(Candidate(
            source="crossref",
            title=title,
            year=date_parts[0][0] if date_parts[0] else None,
            authors=[n for n in names if n],
            doi=item.get("DOI"),
            url=item.get("URL"),
            venue=(item.get("container-title") or [None])[0],
            abstract=_clean_markup(item.get("abstract")),
            venue_type=_CROSSREF_VENUE_TYPES.get(item.get("type")),
            volume=item.get("volume"),
            issue=item.get("issue"),
            pages=(page.replace("-", "–") if page.count("-") == 1 else page) or None,
        ))
    return found


_OPENALEX_FIELDS = ("id,doi,display_name,publication_year,authorships,primary_location,is_retracted,"
                    "abstract_inverted_index,biblio")


def _openalex_params(params: dict) -> dict:
    for env_name, param in (("OPENALEX_API_KEY", "api_key"), ("OPENALEX_MAILTO", "mailto")):
        if os.environ.get(env_name):
            params[param] = os.environ[env_name]
    return params


def _printed_name(authorship: dict) -> str:
    """The author's name as the paper prints it. OpenAlex's name for the person can reorder it
    ("J. Edward Hu" for "Hu, Edward J."), which garbles the initials in a reference."""
    raw = (authorship.get("raw_author_name") or "").strip().rstrip("*†‡§0123456789 ")
    if raw.isupper():  # a few records shout: "HE, KAIMING"
        raw = raw.title()
    return raw or (authorship.get("author") or {}).get("display_name") or ""


def _openalex_work(work: dict) -> Candidate | None:
    doi = work.get("doi") or None
    if doi and doi.startswith("https://doi.org/"):
        doi = doi[len("https://doi.org/"):]
    location = work.get("primary_location") or {}
    venue = location.get("source") or {}
    biblio = work.get("biblio") or {}
    names = [_printed_name(a) for a in work.get("authorships") or []]
    cand = Candidate(
        source="openalex",
        title=_clean_title(work.get("display_name") or ""),
        year=work.get("publication_year"),
        authors=[n for n in names if n],
        doi=doi,
        url=location.get("landing_page_url") or work.get("id"),
        venue=venue.get("display_name"),
        retracted=work.get("is_retracted"),
        abstract=_inverted_to_text(work.get("abstract_inverted_index")),
        venue_type=venue.get("type"),
        volume=biblio.get("volume"),
        issue=biblio.get("issue"),
        pages=_pages(biblio.get("first_page"), biblio.get("last_page")),
    )
    # CHOICE Reviews (10.5860/choice...) are short reviews of books, filed under the book's own title: never what a
    # reference cites, and they would stand in for the book.
    if not cand.title or (cand.doi or "").lower().startswith("10.5860/choice"):
        return None
    return cand


def openalex(query: str, years: Years | None = None, per_page: int = 5) -> list[Candidate]:
    search = normalize(query)  # lower case, so words like AND/OR are not read as operators
    if not search:
        return []
    params = {"search": search, "per-page": per_page, "select": _OPENALEX_FIELDS}
    if years:
        params["filter"] = f"publication_year:{years[0]}-{years[1]}"
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(_openalex_params(params))
    return [c for c in map(_openalex_work, _json(_get(url, "openalex")).get("results", [])) if c]


_OPENLIBRARY_FIELDS = "key,title,subtitle,author_name,first_publish_year,publish_year,publisher"


def _openlibrary_book(doc: dict, year: int | None) -> Candidate | None:
    """One Open Library work. A book has editions; the one from the cited year stands for it when there is one,
    so a 2018 second edition is not judged against the 1998 first."""
    title = doc.get("title") or ""
    if doc.get("subtitle") and normalize(doc["subtitle"]) not in normalize(title):
        title = f"{title}: {doc['subtitle']}"
    years = [y for y in doc.get("publish_year") or [] if isinstance(y, int)]
    chosen = year if year in years else doc.get("first_publish_year")
    if not title:
        return None
    return Candidate(source="openlibrary", title=title, year=chosen, authors=list(doc.get("author_name") or []),
                     url=f"https://openlibrary.org{doc['key']}" if doc.get("key") else None,
                     venue=(doc.get("publisher") or [None])[0], venue_type="book")


def openlibrary(title: str, author: str | None = None, year: int | None = None) -> list[Candidate]:
    """Books in Open Library (the Internet Archive's catalogue), by title and the first author's surname: the
    textbooks and monographs that theses cite, many of them without a DOI and so missing from the other indexes."""
    params = {"title": title, "limit": 5, "fields": _OPENLIBRARY_FIELDS}
    if author:
        params["author"] = author
    body = _get("https://openlibrary.org/search.json?" + urllib.parse.urlencode(params), "openlibrary")
    return [c for c in (_openlibrary_book(d, year) for d in _json(body).get("docs") or []) if c]


def openlibrary_isbn(isbn: str, year: int | None = None) -> list[Candidate]:
    """The book with this ISBN in Open Library, or nothing."""
    body = _get("https://openlibrary.org/search.json?" + urllib.parse.urlencode(
        {"q": f"isbn:{isbn}", "limit": 1, "fields": _OPENLIBRARY_FIELDS}), "openlibrary")
    return [c for c in (_openlibrary_book(d, year) for d in _json(body).get("docs") or []) if c][:1]


def openalex_by_numbers(year: int, volume: str, page: str) -> list[Candidate]:
    """Works from this year with this volume and first page (or article number): what a reference without a
    title, as physics journals write them ("Alicki R, Fannes M 2013 Phys. Rev. E 87 042123"), gives to go by."""
    filters = f"publication_year:{year},biblio.volume:{volume},biblio.first_page:{page}"
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(
        _openalex_params({"filter": filters, "per-page": 5, "select": _OPENALEX_FIELDS}))
    return [c for c in map(_openalex_work, _json(_get(url, "openalex")).get("results", [])) if c]


def openalex_doi(doi: str) -> list[Candidate]:
    """The work with this DOI, or nothing. Fetching one work costs no OpenAlex credits; a search does."""
    return openalex_by_id(f"doi:{doi}")


def openalex_by_id(key: str) -> list[Candidate]:
    """The work with this id ("doi:10.1038/...", "pmid:26017442", "pmcid:PMC4589826"), or nothing; free too."""
    kind, _, value = key.partition(":")
    url = (f"https://api.openalex.org/works/{kind}:{urllib.parse.quote(value, safe='/')}?"
           + urllib.parse.urlencode(_openalex_params({"select": _OPENALEX_FIELDS})))
    work = _json(_get(url, "openalex"))
    cand = _openalex_work(work) if work else None
    return [cand] if cand else []


def has_semantic_scholar_key() -> bool:
    """Semantic Scholar's keyless pool rate-limited every call in testing, so it needs a key."""
    return bool(os.environ.get("S2_API_KEY"))


def semantic_scholar(title: str) -> list[Candidate]:
    """Semantic Scholar's title-match endpoint returns its single best match, or 404."""
    params = {"query": title, "fields": "title,year,authors,externalIds,venue,url,abstract"}
    data = _json(_get("https://api.semanticscholar.org/graph/v1/paper/search/match?"
                      + urllib.parse.urlencode(params), "semantic_scholar",
                      {"x-api-key": os.environ.get("S2_API_KEY", "")}))
    found = []
    for paper in data.get("data", []):
        found.append(Candidate(
            source="semantic_scholar",
            title=paper.get("title") or "",
            year=paper.get("year"),
            authors=[a.get("name") for a in paper.get("authors") or [] if a.get("name")],
            doi=(paper.get("externalIds") or {}).get("DOI"),
            url=paper.get("url"),
            venue=paper.get("venue") or None,
            abstract=paper.get("abstract") or None,
        ))
    return [c for c in found if c.title]


_EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"


def _xml_text(element: ET.Element | None) -> str:
    return " ".join("".join(element.itertext()).split()) if element is not None else ""


def openaire_abstract(doi: str) -> tuple[str, str] | None:
    """OpenAIRE Graph's public abstract for an exact DOI, when its record supplies one."""
    query = {"filter": f"ids.doi:{doi}", "select": "mainTitle,pids,descriptions", "page_size": 3}
    url = "https://api.openaire.eu/graph/v4/research-products?" + urllib.parse.urlencode(query)
    data = _json(_get(url, "openaire"))
    for record in data.get("results") or []:
        named = any(pid.get("scheme", "").lower() == "doi" and pid.get("value", "").lower() == doi.lower()
                    for pid in record.get("pids") or [])
        title = record.get("mainTitle")
        if not named or not title:
            continue
        descriptions = record.get("descriptions") or []
        for value in descriptions:
            abstract = _clean_markup(value) if isinstance(value, str) else None
            if abstract:
                return _clean_title(title), abstract
    return None


def pubmed_abstract(doi: str) -> tuple[str, str] | None:
    """The title and abstract PubMed holds for this DOI, or None. OpenAlex and Crossref lack the
    abstracts of many publishers' papers that PubMed has, in medicine, psychology and the environment."""
    query = {"db": "pubmed", "term": f"{doi}[doi]", "retmode": "json", "tool": "citefix"}
    found = _json(_get(_EUTILS + "esearch.fcgi?" + urllib.parse.urlencode(query), "pubmed"))
    ids = (found.get("esearchresult") or {}).get("idlist") or []
    if not ids:
        return None
    query = {"db": "pubmed", "id": ids[0], "retmode": "xml", "tool": "citefix"}
    body = _get(_EUTILS + "efetch.fcgi?" + urllib.parse.urlencode(query), "pubmed")
    if not body:
        return None
    try:
        article = ET.fromstring(body).find(".//Article")
    except ET.ParseError as err:
        raise SourceError("unreadable reply") from err
    if article is None:
        return None
    parts = []
    for part in article.findall("Abstract/AbstractText"):  # structured abstracts come in labelled parts
        text = _xml_text(part)
        if text:
            parts.append(f"{part.get('Label')}: {text}" if part.get("Label") else text)
    title = _xml_text(article.find("ArticleTitle"))
    return (title, " ".join(parts)) if title and parts else None


_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV = "{http://arxiv.org/schemas/atom}"
_STOP = {
    "the", "and", "for", "with", "from", "that", "this", "into", "via", "using", "based", "are", "can",
    "its", "our", "their", "than", "which", "when", "where", "have", "has", "was", "were", "been",
    "these", "those", "such", "also", "between", "over", "more", "most", "each", "not",
}


def _arxiv_entries(body: bytes | None) -> list[Candidate]:
    if not body:
        return []
    try:
        root = ET.fromstring(body)
    except ET.ParseError as err:
        raise SourceError("unreadable reply") from err
    found = []
    for entry in root.findall(f"{_ATOM}entry"):
        url = entry.findtext(f"{_ATOM}id") or ""
        if "/api/errors" in url:  # what arXiv answers for an identifier it does not have
            continue
        published = entry.findtext(f"{_ATOM}published") or ""
        names = [a.findtext(f"{_ATOM}name") or "" for a in entry.findall(f"{_ATOM}author")]
        found.append(Candidate(
            source="arxiv",
            title=" ".join((entry.findtext(f"{_ATOM}title") or "").split()),
            year=int(published[:4]) if published[:4].isdigit() else None,
            authors=[n for n in names if n],
            doi=entry.findtext(f"{_ARXIV}doi"),
            url=url or None,
            venue="arXiv",
            abstract=" ".join((entry.findtext(f"{_ATOM}summary") or "").split()) or None,
            venue_type="repository",
            arxiv_id=re.sub(r"v\d+$", "", url.split("/abs/", 1)[-1]) if "/abs/" in url else None,
        ))
    return [c for c in found if c.title]


def arxiv(text: str, max_results: int = 3, field: str = "ti") -> list[Candidate]:
    """field "ti" searches titles; "all" also searches abstracts. All words must match."""
    words = [w for w in normalize(text).split() if len(w) > 2 and w not in _STOP]
    words = words[:8] if field == "ti" else words[:6]
    if not words:
        return []
    query = " AND ".join(f"{field}:{w}" for w in words)
    return _arxiv_entries(_get("https://export.arxiv.org/api/query?"
                               + urllib.parse.urlencode({"search_query": query, "max_results": max_results}), "arxiv"))


def arxiv_by_id(arxiv_id: str) -> list[Candidate]:
    """The paper with this arXiv identifier, or nothing. For papers too new for OpenAlex, which otherwise
    answers for arXiv's papers by their DOI (10.48550/arXiv.<id>) faster and without arXiv's 3 s pace."""
    return _arxiv_entries(_get("https://export.arxiv.org/api/query?"
                               + urllib.parse.urlencode({"id_list": arxiv_id, "max_results": 1}), "arxiv"))[:1]


# The DOI system itself knows every DOI, also those of registration agencies whose records no index holds,
# such as China's (chndoi.org). That agency's resolver page shows the paper's record, so its title can be
# checked there. Pages are fetched from that host only, without following redirects.
_DOI_RECORD_PAGES = {"www.chndoi.org", "chndoi.org"}


def doi_registration(doi: str) -> tuple[bool | None, str | None]:
    """(True, address) when an agency registered this DOI, (False, None) when none did, (None, None) when
    the DOI system gave no clear answer."""
    body = _get("https://doi.org/api/handles/" + urllib.parse.quote(doi, safe="/:()"), "doi")
    if body is None:  # 404: the handle does not exist
        return False, None
    data = _json(body)
    if data.get("responseCode") == 100:
        return False, None
    if data.get("responseCode") != 1:
        return None, None
    url = next((v.get("data", {}).get("value") for v in data.get("values") or [] if v.get("type") == "URL"), None)
    return True, url if isinstance(url, str) else None


def doi_record_page(url: str | None) -> str | None:
    """The text of a registration agency's page about a paper, when the DOI points to one this module reads."""
    if not url or (urllib.parse.urlsplit(url).hostname or "").lower() not in _DOI_RECORD_PAGES:
        return None
    body = _get(url, "doi", follow_redirects=False)
    if not body:
        return None
    return " ".join(html.unescape(_TAGS.sub(" ", body[:1_000_000].decode("utf-8", "replace"))).split())
