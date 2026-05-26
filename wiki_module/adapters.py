"""ホストシステムとの統合点となる 3 つのアダプター基底クラス。

ホスト側はこれらを継承して実装し、WikiModule に渡す。
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class DocMeta:
    """ドキュメントのメタ情報。host 側システムに依存しない最低限のフィールド。"""
    id: str                               # ホスト側の一意ID (str に統一)
    title: str                            # ファイル名 or 表題
    file_type: str = "unknown"            # pdf/docx/xlsx/pptx/md/txt 等
    source_path: str = ""                 # ファイルパス (UI 表示用、任意)
    language: str = "ja"
    created_at: str = ""                  # ISO8601、任意
    extra: dict = field(default_factory=dict)  # ホスト固有情報


# ──────────────────────────────────────────
# DocumentAdapter: ドキュメント取得
# ──────────────────────────────────────────
class DocumentAdapter(ABC):
    """ホストのドキュメントストアと Wiki モジュールを繋ぐアダプター。

    Wiki モジュールはこのクラスを通じてのみドキュメントにアクセスする。
    ホスト側のスキーマ・テーブル名・ファイル管理方法には依存しない。
    """

    @abstractmethod
    def list_unprocessed(self, limit: int = 50) -> List[DocMeta]:
        """まだ Wiki に取り込まれていないドキュメントを列挙する。

        ホスト側で wiki_module.docs_wiki_processed テーブルとの差分を取って返す。
        """
        ...

    @abstractmethod
    def get_text(self, doc_id: str) -> str:
        """ドキュメント全文を取得する。

        local-rag-chat のように chunk 化されている場合は、chunk を結合した
        全文を返す (max_chars 程度で打ち切ってよい)。
        """
        ...

    @abstractmethod
    def get_meta(self, doc_id: str) -> Optional[DocMeta]:
        """ドキュメントのメタ情報。見つからなければ None。"""
        ...

    def get_excerpt(self, doc_id: str, max_chars: int = 1500) -> str:
        """エンティティ抽出時に渡す抜粋 (デフォルトは get_text の先頭)。

        ホスト側で重要箇所抽出ロジックがあればオーバーライド可能。
        """
        text = self.get_text(doc_id) or ""
        return text[:max_chars]


# ──────────────────────────────────────────
# LLMAdapter: LLM 呼び出し
# ──────────────────────────────────────────
class LLMAdapter(ABC):
    """LLM 呼び出しを抽象化。Ollama でも OpenAI 互換 API でも可。"""

    @abstractmethod
    def generate(self, prompt: str, max_retries: int = 2, timeout: int = 120) -> str:
        """プロンプトに対する応答テキストを返す。

        失敗時は空文字 or "[エラー: ...]" のような文字列を返す (例外を投げない)。
        Wiki モジュールは応答が空文字 or "[" で始まる場合を失敗扱いする。
        """
        ...


# ──────────────────────────────────────────
# RAGAdapter: ChromaDB 連携 (任意)
# ──────────────────────────────────────────
class RAGAdapter(ABC):
    """ChromaDB など RAG 用ベクトル DB との連携。任意。
    None を渡すと RAG 統合機能は無効になる。
    """

    @abstractmethod
    def upsert_wiki_page(self, entity_id: str, title: str, content: str, metadata: dict) -> None:
        """Wiki ページを RAG コレクションに追加 / 更新する。

        ID は f"wiki:{entity_id}" のように Wiki 由来であることを明示するのが推奨。
        metadata には少なくとも以下を含める:
          - source_type: "wiki"
          - entity_type: 人物/組織/...
          - canonical_name
        """
        ...

    @abstractmethod
    def remove_wiki_page(self, entity_id: str) -> None:
        """アーカイブ・削除時に対応する Wiki エントリを除去する。"""
        ...
