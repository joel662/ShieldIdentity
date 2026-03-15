"""
VaultVerify — API Server
Connects the Python RAG backend to the VaultVerify frontend console.
Run with: uvicorn api:app --reload --port 8000
"""

from __future__ import annotations
import os
import json
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, UploadFile, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ingest import ingest_file, get_collection, SentenceTransformer, EMBED_MODEL
from retriever import EvidenceRetriever
from generator import AnswerGenerator, AuditAnswer
from exporter import export_pdf, export_csv

# ── App setup ─────────────────────────────────────────────────────────────────

app = FastAPI(
    title="VaultVerify API",
    description="Evidence-backed audit response system",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],    # tighten in production
    allow_methods=["*"],
    allow_headers=["*"],
)

UPLOAD_DIR = Path("./uploads")
UPLOAD_DIR.mkdir(exist_ok=True)

_embedder  = SentenceTransformer(EMBED_MODEL)
_generator = AnswerGenerator()

# ── In-memory answer store (swap for a DB in production) ──────────────────────
_answers: dict[str, dict] = {}

# ── Request/response models ───────────────────────────────────────────────────

class GenerateRequest(BaseModel):
    question: str
    control_id: Optional[str] = None
    doc_filter: Optional[list[str]] = None

class ReworkRequest(BaseModel):
    question: str
    control_id: Optional[str] = None
    previous_answer: str
    feedback: str

class StatusUpdate(BaseModel):
    status: str    # approved | rejected | pending | changes
    reviewer: Optional[str] = None
    note: Optional[str] = None

class ExportRequest(BaseModel):
    format: str = "pdf"    # pdf | csv | both
    org_name: str = "Your Organization"
    framework: str = "SOC 2 Type II"

class SyncAnswer(BaseModel):
    control_id: str
    question: str
    answer: str
    status: str = "approved"
    grounded: bool = True
    evidence: list = []

class SyncRequest(BaseModel):
    answers: list[SyncAnswer]
    org_name: str = "Your Organization"
    framework: str = "SOC 2 Type II"

# ── Document endpoints ────────────────────────────────────────────────────────

@app.post("/documents/upload")
async def upload_document(
    file: UploadFile = File(...),
    background_tasks: BackgroundTasks = BackgroundTasks(),
):
    """Upload and index a document into the Data Room."""
    suffix = Path(file.filename).suffix.lower()
    allowed = {".pdf", ".docx", ".png", ".jpg", ".jpeg"}
    if suffix not in allowed:
        raise HTTPException(400, f"Unsupported file type: {suffix}")

    dest = UPLOAD_DIR / file.filename
    with open(dest, "wb") as f:
        shutil.copyfileobj(file.file, f)

    # Index in background so upload returns immediately
    collection = get_collection()
    background_tasks.add_task(ingest_file, dest, collection, _embedder)

    return {"status": "queued", "filename": file.filename}


@app.get("/documents")
def list_documents():
    """List all indexed documents in the Data Room."""
    files = list(UPLOAD_DIR.iterdir())
    return [
        {"name": f.name, "size_kb": round(f.stat().st_size / 1024, 1)}
        for f in files if f.is_file()
    ]

# ── Evidence endpoints ────────────────────────────────────────────────────────

@app.post("/evidence/retrieve")
def retrieve_evidence(req: GenerateRequest):
    """Return ranked source excerpts for a given question."""
    retriever = EvidenceRetriever()
    results   = retriever.retrieve(
        req.question,
        control_id=req.control_id,
        doc_filter=req.doc_filter,
    )
    return {"evidence": [r.to_proof_panel() for r in results]}

# ── Answer endpoints ──────────────────────────────────────────────────────────

@app.post("/answers/generate")
def generate_answer(req: GenerateRequest):
    """Generate a fresh evidence-backed answer for an audit question."""
    result = _generator.generate(
        req.question,
        control_id=req.control_id,
        doc_filter=req.doc_filter,
    )
    answer_dict = result.to_dict()
    answer_dict["status"] = "pending"
    _answers[req.control_id or req.question[:40]] = answer_dict
    return answer_dict


@app.post("/answers/rework")
def rework_answer(req: ReworkRequest):
    """Apply reviewer feedback and regenerate the answer."""
    result = _generator.generate(
        req.question,
        control_id=req.control_id,
        feedback=req.feedback,
        previous_answer=req.previous_answer,
    )
    answer_dict = result.to_dict()
    answer_dict["status"] = "pending"
    key = req.control_id or req.question[:40]
    _answers[key] = answer_dict
    return answer_dict


@app.patch("/answers/{control_id}/status")
def update_status(control_id: str, update: StatusUpdate):
    """Approve, reject, or flag an answer for changes."""
    valid = {"approved", "rejected", "pending", "changes"}
    if update.status not in valid:
        raise HTTPException(400, f"status must be one of: {valid}")

    key = control_id
    if key not in _answers:
        raise HTTPException(404, "Answer not found")

    _answers[key]["status"]   = update.status
    _answers[key]["reviewer"] = update.reviewer
    if update.note:
        _answers[key]["review_note"] = update.note

    return _answers[key]


@app.get("/answers")
def list_answers():
    return list(_answers.values())

# ── Export endpoints ──────────────────────────────────────────────────────────

@app.post("/export/sync")
def sync_answers(req: SyncRequest):
    """
    Receive the full reviewed answer set from the frontend.
    Overwrites the in-memory store so /export sees the correct approved answers.
    """
    for a in req.answers:
        _answers[a.control_id] = {
            "control_id": a.control_id,
            "question":   a.question,
            "answer":     a.answer,
            "status":     a.status,
            "grounded":   a.grounded,
            "evidence":   [e if isinstance(e, dict) else dict(e) for e in a.evidence],
        }
    return {"synced": len(req.answers)}


@app.post("/export")
def export_package(req: ExportRequest):
    """Generate the final Response Package (PDF and/or CSV)."""
    # Only export answers that have been approved
    approved = [a for a in _answers.values() if a.get("status") == "approved"]
    if not approved:
        raise HTTPException(400, "No approved answers to export. Make sure you called /export/sync first.")

    paths = []
    if req.format in ("pdf", "both"):
        pdf_path = "vaultverify_response_package.pdf"
        export_pdf(approved, pdf_path, req.org_name, req.framework)
        paths.append(pdf_path)
    if req.format in ("csv", "both"):
        csv_path = "vaultverify_response_package.csv"
        export_csv(approved, csv_path)
        paths.append(csv_path)

    return {"exported": paths}


@app.get("/export/download/{filename}")
def download_file(filename: str):
    path = Path(filename)
    if not path.exists():
        raise HTTPException(404, "File not found")
    return FileResponse(str(path), filename=filename)


# ── Health check ──────────────────────────────────────────────────────────────

@app.get("/health")
def health():
    from generator import check_ollama, MODEL, OLLAMA_BASE_URL
    collection  = get_collection()
    ollama_info = check_ollama()
    return {
        "status":            "ok",
        "ollama_reachable":  ollama_info.get("reachable"),
        "model":             MODEL,
        "model_available":   ollama_info.get("model_available"),
        "ollama_url":        OLLAMA_BASE_URL,
        "chunks_indexed":    collection.count(),
        "answers_in_memory": len(_answers),
    }