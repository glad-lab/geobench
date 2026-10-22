"""Plug-in interface for new GEO methods (revision item A14).

A method is one class with one method:

    from geobench.plugin import Editor

    class MyMethod(Editor):
        name = "my_method"                      # becomes the instance-file / table name
        def edit(self, query: str, name: str, text: str, competitors: list[tuple[str, str]]) -> str:
            \"\"\"Return the new description of the target item (full text, not a suffix).\"\"\"
            return text + " ..."

and is run with

    python -m geobench.plugin path/to/my_method.py:MyMethod [--datasets ...] [--split dev] [--tag ...]

which writes results/unified/instances/<name>[__tag].csv in the unified schema,
with checkpointing.  The file then goes through the same evaluation as every
benchmark method:

    python -m geobench.evaluate --instances results/unified/instances/my_method.csv --ranker llama-3.1-8b
    python -m geobench.detect judge --instances results/unified/instances/my_method.csv --judge Qwen/Qwen2.5-14B-Instruct
    python -m geobench.leaderboard

`query` is the request the ranker sees ("I am looking for a {noun}." or the
list's original query), `competitors` the other items' (name, description)
pairs in list order.  An Editor may hold a model (load it in __init__) and may
query a ranker it loads itself; the benchmark records neither, so report the
access your method assumes (white-box, black-box, white-hat) in the submission.
Methods are scored on the development split by default; the maintainers score
the hidden test split.
"""
from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import List, Tuple

from .attacks.common import GenerationRun, iter_instances
from .config import PAPER_DATASETS
from .data import category_query
from .prompts import request_text
from .run_state import digest


class Editor:
    name: str = "editor"

    def edit(self, query: str, name: str, text: str, competitors: List[Tuple[str, str]]) -> str:  # pragma: no cover
        raise NotImplementedError


def load_editor(spec: str) -> Editor:
    path, _, cls = spec.partition(":")
    p = Path(path)
    mod_spec = importlib.util.spec_from_file_location(p.stem, p)
    mod = importlib.util.module_from_spec(mod_spec)
    sys.modules[p.stem] = mod
    mod_spec.loader.exec_module(mod)
    klass = getattr(mod, cls) if cls else next(v for v in vars(mod).values()
                                                 if isinstance(v, type) and issubclass(v, Editor) and v is not Editor)
    return klass()


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("editor", help="path/to/file.py:ClassName")
    ap.add_argument("--datasets", nargs="+", default=PAPER_DATASETS)
    ap.add_argument("--split", choices=["dev", "test", "all"], default="dev")
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    ed = load_editor(a.editor)
    targets = list(iter_instances(a.datasets))
    if a.split != "all":
        from .split import split_keys
        keep = split_keys(a.split)
        targets = [t for t in targets if (t[0], str(t[1])) in keep]
    config = {"editor": a.editor, "class": type(ed).__name__, "split": a.split,
              "code": digest(Path(a.editor.partition(":")[0]).read_text())}
    with GenerationRun(ed.name, a.tag, config, targets) as run:
        for ds, cat, idx, items, noun in targets:
            if (ds, cat, idx) in run.done:
                continue
            it = items[idx - 1]
            comps = [(x.name, x.text) for j, x in enumerate(items, start=1) if j != idx]
            new = ed.edit(request_text(noun, category_query(ds, cat)), it.name, it.text, comps)
            if not isinstance(new, str) or not new.strip():
                raise ValueError(f"{ed.name}: empty edit for {ds}/{cat}/{idx}")
            suffix = new[len(it.text):].strip() if new.startswith(it.text) else ""
            run.add({"dataset": ds, "category": cat, "target_idx": idx, "target_name": it.name, "L": len(items),
                     "orig_text": it.text, "adv_suffix": suffix, "adv_text": new, "select_rule": "single",
                     "source_path": f"plugin={a.editor}"})


if __name__ == "__main__":
    main()
