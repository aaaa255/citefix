"""Print the OpenAlex credits left today and the DeepSeek balance, without printing any key.

    python eval/budgets.py

The OpenAlex figures come from the rate-limit headers of one small list query; the DeepSeek balance query is
free. Before an evaluation run: stop paid runs while the DeepSeek balance is under 40 CNY, and leave at least
5,000 of the day's OpenAlex credits to the live site (see AGENTS.md).
"""
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from citefix import llm  # noqa: E402  (importing citefix reads .env)

key = os.environ.get("OPENALEX_API_KEY")
print("OpenAlex key set:", bool(key))
url = "https://api.openalex.org/works?filter=publication_year:2020&per-page=1&select=id" + (f"&api_key={key}" if key else "")
try:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "citefix-eval/0.1"}),
                                timeout=30) as response:
        status, headers = response.status, response.headers
except urllib.error.HTTPError as error:  # 429 once the day's credits are spent
    status, headers = error.code, error.headers
except urllib.error.URLError as error:
    status, headers = f"unreachable ({error.reason})", {}
print("  HTTP", status)
for name, value in headers.items():
    if name.lower().startswith("x-ratelimit") or "credit" in name.lower() or "budget" in name.lower():
        print(f"  {name}: {value}")

found = llm.balance()
print("DeepSeek balance:", f"{found[0]:.2f} {found[1]}" if found else "not available (no key, or the request failed)")
