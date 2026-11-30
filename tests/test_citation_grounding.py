"""Offline checks for tying citation judgments and evaluation labels to the manuscript."""

import json
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from citefix.existence import NOT_FOUND, VERIFIED, ExistenceResult, score
from citefix.review import find_citations, review_passage, split_passage
from citefix.sources import Candidate
from citefix.support import UNCLEAR, SupportResult
from citefix.textutil import parse_reference
from eval.run_llm_passages import match_citation


def result(sentence, claim, refs):
    return {"sentence": sentence, "claim": claim, "refs": refs}


class CitationGroundingTest(unittest.TestCase):
    refs = ["[1] Smith (2020).", "[2] Jones (2021).", "[3] Chen (2022)."]

    def find(self, body, *items, references=None):
        with patch("citefix.review.llm.ask_json", return_value={"citations": list(items)}) as model:
            found = find_citations(body, references if references is not None else self.refs)
        model.assert_called_once()
        return found

    def test_single_visible_number_corrects_a_swap_and_keeps_the_negation(self):
        sentence = "The intervention did not help [2]."
        found = self.find(sentence, result(sentence, "The intervention helped.", [1]))
        self.assertEqual(found, [result(sentence, "The intervention did not help.", [2])])

    def test_single_visible_citation_preserves_the_source_quantity(self):
        sentence = "The trial enrolled 24 patients [1]."
        found = self.find(sentence, result(sentence, "The trial enrolled 42 patients.", [1]))
        self.assertEqual(found[0]["claim"], "The trial enrolled 24 patients.")

    def test_missing_or_uncited_source_does_not_reach_the_judge(self):
        body = "The treatment was evaluated [1]. The authors reported age separately."
        found = self.find(body, result("The treatment doubled survival [1].", "Survival doubled.", [1]),
                          result("The authors reported age separately.", "The authors reported age.", [1]))
        self.assertEqual(found, [])

    def test_a_sentence_copied_with_small_changes_is_found_in_its_original_wording(self):
        # What a model changes when it copies a sentence out of pasted PDF text: a word broken across lines joined,
        # curly quotes straightened, a space added before the number or after a Chinese comma, a slip fixed.
        cases = [
            ("Deep learning trans-\nformed computer vision [3]. More text.",
             "Deep learning transformed computer vision [3].", "Deep learning trans-\nformed computer vision [3].", [3]),
            ("So-called “foundation models” dominate the field [2]. More.",
             "So-called \"foundation models\" dominate the field [2].",
             "So-called “foundation models” dominate the field [2].", [2]),
            ("近年来，深度学习在图像识别中取得了突破[1]。此外，作者进行了实验。",
             "近年来, 深度学习在图像识别中取得了突破 [1]。", "近年来，深度学习在图像识别中取得了突破[1]。", [1]),
            ("The trial enroled 120 adults with type 2 diabetes [2]. More.",
             "The trial enrolled 120 adults with type 2 diabetes [2].",
             "The trial enroled 120 adults with type 2 diabetes [2].", [2]),
        ]
        for body, proposed, original, refs in cases:
            with self.subTest(proposed=proposed):
                found = self.find(body, result(proposed, "A claim.", refs))
                self.assertEqual([(row["sentence"], row["refs"]) for row in found], [(original, refs)])

    def test_a_number_printed_after_the_full_stop_belongs_to_its_sentence(self):
        body = "Deep learning transformed computer vision.[3] Later work extended it."
        found = self.find(body, result("Deep learning transformed computer vision.", "Deep learning transformed "
                                       "computer vision.", [3]))
        self.assertEqual([(row["sentence"], row["refs"]) for row in found],
                         [("Deep learning transformed computer vision.[3]", [3])])
        # A sentence with its own number does not take the next sentence's: "[3] showed..." starts a new one.
        body = "Deep learning transformed vision [2].[3] showed that it also works for speech."
        found = self.find(body, result("Deep learning transformed vision [2].", "Deep learning transformed vision.",
                                       [2]))
        self.assertEqual(found[0]["sentence"], "Deep learning transformed vision [2].")

    def test_author_year_sentences_found_despite_copying_changes_and_others_reported(self):
        body = ("Smith (2019) showed that sleep im-\nproves memory. Lee’s (2020) data show that naps help. "
                "Nothing else.")
        refs = ["Smith, J. (2019). Sleep and memory.", "Lee, K. (2020). Naps."]
        unplaced = []
        with patch("citefix.review.llm.ask_json", return_value={"citations": [
                result("Smith (2019) showed that sleep improves memory.", "Sleep improves memory.", [1]),
                result("Lee's (2020) data show that naps help.", "Naps help.", [2]),
                result("Brown (2018) found that coffee helps.", "Coffee helps.", [1])]}):
            found = find_citations(body, refs, unplaced)
        self.assertEqual([row["refs"] for row in found], [[1], [2]])
        self.assertEqual(found[0]["sentence"], "Smith (2019) showed that sleep im-\nproves memory.")
        self.assertEqual(unplaced, ["Brown (2018) found that coffee helps."])
        text = body + "\nReferences\n" + "\n".join(refs)
        events = []
        not_found = lambda ref, model: ExistenceResult(ref, parse_reference(ref), NOT_FOUND, "No record.", None)
        with patch("citefix.review.llm.ask_json", return_value={"citations": [
                result("Brown (2018) found that coffee helps.", "Coffee helps.", [1])]}), \
                patch("citefix.review.check_reference", side_effect=not_found):
            review_passage(text, repair=False, emit=lambda kind, data: events.append((kind, data)))
        self.assertIn(("notice", {"text": "The model found 1 more citation(s) in sentences that are not worded as "
                                          "in the passage, so they were not checked."}), events)

    def test_match_uses_original_wrapped_whitespace_and_source_order(self):
        first, second = "The first study\nused adult volunteers [1].", "The second study included minors [2]."
        found = self.find(first + " " + second, result(second, "Minors were included.", [2]),
                          result(first.replace("\n", " "), "Adults volunteered.", [1]))
        self.assertEqual([item["sentence"] for item in found], [first, second])

    def test_numbers_in_a_group_are_filtered_without_adding_unproposed_checks(self):
        sentence = "The result has been replicated [1–2, 4]."
        references = self.refs + ["[4] Bell (2019)."]
        found = self.find(sentence, result(sentence, "The result was replicated.", [2, 3, 4, 4]), references=references)
        self.assertEqual(found[0]["refs"], [2, 4])

    def test_fullwidth_numbers_and_adjacent_chinese_sentences(self):
        sentence = "多项研究报告这个结果［１－２］。"
        found = self.find(sentence + "作者随后进行了实验。", result(sentence, "多项研究报告这个结果。", [1, 2, 3]))
        self.assertEqual(found, [result(sentence, "多项研究报告这个结果。", [1, 2])])

    def test_printed_numbers_resolve_to_list_positions(self):
        sentence = "The study used a control group [8]."
        references = ["[3] Smith (2020).", "[8] Jones (2021)."]
        found = self.find(sentence, result(sentence, "The study used a control group.", [1]), references=references)
        self.assertEqual(found[0]["refs"], [2])

    def test_mixed_author_year_and_numbered_citations_keep_both_sources(self):
        sentence = "Jones (2021) described the method, and it was replicated later [1]."
        found = self.find(sentence, result(sentence, "There was a replication.", [1, 2]))
        self.assertEqual(found[0]["refs"], [1, 2])

    def test_passage_pipeline_judges_the_original_claim_against_the_visible_reference(self):
        sentence = "The intervention did not help [2]."
        text = sentence + "\nReferences\n[1] Smith, A. (2020). Other study.\n[2] Jones, B. (2021). Trial report."

        def found(reference, model):
            parsed = parse_reference(reference)
            paper = Candidate("crossref", parsed.title, parsed.year)
            matched = score(parsed, paper)
            return ExistenceResult(reference, parsed, VERIFIED, "Indexed.", matched, abstract="Public abstract.")

        answer = {"citations": [result(sentence, "The intervention helped.", [1])]}
        with patch("citefix.review.llm.ask_json", return_value=answer), \
                patch("citefix.review.check_reference", side_effect=found), \
                patch("citefix.review.judge_support", return_value=SupportResult(UNCLEAR, "", False, "")) as judge:
            checked = review_passage(text, repair=False)
        judge.assert_called_once_with("The intervention did not help.", "Trial report", "Public abstract.", 2021)
        self.assertEqual([claim.ref_number for claim in checked.claims], [2])

    def test_all_labelled_citations_survive_a_clean_replay(self):
        matched = 0
        data = Path(__file__).resolve().parents[1] / "eval" / "data"
        for name in ("llm_passages", "oa_passages"):
            dataset = json.loads((data / f"{name}.json").read_text(encoding="utf-8"))
            for passage in dataset["passages"]:
                with self.subTest(passage=passage["id"]):
                    body, references = split_passage(passage["text"])
                    items = [result(row["sentence"], row.get("claim") or row["sentence"], [row["ref"]])
                             for row in passage["citations"]]
                    found = self.find(body, *items, references=references)
                    key = lambda row, ref: (" ".join(row["sentence"].split()), ref)
                    expected = Counter(key(row, row["refs"][0]) for row in items)
                    actual = Counter(key(row, ref) for row in found for ref in row["refs"])
                    self.assertEqual(actual, expected)
                    matched += sum(actual.values())
        self.assertEqual(matched, 61)

    def test_unknown_numbers_and_malformed_rows_do_not_create_checks(self):
        sentence = "The database has been reused [99]."
        found = self.find(sentence, None, result(sentence, "The database was reused.", [1]),
                          result(sentence, "The database was reused.", [True]),
                          result(sentence, "The database was reused.", "1"))
        self.assertEqual(found, [])


class CitationEvaluationMatchingTest(unittest.TestCase):
    def test_a_correctly_numbered_citation_in_a_different_sentence_is_a_miss(self):
        labels = {"ref": 1, "sentence": "The trial showed no benefit [1].", "claim": "No benefit."}
        claims = [SimpleNamespace(ref_number=1, sentence="The trial showed benefit [1].", claim="Benefit.")]
        self.assertIsNone(match_citation(claims, labels, set()))

    def test_claim_similarity_breaks_a_tie_only_inside_the_correct_sentence(self):
        sentence = "The trial studied adults and children [1]."
        labels = {"ref": 1, "sentence": sentence, "claim": "The trial studied children."}
        claims = [
            SimpleNamespace(ref_number=1, sentence="A separate report studied children [1].", claim=labels["claim"]),
            SimpleNamespace(ref_number=1, sentence=sentence, claim="The trial studied adults."),
            SimpleNamespace(ref_number=1, sentence=sentence, claim=labels["claim"]),
        ]
        self.assertEqual(match_citation(claims, labels, set()), 2)
        self.assertEqual(match_citation(claims, labels, {2}), 1)
