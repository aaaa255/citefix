"""Step 2: does the cited paper support the sentence that cites it?

The judgement uses only the paper's abstract, and a "supported" verdict needs a quote that
really appears in that abstract: the model is not trusted to remember papers correctly.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from . import llm

SUPPORTED = "supported"
PARTIAL = "partially_supported"
UNSUPPORTED = "not_supported"
UNCLEAR = "insufficient_evidence"
VERDICTS = {SUPPORTED, PARTIAL, UNSUPPORTED, UNCLEAR}

SYSTEM = """You check whether a cited paper supports the claim that cites it.
You are given a claim from a manuscript and the title and abstract of the cited paper.
Judge only from the abstract. Do not use anything you remember about the paper.

Verdicts:
- supported: the abstract states the claim or directly implies it.
- partially_supported: the abstract supports part of the claim, but another part is missing from it or goes beyond it.
- not_supported: the abstract contradicts the claim, or is about something else.
- insufficient_evidence: the abstract is on the right topic but says too little to decide; the full paper might settle it.

Copy, word for word, the one abstract sentence that best supports or contradicts the claim. Leave "quote" empty if there is none.
Answer in json, for example:
{"verdict": "supported", "quote": "We propose a new simple network architecture, the Transformer, based solely on attention mechanisms.", "explanation": "The abstract says the model uses only attention, which is what the claim says."}"""


REWRITE_SYSTEM = """You check a corrected claim that is to replace a sentence in a manuscript.
You are given the original sentence, the corrected claim, and the title, authors and abstract of the paper the corrected
claim would cite. Judge only from the abstract, and from the authors for who did the work: the corrected claim may name
them, for example as "Lee et al.", but naming anyone else is not supported. Do not use anything you remember about the
paper.
When you are also given the paragraph the sentence comes from, use it only to tell what the sentence is about, such as
an application the sentence itself does not name. It is not evidence for the claim.

Verdicts for the corrected claim:
- supported: the abstract states the claim or directly implies it.
- partially_supported: the abstract supports part of the claim, but another part is missing from it or goes beyond it.
- not_supported: the abstract contradicts the claim, or is about something else.
- insufficient_evidence: the abstract is on the right topic but says too little to decide; the full paper might settle it.

scope_preserved: true when the corrected claim is about what the original sentence studies, in the same application or
setting or in a broader one that includes it (images in general for a sentence on medical images). It may correct,
narrow or weaken what the sentence says, its results, its conclusions and who did the work included. It is false when
the corrected claim moves to another application or setting (machine translation for a sentence on protein structure
prediction). A method the two share does not by itself keep the subject.

Copy, word for word, the one abstract sentence that best supports the corrected claim. Leave "quote" empty if there is none.
Answer in json, for example:
{"verdict": "supported", "scope_preserved": true, "quote": "We propose a new simple network architecture, the Transformer, based solely on attention mechanisms.", "explanation": "Like the original sentence, the corrected claim is about the Transformer's architecture, and the abstract states it."}"""


REPLACE_SYSTEM = """You check a paper suggested as the source of a claim in a manuscript, in place of the paper the claim
cites now. You are given the sentence the claim comes from, the claim, and the title and abstract of the suggested
paper. Judge only from the abstract. Do not use anything you remember about the paper.
When you are also given the paragraph the sentence comes from, use it only to tell what the sentence is about, such as
an application the sentence itself does not name. It is not evidence for the claim.

Verdicts for the claim:
- supported: the abstract states the claim or directly implies it.
- partially_supported: the abstract supports part of the claim, but another part is missing from it or goes beyond it.
- not_supported: the abstract contradicts the claim, or is about something else.
- insufficient_evidence: the abstract is on the right topic but says too little to decide; the full paper might settle it.

same_subject: true when the paper studies what the sentence is about, in the same application or setting or in a
broader one that includes it (images in general for a sentence on medical images). The authors the sentence names do
not count, since it may name the wrong ones. It is false when the paper studies something else and shares only a
method or a term with the sentence, for example a paper that uses transformers for machine translation, for a
sentence on transformers in protein structure prediction.

Copy, word for word, the one abstract sentence that best supports the claim. Leave "quote" empty if there is none.
Answer in json, for example:
{"verdict": "supported", "same_subject": true, "quote": "We propose a new simple network architecture, the Transformer, based solely on attention mechanisms.", "explanation": "Like the sentence, the paper is about the Transformer's architecture, and its abstract states the claim."}"""


@dataclass
class SupportResult:
    verdict: str
    quote: str
    quote_found: bool  # the quote really appears in the abstract
    explanation: str
    scope_preserved: bool | None = None


# Hyphens, dashes and minus signs, which abstracts often print as U+2010 or an en dash where a model types "-".
_DASHES = re.compile("[‐-―−﹘﹣－]")
# Words, numbers with a sign only where nothing joins it to the word before ("-4.8", not the "19" of "COVID-19"),
# and the signs of comparisons. A hyphen or dash between words or numbers is punctuation.
_QUOTE_TOKENS = re.compile(r"(?<!\w)[-+]?\d+(?:[.,:/]\d+)*|[^\W_]+|[+±=<>≤≥]")


def quote_in(quote: str, text: str) -> bool:
    """A contiguous quote may vary in case, spacing, prose punctuation or the kind of hyphen or dash.
    Keep words, numbers and signs."""
    def words(value: str) -> str:
        value = unicodedata.normalize("NFKC", value).casefold().replace("­", "")  # and soft hyphens
        return " ".join(_QUOTE_TOKENS.findall(_DASHES.sub("-", value)))

    copied = words(quote)
    return bool(copied) and f" {copied} " in f" {words(text)} "


def _names(authors: list[str], shown: int = 8) -> str:
    more = len(authors) - shown
    return ", ".join(authors[:shown]) + (f" and {more} more" if more > 0 else "")


def judge_support(claim: str, title: str, abstract: str, year: int | None = None,
                  model: str | None = None, *, original_claim: str | None = None,
                  suggested_for: str | None = None, context: str | None = None,
                  authors: list[str] | None = None) -> SupportResult:
    """model overrides CITEFIX_JUDGE_MODEL, for comparing judges. original_claim is the sentence that a corrected
    claim is to replace; suggested_for, the sentence in which a suggested paper is to replace the citation. Either
    one also asks whether the corrected claim, or the suggested paper, keeps to that sentence's subject, and the
    answer is scope_preserved. context, the paragraph around that sentence, shows what it is about when the sentence
    does not say; a plain judgment of the claim does not use it. authors, the paper's authors from its index record,
    let the check of a corrected claim confirm the names it gives ("Lee et al. showed ..."); an abstract does not
    name its authors."""
    paper = f"{title} ({year})" if year else title
    paragraph = f"Paragraph the sentence comes from: {context}\n" if context else ""
    if suggested_for:
        system, subject = REPLACE_SYSTEM, "same_subject"
        passage = (f"{paragraph}Sentence: {suggested_for}\nClaim: {claim}\n\n"
                   f"Suggested paper: {paper}\nAbstract: {abstract}")
    elif original_claim:
        system, subject = REWRITE_SYSTEM, "scope_preserved"
        named = f"Authors: {_names(authors)}\n" if authors else ""
        passage = (f"{paragraph}Original sentence: {original_claim}\nCorrected claim: {claim}\n\n"
                   f"Cited paper: {paper}\n{named}Abstract: {abstract}")
    else:
        system, subject = SYSTEM, None
        passage = f"Claim: {claim}\n\nCited paper: {paper}\nAbstract: {abstract}"
    answer = llm.ask_json(system, passage, model=model or llm.JUDGE_MODEL)
    stated_verdict = answer.get("verdict")
    verdict = stated_verdict if isinstance(stated_verdict, str) and stated_verdict in VERDICTS else UNCLEAR
    quote = str(answer.get("quote") or "").strip()
    explanation = str(answer.get("explanation") or "").strip()
    found = quote_in(quote, abstract)
    # A verdict that the abstract supports the claim needs its quote there. "Not supported" may come without one,
    # since an abstract about something else has no sentence to quote, but a quote it does give must be there.
    if not found and (verdict in (SUPPORTED, PARTIAL) or (verdict == UNSUPPORTED and quote)):
        verdict = UNCLEAR
        explanation = "The model's quote is not in the abstract, so its verdict was not accepted. " + explanation
    scope_preserved = (answer.get(subject) is True) if subject else None
    return SupportResult(verdict, quote if found else "", found, explanation, scope_preserved)
