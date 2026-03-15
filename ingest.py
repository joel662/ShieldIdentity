"""
VaultVerify — Document Ingestion Pipeline
Indexes uploaded audit documents into a local ChromaDB vector store.
Supports PDF, DOCX, and PNG (OCR).
"""

import os
import re
import hashlib
from pathlib import Path
from dataclasses import dataclass, field
from typing import Optional

import fitz  # PyMuPDF
import docx
import pytesseract
from PIL import Image
from sentence_transformers import SentenceTransformer
import chromadb
from chromadb.config import Settings
from rich.console import Console
from rich.progress import track

console = Console()

# ── Config ────────────────────────────────────────────────────────────────────

CHROMA_DIR   = "./vaultverify_db"
COLLECTION   = "audit_docs"
EMBED_MODEL  = "all-MiniLM-L6-v2"   # fast, good for dense retrieval
CHUNK_SIZE   = 400    # characters per chunk
CHUNK_OVERLAP = 80    # overlap to preserve context across chunk boundaries

# ── Data model ────────────────────────────────────────────────────────────────

@dataclass
class Chunk:
    text: str
    doc_name: str
    page: int
    section: str
    chunk_index: int
    doc_id: str = field(init=False)

    def __post_init__(self):
        raw = f"{self.doc_name}::{self.page}::{self.chunk_index}"
        self.doc_id = hashlib.md5(raw.encode()).hexdigest()

# ── Extractors ────────────────────────────────────────────────────────────────

def extract_pdf(path: Path) -> list[dict]:
    """Extract text page-by-page from a PDF, preserving page numbers."""
    pages = []
    doc = fitz.open(str(path))
    for i, page in enumerate(doc, start=1):
        text = page.get_text("text").strip()
        if text:
            pages.append({"page": i, "text": text})
    return pages


def extract_docx(path: Path) -> list[dict]:
    """Extract paragraphs from a DOCX, grouping into synthetic 'pages'."""
    doc = docx.Document(str(path))
    pages, buf, page_num = [], [], 1
    for para in doc.paragraphs:
        t = para.text.strip()
        if not t:
            continue
        buf.append(t)
        if len(" ".join(buf)) > 1800:   # ~1 page worth
            pages.append({"page": page_num, "text": " ".join(buf)})
            buf, page_num = [], page_num + 1
    if buf:
        pages.append({"page": page_num, "text": " ".join(buf)})
    return pages


def extract_image(path: Path) -> list[dict]:
    """OCR an image file and return as a single 'page'."""
    img = Image.open(str(path))
    text = pytesseract.image_to_string(img)
    return [{"page": 1, "text": text.strip()}] if text.strip() else []


EXTRACTORS = {
    ".pdf":  extract_pdf,
    ".docx": extract_docx,
    ".png":  extract_image,
    ".jpg":  extract_image,
    ".jpeg": extract_image,
}

# ── Chunking ─────────────────────────────────────────────────────────────────

_SECTION_RE = re.compile(
    r"(?:^|\n)((?:§\s*[\d.]+|Section\s+[\d.]+|CC[\d.]+|A[\d.]+)\s+[^\n]{0,80})",
    re.IGNORECASE,
)

def _detect_section(text: str, position: int) -> str:
    """Return the nearest section heading before `position`."""
    best = "General"
    for m in _SECTION_RE.finditer(text):
        if m.start() <= position:
            best = m.group(1).strip()
    return best


def chunk_page(text: str, doc_name: str, page: int) -> list[Chunk]:
    """Sliding-window chunker that records section headings."""
    chunks, start, idx = [], 0, 0
    while start < len(text):
        end = min(start + CHUNK_SIZE, len(text))
        snippet = text[start:end]
        section = _detect_section(text, start)
        chunks.append(Chunk(
            text=snippet,
            doc_name=doc_name,
            page=page,
            section=section,
            chunk_index=idx,
        ))
        start += CHUNK_SIZE - CHUNK_OVERLAP
        idx += 1
    return chunks

# ── Indexing ──────────────────────────────────────────────────────────────────

def get_collection() -> chromadb.Collection:
    client = chromadb.PersistentClient(
        path=CHROMA_DIR,
        settings=Settings(anonymized_telemetry=False),
    )
    return client.get_or_create_collection(
        name=COLLECTION,
        metadata={"hnsw:space": "cosine"},
    )


def ingest_file(path: Path, collection: chromadb.Collection, embedder: SentenceTransformer):
    suffix = path.suffix.lower()
    extractor = EXTRACTORS.get(suffix)
    if not extractor:
        console.print(f"[yellow]Skipping unsupported file:[/] {path.name}")
        return

    console.print(f"[cyan]Ingesting[/] {path.name} …")
    pages = extractor(path)
    all_chunks: list[Chunk] = []
    for p in pages:
        all_chunks.extend(chunk_page(p["text"], path.name, p["page"]))

    if not all_chunks:
        console.print(f"[yellow]No text extracted from[/] {path.name}")
        return

    texts     = [c.text      for c in all_chunks]
    ids       = [c.doc_id    for c in all_chunks]
    metadatas = [
        {"doc_name": c.doc_name, "page": c.page, "section": c.section}
        for c in all_chunks
    ]

    embeddings = embedder.encode(texts, show_progress_bar=False).tolist()

    # Upsert in batches of 500 to stay within Chroma limits
    batch = 500
    for i in range(0, len(all_chunks), batch):
        collection.upsert(
            ids=ids[i:i+batch],
            documents=texts[i:i+batch],
            embeddings=embeddings[i:i+batch],
            metadatas=metadatas[i:i+batch],
        )

    console.print(f"  [green]✓[/] {len(all_chunks)} chunks indexed from {len(pages)} pages")


def ingest_directory(doc_dir: str = "./documents"):
    """Ingest all supported files in a directory."""
    doc_path = Path(doc_dir)
    if not doc_path.exists():
        console.print(f"[red]Directory not found:[/] {doc_dir}")
        return

    files = [f for f in doc_path.iterdir() if f.suffix.lower() in EXTRACTORS]
    if not files:
        console.print("[yellow]No supported files found.[/]")
        return

    console.print(f"\n[bold]VaultVerify Ingestor[/] — {len(files)} file(s) found\n")
    embedder   = SentenceTransformer(EMBED_MODEL)
    collection = get_collection()

    for f in track(files, description="Indexing…"):
        ingest_file(f, collection, embedder)

    total = collection.count()
    console.print(f"\n[bold green]Done.[/] Vector store contains {total} chunks total.")


if __name__ == "__main__":
    import sys
    target = sys.argv[1] if len(sys.argv) > 1 else "./documents"
    ingest_directory(target)
