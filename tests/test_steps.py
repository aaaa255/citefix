"""Offline tests for steps 2 and 3 and the passage pipeline (no network, no model calls)."""

import time
import unittest
from unittest import mock

from citefix.existence import NOT_FOUND, VERIFIED, ExistenceResult, Scored
from citefix.repair import CITED, NONE_FOUND, REVISE, Library, check_submission, search
from citefix.review import _venue_name, apa_reference, review_passage, split_passage
from citefix.textutil import parse_reference
from citefix.sources import Candidate, _clean_markup, _inverted_to_text, _openalex_work
from citefix.support import PARTIAL, SUPPORTED, SupportResult, quote_in

ABSTRACT = ("We propose a new simple network architecture, the Transformer, based solely on attention "
            "mechanisms, dispensing with recurrence and convolutions entirely. Experiments on two machine "
            "translation tasks show these models to be superior in quality.")


class QuoteTest(unittest.TestCase):
    def test_exact_and_punctuation_only_copies_count(self):
        self.assertTrue(quote_in("based solely on attention mechanisms, dispensing with recurrence", ABSTRACT))
        self.assertTrue(quote_in("We propose a new simple network architecture the Transformer based solely "
                                 "on attention mechanisms", ABSTRACT))

    def test_another_kind_of_hyphen_or_dash_counts(self):
        # Publishers print U+2010 hyphens, en dashes and minus signs where a model copying the sentence types "-".
        text = ("We enrolled 120 patients with COVID‐19 in a double‐blind, long‑term trial from "
                "2010–2020—the largest so far. Mortality fell by −4.8 points with trans­fusion.")
        self.assertTrue(quote_in("We enrolled 120 patients with COVID-19 in a double-blind, long-term trial "
                                 "from 2010-2020, the largest so far.", text))
        self.assertTrue(quote_in("Mortality fell by -4.8 points with transfusion.", text))
        self.assertTrue(quote_in("Mortality fell by −4.8 points", "Mortality fell by -4.8 points."))

    def test_omitting_a_negation_or_negative_sign_does_not_count(self):
        text = "We found the treatment did not improve the primary outcome in our study. The effect was -4.8."
        self.assertFalse(quote_in("We found the treatment did improve the primary outcome in our study.", text))
        self.assertFalse(quote_in("The effect was 4.8.", text))
        self.assertFalse(quote_in("Mortality fell by 4.8 points", "Mortality fell by −4.8 points."))
        self.assertFalse(quote_in("We enrolled 120 patients", "We enrolled 12 patients."))

    def test_invented_quote_does_not_count(self):
        self.assertFalse(quote_in("Transformers outperform convolutional networks on ImageNet.", ABSTRACT))
        self.assertFalse(quote_in("", ABSTRACT))


class AbstractParsingTest(unittest.TestCase):
    def test_openalex_inverted_index(self):
        self.assertEqual(_inverted_to_text({"attention": [0], "all": [2], "is": [1]}), "attention is all")

    def test_crossref_jats(self):
        jats = "<jats:title>Abstract</jats:title><jats:p>Deep networks &amp; residual learning.</jats:p>"
        self.assertEqual(_clean_markup(jats), "Deep networks & residual learning.")


class OpenAlexRecordTest(unittest.TestCase):
    def test_keeps_author_names_as_printed(self):
        cand = _openalex_work({"display_name": "LoRA: Low-Rank Adaptation of Large Language Models", "authorships": [
            {"author": {"display_name": "J. Edward Hu"}, "raw_author_name": "Hu, Edward J."},
            {"author": {"display_name": "Yelong Shen"}, "raw_author_name": "SHEN, YELONG"},
            {"author": {"display_name": "Phillip Wallis"}}]})
        self.assertEqual(cand.authors, ["Hu, Edward J.", "Shen, Yelong", "Phillip Wallis"])

    def test_reads_pages_and_links_to_the_publisher(self):
        cand = _openalex_work({
            "id": "https://openalex.org/W2095705004", "display_name": "Dropout", "publication_year": 2014,
            "primary_location": {"landing_page_url": "https://jmlr.org/papers/v15/srivastava14a.html",
                                 "source": {"display_name": "Journal of Machine Learning Research", "type": "journal"}},
            "biblio": {"volume": "15", "issue": "1", "first_page": "1929", "last_page": "1958"}})
        self.assertEqual((cand.venue_type, cand.volume, cand.issue, cand.pages), ("journal", "15", "1", "1929–1958"))
        self.assertEqual(cand.url, "https://jmlr.org/papers/v15/srivastava14a.html")
        self.assertEqual(_openalex_work({"id": "https://openalex.org/W1", "display_name": "T"}).url,
                         "https://openalex.org/W1")


class ApaReferenceTest(unittest.TestCase):
    def test_journal_article_with_volume_issue_and_pages(self):
        cand = Candidate("openalex", "Dropout: a simple way to prevent neural networks from overfitting", 2014,
                         ["Nitish Srivastava", "Geoffrey E. Hinton"], url="https://jmlr.org/papers/v15/srivastava14a.html",
                         venue="Journal of Machine Learning Research", venue_type="journal", volume="15", issue="1",
                         pages="1929–1958")
        self.assertEqual(apa_reference(cand), "Srivastava, N., & Hinton, G. E. (2014). Dropout: a simple way to prevent "
                                              "neural networks from overfitting. Journal of Machine Learning Research, "
                                              "15(1), 1929–1958. https://jmlr.org/papers/v15/srivastava14a.html")

    def test_conference_paper_gives_pages_and_no_volume(self):
        cand = Candidate("openalex", "BERT: Pre-training of deep bidirectional transformers for language understanding",
                         2019, ["Jacob Devlin", "Ming-Wei Chang"], doi="10.18653/v1/n19-1423", venue="NAACL-HLT",
                         venue_type="conference", volume="2019", pages="4171–4186")
        self.assertEqual(apa_reference(cand), "Devlin, J., & Chang, M.-W. (2019). BERT: Pre-training of deep "
                                              "bidirectional transformers for language understanding. In NAACL-HLT "
                                              "(pp. 4171–4186). https://doi.org/10.18653/v1/n19-1423")

    def test_initials_of_a_name_written_surname_first(self):
        cand = Candidate("openalex", "LoRA", 2021, ["Hu, Edward J.", "Shen, Yelong", "Chang, M.-W."])
        self.assertTrue(apa_reference(cand).startswith("Hu, E. J., Shen, Y., & Chang, M.-W. (2021)."))

    def test_more_than_twenty_authors_gives_the_first_nineteen_and_the_last(self):
        # GPT-3 has 31 authors; the copied reference used to stop at the twentieth, with no sign of the rest.
        cand = Candidate("openalex", "Language models are few-shot learners", 2020,
                         [f"Ann Author{n}" for n in range(1, 32)])
        first = ", ".join(f"Author{n}, A." for n in range(1, 20))
        self.assertTrue(apa_reference(cand).startswith(f"{first}, . . . Author31, A. (2020). Language models"))

    def test_twenty_authors_are_all_listed(self):
        cand = Candidate("openalex", "T", 2020, [f"Ann Author{n}" for n in range(1, 21)])
        self.assertTrue(apa_reference(cand).startswith(
            ", ".join(f"Author{n}, A." for n in range(1, 20)) + ", & Author20, A. (2020). T."))

    def test_a_venue_the_index_names_twice_is_named_once(self):
        cand = Candidate("openalex", "Deep residual learning for image recognition", 2016,
                         ["Kaiming He"], doi="10.1109/cvpr.2016.90", venue_type="conference", pages="770–778",
                         venue="IEEE Computer Society Conference on Computer Vision and Pattern Recognition/Proceedings"
                               " - IEEE Computer Society Conference on Computer Vision and Pattern Recognition/Proceedings")
        self.assertIn(". In IEEE Computer Society Conference on Computer Vision and Pattern Recognition (pp. 770–778).",
                      apa_reference(cand))
        for twice, once in [
            ("Journal of sport and health science/Journal of Sport and Health Science", "Journal of Sport and Health Science"),
            ("Computers, materials & continua/Computers, materials & continua (Print)", "Computers, materials & continua"),
            ("Physical review. B./Physical review. B", "Physical review. B."),
        ]:
            self.assertEqual(_venue_name(twice), once)
        for name in ("IEEE/ACM Transactions on Audio Speech and Language Processing", "Critical Reviews in Oncology/Hematology",
                     "IEEE/CVF International Conference on Computer Vision (ICCV)", "TU/e Research Portal",
                     "Proceedings - IEEE International Conference on Robotics and Automation"):
            self.assertEqual(_venue_name(name), name)


class SubmissionTest(unittest.TestCase):
    def setUp(self):
        self.library = Library()
        self.pid = self.library.add(Candidate("arxiv", "Attention Is All You Need", 2017, ["Ashish Vaswani"],
                                              abstract=ABSTRACT))
        self.library.shown.add(self.pid)

    def test_same_work_gets_same_id(self):
        copy = Candidate("openalex", "Attention is all you need.", 2017, ["Vaswani, Ashish"])
        self.assertEqual(self.library.add(copy), self.pid)

    def test_unknown_paper_is_rejected(self):
        outcome, objection = check_submission({"decision": "replace", "paper_id": "P9", "quote": "x",
                                               "explanation": ""}, self.library, "claim")
        self.assertIsNone(outcome)
        self.assertIn("paper_id", objection)

    def test_made_up_quote_is_rejected(self):
        outcome, objection = check_submission({"decision": "replace", "paper_id": self.pid,
                                               "quote": "Transformers beat CNNs on ImageNet.",
                                               "explanation": ""}, self.library, "claim")
        self.assertIsNone(outcome)
        self.assertIn("quote", objection)

    def test_no_support_found_is_accepted(self):
        outcome, _ = check_submission({"decision": NONE_FOUND, "explanation": "Nothing fits."}, self.library, "c")
        self.assertEqual(outcome.decision, NONE_FOUND)


QUOTE = "We propose a new simple network architecture, the Transformer, based solely on attention mechanisms."
REWRITE = "The Transformer is based solely on attention."


def judged(verdict):
    """Stands in for the judge model, so these tests make no model calls."""
    return mock.patch("citefix.repair.judge_support", return_value=SupportResult(verdict, QUOTE, True, "why", scope_preserved=True))


class RewriteTest(unittest.TestCase):
    """A rewrite carries a citation, so it must name the paper that supports it."""

    def setUp(self):
        self.cited = Candidate("openalex", "Attention Is All You Need", 2017, ["Ashish Vaswani"], abstract=ABSTRACT)
        self.library = Library(self.cited)
        self.other = self.library.add(Candidate("arxiv", "Another paper", 2020, ["Ann Author"], abstract=ABSTRACT))
        self.library.shown.add(self.other)

    def submit(self, pid, revised=REWRITE):
        return check_submission({"decision": REVISE, "paper_id": pid, "quote": QUOTE, "revised_claim": revised,
                                 "explanation": ""}, self.library, "The Transformer uses recurrence.")

    def test_cited_paper_is_c_and_searches_count_from_p1(self):
        self.assertEqual(self.other, "P1")
        copy = Candidate("crossref", "Attention is all you need.", 2017, ["Vaswani, Ashish"])
        self.assertEqual(self.library.add(copy), CITED)

    def test_rewrite_supported_by_the_cited_paper_keeps_the_citation(self):
        with judged(SUPPORTED):
            outcome, _ = self.submit(CITED)
        self.assertTrue(outcome.keeps_citation)
        self.assertEqual(outcome.revised_claim, REWRITE)

    def test_rewrite_supported_by_a_searched_paper_cites_that_paper(self):
        with judged(SUPPORTED):
            outcome, _ = self.submit(self.other)
        self.assertFalse(outcome.keeps_citation)
        self.assertEqual(outcome.paper.title, "Another paper")

    def test_rewrite_without_a_paper_is_rejected(self):
        outcome, objection = self.submit("")
        self.assertIsNone(outcome)
        self.assertIn("C or one of the ids", objection)

    def test_rewrite_the_paper_only_partly_supports_is_rejected(self):
        with judged(PARTIAL):
            outcome, objection = self.submit(CITED)
        self.assertIsNone(outcome)
        self.assertIn("does not fully support", objection)

    def test_reference_not_found_cannot_keep_its_citation(self):
        library = Library()  # no index had the cited reference
        outcome, objection = check_submission({"decision": REVISE, "paper_id": CITED, "quote": QUOTE,
                                               "revised_claim": REWRITE, "explanation": ""}, library, "claim")
        self.assertIsNone(outcome)
        self.assertNotIn("C or", objection)

    def test_cited_paper_without_an_abstract_cannot_back_a_rewrite(self):
        library = Library(Candidate("openalex", "Attention Is All You Need", 2017))
        outcome, objection = check_submission({"decision": REVISE, "paper_id": CITED, "quote": QUOTE,
                                               "revised_claim": REWRITE, "explanation": ""}, library, "claim")
        self.assertIsNone(outcome)
        self.assertIn("no abstract", objection)

    def test_replacing_a_citation_with_itself_is_rejected(self):
        outcome, objection = check_submission({"decision": "replace", "paper_id": CITED, "quote": QUOTE,
                                               "explanation": ""}, self.library, "claim")
        self.assertIsNone(outcome)
        self.assertIn("already cited", objection)


class SplitPassageTest(unittest.TestCase):
    def test_splits_at_heading(self):
        body, refs = split_passage("Claim one [1].\n\nReferences\n[1] A. (2020). T.\n\n[2] B. (2021). U.\n")
        self.assertEqual(body, "Claim one [1].")
        self.assertEqual(refs, ["[1] A. (2020). T.", "[2] B. (2021). U."])

    def test_a_heading_with_a_note_in_brackets(self):
        # Thesis templates put a note after the heading, and students leave it in.
        for heading in ("References (a list of sources cited within the thesis, including books, journals, articles "
                        "and websites used to support its arguments): ",
                        "参考文献（按 GB/T 7714—2015 著录）", "Bibliography (selected)", "References: (APA 7th edition)"):
            with self.subTest(heading=heading):
                body, refs = split_passage(f"Claim one [1].\n\n{heading}\n\n[1] A. (2020). T.\n[2] B. (2021). U.")
                self.assertEqual(body, "Claim one [1].")
                self.assertEqual(refs, ["[1] A. (2020). T.", "[2] B. (2021). U."])

    def test_a_sentence_that_starts_with_references_is_not_a_heading(self):
        text = "References (see the list below) follow the appendix [1].\n[1] A. (2020). T."
        self.assertEqual(split_passage(text), (text, []))

    def test_a_long_run_of_spaces_is_read_at_once(self):
        # The heading used to try every way of splitting spaces around its colon: 1.2 s for this line.
        start = time.perf_counter()
        split_passage("References" + " " * 20_000 + "x")
        self.assertLess(time.perf_counter() - start, 0.2)

    def test_heading_at_the_end_of_the_last_sentence(self):
        body, refs = split_passage("Intro. Claim two [2]. References\n[1] A. (2020). T.\n[2] B. (2021). U.")
        self.assertEqual(body, "Intro. Claim two [2].")
        self.assertEqual(refs, ["[1] A. (2020). T.", "[2] B. (2021). U."])

    def test_heading_at_the_end_before_an_unnumbered_list(self):
        _, refs = split_passage("Claim (Smith, 2020). References:\nSmith, J. (2020). A title. Journal, 1.")
        self.assertEqual(refs, ["Smith, J. (2020). A title. Journal, 1."])

    def test_the_word_at_the_end_of_prose_is_not_a_heading(self):
        text = "We read them all. References\nThis is more of the passage, not a list."
        self.assertEqual(split_passage(text), (text, []))

    def test_chinese_heading(self):
        _, refs = split_passage("正文。\n参考文献\n周志华. 机器学习[M]. 2016.")
        self.assertEqual(refs, ["周志华. 机器学习[M]. 2016."])

    def test_the_list_ends_at_an_appendix(self):
        for heading in ("Appendices", "Appendix A. Earlier experiments", "Acknowledgments", "附录", "附录一", "附录A：实验"):
            with self.subTest(heading=heading):
                _, refs = split_passage("Claim [1].\n\nReferences\n[1] A. (2020). T.\n[2] B. (2021). U.\n"
                                        f"{heading}\nChapter 3 ran the experiments below.\n\nTable A.1 lists them.")
                self.assertEqual(refs, ["[1] A. (2020). T.", "[2] B. (2021). U."])

    def test_only_a_reference_list(self):
        events = []
        raw = "[1] Vaswani, A. (2017). Attention is all you need."
        found = ExistenceResult(raw, parse_reference(raw), NOT_FOUND, "none", None)
        with mock.patch("citefix.review.check_reference", return_value=found), \
                mock.patch("citefix.review.find_citations") as find:
            review_passage("References\n" + raw, emit=lambda kind, data: events.append((kind, data)))
        self.assertEqual([kind for kind, _ in events[:3]], ["start", "citations", "reference"])
        self.assertEqual(events[1][1], {"items": []})
        find.assert_not_called()

    def test_the_page_is_told_the_year_the_reference_gives(self):
        # The index dates this paper by when it went online (2013), the reference by its journal issue (2014).
        # Testers took the two years for a wrong match, so the page is told both and says why they differ.
        events = []
        raw = ("[1] de Linde Leonard, M., Stanley, T. D., & Doucouliagos, H. (2014). Does the UK minimum wage reduce "
               "employment? A meta-regression analysis. British Journal of Industrial Relations, 52(3), 499-520.")
        online = Candidate("openalex", "Does the UK Minimum Wage Reduce Employment? A Meta-Regression Analysis", 2013,
                           ["Megan de Linde Leonard", "T. D. Stanley", "Hristos Doucouliagos"], doi="10.1111/bjir.12031")
        found = ExistenceResult(raw, parse_reference(raw), VERIFIED, "found", Scored(online, 1.0, "title", True, True))
        with mock.patch("citefix.review.check_reference", return_value=found), \
                mock.patch("citefix.review.find_citations"):
            review_passage("References\n" + raw, emit=lambda kind, data: events.append((kind, data)))
        reference = next(data for kind, data in events if kind == "reference")
        self.assertEqual((reference["cited_year"], reference["paper"]["year"]), (2014, 2013))


if __name__ == "__main__":
    unittest.main()


DIFFUSION = ("We show that diffusion probabilistic models, latent variable models trained to reverse a gradual "
             "noising process, produce high quality image samples on standard benchmarks.")


def preprint():
    return Candidate("arxiv", "Denoising Diffusion Probabilistic Models", 2020, ["Jonathan Ho", "Ajay Jain"],
                     doi="10.48550/arXiv.2006.11239", venue="arXiv", venue_type="repository", abstract=DIFFUSION)


def proceedings():
    return Candidate("crossref", "Denoising diffusion probabilistic models", 2020, ["Ho, Jonathan"],
                     venue="Advances in Neural Information Processing Systems", venue_type="conference")


class VersionTest(unittest.TestCase):
    """A preprint and its published version are one paper: suggest the published one."""

    def test_the_published_details_with_the_preprints_abstract(self):
        library = Library()
        pid = library.add(preprint())
        self.assertEqual(library.add(proceedings()), pid)
        paper = library.papers[pid]
        self.assertEqual((paper.venue_type, paper.abstract), ("conference", DIFFUSION))

    def test_in_either_order(self):
        library = Library()
        pid = library.add(proceedings())
        self.assertEqual(library.add(preprint()), pid)
        self.assertEqual(library.papers[pid].venue, "Advances in Neural Information Processing Systems")
        self.assertEqual(library.papers[pid].abstract, DIFFUSION)

    def test_another_paper_with_the_same_title_stays_apart(self):
        library = Library()
        other = Candidate("openalex", "Denoising Diffusion Probabilistic Models", 2023, ["Maria Lopez"],
                          venue_type="journal", abstract=DIFFUSION)
        self.assertNotEqual(library.add(preprint()), library.add(other))

    def test_a_first_given_name_alone_does_not_merge_two_papers(self):
        library = Library()
        pid = library.add(preprint())
        for author in ("Jonathan Lopez", "James Ho"):
            with self.subTest(author=author):
                other = Candidate("openalex", preprint().title, 2020, [author], abstract=DIFFUSION)
                self.assertNotEqual(pid, library.add(other))

    def test_results_beyond_the_display_limit_cannot_be_submitted(self):
        records = [Candidate("openalex", f"Diffusion models {n}", 2020, ["Jonathan Ho"], abstract=DIFFUSION)
                   for n in range(9)]
        library = Library()
        with mock.patch("citefix.sources.openalex", return_value=records):
            shown, _ = search(library, "diffusion models", None)
        self.assertEqual([row["id"] for row in shown], [f"P{n}" for n in range(1, 9)])
        with judged(SUPPORTED) as judge:
            outcome, objection = check_submission({"decision": "replace", "paper_id": "P9", "quote": DIFFUSION},
                                                  library, "claim")
        self.assertIsNone(outcome)
        self.assertIn("search_papers returned", objection)
        judge.assert_not_called()

    def test_a_search_shows_one_record_with_the_published_venue(self):
        with mock.patch("citefix.sources.openalex", return_value=[proceedings()]),                 mock.patch("citefix.sources.arxiv", return_value=[preprint()]),                 mock.patch("citefix.sources.crossref", return_value=[]):
            results, errors = search(Library(), "denoising diffusion", None)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["venue"], "Advances in Neural Information Processing Systems")
        self.assertEqual(results[0]["abstract"], DIFFUSION)

    def test_arxiv_is_not_asked_when_openalex_gives_enough(self):
        records = [Candidate("openalex", f"Diffusion models {n}", 2021, [f"Author {n}"], abstract=DIFFUSION)
                   for n in "ABC"]
        with mock.patch("citefix.sources.openalex", return_value=records), \
                mock.patch("citefix.sources.crossref") as crossref, \
                mock.patch("citefix.sources.arxiv") as arxiv:
            results, _ = search(Library(), "denoising diffusion", None)
        crossref.assert_not_called()
        arxiv.assert_not_called()
        self.assertEqual(len(results), 3)

    def test_arxiv_is_searched_in_full_when_openalex_fails(self):
        with mock.patch("citefix.sources.openalex", side_effect=OSError("rate-limited")), \
                mock.patch("citefix.sources.crossref", return_value=[]), \
                mock.patch("citefix.sources.arxiv", return_value=[preprint()]) as arxiv:
            results, errors = search(Library(), "denoising diffusion", None)
        self.assertEqual(arxiv.call_args.kwargs.get("field"), "all")
        self.assertEqual([r["title"] for r in results], ["Denoising Diffusion Probabilistic Models"])
        self.assertTrue(errors[0].startswith("openalex"))
