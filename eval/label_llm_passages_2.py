"""Draft labels for eval/data/llm_passages_2.json, the second set of generated passages (IEEE, APA, GB/T 7714).

Labels by Claude (AI), made on 2026-11-25 before citefix was run on these passages; no person has reviewed them.
Seven citations are still PENDING: their cited abstracts could not be read that day, when the OpenAlex budget had
run out. To finish the set:

  1. Read each PENDING citation's cited abstract (OpenAlex, Crossref, PubMed or arXiv) and replace PENDING with the
     list of step 2 verdicts that count as right, as for the other citations. Label before running citefix on these
     passages, so that its verdicts cannot steer the labels.
  2. Whoever adds or changes labels adds their name to the "about" text below, for example
     "Labels by Claude (AI) and Codex (AI)".
  3. python eval/label_llm_passages_2.py
     writes the labels into the JSON; it refuses while any citation is PENDING.
  4. python eval/run_llm_passages.py --data eval/data/llm_passages_2.json
     runs citefix on the set (this spends DeepSeek credit).

Fields as in llm_passages.json, whose references also name the matched record ("record"); the runner does not read
that field.
"""
import json
import re
import sys
from pathlib import Path

PATH = Path(__file__).resolve().parent / "data" / "llm_passages_2.json"
S, P, U, I = "supported", "partially_supported", "not_supported", "insufficient_evidence"
PENDING = "PENDING"

LABELS = {
    "s2p01": {
        "references": [
            ("real", "NeurIPS 2015; the list writes R. Gómez-Bombarelli as \"R. Bombarell\"."),
            ("real", ""), ("real", "ICML 2017 (PMLR 70)."), ("real", ""), ("real", "NeurIPS 2019."),
        ],
        "citations": [
            ([S, P], "A convolutional network on graphs that generalizes circular fingerprints; the abstract says better, not comparable, predictive performance."),
            ([P, I], "Graph convolutions as a new paradigm that does not outperform all fingerprint methods; a drop-in replacement across benchmarks is not claimed."),
            ([S, P], "Existing models reformulated as Message Passing Neural Networks, with state-of-the-art results on a molecular property benchmark; edge features and set2set readouts are not mentioned."),
            ([P, I], "A graph convolutional model that matches or beats earlier ones on 35 datasets; directed bond messages, quantum properties and toxicity are not mentioned."),
            ([U], "About the equivalence of graph isomorphism testing and function approximation (Ring-GNN), not hierarchical pooling over atom clusters, which is DiffPool's idea."),
        ],
    },
    "s2p02": {
        "references": [
            ("real", ""), ("real", "A review in IEEE Access."), ("real", ""), ("real", "About remaining useful life, not state of charge."),
            ("fabricated", "No record of this title in Crossref or a web search; the authors are real (Chemali, Kollmeyer, Preindl, Emadi)."),
        ],
        "citations": [
            (PENDING, "The 2018 Journal of Power Sources paper; check whether its abstract says LSTM (their LSTM paper is a different one)."),
            (PENDING, "A review; check whether the abstract compares feedforward, convolutional and recurrent networks or favours GRUs."),
            ([P], "A self-supervised transformer, tested at varying ambient temperature and transferred to a new cell chemistry; aging is not mentioned."),
            (PENDING, "A remaining-useful-life paper cited for CNN-BiLSTM state-of-charge estimation."),
            (None, "The reference does not exist."),
        ],
    },
    "s2p03": {
        "references": [
            ("real_error", "The paper is McConnell et al. (2006), Environmental Health Perspectives 114(5), 766-772; the list gives 2002, 110(8), 807-812."),
            ("real", ""), ("real", "The indexes date it 2009, when it appeared online."), ("real", ""), ("real", ""),
        ],
        "citations": [
            ([P, S], "Living within 75 m of a major road raised the risk of lifetime and prevalent asthma; new-onset asthma was not studied."),
            ([P], "PM2.5 was associated with asthma incidence in an 8-year birth cohort; lung function growth was not measured."),
            ([S, P], "Exposure in utero and in the first year of life raised the risk of a later asthma diagnosis; heightened susceptibility windows are an interpretation."),
            ([S], "Particulate matter causes oxidative stress and airway inflammation, which may increase the prevalence of asthma."),
            ([I, P, U], "A meta-analysis linking traffic-related air pollution to asthma development; exposure below regulatory standards and asthmatic children are not in the abstract."),
        ],
    },
    "s2p04": {
        "references": [
            ("real", "The second and third authors are swapped (Zhang, Li, Peng)."),
            ("real", ""), ("real", ""), ("real", ""), ("real", ""),
        ],
        "citations": [
            (PENDING, "Check whether the abstract covers steady conditions; the paper is about noise and changing loads."),
            ([U], "A CNN for gearbox faults from statistical and spectral features; recurrent networks and LSTMs are not involved."),
            (PENDING, "Domain adaptation for fault diagnosis: check for varying loads or speeds."),
            (PENDING, "Attention for bearing fault diagnosis: check for impulse components and noise robustness."),
            (PENDING, "A review and roadmap: check for imbalanced or scarce labelled data."),
        ],
    },
}

ABOUT = ("A second set of literature-review paragraphs that deepseek-v4-pro wrote (thinking off), in IEEE, APA and "
         "GB/T 7714 styles. Each reference was looked up in Crossref and OpenAlex, and by a web search when no record "
         "turned up; each citation was judged against the cited paper's abstract. Labels by Claude (AI), made before "
         "citefix was run on these passages, and not yet reviewed by a person. Fields as in llm_passages.json.")


def sentence_with(body: str, number: int) -> str:
    for sentence in re.split(r"(?<=[.!?])\s+(?=[A-Z])", body):
        if f"[{number}]" in sentence:
            return sentence.strip()
    raise ValueError(number)


def main() -> int:
    pending = sum(accept == PENDING for p in LABELS.values() for accept, _ in p["citations"])
    if pending:
        print(f"{pending} citations are still PENDING; label them first.", file=sys.stderr)
        return 1
    data = json.loads(PATH.read_text(encoding="utf-8"))
    for passage in data["passages"]:
        labels = LABELS[passage["id"]]
        body = re.split(r"\s*\bReferences\s*\n", passage["text"])[0]
        passage["references"] = [{"n": n, "label": label, "note": note}
                                 for n, (label, note) in enumerate(labels["references"], 1)]
        passage["citations"] = [{"ref": n, "sentence": sentence_with(body, n), "accept": accept, "why": why}
                                for n, (accept, why) in enumerate(labels["citations"], 1)]
    data["about"] = ABOUT
    PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("labelled", sum(len(p["citations"]) for p in data["passages"]), "citations")
    return 0


if __name__ == "__main__":
    sys.exit(main())
