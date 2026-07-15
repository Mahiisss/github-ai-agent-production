"""
Code Indexer — makes the whole codebase searchable by meaning.

This is what lets the bug-fix agent find the RIGHT file, even when the bug
is in a different file than the one mentioned in the error.

How it works:
  1. Read all code files
  2. Split into chunks
  3. Convert chunks to embeddings (numerical meaning)
  4. Store in Qdrant
  5. Search: give a query, get the most relevant code chunks back

Uses in-memory Qdrant by default (no server needed). Falls back gracefully
if embeddings can't load.
"""
import os

from config import config
from utils.logger import get_logger

log = get_logger(__name__)

# Lazy-loaded — only load the heavy model when actually needed
_model = None

SKIP_DIRS = {".git", "node_modules", "__pycache__", "venv", ".venv",
             "dist", "build", ".pytest_cache", "site-packages"}
CODE_EXTENSIONS = {".py", ".js", ".ts", ".jsx", ".tsx", ".java",
                   ".go", ".rb", ".php", ".c", ".cpp", ".cs"}


def _get_model():
    """Load the embedding model once."""
    global _model
    if _model is None:
        from sentence_transformers import SentenceTransformer
        log.info(f"Loading embedding model: {config.EMBEDDING_MODEL}")
        _model = SentenceTransformer(config.EMBEDDING_MODEL)
    return _model


class CodeIndex:
    """An in-memory searchable index of a repo's code."""

    def __init__(self, collection_name: str = "repo_code"):
        self.collection_name = collection_name
        self.client = None
        self.chunks = []          # fallback storage
        self.embeddings = None    # fallback storage
        self.available = False

    def build(self, repo_path: str):
        """Index all code in the repo. Returns self for chaining."""
        log.info(f"Indexing codebase: {repo_path}")

        self.chunks = _collect_chunks(repo_path)
        if not self.chunks:
            log.warning("No code files found to index")
            return self

        try:
            model = _get_model()
            texts = [c["text"] for c in self.chunks]
            self.embeddings = model.encode(texts, show_progress_bar=False)
            self._build_qdrant()
            self.available = True
            log.info(f"Indexed {len(self.chunks)} chunks")
        except Exception as e:
            log.warning(f"Could not build embeddings index: {e}")
            self.available = False

        return self

    def _build_qdrant(self):
        """Store embeddings in Qdrant."""
        from qdrant_client import QdrantClient
        from qdrant_client.models import Distance, VectorParams, PointStruct

        assert self.embeddings is not None, "embeddings must be built before indexing"
        embeddings = self.embeddings

        self.client = QdrantClient(":memory:")
        dim = len(embeddings[0])

        self.client.recreate_collection(
            collection_name=self.collection_name,
            vectors_config=VectorParams(size=dim, distance=Distance.COSINE),
        )

        points = [
            PointStruct(
                id=i,
                vector=embeddings[i].tolist(),
                payload={
                    "file": self.chunks[i]["file"],
                    "text": self.chunks[i]["text"],
                    "start_line": self.chunks[i]["start_line"],
                },
            )
            for i in range(len(self.chunks))
        ]
        self.client.upsert(collection_name=self.collection_name, points=points)

    def search(self, query: str, top_k: int = 5) -> list:
        """
        Find the most relevant code chunks for a query.

        Returns list of:
          { "file": "...", "text": "...", "start_line": N, "score": 0.85 }
        """
        if not self.available or self.client is None:
            return []

        try:
            model = _get_model()
            query_vector = model.encode(query).tolist()

            # Newer qdrant-client uses query_points; older uses search.
            if hasattr(self.client, "query_points"):
                response = self.client.query_points(
                    collection_name=self.collection_name,
                    query=query_vector,
                    limit=top_k,
                )
                results = response.points
            else:
                results = self.client.search(
                    collection_name=self.collection_name,
                    query_vector=query_vector,
                    limit=top_k,
                )

            return [
                {
                    "file": r.payload["file"],
                    "text": r.payload["text"],
                    "start_line": r.payload["start_line"],
                    "score": round(r.score, 3),
                }
                for r in results
            ]
        except Exception as e:
            log.warning(f"Search failed: {e}")
            return []

    def relevant_files(self, query: str, top_k: int = 5) -> list:
        """Return just the unique file names most relevant to a query."""
        results = self.search(query, top_k=top_k)
        seen = []
        for r in results:
            if r["file"] not in seen:
                seen.append(r["file"])
        return seen


def _collect_chunks(repo_path: str, chunk_lines: int = 40) -> list:
    """Walk the repo and split code files into chunks."""
    chunks = []
    for root, dirs, fnames in os.walk(repo_path):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for fn in fnames:
            if os.path.splitext(fn)[1] not in CODE_EXTENSIONS:
                continue
            full = os.path.join(root, fn)
            rel = os.path.relpath(full, repo_path)
            try:
                with open(full, "r", encoding="utf-8") as f:
                    lines = f.readlines()
            except (UnicodeDecodeError, PermissionError):
                continue
            for i in range(0, len(lines), chunk_lines):
                text = "".join(lines[i:i + chunk_lines])
                if text.strip():
                    chunks.append({
                        "file": rel,
                        "text": text,
                        "start_line": i + 1,
                    })
    return chunks
