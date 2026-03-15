"""
VaultVerify — Answer Generator (LOCAL / OFFLINE)
Runs 100% locally via Ollama — no API keys, no data leaves the machine.
This is critical for the Shield Identity challenge: private org knowledge
must never be sent to external services.

Setup:
  1. Install Ollama: https://ollama.com/download
  2. Pull a model: ollama pull llama3.2
  3. Start Ollama: ollama serve
  4. Run this script normally — it will connect to localhost:11434
"""

from __future__ import annotations
import os
import json
import urllib.request
import urllib.error
from dataclasses import dataclass
from typing import Optional
from pathlib import Path

from dotenv import load_dotenv
from retriever import EvidenceRetriever, EvidenceResult

# ── Load .env ─────────────────────────────────────────────────────────────────
load_dotenv(dotenv_path=Path(__file__).parent / ".env")

# ── Config ────────────────────────────────────────────────────────────────────
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434")
MODEL           = os.environ.get("OLLAMA_MODEL", "llama3.2")
MAX_TOKENS      = int(os.environ.get("MAX_TOKENS", "1024"))
EVIDENCE_TOPK   = 4

# ── System prompt ─────────────────────────────────────────────────────────────
SYSTEM_PROMPT = """You are a professional security auditor drafting responses to compliance questionnaires.

STRICT RULES:
1. Answer ONLY using the evidence excerpts provided — never use general knowledge.
2. Every factual claim must be traceable to a specific excerpt.
3. If the evidence does not contain enough information, say so explicitly rather than guessing.
4. Write in formal, concise audit prose (no bullet points, no markdown headers).
5. Cite evidence inline as [Doc Name, p.N] — e.g. "Access is managed via RBAC [SOC2 Report, p.14]."
6. Keep answers between 80-200 words.
"""

# ── Data model ────────────────────────────────────────────────────────────────
@dataclass
class AuditAnswer:
    control_id: str
    question: str
    answer: str
    evidence: list[EvidenceResult]
    grounded: bool

    def to_dict(self) -> dict:
        return {
            "control_id": self.control_id,
            "question":   self.question,
            "answer":     self.answer,
            "grounded":   self.grounded,
            "evidence":   [e.to_proof_panel() for e in self.evidence],
        }

# ── Ollama client (pure stdlib — no extra dependencies) ───────────────────────
def _ollama_chat(messages: list[dict], stream: bool = False) -> str:
    """
    Call the local Ollama /api/chat endpoint.
    Uses only Python stdlib (urllib) — no openai/anthropic SDK needed.
    """
    url     = f"{OLLAMA_BASE_URL}/api/chat"
    payload = json.dumps({
        "model":    MODEL,
        "messages": messages,
        "stream":   stream,
        "options":  {"num_predict": MAX_TOKENS, "temperature": 0.1},
    }).encode("utf-8")

    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["message"]["content"].strip()
    except urllib.error.URLError as e:
        raise ConnectionError(
            f"Cannot reach Ollama at {OLLAMA_BASE_URL}.\n"
            f"Make sure Ollama is running: 'ollama serve'\n"
            f"And the model is pulled: 'ollama pull {MODEL}'\n"
            f"Original error: {e}"
        )


def check_ollama() -> dict:
    """Check Ollama is reachable and the model is available."""
    try:
        req = urllib.request.Request(f"{OLLAMA_BASE_URL}/api/tags")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read())
        models = [m["name"].split(":")[0] for m in data.get("models", [])]
        model_base = MODEL.split(":")[0]
        return {
            "reachable": True,
            "model_available": model_base in models,
            "available_models": models,
        }
    except Exception as e:
        return {"reachable": False, "error": str(e)}


# ── Prompt builder ────────────────────────────────────────────────────────────
def _build_user_prompt(question: str, control_id: Optional[str],
                       evidence: list[EvidenceResult]) -> str:
    ev_block = "\n\n".join([
        f"[EXCERPT {i+1}]\nSource  : {e.doc_name}, p.{e.page}, {e.section}\n"
        f"Content : {e.excerpt}"
        for i, e in enumerate(evidence)
    ])
    control_line = f"Control : {control_id}\n" if control_id else ""
    return (
        f"{control_line}Question: {question}\n\n"
        f"--- EVIDENCE (use ONLY these) ---\n{ev_block}\n--- END EVIDENCE ---\n\n"
        f"Draft a concise, evidence-backed answer using ONLY the excerpts above."
    )


# ── Generator ─────────────────────────────────────────────────────────────────
class AnswerGenerator:
    def __init__(self):
        self._retriever = EvidenceRetriever()

        # Warn early if Ollama isn't running
        status = check_ollama()
        if not status["reachable"]:
            print(f"[WARNING] Ollama not reachable at {OLLAMA_BASE_URL}")
            print("  Run: ollama serve")
        elif not status.get("model_available"):
            print(f"[WARNING] Model '{MODEL}' not found locally.")
            print(f"  Run: ollama pull {MODEL}")
            print(f"  Available: {status.get('available_models', [])}")

    def generate(
        self,
        question: str,
        control_id: Optional[str] = None,
        doc_filter: Optional[list[str]] = None,
        feedback: Optional[str] = None,
        previous_answer: Optional[str] = None,
    ) -> AuditAnswer:

        evidence = self._retriever.retrieve(
            question, control_id=control_id, doc_filter=doc_filter, top_k=EVIDENCE_TOPK
        )

        if not evidence:
            return AuditAnswer(
                control_id=control_id or "—", question=question,
                answer="Insufficient evidence found. Please upload relevant documentation to the Data Room.",
                evidence=[], grounded=False,
            )

        messages = [{"role": "system", "content": SYSTEM_PROMPT}]

        if previous_answer and feedback:
            # Rework path — include conversation history so the model revises in context
            messages += [
                {"role": "user",      "content": _build_user_prompt(question, control_id, evidence)},
                {"role": "assistant", "content": previous_answer},
                {"role": "user",      "content": (
                    f'Reviewer feedback: "{feedback}"\n\n'
                    f"Revise the answer using only the same evidence excerpts. "
                    f"Do not introduce facts not present in the excerpts."
                )},
            ]
        else:
            messages.append({"role": "user", "content": _build_user_prompt(question, control_id, evidence)})

        answer_text = _ollama_chat(messages)

        return AuditAnswer(
            control_id=control_id or "—",
            question=question,
            answer=answer_text,
            evidence=evidence,
            grounded=True,
        )


# ── Batch processor ───────────────────────────────────────────────────────────
def process_questionnaire(questions: list[dict], output_path: str = "answers.json"):
    gen, results = AnswerGenerator(), []
    for item in questions:
        q, cid = item.get("question", ""), item.get("control")
        print(f"[{cid}] {q[:65]}...")
        answer = gen.generate(q, control_id=cid)
        results.append(answer)
        status = "✓ Grounded" if answer.grounded else "✗ No evidence"
        print(f"  {status} — {len(answer.evidence)} source(s)")
    with open(output_path, "w") as f:
        json.dump([r.to_dict() for r in results], f, indent=2)
    print(f"\nSaved {len(results)} answers → {output_path}")
    return results


# ── CLI ───────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    import sys

    # Health check
    status = check_ollama()
    if not status["reachable"]:
        print("✗ Ollama is not running. Start it with: ollama serve")
        sys.exit(1)
    print(f"✓ Ollama reachable | model: {MODEL} | available: {status.get('model_available')}")

    if len(sys.argv) == 2 and sys.argv[1].endswith(".json"):
        with open(sys.argv[1]) as f:
            process_questionnaire(json.load(f))
    else:
        q   = sys.argv[1] if len(sys.argv) > 1 else "Describe your logical access controls."
        cid = sys.argv[2] if len(sys.argv) > 2 else "CC6.1"
        result = AnswerGenerator().generate(q, control_id=cid)
        print(f"\nModel: {MODEL} (local) | Grounded: {result.grounded} | Sources: {len(result.evidence)}")
        print("─" * 60)
        print(result.answer)
        print("─" * 60)
        for e in result.evidence:
            print(f"  [{e.doc_name}, p.{e.page}] {e.section} ({e.confidence:.0%})")