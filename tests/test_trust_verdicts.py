"""Regression cases for evidence attribution, unavailable indexes, repair scope and missed citations."""

import json
import unittest
from unittest.mock import patch

from citefix import sources
from citefix.citation_coverage import unchecked_numbers
from citefix.existence import NOT_FOUND, SUSPICIOUS, check_reference
from citefix.repair import NONE_FOUND, REPLACE, REVISE, Library, RepairResult, check_submission, find_support
from citefix.repair import SYSTEM as AGENT_SYSTEM
from citefix.review import _check_claim, _reference_event, review_passage
from citefix.sources import Candidate
from citefix.support import (PARTIAL, REPLACE_SYSTEM, REWRITE_SYSTEM, SUPPORTED, UNCLEAR, UNSUPPORTED,
                             SupportResult, judge_support)
from eval.run_llm_passages import references_only


TITLE = "A model for stable battery measurements"
REFERENCE = f"Wang, L. (2020). {TITLE}. Journal of Instrumentation, 10(2), 20-30."
CLAIM = {"sentence": "The model reduced fluctuations in battery readings [1].",
         "claim": "The model reduced fluctuations in battery readings."}
ABSTRACT = ("We tested a model for stable battery measurements and found that the model reduced fluctuations in "
            "successive readings, including those from longer runs in a controlled laboratory environment.")


class EvidenceIdentityTest(unittest.TestCase):
    def test_same_title_from_the_wrong_author_cannot_be_judged_or_reused(self):
        other = Candidate("openalex", TITLE, 2020, ["Ana Brooks"], abstract=ABSTRACT)
        with patch("citefix.sources.openalex", return_value=[other]), \
                patch("citefix.sources.crossref", return_value=[]), \
                patch("citefix.sources.arxiv", return_value=[]), \
                patch("citefix.sources.openlibrary", return_value=[]), \
                patch("citefix.sources.has_semantic_scholar_key", return_value=False):
            reference = check_reference(REFERENCE)
        self.assertEqual(reference.verdict, SUSPICIOUS)
        self.assertFalse(reference.can_judge)
        self.assertIsNone(reference.abstract)
        # A cached or older result carrying an abstract must still pass the gate at the judging boundary.
        reference.abstract = ABSTRACT
        events = []
        with patch("citefix.review.judge_support") as judge, \
                patch("citefix.review.find_support", return_value=RepairResult(NONE_FOUND, None, "", "")) as repair:
            checked = _check_claim(0, CLAIM, 1, reference, True, lambda kind, data: events.append((kind, data)))
        self.assertEqual(checked.skip_reason, "identity_unconfirmed")
        self.assertEqual(events[0][1]["kind"], "identity_unconfirmed")
        judge.assert_not_called()
        # The agent still looks for a paper that supports the sentence, without the unconfirmed one to keep.
        repair.assert_called_once()
        self.assertIsNone(repair.call_args.kwargs["cited_paper"])

    def test_a_retracted_paper_is_not_judged_but_a_replacement_is_sought(self):
        paper = Candidate("openalex", TITLE, 2020, ["Li Wang"], abstract=ABSTRACT, retracted=True)
        with patch("citefix.sources.openalex", return_value=[paper]), \
                patch("citefix.sources.crossref", return_value=[]), \
                patch("citefix.sources.arxiv", return_value=[]), \
                patch("citefix.sources.openlibrary", return_value=[]), \
                patch("citefix.sources.has_semantic_scholar_key", return_value=False):
            reference = check_reference(REFERENCE)
        self.assertEqual(reference.verdict, SUSPICIOUS)
        events = []
        with patch("citefix.review.judge_support") as judge, \
                patch("citefix.review.find_support", return_value=RepairResult(NONE_FOUND, None, "", "")) as repair:
            checked = _check_claim(0, CLAIM, 1, reference, True, lambda kind, data: events.append((kind, data)))
        self.assertEqual((checked.skip_reason, events[0][1]["kind"]), ("retracted", "retracted"))
        self.assertIn("retracted", checked.note)
        judge.assert_not_called()
        self.assertIsNone(repair.call_args.kwargs["cited_paper"])

    def test_a_wrong_year_can_still_be_judged_when_the_cited_doi_and_author_agree(self):
        doi = "10.1111/example.12003"
        paper = Candidate("openalex", TITLE, 2016, ["Li Wang"], doi=doi, abstract=ABSTRACT)
        with patch("citefix.sources.openalex", return_value=[paper]), \
                patch("citefix.sources.openalex_doi", return_value=[paper]), \
                patch("citefix.sources.crossref", return_value=[]), \
                patch("citefix.sources.arxiv", return_value=[]), \
                patch("citefix.sources.openlibrary", return_value=[]), \
                patch("citefix.sources.has_semantic_scholar_key", return_value=False):
            reference = check_reference(f"{REFERENCE} doi:{doi}")
        self.assertEqual(reference.verdict, SUSPICIOUS)
        self.assertTrue(reference.can_judge)
        with patch("citefix.review.judge_support", return_value=SupportResult(SUPPORTED, ABSTRACT, True, "")) as judge:
            result = _check_claim(0, CLAIM, 1, reference, False, lambda *_: None)
        self.assertEqual(result.support.verdict, SUPPORTED)
        judge.assert_called_once_with(CLAIM["claim"], TITLE, ABSTRACT, 2016)

    def test_timeout_is_distinct_from_a_successful_empty_search(self):
        with patch("citefix.sources._get", side_effect=sources.SourceError("temporary timeout")):
            failed = check_reference(REFERENCE)
        with patch("citefix.sources._get", return_value=None):
            empty = check_reference(REFERENCE)
        self.assertTrue(failed.lookup_unavailable)
        self.assertIn("unavailable", failed.reason)
        self.assertEqual(failed.verdict, SUSPICIOUS)
        self.assertFalse(empty.lookup_unavailable)
        self.assertEqual(empty.verdict, NOT_FOUND)
        # The page is told, so that it says "could not check" rather than "details differ".
        self.assertTrue(_reference_event(1, failed)["unavailable"])
        self.assertFalse(_reference_event(1, empty)["unavailable"])
        events = []
        with patch("citefix.review.find_support") as repair:
            result = _check_claim(0, CLAIM, 1, failed, True, lambda kind, data: events.append((kind, data)))
        self.assertEqual((result.skip_reason, events[0][1]["kind"]), ("lookup_unavailable", "lookup_unavailable"))
        repair.assert_not_called()


    def test_unavailable_lookup_does_not_count_as_a_caught_fake_in_the_evaluation(self):
        with patch("citefix.sources._get", side_effect=sources.SourceError("temporary timeout")):
            reference = check_reference(REFERENCE)
        passage = {"id": "case", "text": "\n".join(("Text [1].", "References", f"[1] {REFERENCE}")),
                   "references": [{"n": 1, "label": "fabricated"}]}
        with patch("eval.run_llm_passages.check_many", return_value=[reference]), patch("builtins.print") as printed:
            references_only([passage])
        self.assertIn("lookup_unavailable", printed.call_args_list[0].args[0])
        self.assertIn("0/1", printed.call_args.args[0])


class AbstractJudgmentTest(unittest.TestCase):
    def test_an_unverifiable_negative_quote_becomes_uncertain(self):
        with patch("citefix.support.llm.ask_json", return_value={"verdict": UNSUPPORTED, "quote": "Made up words"}):
            result = judge_support(CLAIM["claim"], TITLE, ABSTRACT)
        self.assertEqual(result.verdict, UNCLEAR)
        self.assertEqual(result.quote, "")

    def test_a_negative_with_an_exact_abstract_quote_can_be_reported(self):
        with patch("citefix.support.llm.ask_json", return_value={"verdict": UNSUPPORTED, "quote": ABSTRACT}):
            result = judge_support(CLAIM["claim"], TITLE, ABSTRACT)
        self.assertEqual(result.verdict, UNSUPPORTED)

    def test_a_negative_without_a_quote_stands(self):
        # An abstract about something else has no sentence to quote, and the judge is told to leave the quote empty
        # then: in recorded passage runs, 13 of 19 "not supported" verdicts came without one.
        with patch("citefix.support.llm.ask_json", return_value={"verdict": UNSUPPORTED, "quote": "",
                                                                  "explanation": "It is about speech recognition."}):
            result = judge_support(CLAIM["claim"], TITLE, ABSTRACT)
        self.assertEqual((result.verdict, result.quote), (UNSUPPORTED, ""))

    def test_a_positive_still_needs_its_quote(self):
        for verdict in (SUPPORTED, PARTIAL):
            with self.subTest(verdict=verdict), \
                    patch("citefix.support.llm.ask_json", return_value={"verdict": verdict, "quote": ""}):
                self.assertEqual(judge_support(CLAIM["claim"], TITLE, ABSTRACT).verdict, UNCLEAR)


class RewriteScopeTest(unittest.TestCase):
    def submit(self, original, revised, abstract, verdict):
        library = Library(Candidate("crossref", TITLE, 2020, ["Li Wang"], abstract=abstract))
        args = {"decision": REVISE, "paper_id": "C", "quote": abstract, "revised_claim": revised}
        with patch("citefix.support.llm.ask_json", return_value=verdict) as judge:
            result, reason = check_submission(args, library, "The model was accurate.", original)
        judge.assert_called_once()
        self.assertIn(original, judge.call_args.args[1])
        self.assertIn(revised, judge.call_args.args[1])
        return result, reason

    def test_supported_rewrites_about_the_wrong_task_are_withheld(self):
        original = "Hybrid models accurately estimated the state of charge of lithium-ion batteries."
        for unrelated in ("Speech recognition accuracy improved under the new model.",
                          "The new classifier increased fake news detection accuracy."):
            with self.subTest(unrelated=unrelated):
                verdict = {"verdict": SUPPORTED, "scope_preserved": False, "quote": unrelated}
                result, reason = self.submit(original, unrelated, unrelated, verdict)
                # Sent back to the agent, like any other objection, not accepted and not the end of the search.
                self.assertIsNone(result)
                self.assertIn("changes the subject", reason)

    def test_an_agent_sent_back_for_scope_can_still_find_a_paper_for_the_original_claim(self):
        original = "Deep networks outperform Kalman filters for state-of-charge estimation [3]."
        drifted = "Lithium-ion cells degrade faster at high temperature."
        supporting = "A convolutional network estimated state of charge better than Kalman filters on three datasets."
        filler = " We describe the data, the models and the measurements in detail, and discuss their limits."
        papers = [Candidate("openalex", "Battery cells and temperature", 2020, ["Ann Lee"], abstract=drifted + filler,
                            doi="10.1/a"),
                  Candidate("openalex", "CNN state of charge", 2021, ["Bo Kim"], abstract=supporting + filler,
                            doi="10.1/b")]
        turns = iter([
            {"tool_calls": [{"id": "1", "function": {"name": "search_papers", "arguments": '{"query": "soc"}'}}]},
            {"tool_calls": [{"id": "2", "function": {"name": "submit", "arguments": json.dumps({
                "decision": REVISE, "paper_id": "P1", "quote": drifted, "revised_claim": drifted})}}]},
            {"tool_calls": [{"id": "3", "function": {"name": "submit", "arguments": json.dumps({
                "decision": REPLACE, "paper_id": "P2", "quote": supporting})}}]},
        ])

        def judge(claim, title, abstract, year=None, model=None, *, original_claim=None, suggested_for=None,
                  context=None, authors=None):
            if original_claim:
                return SupportResult(SUPPORTED, drifted, True, "It is about ageing, not estimation.", False)
            return SupportResult(SUPPORTED, supporting, True, "", True)

        with patch("citefix.repair.llm.chat", side_effect=lambda *a, **k: (next(turns), "stop")), \
                patch("citefix.repair.sources.openalex", return_value=papers), \
                patch("citefix.repair.sources.crossref", return_value=[]), \
                patch("citefix.repair.sources.arxiv", return_value=[]), \
                patch("citefix.repair.judge_support", side_effect=judge):
            result = find_support("Deep networks outperform Kalman filters.", "[3] X", "not supported",
                                  original_sentence=original)
        self.assertEqual((result.decision, result.paper.title), (REPLACE, "CNN state of charge"))
        self.assertEqual([step.action for step in result.steps], ["search", "rejected", "submit"])

    def test_rewrite_can_narrow_certainty_within_the_same_topic(self):
        original = "Calibration always reduced fluctuations in battery readings."
        revised = "Calibration was associated with fewer fluctuations in battery readings."
        verdict = {"verdict": SUPPORTED, "scope_preserved": True, "quote": revised}
        result, reason = self.submit(original, revised, revised, verdict)
        self.assertEqual((result.decision, result.revised_claim, reason), (REVISE, revised, ""))

    def test_missing_scope_confirmation_never_accepts_a_rewrite(self):
        revised = CLAIM["claim"]
        result, reason = self.submit(revised, revised, revised, {"verdict": SUPPORTED, "quote": revised})
        self.assertIsNone(result)
        self.assertTrue(reason)

    def test_the_rewrite_check_judges_from_the_abstract_alone(self):
        for system in (REWRITE_SYSTEM, REPLACE_SYSTEM):
            self.assertIn("Judge only from the abstract", system)
            self.assertIn("insufficient_evidence:", system)

    def test_a_rewrite_may_correct_what_the_sentence_says_about_its_subject(self):
        # Correcting a result, or who reported it, is what a rewrite is for; only a change of subject is sent back.
        self.assertIn("narrow or weaken", REWRITE_SYSTEM)
        self.assertIn("who did the work", REWRITE_SYSTEM)
        self.assertNotIn("If unsure, answer false", REWRITE_SYSTEM)


class ReplacementSubjectTest(unittest.TestCase):
    sentence = "Under changing temperatures, a hybrid convolutional and recurrent network estimated battery charge [4]."
    claim = "A hybrid convolutional and recurrent network estimated battery charge."

    def test_the_replacement_check_reads_the_whole_sentence_and_asks_for_its_subject(self):
        for answer, kept in (({"verdict": PARTIAL, "same_subject": True, "quote": ABSTRACT}, True),
                             ({"verdict": PARTIAL, "same_subject": False, "quote": ABSTRACT}, False),
                             ({"verdict": PARTIAL, "quote": ABSTRACT}, False)):
            with self.subTest(answer=answer), patch("citefix.support.llm.ask_json", return_value=answer) as judge:
                result = judge_support(self.claim, TITLE, ABSTRACT, 2020, suggested_for=self.sentence)
                self.assertEqual(judge.call_args.args[0], REPLACE_SYSTEM)
                self.assertIn(self.sentence, judge.call_args.args[1])
                self.assertIn(self.claim, judge.call_args.args[1])
                self.assertEqual((result.verdict, result.scope_preserved), (PARTIAL, kept))

    def test_a_replacement_that_shares_only_a_method_goes_back_to_the_agent(self):
        filler = " We describe the data, the models and the measurements in detail, and discuss their limits."
        text = "A hybrid convolutional and recurrent network tagged names in news text."
        battery = "A hybrid convolutional and recurrent network estimated the charge of lithium-ion cells."
        papers = [Candidate("openalex", "Tagging names in text", 2016, ["Jo Park"], abstract=text + filler,
                            doi="10.1/c"),
                  Candidate("openalex", "Estimating battery charge", 2020, ["Mia Chen"], abstract=battery + filler,
                            doi="10.1/d")]
        turns = iter([
            {"tool_calls": [{"id": "1", "function": {"name": "search_papers", "arguments": '{"query": "cnn lstm"}'}}]},
            {"tool_calls": [{"id": "2", "function": {"name": "submit", "arguments": json.dumps({
                "decision": REPLACE, "paper_id": "P1", "quote": text})}}]},
            {"tool_calls": [{"id": "3", "function": {"name": "submit", "arguments": json.dumps({
                "decision": REPLACE, "paper_id": "P2", "quote": battery})}}]},
        ])
        asked = []

        def judge(claim, title, abstract, year=None, model=None, *, original_claim=None, suggested_for=None,
                  context=None, authors=None):
            asked.append(suggested_for)
            return SupportResult(PARTIAL, "", True, "It tags names in text.", title == "Estimating battery charge")

        with patch("citefix.repair.llm.chat", side_effect=lambda *a, **k: (next(turns), "stop")), \
                patch("citefix.repair.sources.openalex", return_value=papers), \
                patch("citefix.repair.sources.crossref", return_value=[]), \
                patch("citefix.repair.sources.arxiv", return_value=[]), \
                patch("citefix.repair.judge_support", side_effect=judge):
            result = find_support(self.claim, "[4] X", "not supported", original_sentence=self.sentence)
        self.assertEqual((result.decision, result.paper.title, result.check),
                         (REPLACE, "Estimating battery charge", PARTIAL))
        self.assertEqual([step.action for step in result.steps], ["search", "rejected", "submit"])
        self.assertIn("changes the subject", result.steps[1].detail)
        self.assertEqual(asked, [self.sentence, self.sentence])


class CitedPaperFirstTest(unittest.TestCase):
    def test_the_agent_is_told_to_try_the_cited_paper_before_searching(self):
        self.assertIn("try C first, before any search", AGENT_SYSTEM)

    def test_a_sentence_narrowed_to_the_cited_paper_needs_no_search(self):
        cited = Candidate("crossref", TITLE, 2020, ["Li Wang"], abstract=ABSTRACT)
        narrowed = "The model reduced fluctuations in successive battery readings in a laboratory."
        turn = {"tool_calls": [{"id": "1", "function": {"name": "submit", "arguments": json.dumps({
            "decision": REVISE, "paper_id": "C", "quote": ABSTRACT, "revised_claim": narrowed})}}]}
        briefs = []

        def chat(messages, **kwargs):
            briefs.append(messages[1]["content"])
            return turn, "stop"

        with patch("citefix.repair.llm.chat", side_effect=chat), \
                patch("citefix.repair.sources.openalex") as openalex, \
                patch("citefix.repair.judge_support", return_value=SupportResult(SUPPORTED, ABSTRACT, True, "", True)):
            result = find_support(CLAIM["claim"], REFERENCE, "partially_supported", cited_paper=cited,
                                  original_sentence=CLAIM["sentence"])
        self.assertEqual((result.decision, result.keeps_citation, result.revised_claim), (REVISE, True, narrowed))
        self.assertEqual([step.action for step in result.steps], ["submit"])
        openalex.assert_not_called()
        self.assertIn(ABSTRACT[:60], briefs[0])  # the agent sees the cited paper's abstract from the start


class NumberCoverageTest(unittest.TestCase):
    def test_placeholder_output_does_not_hide_a_visible_citation(self):
        events = []
        raw = "The model reduced fluctuations in battery readings [1].\n\nReferences\n[1] " + REFERENCE
        with patch("citefix.review.find_citations", return_value=[]), \
                patch("citefix.review.check_reference"), patch("citefix.review._reference_event", return_value={}):
            review = review_passage(raw, emit=lambda kind, data: events.append((kind, data)))
        self.assertEqual(review.notices, ["Explicit citations left unchecked (1): [1]."])
        self.assertIn(("notice", {"text": review.notices[0]}), events)
        self.assertEqual(review.claims, [])

    def test_repeated_occurrences_and_group_members_are_counted_independently(self):
        refs = ["[1] A", "[2] B", "[3] C"]
        sentence = "See these results ［１－３］。"
        body = sentence + " Replicated earlier [1]."
        checks = [(0, {"sentence": sentence}, 1), (0, {"sentence": sentence}, 3)]
        self.assertEqual(unchecked_numbers(body, refs, checks), [2, 1])


class OpenAIREAbstractTest(unittest.TestCase):
    doi = "10.1111/example.12003"

    def test_uses_only_an_exact_doi_and_removes_abstract_markup(self):
        rows = [
            {"mainTitle": TITLE, "pids": [{"scheme": "doi", "value": "10.1111/different"}],
             "descriptions": ["Wrong record"]},
            {"mainTitle": TITLE, "pids": [{"scheme": "doi", "value": self.doi.upper()}],
             "descriptions": [f"<p>Abstract {ABSTRACT}</p>"]},
        ]
        with patch("citefix.sources._get", return_value=json.dumps({"results": rows}).encode()) as request:
            found = sources.openaire_abstract(self.doi)
        self.assertEqual(found, (TITLE, ABSTRACT))
        self.assertEqual(request.call_args.args[1], "openaire")

    def test_missing_abstract_is_recovered_with_the_verified_papers_doi(self):
        paper = Candidate("openalex", TITLE, 2020, ["Li Wang"], doi=self.doi)
        with patch("citefix.sources.has_semantic_scholar_key", return_value=False), \
                patch("citefix.sources.openalex", return_value=[paper]), \
                patch("citefix.sources.pubmed_abstract", return_value=None), \
                patch("citefix.sources.openaire_abstract", return_value=(TITLE, ABSTRACT)) as lookup:
            result = check_reference(REFERENCE)
            self.assertEqual((result.abstract, result.abstract_source), (ABSTRACT, "openaire"))
        lookup.assert_called_once_with(self.doi)

    def test_wrong_title_cannot_supply_the_abstract_even_with_the_same_doi(self):
        paper = Candidate("openalex", TITLE, 2020, ["Li Wang"], doi=self.doi)
        with patch("citefix.sources.has_semantic_scholar_key", return_value=False), \
                patch("citefix.sources.openalex", return_value=[paper]), \
                patch("citefix.sources.pubmed_abstract", return_value=None), \
                patch("citefix.sources.openaire_abstract", return_value=("An unrelated work", ABSTRACT)), \
                patch("citefix.sources.arxiv", return_value=[]):
            result = check_reference(REFERENCE)
        self.assertIsNone(result.abstract)

    def test_optional_source_skips_uncached_requests_at_its_hourly_limit(self):
        gate = sources._Gate(0, 1, requests_per_hour=2)
        with patch("citefix.sources.time.monotonic", side_effect=[0, 1, 2, 3600]):
            gate.wait()
            gate.wait()
            with self.assertRaisesRegex(sources.SourceError, "hourly"):
                gate.wait()
            gate.wait()
