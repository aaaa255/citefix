"""The paragraph around a sentence tells the agent and its subject checks what the sentence is about."""

import unittest
from unittest.mock import patch

from citefix.existence import NOT_FOUND, ExistenceResult
from citefix.repair import (CITED, NONE_FOUND, REVISE, Library, RepairResult, _brief, _without_citation_numbers,
                            check_submission)
from citefix.review import CONTEXT_CHARS, _around, review_passage
from citefix.sources import Candidate
from citefix.support import PARTIAL, REWRITE_SYSTEM, SUPPORTED, SupportResult, judge_support
from citefix.textutil import parse_reference

BATTERY = "Battery packs age quickly in hot climates, and their charge is hard to estimate."
SENTENCE = "Hybrid models improved robustness under varying temperature and ageing conditions [1]."
FISH = "Fish in rivers ingest microplastics. Their guts hold fibres [2]."


class ParagraphTest(unittest.TestCase):
    def test_the_paragraph_of_the_sentence_is_kept_and_others_are_not(self):
        body = f"{BATTERY} {SENTENCE}\n\n{FISH}"
        self.assertEqual(_around(body, SENTENCE), f"{BATTERY} {SENTENCE}")
        self.assertEqual(_around(body, "Their guts hold fibres [2]."), FISH)

    def test_wrapped_lines_are_joined(self):
        self.assertEqual(_around(f"{BATTERY}\n{SENTENCE}", SENTENCE), f"{BATTERY} {SENTENCE}")

    def test_a_long_paragraph_keeps_the_sentence_and_the_text_before_it(self):
        before = " ".join(f"Earlier sentence number {i} about battery packs." for i in range(80))
        after = " ".join(f"Later sentence {i}." for i in range(80))
        text = _around(f"{before} {SENTENCE} {after}", SENTENCE)
        self.assertIn(SENTENCE, text)
        self.assertTrue(text.startswith("…") and text.endswith("…"))
        self.assertLessEqual(len(text), CONTEXT_CHARS + 2)
        self.assertGreater(text.index(SENTENCE), CONTEXT_CHARS // 2)  # most of it comes before the sentence

    def test_nothing_when_the_sentence_is_its_own_paragraph_or_is_missing(self):
        self.assertEqual(_around(f"{SENTENCE}\n\n{FISH}", SENTENCE), "")
        self.assertEqual(_around(FISH, SENTENCE), "")
        self.assertEqual(_around(FISH, ""), "")


class CheckInputTest(unittest.TestCase):
    def test_the_subject_checks_get_the_paragraph_and_the_plain_judgment_does_not(self):
        paragraph = f"{BATTERY} {SENTENCE}"
        answer = {"verdict": PARTIAL, "same_subject": True, "scope_preserved": True, "quote": ""}
        for kwargs, given in (({"suggested_for": SENTENCE, "context": paragraph}, True),
                              ({"original_claim": SENTENCE, "context": paragraph}, True),
                              ({"context": paragraph}, False)):
            with self.subTest(mode=sorted(kwargs)), \
                    patch("citefix.support.llm.ask_json", return_value=answer) as judge:
                judge_support("A hybrid network estimated charge.", "A title", "An abstract.", 2020, **kwargs)
                self.assertEqual(BATTERY in judge.call_args.args[1], given)

    def test_the_agent_brief_shows_the_paragraph(self):
        brief = _brief("A claim.", "[1] X", None, "not found", context="A paragraph on battery packs.")
        self.assertIn("Paragraph the sentence comes from: A paragraph on battery packs.", brief)
        self.assertNotIn("Paragraph", _brief("A claim.", "[1] X", None, "not found"))

    def test_the_agent_gets_the_paragraph_of_its_sentence(self):
        reference = "Lee, A. (2020). A study of battery packs. Journal of Batteries, 1, 1-2."
        raw = f"{BATTERY} {SENTENCE}\n\n{FISH}\n\nReferences\n[1] {reference}\n[2] {reference}"
        cites = [{"sentence": SENTENCE, "claim": "Hybrid models improved robustness.", "refs": [1]}]
        not_found = lambda ref, model: ExistenceResult(ref, parse_reference(ref), NOT_FOUND, "No record.", None)
        with patch("citefix.review.find_citations", return_value=cites), \
                patch("citefix.review.check_reference", side_effect=not_found), \
                patch("citefix.review.find_support",
                      return_value=RepairResult(NONE_FOUND, None, "", "None found.")) as agent:
            review_passage(raw)
        self.assertEqual(agent.call_args.kwargs["context"], f"{BATTERY} {SENTENCE}")


class CitationNumberTest(unittest.TestCase):
    """Writing in the paragraph's style, the agent may copy its citation numbers into a corrected claim."""

    def test_citation_numbers_copied_into_a_rewrite_are_dropped(self):
        for text, expected in (("Fish ingest microplastics, which reach their tissues [2].",
                                "Fish ingest microplastics, which reach their tissues."),
                               ("Karpicke and Blunt [2] found that retrieval helps.",
                                "Karpicke and Blunt found that retrieval helps."),
                               ("Two reviews [3, 5] and a trial [7–9] agree.", "Two reviews and a trial agree."),
                               ("Scores were scaled to [0, 1] before training.",
                                "Scores were scaled to [0, 1] before training.")):
            with self.subTest(text=text):
                self.assertEqual(_without_citation_numbers(text), expected)

    def test_the_check_and_the_page_get_the_rewrite_without_the_number(self):
        abstract = ("Fish in rivers ingest microplastics, and the particles reach their tissues. We sampled many "
                    "rivers over two years and describe the fibres and fragments that we found in the fish.")
        library = Library(Candidate("crossref", "Microplastics in river fish", 2021, ["Ann Lee"], abstract=abstract))
        args = {"decision": REVISE, "paper_id": CITED, "quote": abstract.split(". ")[0] + ".",
                "revised_claim": "Fish ingest microplastics, which reach their tissues [2]."}
        with patch("citefix.repair.judge_support", return_value=SupportResult(SUPPORTED, "", True, "", True)) as judge:
            result, _ = check_submission(args, library, "Fish ingest microplastics.", "Fish eat plastics [2].")
        self.assertEqual(result.revised_claim, "Fish ingest microplastics, which reach their tissues.")
        self.assertEqual(judge.call_args.args[0], "Fish ingest microplastics, which reach their tissues.")


class AuthorsTest(unittest.TestCase):
    """A literature review names authors ("Kearnes et al. showed ..."), and an abstract does not, so the check of a
    corrected claim gets the paper's authors from its index record."""

    answer = {"verdict": SUPPORTED, "same_subject": True, "scope_preserved": True, "quote": ""}

    def test_only_the_rewrite_check_gets_the_authors(self):
        claim = "Kearnes et al. introduced molecular graph convolutions."
        for kwargs, given in (({"original_claim": SENTENCE}, True), ({"suggested_for": SENTENCE}, False), ({}, False)):
            with self.subTest(mode=sorted(kwargs)), \
                    patch("citefix.support.llm.ask_json", return_value=self.answer) as judge:
                judge_support(claim, "A title", "An abstract.", 2016, authors=["Steven Kearnes", "Kevin McCloskey"],
                              **kwargs)
                self.assertEqual("Authors: Steven Kearnes, Kevin McCloskey\n" in judge.call_args.args[1], given)

    def test_a_long_author_list_is_shortened(self):
        with patch("citefix.support.llm.ask_json", return_value=self.answer) as judge:
            judge_support("A claim.", "A title", "An abstract.", 2020, original_claim=SENTENCE,
                          authors=[f"Author {i}" for i in range(1, 13)])
        self.assertIn("Authors: Author 1, Author 2, Author 3, Author 4, Author 5, Author 6, Author 7, Author 8 "
                      "and 4 more\n", judge.call_args.args[1])

    def test_the_rewrite_check_gets_the_papers_authors(self):
        abstract = ("Fish in rivers ingest microplastics, and the particles reach their tissues. We sampled many "
                    "rivers over two years and describe the fibres and fragments that we found in the fish.")
        library = Library(Candidate("crossref", "Microplastics in river fish", 2021, ["Ann Lee", "Bo Kim"],
                                    abstract=abstract))
        args = {"decision": REVISE, "paper_id": CITED, "quote": abstract.split(". ")[0] + ".",
                "revised_claim": "Lee et al. found that fish ingest microplastics."}
        with patch("citefix.repair.judge_support", return_value=SupportResult(SUPPORTED, "", True, "", True)) as judge:
            result, _ = check_submission(args, library, "Fish ingest microplastics.", "Fish eat plastics [2].")
        self.assertEqual(judge.call_args.kwargs["authors"], ["Ann Lee", "Bo Kim"])
        self.assertEqual(result.revised_claim, "Lee et al. found that fish ingest microplastics.")

    def test_the_rewrite_check_is_told_that_other_names_are_not_supported(self):
        self.assertIn("naming anyone else is not supported", REWRITE_SYSTEM)


if __name__ == "__main__":
    unittest.main()
