"""Load the PDF library.

    cd backend
    python -m app.assistant.ingest                 # reads ../knowledge_pdfs/*.pdf
    python -m app.assistant.ingest path/to/folder

Run it again any time: files already loaded are skipped, and passages without an embedding get one
(needs OPENAI_API_KEY; without it only keyword search works).
"""
import sys
from pathlib import Path

from ..db import SessionLocal
from . import knowledge


def main() -> None:
    folder = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[3] / "knowledge_pdfs"
    pdfs = sorted(folder.glob("*.pdf"))
    if not pdfs:
        sys.exit(f"No PDFs found in {folder}. Put the files there and run again.")
    with SessionLocal() as db:
        for pdf in pdfs:
            print(knowledge.ingest_pdf(db, pdf))
        filled = knowledge.embed_missing(db)
        print(f"embedded {filled} passages" if filled else "no embeddings added (no OPENAI_API_KEY, or all done); keyword search still works")


if __name__ == "__main__":
    main()
