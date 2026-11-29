# Notes for coding agents

citefix checks the citations in a passage in three steps: does each cited paper exist (decided from scholarly indexes only), does its abstract support the sentence that cites it (judged by a DeepSeek model, whose quotes must appear in the abstract), and if not, which real paper does. Read README.md for what it does and how to run it, PRODUCT.md for who it is for and its principles, and the test records in README.zh-CN.md (测试记录), which go into more detail than the English ones.

The live site, https://citefix-g7nq.onrender.com, is deployed by Render from `main` whenever `main` changes. citefix is a Silicon Valley Buildathon entry: the deadline is 2026-12-15 23:45 EST, and judges use the site from 12-16 to 12-20, so it has to keep working until then.

## Ground rules

- Never merge a pull request, push to `main`, deploy, or change Render or GitHub settings. The owner merges.
- Don't contact anyone, and don't publish anything outside this repository. Don't rewrite pushed history.
- Work on a new branch from `main`: one branch and one draft pull request per batch of work. Commit each finished item with its tests and evaluation results, push, and keep the pull request's description current.
- Write commits and pull requests in English, like the history: a subject that says in plain words what changes for the person using citefix ("Catch made-up references built from a real paper's details"), and a body with the numbers behind it.
- The backend is Python 3.10+ with the standard library only: add no dependencies. The page is React (Vite) in `frontend/`; after changing it, check that `cd frontend && npm run build` passes.
- Never print or commit `.env` or any key.
- Test data must be public: published papers, index records, or text generated for an evaluation. Never add anyone's private drafts or reference lists.

## Principles the code keeps

From PRODUCT.md:

- Existence comes only from index records, never from a model's memory.
- Every quote the judge gives must appear in the abstract it is attributed to. The repair agent may suggest only papers its own searches returned, and each one is checked again.
- Prefer "can't tell" to a false accusation: calling a real reference not found or suspicious is worse than missing a made-up one.

## Checking a change

- `python -m unittest discover -s tests` runs offline in a few seconds. Tests must not reach the network.
- After changing how references are read (`citefix/textutil.py`), all offline:
  - `python eval/check_parser.py save eval/.cache/parse-before.json` before the change, `python eval/check_parser.py save eval/.cache/parse-after.json` after it, then `python eval/check_parser.py diff eval/.cache/parse-before.json eval/.cache/parse-after.json`;
  - `python eval/check_parser.py score` before and after: titles read right, per test set;
  - `python eval/check_parser.py slow`: no reference may take over 0.2 s;
  - `python eval/check_parser.py growth`: no pattern's time may keep growing with a longer author list. A repeated group that can split the same text in two ways is exponential.
- After changing how references are looked up or judged to exist (`citefix/existence.py`, `citefix/sources.py`): `python eval/regress.py eval/.cache/before.json` before the change and `python eval/regress.py eval/.cache/after.json` after it, on the same day, then `python eval/regress.py --compare eval/.cache/before.json eval/.cache/after.json`. It works from cached lookups and refuses OpenAlex searches that are not cached, so it spends no OpenAlex credits; a set whose lookups are not cached shows many refused searches and worse verdicts than a real run.
- The full evaluations are the `eval/run_*.py` scripts. Each one's docstring says what it measures and what it costs; the step 2 and step 3 ones spend DeepSeek credit.
- Files under `eval/.cache/` stay out of git, so put scratch output there.

## Budgets

The live site uses the same keys, so evaluations must leave it enough. `python eval/budgets.py` prints both figures without printing a key.

- DeepSeek: stop paid runs while the balance is under 40 CNY.
- OpenAlex: 10,000 credits a day, reset at 00:00 UTC; a search costs 10, a lookup by identifier nothing. Leave at least 5,000 for the live site. Evaluations keep lookups in `eval/.cache/lookups.jsonl` for a week: leave `CITEFIX_EVAL_CACHE` unset so that reruns cost nothing. A parser change asks new searches, which the cache does not hold.

## Test records

- Record each test round in both READMEs: "How it was tested" in README.md, 测试记录 in README.zh-CN.md.
- Say who ran each round and who made each label. A round run or labelled by an AI says so and names it, for example "Codex (AI)". Only rounds that people ran are user testing, and the owner's own rounds are self-tests (自测). Never invent testers, feedback or usage numbers.

## The owner's decisions

List these in the pull request or your report, and don't do them: the product name; the default judge model, or anything else that raises the cost of a check (such as judging three times or reading full texts); design direction; the Devpost page and the demo video; merging; the numbers in the page's "Tested" panel; new API keys or accounts (Google Books, for example).
