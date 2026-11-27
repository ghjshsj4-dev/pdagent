"""Hybrid RAG retrieval over knowledge/*.md for pdagent.

- Always runs exact BM25 keyword search (pure Python, zero dependencies).
- Optionally fuses semantic search from ChromaDB (via Reciprocal Rank Fusion)
  if `chromadb` is installed and `use_chroma=True`.
- Logs every retrieval's doc_ids into runs.jsonl via pdagent.state.append_event.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from pathlib import Path
from typing import Any

from pdagent.state import DEFAULT_STATE_DIR, append_event

DEFAULT_KNOWLEDGE_DIR = Path("knowledge")
_TOKEN_RE = re.compile(r"[a-z0-9_]+")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


class KnowledgeIndex:
    def __init__(
        self,
        knowledge_dir: Path = DEFAULT_KNOWLEDGE_DIR,
        use_chroma: bool = False,
    ) -> None:
        self.knowledge_dir = Path(knowledge_dir)
        self.docs: list[dict[str, str]] = []
        for path in sorted(self.knowledge_dir.glob("*.md")):
            text = path.read_text(encoding="utf-8")
            first_line = text.splitlines()[0].lstrip("# ").strip() if text else path.stem
            self.docs.append({
                "doc_id": path.stem,
                "title": first_line,
                "path": str(path),
                "text": text,
            })

        self._doc_tokens = [_tokenize(d["text"]) for d in self.docs]
        self._doc_freqs: Counter[str] = Counter()
        for tokens in self._doc_tokens:
            for term in set(tokens):
                self._doc_freqs[term] += 1
        self._avgdl = (
            sum(len(t) for t in self._doc_tokens) / len(self._doc_tokens)
            if self._doc_tokens
            else 1.0
        )

        self._chroma_collection = None
        if use_chroma and self.docs:
            try:
                import chromadb  # type: ignore

                client = chromadb.Client()
                col = client.get_or_create_collection(name="pdagent_knowledge")
                if col.count() == 0:
                    col.add(
                        ids=[d["doc_id"] for d in self.docs],
                        documents=[d["text"] for d in self.docs],
                    )
                self._chroma_collection = col
            except Exception:
                self._chroma_collection = None

    def _bm25_rank(self, query: str, k1: float = 1.5, b: float = 0.75) -> list[tuple[str, float]]:
        q_terms = _tokenize(query)
        n_docs = len(self.docs)
        if not q_terms or n_docs == 0:
            return []

        scored: list[tuple[str, float]] = []
        for doc, tokens in zip(self.docs, self._doc_tokens):
            tf_map = Counter(tokens)
            dl = len(tokens)
            score = 0.0
            for term in q_terms:
                tf = tf_map.get(term, 0)
                if tf == 0:
                    continue
                df = self._doc_freqs.get(term, 0)
                idf = math.log((n_docs - df + 0.5) / (df + 0.5) + 1.0)
                denom = tf + k1 * (1.0 - b + b * dl / self._avgdl)
                score += idf * (tf * (k1 + 1.0)) / denom
            if score > 0.0:
                scored.append((doc["doc_id"], score))

        scored.sort(key=lambda item: item[1], reverse=True)
        return scored

    def retrieve(
        self,
        query: str,
        top_k: int = 3,
        run_id: str | None = None,
        state_dir: Path = DEFAULT_STATE_DIR,
        log_event: bool = True,
    ) -> list[dict[str, Any]]:
        bm25_hits = self._bm25_rank(query)
        mode = "bm25"

        if self._chroma_collection is not None:
            mode = "hybrid_bm25_chroma"
            chroma_res = self._chroma_collection.query(
                query_texts=[query],
                n_results=min(top_k * 2, len(self.docs)),
            )
            chroma_ids = (chroma_res.get("ids") or [[]])[0]
            rrf: dict[str, float] = {}
            for rank, (doc_id, _) in enumerate(bm25_hits, start=1):
                rrf[doc_id] = rrf.get(doc_id, 0.0) + 1.0 / (60 + rank)
            for rank, doc_id in enumerate(chroma_ids, start=1):
                rrf[doc_id] = rrf.get(doc_id, 0.0) + 1.0 / (60 + rank)
            ordered_ids = [k for k, _ in sorted(rrf.items(), key=lambda x: x[1], reverse=True)]
        else:
            ordered_ids = [doc_id for doc_id, _ in bm25_hits]

        doc_map = {d["doc_id"]: d for d in self.docs}
        results = [doc_map[doc_id] for doc_id in ordered_ids[:top_k] if doc_id in doc_map]

        if log_event:
            append_event(
                "rag_retrieval",
                {
                    "run_id": run_id,
                    "query": query,
                    "mode": mode,
                    "doc_ids": [r["doc_id"] for r in results],
                },
                state_dir=state_dir,
            )
        return results
