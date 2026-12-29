"""Search index over the MoH price list: word/prefix lookup plus local embeddings.

* **Words** (always available, fast enough for suggestions while typing): every
  typed word must start, or be, a word of the service's search text.
* **Meaning** (``intfloat/multilingual-e5-small``, run locally): cosine
  similarity between the query and each service. The vectors are cached on disk
  under ``services_guide/data/cache/`` (not committed).

The model is never downloaded while the application runs. Fetch it and build
the cache once::

    python -m services_guide.moh_index

Until the model is loaded, or when it is not there, search uses words only.
``RAFIQ_RAG_SEMANTIC=0`` turns the embeddings off. Queries are never logged or
stored.
"""
from __future__ import annotations

import bisect
import hashlib
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from services_guide import moh_catalog, search_tool
from services_guide.moh_catalog import MohTable

MODEL_NAME = "intfloat/multilingual-e5-small"
_MODEL_FILES = ["config.json", "model.safetensors", "tokenizer.json", "tokenizer_config.json",
                "special_tokens_map.json"]
CACHE_ENV = "RAFIQ_RAG_CACHE"
SEMANTIC_ENV = "RAFIQ_RAG_SEMANTIC"
MIN_PREFIX = 3   # shorter typed words must be whole words ("CT" is not the start of "CTA")

log = logging.getLogger(__name__)


def cache_dir() -> Path:
    return Path(os.environ.get(CACHE_ENV) or moh_catalog.DATA_DIR / "cache")


# --------------------------------------------------------------------------
# Search text
# --------------------------------------------------------------------------
def curated_words(catalog: search_tool.Catalog) -> dict[str, list[str]]:
    """MoH code -> the manual names, keywords and search aliases of that curated service."""
    words: dict[str, list[str]] = {}
    for service in catalog.services:
        extra = [t.phrase.text for t in service.terms]
        extra += [word for _, word in search_tool.SEARCH_ALIASES.get(service.service_id, ())]
        for code in service.codes:
            if code["authority"] == "MOH":
                words.setdefault(code["code"], []).extend(extra)
    return words


def search_text(service: moh_catalog.MohService, extra: Sequence[str] = ()) -> str:
    parts = [service.name["he"], service.name["en"], service.name["ar"], *extra]
    return " | ".join(dict.fromkeys(parts))


# --------------------------------------------------------------------------
# Words
# --------------------------------------------------------------------------
class LexicalIndex:
    def __init__(self, texts: Sequence[str]):
        postings: dict[str, set[int]] = {}
        for index, text in enumerate(texts):
            for token in search_tool.tokenize(text):
                for form in search_tool._variants(token):
                    postings.setdefault(form, set()).add(index)
        self._postings = postings
        self._words = sorted(postings)

    def _word(self, variants: frozenset[str]) -> dict[int, float]:
        """Services holding one typed word: 1.0 for the whole word, 0.8 for its start."""
        found: dict[int, float] = {}
        for form in variants:
            if len(form) >= MIN_PREFIX and not form.isdigit():
                position = bisect.bisect_left(self._words, form)
                while position < len(self._words) and self._words[position].startswith(form):
                    for index in self._postings[self._words[position]]:
                        found.setdefault(index, 0.8)
                    position += 1
        for form in variants:
            for index in self._postings.get(form, ()):
                found[index] = 1.0
        return found

    def lookup(self, typed: Sequence[frozenset[str]]) -> dict[int, float]:
        """Services that hold **every** typed word, with the mean quality of the match."""
        total: dict[int, float] | None = None
        for variants in typed:
            found = self._word(variants)
            total = found if total is None else {i: total[i] + q for i, q in found.items() if i in total}
            if not total:
                return {}
        return {i: q / len(typed) for i, q in (total or {}).items()}


# --------------------------------------------------------------------------
# Meaning
# --------------------------------------------------------------------------
class E5Embedder:
    """Mean-pooled, normalized e5 vectors on the CPU, from the local model cache only."""

    name = MODEL_NAME

    def __init__(self) -> None:
        import torch
        from huggingface_hub import snapshot_download
        from transformers import AutoModel, AutoTokenizer

        path = snapshot_download(MODEL_NAME, allow_patterns=_MODEL_FILES, local_files_only=True)
        self._torch = torch
        self._tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True)
        self._model = AutoModel.from_pretrained(path, local_files_only=True).eval()

    def encode(self, texts: Sequence[str]) -> np.ndarray:
        torch = self._torch
        out = []
        for start in range(0, len(texts), 32):
            batch = self._tokenizer(list(texts[start:start + 32]), padding=True, truncation=True,
                                    max_length=512, return_tensors="pt")
            with torch.inference_mode():
                hidden = self._model(**batch).last_hidden_state
            mask = batch["attention_mask"].unsqueeze(-1).to(hidden.dtype)
            pooled = (hidden * mask).sum(1) / mask.sum(1).clamp(min=1)
            out.append(torch.nn.functional.normalize(pooled, dim=1).numpy().astype(np.float32))
        return np.concatenate(out)


def passage_vectors(embedder: Any, texts: Sequence[str], directory: Path) -> np.ndarray:
    """Vectors of all services, from the disk cache when the model and texts are unchanged."""
    passages = [f"passage: {text}" for text in texts]
    key = hashlib.sha256("\x00".join([embedder.name, *passages]).encode("utf-8")).hexdigest()[:24]
    path = directory / f"passages-{key}.npz"
    try:
        with np.load(path, allow_pickle=False) as stored:
            vectors = stored["vectors"]
        if vectors.ndim == 2 and len(vectors) == len(passages):
            return vectors
    except (OSError, ValueError, KeyError):
        pass
    vectors = embedder.encode(passages)
    try:
        directory.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, suffix=".tmp")
        with os.fdopen(fd, "wb") as handle:
            np.savez_compressed(handle, vectors=vectors)
        os.replace(tmp, path)
    except OSError:
        log.warning("the embedding cache could not be written; it will be rebuilt next time")
    return vectors


class MohIndex:
    """One loaded price list with its word index and, when ready, its vectors."""

    def __init__(self, table: MohTable, catalog: search_tool.Catalog, *, embedder: Any = None,
                 semantic: bool = True):
        extra = curated_words(catalog)
        self.table = table
        self.texts = [search_text(s, extra.get(s.code, ())) for s in table.services]
        self.position = {s.code: i for i, s in enumerate(table.services)}
        self.lexical = LexicalIndex(self.texts)
        self._embedder = embedder
        self._vectors: np.ndarray | None = None
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self.state = "idle" if semantic and os.environ.get(SEMANTIC_ENV, "1") != "0" else "off"

    def _load(self) -> None:
        try:
            embedder = self._embedder or E5Embedder()
            self._vectors = passage_vectors(embedder, self.texts, cache_dir())
            self._embedder = embedder
            self.state = "ready"
        except Exception as exc:  # no model or no torch: word search still works
            self.state = "unavailable"
            log.warning("semantic search is unavailable (%s); run: python -m services_guide.moh_index",
                        type(exc).__name__)

    def warm(self, *, wait: bool = False) -> None:
        """Start loading the model in the background (once). ``wait=True`` blocks until it is done."""
        with self._lock:
            if self.state == "idle":
                self.state = "loading"
                self._thread = threading.Thread(target=self._load, name="moh-index", daemon=True)
                self._thread.start()
        if wait and self._thread is not None:
            self._thread.join()

    def cached(self) -> bool:
        """The vectors are on disk, so loading takes seconds, not minutes."""
        return self.state != "off" and any(cache_dir().glob("passages-*.npz"))

    def similarities(self, query: str) -> np.ndarray | None:
        """Cosine similarity of every service to ``query``, or ``None`` while the vectors are not ready."""
        self.warm()
        if self.state != "ready":
            return None
        return self._vectors @ self._embedder.encode([f"query: {query}"])[0]


_instances: dict[int, MohIndex] = {}
_instances_lock = threading.Lock()


def default_index() -> MohIndex | None:
    """The index of the local price list, or ``None`` when there is no usable file."""
    table = moh_catalog.available_table()
    if table is None:
        return None
    with _instances_lock:
        index = _instances.get(id(table))
        if index is None:
            _instances.clear()
            index = _instances[id(table)] = MohIndex(table, search_tool.default_catalog())
    return index


def main() -> int:
    """Download the model (once) and build the vector cache."""
    from huggingface_hub import snapshot_download

    table = moh_catalog.default_table()
    if table is None:
        print("price list not found (services_guide/data/)", file=sys.stderr)
        return 1
    print(moh_catalog.report(table))
    snapshot_download(MODEL_NAME, allow_patterns=_MODEL_FILES)
    index = MohIndex(table, search_tool.default_catalog())
    index.state = "idle"
    index.warm(wait=True)
    print(f"semantic index: {index.state}, {len(index.texts)} services")
    return 0 if index.state == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
