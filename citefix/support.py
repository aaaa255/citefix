"""Step 2: does the cited paper support the sentence that cites it?

The judgement uses only the paper's abstract, and a "supported" verdict needs a quote that
really appears in that abstract: the model is not trusted to remember papers correctly.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import llm
from .textutil import normalize, partial_similarity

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
You are given the original sentence, the corrected claim, and the title and abstract of the paper the corrected claim
would cite. Judge only from the abstract. Do not use anything you remember about the paper.

Verdicts for the corrected claim:
- supported: the abstract states the claim or directly implies it.
- partially_supported: the abstract supports part of the claim, but another part is missing from it or goes beyond it.
- not_supported: the abstract contradicts the claim, or is about something else.
- insufficient_evidence: the abstract is on the right topic but says too little to decide; the full paper might settle it.

scope_preserved: true when the corrected claim is about the same research object, task and outcome as the original
sentence. It may narrow a conclusion or weaken its certainty, but a shared method alone does not keep the subject.
If unsure, answer false.

Copy, word for word, the one abstract sentence that best supports the corrected claim. Leave "quote" empty if there is none.
Answer in json, for example:
{"verdict": "supported", "scope_preserved": true, "quote": "We propose a new simple network architecture, the Transformer, based solely on attention mechanisms.", "explanation": "Like the original sentence, the corrected claim is about the Transformer's architecture, and the abstract states it."}"""


@dataclass
class SupportResult:
    verdict: str
    quote: str
    quote_found: bool  # the quote really appears in the abstract
    explanation: str
    scope_preserved: bool | None = None


def quote_in(quote: str, text: str) -> bool:
    """True when the quote appears in the text, allowing small copying differences."""
    q, t = normalize(quote), normalize(text)
    if not q or not t:
        return False
    return q in t or (len(q.split()) >= 4 and partial_similarity(quote, text) >= 0.9)


def judge_support(claim: str, title: str, abstract: str, year: int | None = None,
                  model: str | None = None, *, original_claim: str | None = None) -> SupportResult:
    """model overrides CITEFIX_JUDGE_MODEL, for comparing judges."""
    paper = f"{title} ({year})" if year else title
    system = REWRITE_SYSTEM if original_claim else SYSTEM
    passage = f"Claim: {claim}\n\nCited paper: {paper}\nAbstract: {abstract}"
    if original_claim:
        passage = (f"Original sentence: {original_claim}\nCorrected claim: {claim}\n\n"
                   f"Cited paper: {paper}\nAbstract: {abstract}")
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
    scope_preserved = (answer.get("scope_preserved") is True) if original_claim else None
    return SupportResult(verdict, quote if found else "", found, explanation, scope_preserved)
