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


@dataclass
class SupportResult:
    verdict: str
    quote: str
    quote_found: bool  # the quote really appears in the abstract
    explanation: str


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


def judge_support(claim: str, title: str, abstract: str, year: int | None = None,
                  model: str | None = None) -> SupportResult:
    """model overrides CITEFIX_JUDGE_MODEL, for comparing judges."""
    paper = f"{title} ({year})" if year else title
    answer = llm.ask_json(SYSTEM, f"Claim: {claim}\n\nCited paper: {paper}\nAbstract: {abstract}",
                          model=model or llm.JUDGE_MODEL)
    verdict = answer.get("verdict") if answer.get("verdict") in VERDICTS else UNCLEAR
    quote = str(answer.get("quote") or "").strip()
    explanation = str(answer.get("explanation") or "").strip()
    found = quote_in(quote, abstract)
    if verdict in (SUPPORTED, PARTIAL) and not found:
        verdict = UNCLEAR
        explanation = "The model's supporting quote is not in the abstract, so its verdict was not accepted. " + explanation
    return SupportResult(verdict, quote, found, explanation)
