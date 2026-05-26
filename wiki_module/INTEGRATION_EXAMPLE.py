"""local-rag-chat への統合スターター例

このファイルは「使用例」です。local-rag-chat の実際の DB スキーマや LLM 呼び出し
ヘルパーに合わせて 3 つのアダプターを書き換えてください。

============================================================
配置例:
    local-rag-chat/
    ├── app.py                      # 既存
    ├── wiki_module/                # この丸ごとコピー
    └── wiki_adapters.py            # このファイルを元に作る
============================================================
"""
import sqlite3
import requests
from typing import List, Optional

from wiki_module import WikiModule
from wiki_module.adapters import DocumentAdapter, LLMAdapter, RAGAdapter, DocMeta


# ──────────────────────────────────────────
# ① DocumentAdapter: local-rag-chat の documents/chunks テーブルから取得
# ──────────────────────────────────────────
class LocalRagDocAdapter(DocumentAdapter):
    """
    想定スキーマ (local-rag-chat 側):
      documents      (id TEXT PK, filename TEXT, file_type TEXT, uploaded_at, ...)
      document_chunks(document_id, chunk_index, content TEXT, ...)
    実際のスキーマに合わせて SQL を書き換えてください。
    """
    def __init__(self, db_path: str):
        self.db_path = db_path

    def _conn(self):
        c = sqlite3.connect(self.db_path, timeout=30)
        c.row_factory = sqlite3.Row
        return c

    def list_unprocessed(self, limit: int = 50) -> List[DocMeta]:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT id, filename, file_type, uploaded_at "
                "FROM documents "
                "WHERE id NOT IN (SELECT document_id FROM docs_wiki_processed) "
                "ORDER BY uploaded_at DESC LIMIT ?",
                [limit]
            ).fetchall()
            return [
                DocMeta(
                    id=r["id"],
                    title=r["filename"],
                    file_type=r["file_type"] or "unknown",
                    created_at=r["uploaded_at"] or "",
                )
                for r in rows
            ]
        finally:
            conn.close()

    def get_text(self, doc_id: str) -> str:
        conn = self._conn()
        try:
            rows = conn.execute(
                "SELECT content FROM document_chunks WHERE document_id=? ORDER BY chunk_index",
                [doc_id]
            ).fetchall()
            return "\n\n".join(r["content"] for r in rows if r["content"])[:8000]
        finally:
            conn.close()

    def get_meta(self, doc_id: str) -> Optional[DocMeta]:
        conn = self._conn()
        try:
            r = conn.execute(
                "SELECT id, filename, file_type, uploaded_at FROM documents WHERE id=?",
                [doc_id]
            ).fetchone()
            if not r:
                return None
            return DocMeta(
                id=r["id"], title=r["filename"],
                file_type=r["file_type"] or "unknown",
                created_at=r["uploaded_at"] or ""
            )
        finally:
            conn.close()


# ──────────────────────────────────────────
# ② LLMAdapter: Ollama を直接叩く例
# ──────────────────────────────────────────
class OllamaLLMAdapter(LLMAdapter):
    def __init__(self, model: str = "qwen3.5:35b-a3b", url: str = "http://localhost:11434"):
        self.model = model
        self.url = url.rstrip('/')

    def generate(self, prompt: str, max_retries: int = 2, timeout: int = 180) -> str:
        last_err = None
        for attempt in range(max_retries + 1):
            try:
                r = requests.post(
                    f"{self.url}/api/generate",
                    json={"model": self.model, "prompt": prompt, "stream": False},
                    timeout=timeout
                )
                if r.status_code == 200:
                    return r.json().get("response", "")
                last_err = f"HTTP {r.status_code}"
            except Exception as e:
                last_err = str(e)
        return f"[Ollama接続エラー] {last_err}"


# ──────────────────────────────────────────
# ③ RAGAdapter: ChromaDB に Wiki ページを投入
# ──────────────────────────────────────────
class ChromaRAGAdapter(RAGAdapter):
    """
    local-rag-chat の ChromaDB クライアントとコレクションを受け取って動く。
    embedder は multilingual-e5-small 等、既に local-rag-chat で使われているものを渡す。
    """
    def __init__(self, chroma_collection, embedder):
        """
        Args:
          chroma_collection: chromadb.Collection
          embedder: callable(texts: List[str]) -> List[List[float]]
                    例: SentenceTransformer().encode
        """
        self.collection = chroma_collection
        self.embedder = embedder

    def upsert_wiki_page(self, entity_id: str, title: str, content: str, metadata: dict) -> None:
        # e5系は "passage: " プレフィックスを推奨
        emb = self.embedder([f"passage: {title}\n{content}"])
        if hasattr(emb, 'tolist'):
            emb = emb.tolist()
        self.collection.upsert(
            ids=[f"wiki:{entity_id}"],
            embeddings=emb,
            documents=[content],
            metadatas=[{"source_type": "wiki", "title": title, **metadata}]
        )

    def remove_wiki_page(self, entity_id: str) -> None:
        try:
            self.collection.delete(ids=[f"wiki:{entity_id}"])
        except Exception as e:
            print(f"[ChromaRAGAdapter] delete failed: {e}")


# ──────────────────────────────────────────
# 統合 (app.py での使用例)
# ──────────────────────────────────────────
def init_wiki(app, db_path: str, chroma_collection=None, embedder=None):
    """
    app.py から次のように呼び出す:

        from wiki_adapters import init_wiki
        init_wiki(
            app,
            db_path='./data/app.db',
            chroma_collection=chroma_client.get_collection('documents'),
            embedder=embed_model.encode,
        )
    """
    rag_adapter = None
    if chroma_collection is not None and embedder is not None:
        rag_adapter = ChromaRAGAdapter(chroma_collection, embedder)

    wiki = WikiModule(
        db_path=db_path,
        doc_adapter=LocalRagDocAdapter(db_path),
        llm_adapter=OllamaLLMAdapter(model='qwen3.5:35b-a3b'),
        rag_adapter=rag_adapter,
        config={
            'language': 'ja',
            'max_entities': 2000,
            'enable_predictions': False,    # 法律/医療では推奨 OFF
            'enable_web_fetch': True,
            'rag_integration': True,
        }
    )
    app.register_blueprint(wiki.blueprint)
    return wiki
