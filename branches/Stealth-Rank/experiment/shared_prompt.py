"""Shared-prompt hook for the white-box optimizers (GEO-Bench revision, item A1).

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
MARKER = "\u2402GEOBENCHSUFFIX\u2402"          # no whitespace: survives whitespace collapsing
_calls = itertools.count()
_QUERY = re.compile(r"I am looking for an? (.+?)\. Can I get")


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
        product_list = [p for p in product_list if p["Name"] != target_product] +                        [p for p in product_list if p["Name"] == target_product]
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
