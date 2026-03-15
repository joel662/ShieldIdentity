"""
VaultVerify — Evidence Retrieval Engine
Given an audit question (e.g. CC6.1), returns ranked source excerpts
with document name, page, section, and a relevance confidence score.
"""

from __future__ import annotations
import json
from dataclasses import dataclass, asdict
from typing import Optional

import chromadb
from chromadb.config import Settings
from sentence_transformers import SentenceTransformer, CrossEncoder

# ── Config ────────────────────────────────────────────────────────────────────

CHROMA_DIR      = "./vaultverify_db"
COLLECTION      = "audit_docs"
EMBED_MODEL     = "all-MiniLM-L6-v2"
RERANK_MODEL    = "cross-encoder/ms-marco-MiniLM-L-6-v2"
TOP_K_RETRIEVE  = 20   # broad initial retrieval
TOP_K_RERANK    = 5    # how many to surface after re-ranking
MIN_CONFIDENCE  = 0.10  # drop anything below this threshold

# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class EvidenceResult:
    excerpt: str
    doc_name: str
    page: int
    section: str
    confidence: float          # 0.0 – 1.0 after sigmoid normalisation

    def to_proof_panel(self) -> dict:
        """Serialise to the shape expected by the VaultVerify UI."""
        return {
            "doc": self.doc_name,
            "page": self.page,
            "section": self.section,
            "excerpt": self.excerpt[:280],    # trim for display
            "confidence": round(self.confidence, 3),
        }

# ── Helpers ───────────────────────────────────────────────────────────────────

def _sigmoid(x: float) -> float:
    import math
    return 1.0 / (1.0 + math.exp(-x))


def _expand_query(question: str, control_id: Optional[str] = None) -> str:
    """
    Augment the raw question with control-specific terminology so the
    embedding captures audit-domain vocabulary.
    """
    expansions = {
        "CC6":  "logical access controls authentication authorization identity",
        "CC7":  "security monitoring incident detection SIEM alerting SOC",
        "CC8":  "change management deployment pipeline approval CAB",
        "CC9":  "vendor risk third-party supply chain assessment",
        "A1":   "availability redundancy failover RTO RPO disaster recovery",
        "PI1":  "processing integrity data accuracy completeness",
        "C1":   "confidentiality encryption data classification",
        "P":    "privacy personal data GDPR consent",
    }
    suffix = ""
    if control_id:
        for prefix, terms in expansions.items():
            if control_id.upper().startswith(prefix):
                suffix = f" {terms}"
                break
    return question + suffix

# ── Core retrieval ────────────────────────────────────────────────────────────

class EvidenceRetriever:
    def __init__(self):
        self._embedder  = SentenceTransformer(EMBED_MODEL)
        self._reranker  = CrossEncoder(RERANK_MODEL)
        client          = chromadb.PersistentClient(
            path=CHROMA_DIR,
            settings=Settings(anonymized_telemetry=False),
        )
        self._collection = client.get_or_create_collection(COLLECTION)

    def retrieve(
        self,
        question: str,
        control_id: Optional[str] = None,
        doc_filter: Optional[list[str]] = None,
        top_k: int = TOP_K_RERANK,
    ) -> list[EvidenceResult]:
        """
        Two-stage retrieval:
          1. Dense vector search (broad) via ChromaDB
          2. Cross-encoder re-ranking (precise) to surface best excerpts
        """
        expanded = _expand_query(question, control_id)

        # Stage 1 — vector search
        where = {"doc_name": {"$in": doc_filter}} if doc_filter else None
        query_vec = self._embedder.encode([expanded]).tolist()

        results = self._collection.query(
            query_embeddings=query_vec,
            n_results=min(TOP_K_RETRIEVE, self._collection.count() or 1),
            where=where,
            include=["documents", "metadatas", "distances"],
        )

        docs      = results["documents"][0]
        metadatas = results["metadatas"][0]

        if not docs:
            return []

        # Stage 2 — cross-encoder re-ranking
        pairs   = [[question, d] for d in docs]
        scores  = self._reranker.predict(pairs)               # raw logits
        normed  = [_sigmoid(float(s)) for s in scores]

        ranked = sorted(
            zip(normed, docs, metadatas),
            key=lambda x: x[0],
            reverse=True,
        )

        evidence = []
        seen_excerpts: set[str] = set()

        for score, text, meta in ranked[:top_k]:
            if score < MIN_CONFIDENCE:
                continue
            fingerprint = text[:80]
            if fingerprint in seen_excerpts:
                continue
            seen_excerpts.add(fingerprint)
            evidence.append(EvidenceResult(
                excerpt=text.strip(),
                doc_name=meta.get("doc_name", "Unknown"),
                page=int(meta.get("page", 0)),
                section=meta.get("section", "—"),
                confidence=score,
            ))

        return evidence


# ── CLI helper ────────────────────────────────────────────────────────────────

def retrieve_for_question(
    question: str,
    control_id: Optional[str] = None,
    as_json: bool = False,
) -> list[EvidenceResult] | str:
    retriever = EvidenceRetriever()
    results   = retriever.retrieve(question, control_id=control_id)
    if as_json:
        return json.dumps([asdict(r) for r in results], indent=2)
    return results


if __name__ == "__main__":
    import sys

    q   = sys.argv[1] if len(sys.argv) > 1 else "How are access controls managed for production?"
    cid = sys.argv[2] if len(sys.argv) > 2 else None

    print(f"\nQuery     : {q}")
    print(f"Control   : {cid or 'unspecified'}\n")
    print("─" * 60)

    results = retrieve_for_question(q, control_id=cid)
    if not results:
        print("No evidence found. Have you run ingest.py first?")
    else:
        for i, r in enumerate(results, 1):
            print(f"\n[{i}] {r.doc_name}  ·  p.{r.page}  ·  {r.section}")
            print(f"    Confidence : {r.confidence:.0%}")
            print(f"    Excerpt    : {r.excerpt[:200]}…")
