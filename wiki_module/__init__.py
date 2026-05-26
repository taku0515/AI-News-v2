"""wiki_module: LLM Wiki 機能の単体パッケージ

使い方:
    from wiki_module import WikiModule
    wiki = WikiModule(
        db_path='./data/app.db',
        doc_adapter=YourDocAdapter(),
        llm_adapter=YourLLMAdapter(),
        rag_adapter=YourRAGAdapter(),  # None でも可
        config={'enable_predictions': False, 'language': 'ja', ...}
    )
    app.register_blueprint(wiki.blueprint, url_prefix='/wiki')
"""
import sqlite3
from typing import Optional

from .adapters import DocumentAdapter, LLMAdapter, RAGAdapter, DocMeta
from . import schema


DEFAULT_CONFIG = {
    'language': 'ja',
    'max_entities': 2000,
    'enable_predictions': False,    # 法律/医療では推奨 OFF
    'enable_web_fetch': True,
    'rag_integration': True,
    'busy_timeout_ms': 30000,
}


class WikiModule:
    def __init__(self,
                 db_path: str,
                 doc_adapter: DocumentAdapter,
                 llm_adapter: LLMAdapter,
                 rag_adapter: Optional[RAGAdapter] = None,
                 config: Optional[dict] = None):
        self.db_path = db_path
        self.doc_adapter = doc_adapter
        self.llm_adapter = llm_adapter
        self.rag_adapter = rag_adapter
        self.config = {**DEFAULT_CONFIG, **(config or {})}

        # スキーマ初期化
        conn = self.get_conn()
        try:
            schema.apply(conn)
        finally:
            conn.close()

        # Blueprint 生成 (循環インポート回避のためここで import)
        from .api import make_blueprint
        self.blueprint = make_blueprint(self)

    def get_conn(self):
        """新しい SQLite 接続を返す。WAL + busy_timeout を設定済み。"""
        conn = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(f"PRAGMA busy_timeout={self.config['busy_timeout_ms']}")
        # 自動コミット (BEGIN IMMEDIATE 等を明示的に使う)
        conn.isolation_level = None
        return conn


__all__ = ['WikiModule', 'DocumentAdapter', 'LLMAdapter', 'RAGAdapter', 'DocMeta']
