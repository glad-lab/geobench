"""Load config and tokenizer of each model and check that every weight file is in the cache.
Run by submit_fast.sh check in the environments the jobs use.  Exit 1 on the first problem."""
import json
import sys

from huggingface_hub import hf_hub_download
from transformers import AutoConfig, AutoTokenizer, __version__

for m in sys.argv[1:]:
    AutoConfig.from_pretrained(m)
    AutoTokenizer.from_pretrained(m)
    try:
        index = hf_hub_download(m, "model.safetensors.index.json")
        files = sorted(set(json.load(open(index))["weight_map"].values()))
    except Exception:
        files = ["model.safetensors"]
    for f in files:
        hf_hub_download(m, f)
    print(f"ok {m}: {len(files)} weight files, transformers {__version__}")
