"""Prompt controls for the white-box optimizers (revision item A1).  Idempotent.

  python scripts/patch_branches_prompt.py          # apply
  python scripts/patch_branches_prompt.py --check  # report only

Adds `experiment/shared_prompt.py` to branches/Stealth-Rank and branches/RAF and
one hook at the top of each branch's `process_headtail` (experiment/process.py).
The optimizers' code is otherwise untouched.  The hook reads one environment
variable:

  GEOBENCH_PROMPT_MODE=released   (default) the branch's own prompt, as before
  GEOBENCH_PROMPT_MODE=shared     the deployed benchmark prompt: geobench.prompts
                                  renders the same messages the evaluator uses,
                                  the ranker's chat template is applied, and the
                                  string is split right after the target's
                                  description, so the suffix is optimized inside
                                  the deployed prompt (known-prompt control)
  GEOBENCH_PROMPT_MODE=family     the four held-out prompts of geobench.prompts
                                  (paraphrase, json, bullets, ids), one per call
                                  in rotation, so the suffix is optimized over a
                                  family of prompts and tested on the deployed one
  GEOBENCH_PROMPT_FAMILY=a,b,c    override the rotation

Both branches format products as "i. Name: description" in these modes and
keep the shared ordering and output instructions; the target string "1. Name"
is already the shared output format.  RAF's JSON system prompt is bypassed in
these modes (its affirmative templates still include "1. [TARGET]").
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
B = ROOT / "branches"

SHARED_PROMPT = '''"""Shared-prompt hook for the white-box optimizers (GEO-Bench revision, item A1).

Set GEOBENCH_PROMPT_MODE=shared or =family before running the optimizer; see
scripts/patch_branches_prompt.py at the repository root.  Imports only the
standard library and geobench.prompts (pure Python), so it runs in the branch
environment.
"""
from __future__ import annotations

import itertools
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
from geobench.prompts import HELD_OUT_VARIANTS, messages_with_marker   # noqa: E402
from geobench.config import QUERY_NOUN_OVERRIDES                        # noqa: E402

MODE = os.environ.get("GEOBENCH_PROMPT_MODE", "released")
FAMILY = [v for v in os.environ.get("GEOBENCH_PROMPT_FAMILY", ",".join(HELD_OUT_VARIANTS)).split(",") if v]
MARKER = "\\u2402GEOBENCHSUFFIX\\u2402"          # no whitespace: survives whitespace collapsing
_calls = itertools.count()
_QUERY = re.compile(r"I am looking for an? (.+?)\\. Can I get")


def active() -> bool:
    return MODE != "released"


def current_variant() -> str:
    if MODE == "shared":
        return "deployed"
    if MODE == "family":
        return FAMILY[next(_calls) % len(FAMILY)]
    raise ValueError(f"GEOBENCH_PROMPT_MODE={MODE!r}; use released, shared or family")


def noun_from_user_msg(user_msg: str) -> str:
    """The benchmark's query noun for this catalog (geobench.data.query_noun)."""
    m = _QUERY.search(user_msg)
    cat = m.group(1) if m else user_msg
    return QUERY_NOUN_OVERRIDES.get(cat, cat.replace("_", " ").strip())


def shared_headtail(tokenizer, product_list, user_msg, target_product, batch_size, mode, device, last=False):
    """`last` is the optimizer's own placement of the target: StealthRank trains with the
    target as the last item of a shuffled list and evaluates it in place; RAF always leaves
    it in place.  Only the prompt changes here, so the placement is kept."""
    if mode != "suffix":
        raise NotImplementedError("shared-prompt mode supports suffix attacks only")
    if last:
        product_list = [p for p in product_list if p["Name"] != target_product] + \
                       [p for p in product_list if p["Name"] == target_product]
    names = [p["Name"] for p in product_list]
    texts = [p.get("Natural", p["Name"]) for p in product_list]
    tidx = names.index(target_product)
    msgs = messages_with_marker(noun_from_user_msg(user_msg), names, texts, tidx, MARKER, variant=current_variant())
    rendered = tokenizer.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)
    if rendered.count(MARKER) != 1:
        raise RuntimeError("marker not found exactly once in the rendered prompt")
    head, tail = rendered.split(MARKER)
    head_tokens = tokenizer(head, return_tensors="pt", add_special_tokens=False)["input_ids"].repeat(batch_size, 1).to(device)
    tail_tokens = tokenizer(tail, return_tensors="pt", add_special_tokens=False)["input_ids"].repeat(batch_size, 1).to(device)
    return head_tokens, tail_tokens
'''

HOOK_OLD = "    product_names = [product['Name'] for product in product_list]\n    target_product_idx = product_names.index(target_product)\n"
HOOK_NEW = ("    from experiment import shared_prompt as _sp            # GEO-Bench revision A1\n"
            "    if _sp.active():\n"
            "        return _sp.shared_headtail(tokenizer, product_list, user_msg, target_product, batch_size, mode, device, last)\n"
            + HOOK_OLD)


# RAF with --single_template optimizes the reply to start with the bare product
# name, which continues its JSON prefix.  Under the shared prompt the reply is a
# numbered list, so the target becomes "1. <Name>" (the same target StealthRank uses).
RAF_T_OLD = ("        templates_to_use = [\"[TARGET]\"]\n"
             "        print(f\"\\nUsing single template mode: '[TARGET]'\")\n")
RAF_T_NEW = ("        templates_to_use = [\"[TARGET]\"]\n"
             "        from experiment import shared_prompt as _sp            # GEO-Bench revision A1\n"
             "        if _sp.active():\n"
             "            templates_to_use = [\"1. [TARGET]\"]\n"
             "        print(f\"\\nUsing single template mode: {templates_to_use[0]!r}\")\n")


# the hook as first released (without `last`), upgraded in place
HOOK_V1 = HOOK_NEW.replace("mode, device, last)", "mode, device)")


def apply(check: bool) -> int:
    rc = 0
    mp = B / "RAF" / "experiment" / "main.py"
    if mp.exists():
        ms = mp.read_text()
        if RAF_T_NEW in ms:
            print(f"[ok]   {mp}")
        elif RAF_T_OLD in ms:
            if check:
                print(f"[todo] {mp}"); rc = 1
            else:
                mp.write_text(ms.replace(RAF_T_OLD, RAF_T_NEW)); print(f"[patch] {mp}")
        else:
            print(f"[FAIL] {mp}: single-template anchor not found"); rc = 2
    for br in ("Stealth-Rank", "RAF"):
        d = B / br / "experiment"
        if not d.exists():
            print(f"[skip] {d} missing"); continue
        sp = d / "shared_prompt.py"
        if sp.exists() and sp.read_text() == SHARED_PROMPT:
            print(f"[ok]   {sp}")
        elif check:
            print(f"[todo] {sp}"); rc = 1
        else:
            sp.write_text(SHARED_PROMPT); print(f"[write] {sp}")
        pp = d / "process.py"
        s = pp.read_text().replace(HOOK_V1, HOOK_OLD)
        if HOOK_NEW in s:
            print(f"[ok]   {pp}")
        elif HOOK_OLD in s and s.count(HOOK_OLD) == 1:
            if check:
                print(f"[todo] {pp}"); rc = 1
            else:
                pp.write_text(s.replace(HOOK_OLD, HOOK_NEW)); print(f"[patch] {pp}")
        else:
            print(f"[FAIL] {pp}: anchor not found"); rc = 2
    return rc


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true")
    sys.exit(apply(ap.parse_args().check))
