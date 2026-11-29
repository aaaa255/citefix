import unittest

from citefix.textutil import (extract_doi, join_wrapped, normalize, parse_reference, partial_similarity,
                              plausible_abstract, title_similarity, volume_and_page)


class ParseReferenceTest(unittest.TestCase):
    def test_apa(self):
        ref = parse_reference("Vaswani, A., Shazeer, N., & Polosukhin, I. (2017). Attention is all you need. "
                              "Advances in Neural Information Processing Systems, 30.")
        self.assertEqual(ref.title, "Attention is all you need")
        self.assertEqual(ref.year, 2017)
        self.assertEqual(ref.first_author, "Vaswani")

    def test_ieee_with_list_number(self):
        ref = parse_reference("[13] K. He, X. Zhang, S. Ren, and J. Sun, “Deep residual learning for image "
                              "recognition,” in Proc. CVPR, 2016, pp. 770–778.")
        self.assertEqual(ref.title, "Deep residual learning for image recognition")
        self.assertEqual(ref.year, 2016)
        self.assertEqual(ref.first_author, "He")

    def test_acm(self):
        ref = parse_reference("Ashish Vaswani, Noam Shazeer, and Illia Polosukhin. 2017. Attention is all you need. "
                              "In Advances in Neural Information Processing Systems 30. 5998–6008.")
        self.assertEqual(ref.title, "Attention is all you need")
        self.assertEqual(ref.year, 2017)
        self.assertEqual(ref.first_author, "Vaswani")

    def test_gbt_7714(self):
        ref = parse_reference("He K, Zhang X, Ren S, et al. Deep residual learning for image recognition[C]//"
                              "Proceedings of CVPR. 2016: 770-778.")
        self.assertEqual(ref.title, "Deep residual learning for image recognition")
        self.assertEqual(ref.year, 2016)
        self.assertEqual(ref.first_author, "He")

    def test_gbt_7714_chinese(self):
        ref = parse_reference("周志华. 机器学习[M]. 北京: 清华大学出版社, 2016.")
        self.assertEqual(ref.title, "机器学习")
        self.assertEqual(ref.year, 2016)
        self.assertEqual(ref.first_author, "周志华")

    def test_page_range_is_not_a_year(self):
        ref = parse_reference("Srivastava, N. Dropout. Journal of Machine Learning Research, 15(1), 1929–1958, 2014.")
        self.assertEqual(ref.year, 2014)


class FullNamesFirstTest(unittest.TestCase):
    """Full names, the title, then the venue and year, perhaps a note and an identifier. The sentence after the
    year is a note here, not the title as in ACM style."""

    def test_title_after_the_names(self):
        ref = parse_reference("[6]\tJoon Sung Park, Joseph C. O'Brien, Carrie J. Cai, Meredith Ringel Morris, Percy Liang, "
                              "Michael S. Bernstein. Generative Agents: Interactive Simulacra of Human Behavior. 2023. "
                              "Read version: v2. DOI: 10.48550/arXiv.2304.03442.")
        self.assertEqual(ref.title, "Generative Agents: Interactive Simulacra of Human Behavior")
        self.assertEqual((ref.first_author, ref.year, ref.arxiv_id), ("Park", 2023, "2304.03442"))

    def test_venue_and_year_after_the_title(self):
        ref = parse_reference("Zhenyu Guan, Xiangyu Kong, Fangwei Zhong, Yizhou Wang. Richelieu: Self-Evolving LLM-Based "
                              "Agents for AI Diplomacy. NeurIPS, 2024. Main track.")
        self.assertEqual(ref.title, "Richelieu: Self-Evolving LLM-Based Agents for AI Diplomacy")
        self.assertEqual(ref.first_author, "Guan")

    def test_et_al_then_the_title(self):
        ref = parse_reference("Wenyue Hua et al. War and Peace (WarAgent): Large Language Model-based Multi-Agent "
                              "Simulation of World Wars. 2023. Read: method and results. arXiv:2311.17227.")
        self.assertEqual(ref.title, "War and Peace (WarAgent): Large Language Model-based Multi-Agent Simulation of World Wars")
        self.assertEqual((ref.first_author, ref.arxiv_id), ("Hua", "2311.17227"))

    def test_middle_initial_is_not_the_end_of_the_names(self):
        ref = parse_reference("Theodore R. Sumers, Shunyu Yao, Karthik Narasimhan, Thomas L. Griffiths. Cognitive "
                              "Architectures for Language Agents. 2023. arXiv:2309.02427.")
        self.assertEqual(ref.title, "Cognitive Architectures for Language Agents")
        self.assertEqual(ref.first_author, "Sumers")

    def test_chinese_without_a_type_tag(self):
        ref = parse_reference("周志华. 机器学习. 北京: 清华大学出版社, 2016.")
        self.assertEqual((ref.title, ref.first_author, ref.year), ("机器学习", "周志华", 2016))

    def test_acm_year_still_follows_the_names(self):
        ref = parse_reference("Wenyue Hua, Lizhou Fan, et al. 2023. War and peace (WarAgent): Large language model-based "
                              "multi-agent simulation of world wars. arXiv.")
        self.assertEqual(ref.title, "War and peace (WarAgent): Large language model-based multi-agent simulation of world wars")

    def test_a_doi_is_never_the_title(self):
        self.assertIsNone(parse_reference("Doe, J. 2020. DOI: 10.1234/abcd.5678.").title)


class StylesTest(unittest.TestCase):
    """One paper as the common citation styles write it (rendered by the DOI system's CSL styles)."""

    def test_title_in_each_style(self):
        for style, text in (
            ("vancouver", "LeCun Y, Bengio Y, Hinton G. Deep learning. Nature. 2015;521(7553):436-444."),
            ("nature", "LeCun, Y., Bengio, Y. & Hinton, G. Deep learning. Nature 521, 436–444 (2015)."),
            ("acs", "LeCun, Y.; Bengio, Y.; Hinton, G. Deep Learning. Nature 2015, 521 (7553), 436–444."),
            ("science", "Y. LeCun, Y. Bengio, G. Hinton, Deep learning. Nature 521, 436–444 (2015)."),
            ("springer", "LeCun Y, Bengio Y, Hinton G (2015) Deep learning. Nature 521:436–444."),
            ("harvard", "LeCun, Y., Bengio, Y. and Hinton, G. (2015) ‘Deep learning’, Nature, 521(7553), pp. 436–444."),
            ("mla", "LeCun, Yann, et al. “Deep Learning.” Nature, vol. 521, no. 7553, 2015, pp. 436–44."),
            ("elsevier", "LeCun, Y., Bengio, Y., Hinton, G., 2015. Deep learning. Nature 521, 436–444."),
            ("ieee, no quotes", "Y. LeCun, Y. Bengio, and G. Hinton, Deep learning, in Proc. Nature, 2015, pp. 436–444."),
        ):
            with self.subTest(style=style):
                ref = parse_reference(text)
                self.assertEqual(normalize(ref.title or ""), "deep learning")
                self.assertEqual((ref.first_author, ref.year), ("LeCun", 2015))

    def test_details_of_real_lists(self):
        for text, title, author in (
            ("1 Y. LeCun, Y. Bengio, and G. Hinton, “Deep learning,” Nature 521(7553), 436–444 (2015).",
             "Deep learning", "LeCun"),  # AIP numbers its list without brackets
            ("Park JS, O’Brien J, Cai CJ, et al (2023) Generative Agents: Interactive Simulacra of Human Behavior. "
             "Proceedings of UIST.", "Generative Agents: Interactive Simulacra of Human Behavior", "Park"),
            ("PARK J S, O’BRIEN J, CAI C J, et al. Generative Agents: Interactive Simulacra of Human Behavior[C]. "
             "UIST, 2023.", "Generative Agents: Interactive Simulacra of Human Behavior", "PARK"),
            ("Park, J.S., O’Brien, J., Cai, C.J., Bernstein, M.S., 2023. Generative Agents: Interactive Simulacra of "
             "Human Behavior. Proceedings of UIST.", "Generative Agents: Interactive Simulacra of Human Behavior", "Park"),
            ("Polack, F. P.; Pérez Marc, G.; Türeci, Ö.; Gruber, W. C. Safety and Efficacy of the BNT162b2 mRNA "
             "Covid-19 Vaccine. N. Engl. J. Med. 2020, 383 (27), 2603–2615.",
             "Safety and Efficacy of the BNT162b2 mRNA Covid-19 Vaccine", "Polack"),
            ("Albert Bandura. 1977. Self-efficacy: Toward a unifying theory of behavioral change. Psychological "
             "Review 84, 2 (1977), 191–215.", "Self-efficacy: Toward a unifying theory of behavioral change", "Bandura"),
            ("Vaswani, A., Shazeer, N., & Polosukhin, I. (2017). Attention Is All You Need (Version 7). arXiv.",
             "Attention Is All You Need", "Vaswani"),
            ("Vaswani A, Shazeer N, Parmar N, et al (2017) Attention Is All You Need", "Attention Is All You Need",
             "Vaswani"),
            ("Hastie, Trevor, et al. The Elements of Statistical Learning. Springer Series in Statistics, 2009.",
             "The Elements of Statistical Learning", "Hastie"),
            ("1 T. Hastie, R. Tibshirani, and J. Friedman, The Elements of Statistical Learning (Springer New York, 2009).",
             "The Elements of Statistical Learning", "Hastie"),
        ):
            with self.subTest(text=text[:40]):
                ref = parse_reference(text)
                self.assertEqual((ref.title, ref.first_author), (title, author))

    def test_physics_style(self):
        ref = parse_reference("Namiki T 1999 IEEE Trans. Microw. Theory Tech.47 2003")
        self.assertEqual((ref.title, ref.first_author, ref.year), (None, "Namiki", 1999))  # 2003 is the page
        self.assertEqual(volume_and_page(ref.text), ("47", "2003"))
        ref = parse_reference("Quach J Q, McGhee K E, Virgili T 2022 Sci. Adv. 8 eabk3160")
        self.assertEqual((ref.first_author, ref.year, volume_and_page(ref.text)), ("Quach", 2022, ("8", "eabk3160")))

    def test_surname_particles_and_translated_titles(self):
        ref = parse_reference("de Man, F. M., Goey, A. K. L. & Bins, S. Individualization of irinotecan treatment: "
                              "A review. Clin. Pharmacokinet. 57, 1229–1254 (2018).")
        self.assertEqual((ref.title, ref.first_author), ("Individualization of irinotecan treatment: A review", "Man"))
        ref = parse_reference("Lubienski, A. et al. Update Chemoperfusion und -embolisation [Update on chemoinfusion "
                              "and chemoembolization treatments]. Radiologe (2007).")
        self.assertEqual(ref.title, "Update Chemoperfusion und -embolisation")

    def test_a_stray_quote_from_the_reference_before(self):
        ref = parse_reference('Mentorship." Management Science 72 (6): 4610-32. Starr, Evan. 2019. "Consider This: '
                              'Training, Wages, and the Enforceability of Covenants Not to Compete." ILR Review 72 (4).')
        self.assertTrue(ref.title.startswith("Consider This"))

    def test_a_note_date_is_not_the_year(self):
        ref = parse_reference("K. He et al., “Deep residual learning for image recognition,” in Proc. CVPR, 2016, "
                              "pp. 770–778. Accessed 12 March 2026.")
        self.assertEqual(ref.year, 2016)

    def test_gbt_with_any_type_tag(self):
        ref = parse_reference("VASWANI A, SHAZEER N, PARMAR N, et al. Attention Is All You Need[A/OL]. arXiv, 2017.")
        self.assertEqual(ref.title, "Attention Is All You Need")

    def test_a_venue_with_numbers_is_not_a_title(self):
        ref = parse_reference("Y. LeCun, Y. Bengio, and G. Hinton, Nature 521, 436 (2015).")  # AIP leaves out titles
        self.assertIsNone(ref.title)
        self.assertEqual(ref.first_author, "LeCun")

    def test_bibtex(self):
        ref = parse_reference("@article{LeCun_2015, title={Deep {L}earning}, volume={521}, journal={Nature}, "
                              "author={LeCun, Yann and Bengio, Yoshua}, year={2015}, doi={10.1038/nature14539}}")
        self.assertEqual((ref.title, ref.first_author, ref.year, ref.doi),
                         ("Deep Learning", "LeCun", 2015, "10.1038/nature14539"))

    def test_bibtex_year_with_a_letter_suffix(self):
        ref = parse_reference("@article{key, title={A research paper}, year={2020a}}")
        self.assertEqual(ref.year, 2020)

    def test_bibtex_entries_over_several_lines(self):
        lines = ["@article{a,", "  title={Deep learning},", "  author={LeCun, Yann},", "}",
                 "@inproceedings{b,", "  title = {Attention is all you need},", "}"]
        self.assertEqual(len(join_wrapped(lines)), 2)


class HouseStylesTest(unittest.TestCase):
    """Styles from papers drawn at random (eval/data/random_refs.jsonl): (reference, title, first author, year)."""

    CASES = [
        # GOST 7.0.5, Russian journals, in Latin and in Cyrillic letters
        ("Shi Z., Fu X., Li X. et al. EVSSE: enabling efficient, secure, verifiable searchable symmetric encryption "
         "// IEEE Transactions on Knowledge and Data Engineering. 2020. Vol. 32(1). P. 1–14.",
         "EVSSE: enabling efficient, secure, verifiable searchable symmetric encryption", "Shi", 2020),
        ("Иванов И. И., Петров П. П. Методы анализа данных // Вестник НГУ. 2020. Т. 18, № 2. С. 5–15.",
         "Методы анализа данных", None, 2020),
        # French quotes
        ("Pepin M., « Enterprise education : a Deweyan perspective », Education + Training, no 8-9, vol. 54, 2012, "
         "p. 801-812.", "Enterprise education : a Deweyan perspective", "Pepin", 2012),
        # AMS, mathematics
        ("Zemin Jin and Xueliang Li, Graphs with the second largest number of maximal independent sets, Discr. Math. "
         "308 (2008), 5864–5870.", "Graphs with the second largest number of maximal independent sets", "Jin", 2008),
        ("Herbert S. Wilf, The number of maximal independent sets in a tree, SIAM J. Alg. Discr. Meth. 7 (1986), "
         "125–130.", "The number of maximal independent sets in a tree", "Wilf", 1986),
        # EndNote's numbered style; the volume and page after the year are not a title
        ("Ciccia, A. and S.J. Elledge, The DNA damage response: making it safe to play with knives. Mol Cell, 2010. "
         "40(2): p. 179-204.", "The DNA damage response: making it safe to play with knives", "Ciccia", 2010),
        ("Simon, G.R., et al., ERCC1 expression is a predictor of survival in resected patients with non-small cell "
         "lung cancer. 2005. 127(3): p. 978-983.",
         "ERCC1 expression is a predictor of survival in resected patients with non-small cell lung cancer", "Simon", 2005),
        # JMIR: no commas between the authors
        ("Chen H Fang Z Singla Y Dredze M. Benchmarking large language models on answering and explaining challenging "
         "medical questions. Presented at: NAACL 2025; Apr 29-May 4, 2025.",
         "Benchmarking large language models on answering and explaining challenging medical questions", "Chen", 2025),
        # initials without stops, then the year
        ("Keshri, AK, Shukla, A, Gupta, RP 2009. ASTER ratio indices for supraglacial terrain mapping. International "
         "Journal of Remote Sensing 30, 519–524.", "ASTER ratio indices for supraglacial terrain mapping", "Keshri", 2009),
        # Vancouver with a comma after the last name and no space after the title
        ("Bøgehøj M, Emmeluth C, Overgaard S, Blood flow and microdialysis in the human femoral head.Acta Orthop "
         "2007;78(1):56-62", "Blood flow and microdialysis in the human femoral head", "Bøgehøj", 2007),
        # hyphenated initials; two initials are not a full name
        ("Devlin J, Chang M-W, Lee K, Toutanova K. BERT: Pre-training of Deep Bidirectional Transformers for Language "
         "Understanding. Proceedings of NAACL-HLT 2019.",
         "BERT: Pre-training of Deep Bidirectional Transformers for Language Understanding", "Devlin", 2019),
        ("Sievers HH, Weyand M, Kraatz EG, Bernhard A. An alternative technique for orthotopic cardiac transplantation, "
         "with preservation of the normal anatomy of the right atrium. Thorac Cardiovasc Surg. 1991;39:70-72.",
         "An alternative technique for orthotopic cardiac transplantation, with preservation of the normal anatomy of "
         "the right atrium", "Sievers", 1991),
        # quotes inside a title; "No." and "15,000" inside one; "et al." in Spanish; names after a lower-case one
        ("Cameron KA, Roloff ME, Hauber S et al (2013) Patient knowledge and recall of health information following "
         "exposure to “facts and myths” message format variations. Patient Educ Couns 92:381–387",
         "Patient knowledge and recall of health information following exposure to “facts and myths” message format "
         "variations", "Cameron", 2013),
        ("Leduc D, Senikas V, Lalonde AB. No. 235-Active Management of the Third Stage of Labour. J Obstet Gynaecol "
         "Can. 2018;40(12):e841-e855.", "No. 235-Active Management of the Third Stage of Labour", "Leduc", 2018),
        ("Kirklin JK, Naftel DC, Pagani FD, et al. Seventh INTERMACS annual report: 15,000 patients and counting. "
         "J Heart Lung Transplant. 2015;34:1495-1504.", "Seventh INTERMACS annual report: 15,000 patients and counting",
         "Kirklin", 2015),
        ("Bradbury BD, Fissell RB, Albert JM y col. Predictors of early mortality among incident US hemodialysis "
         "patients. Clin J Am Soc Nephrol. 2007;2(1):89-99.",
         "Predictors of early mortality among incident US hemodialysis patients", "Bradbury", 2007),
        ("Ford CE, jones KW, Polani PE, et al. A sex-chromosome anomaly in a case of gonadal dysgenesis (Turner’s "
         "syndrome). Lancet. 1959;273(7075):711-713.",
         "A sex-chromosome anomaly in a case of gonadal dysgenesis (Turner’s syndrome)", "Ford", 1959),
        # names: a particle with a hyphen, a Russian two-letter initial (and no title, so none is read)
        ("Abd el-Kader AI, Gonied AS, Mohamed ML. Risk factors for endometriosis among Egyptian infertile women. "
         "SAGE Open Med. 2022;10.", "Risk factors for endometriosis among Egyptian infertile women", "Abd el-Kader", 2022),
        ("I. Ya. Aref’eva, Phys. Part. Nucl. 52, 512 (2021).", None, "Aref’eva", 2021),
        ("Camps-Valls, G 2009. Machine learning in remote sensing data processing, 2009 IEEE International Workshop "
         "on Machine Learning for Signal Processing, Grenoble, France.", "Machine learning in remote sensing data "
         "processing", "Camps-Valls", 2009),
    ]

    def test_each_style(self):
        for raw, title, author, year in self.CASES:
            with self.subTest(raw[:50]):
                ref = parse_reference(raw)
                self.assertEqual((ref.title, ref.first_author, ref.year), (title, author, year))

    def test_a_long_author_list_is_read_quickly(self):
        # A pattern that could split a list of names in many ways took seconds on 20 names, and minutes on 29.
        import time
        names = ", ".join(f"{c}. {name}" for c, name in zip("CYXLJYLGJXZTJYWXWHMYHLJGRZQJB", (
            "Huang Wang Li Ren Zhao Hu Zhang Fan Xu Gu Cheng Yu Xia Wei Wu Xie Yin Li Liu Xiao Gao Guo Xie Wang Jiang "
            "Gao Jin Wang Cao").split()))
        started = time.monotonic()
        ref = parse_reference(f"{names}, Clinical features of patients infected with 2019 novel coronavirus in Wuhan, "
                              "China. The Lancet 395, 497–506 (2020).")
        self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual(ref.first_author, "Huang")

    def test_an_ambiguous_comma_free_author_list_fails_quickly(self):
        import time

        raw = "LI AB CD " * 16 + "Clinical features of patients without a year"
        start = time.perf_counter()
        self.assertIsNone(parse_reference(raw).title)
        self.assertLess(time.perf_counter() - start, 0.2)

    def test_a_long_vancouver_list_is_read_quickly(self):
        # The pattern for a year right after the names could read "HAB" as HAB, H+AB, HA+B or H+A+B: 22 names with
        # two initials took 7 seconds, 11 names with three took 3 seconds, and 14 took minutes.
        import time
        surnames = "Huang Wang Li Ren Zhao Hu Zhang Fan Xu Gu Cheng Yu Xia Wei Wu Xie Yin Liu Xiao Gao Guo Jiang".split()
        for initials, count in (("HA", 22), ("HAB", 11)):
            with self.subTest(initials):
                names = ", ".join(f"{name} {initials}" for name in surnames[:count])
                started = time.monotonic()
                ref = parse_reference(f"{names}. Clinical features of patients infected with 2019 novel coronavirus "
                                      "in Wuhan, China. Lancet. 2020;395:497-506.")
                self.assertLess(time.monotonic() - started, 0.5)
                self.assertEqual((ref.title, ref.first_author, ref.year), (
                    "Clinical features of patients infected with 2019 novel coronavirus in Wuhan, China", "Huang", 2020))


class OtherIdsTest(unittest.TestCase):
    def test_pubmed_ids_and_acl_anthology(self):
        ref = parse_reference("Polack FP, et al. Safety and efficacy. N Engl J Med. 2020;383(27):2603-15. "
                              "PMID: 33301246; PMCID: PMC7745181.")
        self.assertEqual(ref.other_ids, ["pmid:33301246", "pmcid:PMC7745181"])
        ref = parse_reference("Devlin, J. et al. BERT. In NAACL, 2019. https://aclanthology.org/N19-1423/")
        self.assertEqual(ref.other_ids, ["doi:10.18653/v1/N19-1423"])


class ArxivIdTest(unittest.TestCase):
    def test_written_in_several_ways(self):
        for text in ("arXiv:2309.02427.", "arXiv: 2309.02427v3", "https://arxiv.org/abs/2309.02427v2",
                     "DOI: 10.48550/arXiv.2309.02427.", "arxiv.org/pdf/2309.02427"):
            with self.subTest(text=text):
                self.assertEqual(parse_reference("Sumers, T. (2023). Cognitive architectures. " + text).arxiv_id,
                                 "2309.02427")

    def test_old_style_and_none(self):
        self.assertEqual(parse_reference("Maldacena, J. (1997). The large N limit. arXiv:hep-th/9711200.").arxiv_id,
                         "hep-th/9711200")
        self.assertIsNone(parse_reference("He, K. (2016). Deep residual learning. CVPR, 770–778.").arxiv_id)


class DoiTest(unittest.TestCase):
    def test_doi_link_without_the_final_stop(self):
        ref = parse_reference("Piwowar, H. A., Day, R. S., & Fridsma, D. B. (2007). Sharing detailed research data is "
                              "associated with increased citation rate. PLoS ONE, 2(3), e308. "
                              "https://doi.org/10.1371/journal.pone.0000308.")
        self.assertEqual(ref.doi, "10.1371/journal.pone.0000308")
        self.assertEqual(ref.year, 2007)

    def test_parentheses_belong_to_the_doi_only_when_they_pair_up(self):
        self.assertEqual(extract_doi("Lancet, 395. doi:10.1016/S0140-6736(20)30183-5"), "10.1016/S0140-6736(20)30183-5")
        self.assertEqual(extract_doi("(NAACL version: 10.18653/v1/N19-1423)."), "10.18653/v1/N19-1423")

    def test_no_doi(self):
        self.assertIsNone(parse_reference("Vaswani, A. (2017). Attention is all you need. arXiv:1706.03762.").doi)


class SimilarityTest(unittest.TestCase):
    def test_title_similarity(self):
        self.assertEqual(title_similarity("Attention Is All You Need", "attention is all you need."), 1.0)
        self.assertLess(title_similarity("Attention is all you need", "Deep residual learning for image recognition"), 0.5)
        self.assertLess(title_similarity("Attention is all you need for graph reasoning", "Attention is all you need"), 0.75)

    def test_partial_similarity(self):
        text = "K. He et al. Deep residual learning for image recognition. CVPR 2016"
        self.assertGreater(partial_similarity("Deep residual learning for image recognition", text), 0.95)
        self.assertEqual(partial_similarity("Deep learning", text), 0.0)


if __name__ == "__main__":
    unittest.main()


class JoinWrappedTest(unittest.TestCase):
    """References pasted from a PDF or a word processor, wrapped onto several lines."""

    def test_numbered_list(self):
        lines = ["[1] Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A. N., Kaiser, Ł., &",
                 "Polosukhin, I. (2017). Attention is all you need. Advances in Neural Information Processing",
                 "Systems, 30.",
                 "[2] He, K., Zhang, X., Ren, S., & Sun, J. (2016). Deep residual learning for image recognition.",
                 "In Proceedings of CVPR (pp. 770–778)."]
        refs = join_wrapped(lines)
        self.assertEqual(len(refs), 2)
        self.assertEqual(parse_reference(refs[0]).title, "Attention is all you need")
        self.assertTrue(refs[0].endswith("Information Processing Systems, 30."))
        self.assertTrue(refs[1].endswith("(pp. 770–778)."))

    def test_unnumbered_list_with_a_doi_on_its_own_line(self):
        lines = ["Roediger, H. L., & Karpicke, J. D. (2006). Test-enhanced learning: Taking memory tests improves",
                 "long-term retention. Psychological Science, 17(3), 249–255.",
                 "Butler, A. C. (2010). Repeated testing produces superior transfer of learning relative to",
                 "repeated studying. Journal of Experimental Psychology: Learning, Memory, and Cognition,",
                 "36(5), 1118–1133.",
                 "https://doi.org/10.1037/a0019902"]
        refs = join_wrapped(lines)
        self.assertEqual(len(refs), 2)
        self.assertIn("improves long-term retention", refs[0])
        self.assertEqual(extract_doi(refs[1]), "10.1037/a0019902")

    def test_a_wrap_right_after_the_title(self):
        refs = join_wrapped(["Karpicke, J. D., & Blunt, J. R. (2011). Retrieval practice produces more learning.",
                             "Science, 331(6018), 772–775."])
        self.assertEqual(len(refs), 1)

    def test_a_doi_cut_by_the_line_break(self):
        refs = join_wrapped(["Eerkes-Medrano, D. (2015). Microplastics in freshwater systems. Water Research, 75,",
                             "63–82. https://doi.org/10.1016/j.",
                             "watres.2015.02.012"])
        self.assertEqual(len(refs), 1)
        self.assertEqual(extract_doi(refs[0]), "10.1016/j.watres.2015.02.012")

    def test_complete_lines_stay_apart(self):
        lines = ["Vaswani, A., & Polosukhin, I. (2017). Attention is all you need. NeurIPS, 30",
                 "[2] K. He, X. Zhang, S. Ren, and J. Sun, “Deep residual learning,” in Proc. CVPR, 2016.",
                 "Hinton, G., & Shazeer, N. (2017). Attention is all you need. NeurIPS, 30.",
                 "van der Maaten, L., & Hinton, G. (2008). Visualizing data using t-SNE. JMLR, 9, 2579–2605.",
                 "",
                 "Ioffe, S. Batch normalization (n.d.)."]
        self.assertEqual(join_wrapped(lines), [line for line in lines if line])

    def test_a_group_author_starts_a_reference(self):
        lines = ["Smith, J. (2019). A study of children's asthma. Journal of Asthma, 1, 1–2.",
                 "World Health Organization. (2020). Global report on asthma. WHO.",
                 "Organisation for Economic Co-operation and Development. (2018). Education at a glance. OECD."]
        self.assertEqual(join_wrapped(lines), lines)

    def test_a_line_that_opens_with_the_year_carries_on(self):
        refs = join_wrapped(["Vaswani, A., Shazeer, N., Parmar, N., Uszkoreit, J., Jones, L., Gomez, A. N.,",
                             "Kaiser, Ł., Polosukhin, I.",
                             "(2017). Attention is all you need. Advances in Neural Information Processing Systems, 30."])
        self.assertEqual(len(refs), 1)

    def test_chinese_reference_wrapped(self):
        refs = join_wrapped(["[1] 周志华. 机器学习[M]. 北京:",
                             "清华大学出版社, 2016."])
        self.assertEqual(len(refs), 1)

    def test_a_long_author_list_pushes_the_year_down(self):
        refs = join_wrapped(["Kingma, D. P., & Ba, J. (2015). Adam: A method for stochastic optimization. In ICLR.",
                             "Wadden, D., Lin, S., Lo, K., Wang, L. L., van Zuylen, M.,",
                             "Cohan, A., & Hajishirzi, H. (2020). Fact or fiction: Verifying scientific claims."])
        self.assertEqual(len(refs), 2)

    def test_full_names_first(self):
        refs = join_wrapped(["He, K., & Sun, J. (2016). Deep residual learning. In Proc. CVPR (pp. 770–778).",
                             "Ashish Vaswani, Noam Shazeer, Niki Parmar, Jakob Uszkoreit, Llion Jones,",
                             "Aidan N. Gomez, Łukasz Kaiser, and Illia Polosukhin. 2017. Attention is all you need."])
        self.assertEqual(len(refs), 2)
        self.assertTrue(refs[1].startswith("Ashish Vaswani"))

    def test_every_test_reference_list_survives_wrapping(self):
        import json
        import textwrap
        from pathlib import Path

        from citefix.review import split_passage
        data = Path(__file__).resolve().parents[1] / "eval" / "data"
        lists = [split_passage(p["text"])[1] for name in ("llm_passages.json", "oa_passages.json")
                 for p in json.loads((data / name).read_text(encoding="utf-8"))["passages"]]
        lists.append([json.loads(line)["reference"] for line in
                      (data / "existence_sample.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()])
        for width in (40, 75, 110):
            for refs in lists:
                lines = [w for r in refs for w in textwrap.wrap(r, width, break_long_words=False, break_on_hyphens=False)]
                self.assertEqual(join_wrapped(lines), refs, f"width {width}")


class PlausibleAbstractTest(unittest.TestCase):
    """Indexes sometimes hold something else in a paper's abstract field."""

    ATTENTION = ("We propose a new simple network architecture, the Transformer, based solely on attention mechanisms, "
                 "dispensing with recurrence and convolutions entirely. Experiments on two machine translation tasks "
                 "show these models to be superior in quality.")

    def test_a_real_abstract(self):
        self.assertTrue(plausible_abstract("Attention Is All You Need", self.ATTENTION))

    def test_a_real_abstract_that_links_to_its_code(self):
        text = self.ATTENTION + " Code and trained models are released at https://github.com/example/transformer."
        self.assertTrue(plausible_abstract("Attention Is All You Need", text))

    def test_a_software_readme(self):
        text = ("DiffuCpG. In this repository we deposit the code used to build the diffusion models with example "
                "datasets for methylation imputation. Docker usage: install Docker from the link below; a machine "
                "with 16 GB of memory is recommended.")
        self.assertFalse(plausible_abstract("Denoising Diffusion Probabilistic Models", text))

    def test_acknowledgments(self):
        text = ("We thank two referees for help at various stages of this work, which was originally supported by a "
                "study commission and has been revised substantially for this survey of the evidence.")
        self.assertFalse(plausible_abstract("The Effect of the Minimum Wage on Employment and Unemployment", text))

    def test_publication_details(self):
        text = ("Minimum Wages and Employment: A Case Study of the Fast-Food Industry in New Jersey and Pennsylvania: "
                "Reply by David Card and Alan B. Krueger. Published in volume 90, issue 5, pages 1397-1420 of "
                "American Economic Review, December 2000")
        self.assertFalse(plausible_abstract("Minimum Wages and Employment: Reply", text))

    def test_an_abstract_about_installing_things(self):
        text = ("We studied the installation and usage of rooftop solar panels in 300 households and found that "
                "installation costs, not usage habits, explained most of the variation in adoption.")
        self.assertTrue(plausible_abstract("Rooftop solar adoption in households", text))

    def test_an_abstract_with_a_funding_note(self):
        text = ("Our results are supported by a randomized trial of 139 patients with obesity, in which weight loss "
                "did not differ between groups after 12 months. (Funded by the National Key Research Project.)")
        self.assertTrue(plausible_abstract("Time-restricted eating for weight loss", text))

    def test_text_about_something_else(self):
        self.assertFalse(plausible_abstract("Deep Residual Learning for Image Recognition", self.ATTENTION))

    def test_too_short(self):
        self.assertFalse(plausible_abstract("Attention Is All You Need", "Attention matters a great deal."))

    def test_a_title_in_chinese_skips_the_shared_word_check(self):
        self.assertTrue(plausible_abstract("机器学习", self.ATTENTION))

    def test_an_ieee_author_list_broken_after_an_initial(self):
        refs = join_wrapped(["[1] D. K. Duvenaud, D. Maclaurin, J.",
                             "Iparraguirre, R. Gomez-Bombarelli, and R. P. Adams, \"Convolutional networks on graphs,\"",
                             "in Advances in Neural Information Processing Systems 28, 2015, pp. 2224-2232.",
                             "[2] S. Kearnes and P. Riley, \"Molecular graph convolutions,\" J. Comput.-Aided Mol. Des., 2016."])
        self.assertEqual(len(refs), 2)
