# wiki_module

社内RAGチャット (local-rag-chat) などの Flask + Ollama + SQLite ベースのシステムに、
**LLM Wiki 機能** をドロップインで追加するための独立モジュールです。

## 機能

- **エンティティ抽出**: ドキュメントから人物/組織/製品・技術/事件・イベントを LLM で抽出
- **百科事典ページ生成**: 関連ドキュメントを集約して要約 + 詳細マークダウンを LLM で生成
- **Wikipedia 自動取得**: 外部情報で社内文書を補完
- **エンティティ間リンク**: `[[...]]` 記法で双方向リンク
- **FTS5 全文検索**: エンティティ名 / 別名 / 本文を高速検索
- **重要度学習**: 閲覧回数 + 👍/👎 で重要度を自動調整
- **更新ダイジェスト**: 昨日 Wiki に追加・更新された内容を LLM がまとめる
- **RAG 統合**: 生成されたページを ChromaDB に投入し、通常 RAG 検索でヒット
- **今後の予想** (オプション): 既知情報からの予想生成 (デフォルト OFF)

## アーキテクチャ

Wiki モジュールは **ホストシステムのスキーマや内部 API を知りません**。代わりに
3 つのアダプターインターフェイスを通じてホスト側と連携します。

```
host system (Flask app)
    │
    ├─ DocumentAdapter   ← ドキュメント取得をホストが提供
    ├─ LLMAdapter        ← LLM 呼び出しをホストが提供
    └─ RAGAdapter        ← ChromaDB 連携をホストが提供
              │
              ↓
        wiki_module
              │
              └─ Wiki専用 SQLite テーブル (独立)
```

## ホスト側の必要作業 (3 アダプター実装)

### 1. `DocumentAdapter` (必須)

`local-rag-chat` の `documents` テーブルから読み出すアダプタを実装:

```python
from wiki_module.adapters import DocumentAdapter, DocMeta

class MyDocAdapter(DocumentAdapter):
    def __init__(self, db_path):
        self.db_path = db_path

    def list_unprocessed(self, limit=50):
        """まだWikiに取り込まれていないドキュメントを列挙"""
        # SELECT id, title FROM documents
        #   WHERE id NOT IN (SELECT document_id FROM wiki_documents_processed)
        ...

    def get_text(self, doc_id):
        """ドキュメント全文 (チャンク結合) を取得"""
        # SELECT content FROM document_chunks WHERE document_id=? ORDER BY chunk_index
        ...

    def get_meta(self, doc_id):
        """タイトル・ファイル種別等のメタ情報"""
        return DocMeta(id=doc_id, title="...", file_type="pdf", ...)
```

### 2. `LLMAdapter` (必須)

```python
from wiki_module.adapters import LLMAdapter
import requests

class OllamaAdapter(LLMAdapter):
    def __init__(self, model="qwen3.5:35b-a3b", url="http://localhost:11434"):
        self.model = model
        self.url = url

    def generate(self, prompt, max_retries=2):
        # POST /api/generate (Ollama)
        ...
```

`local-rag-chat` には既に同等のラッパーがあるはずなので、それを呼ぶラッパで OK。

### 3. `RAGAdapter` (任意・Wiki→RAG統合する場合)

```python
from wiki_module.adapters import RAGAdapter

class ChromaRAGAdapter(RAGAdapter):
    def __init__(self, chroma_client, collection_name="documents"):
        self.client = chroma_client
        self.collection = chroma_client.get_collection(collection_name)
        self.embedder = ...  # multilingual-e5-small

    def upsert_wiki_page(self, entity_id, title, content, metadata):
        # 既存のChromaDBコレクションに wiki 名前空間でエントリ追加
        emb = self.embedder.embed(content)
        self.collection.upsert(
            ids=[f"wiki:{entity_id}"],
            embeddings=[emb],
            documents=[content],
            metadatas=[{"source_type":"wiki", **metadata}]
        )

    def remove_wiki_page(self, entity_id):
        self.collection.delete(ids=[f"wiki:{entity_id}"])
```

## セットアップ手順 (local-rag-chat 側)

### ステップ 1: モジュールをコピー
```bash
cp -r /path/to/wiki_module /path/to/local-rag-chat/
```

### ステップ 2: 依存パッケージ確認
すでに `requests` が入っていれば追加不要。

### ステップ 3: アダプター実装
`local-rag-chat/wiki_adapters.py` を作成 (上記例を参考)。

### ステップ 4: app.py に統合
```python
from wiki_module import WikiModule
from wiki_adapters import MyDocAdapter, OllamaAdapter, ChromaRAGAdapter

wiki = WikiModule(
    db_path='./data/app.db',  # 既存DBで OK (テーブル名衝突なし)
    doc_adapter=MyDocAdapter('./data/app.db'),
    llm_adapter=OllamaAdapter(model='qwen3.5:35b-a3b'),
    rag_adapter=ChromaRAGAdapter(chroma_client),
    config={
        'enable_predictions': False,  # 法律/医療では推奨OFF
        'enable_web_fetch': True,
        'rag_integration': True,
        'language': 'ja',
        'max_entities': 2000,
    }
)
app.register_blueprint(wiki.blueprint, url_prefix='/wiki')
```

### ステップ 5: フロント側にボタン追加
チャット画面のヘッダに以下を追加 (任意):
```html
<a href="/wiki/" class="header-btn">📚 Wiki</a>
```

または既存テンプレートに以下を include:
```html
{% include 'wiki_module/frontend/overlay.html' %}
```

### ステップ 6: 初回バックフィル
管理画面 or CLI からトリガー:
```bash
curl -X POST http://localhost:5000/wiki/api/backfill
```
→ 既存ドキュメントを全て Wiki に取り込み。

## ファイル構成

```
wiki_module/
├── __init__.py         WikiModule 統合クラス (主入口)
├── schema.py           CREATE TABLE 文 (DDL)
├── prompts.py          LLM プロンプト集 (日本語/英語)
├── adapters.py         3 つの抽象基底クラス
├── entity_extract.py   ドキュメント→エンティティ抽出
├── page_generate.py    ページ要約+詳細生成
├── web_fetch.py        Wikipedia API
├── predictions.py      今後の予想 (オプション)
├── briefing.py         更新ダイジェスト
├── feedback.py         重要度学習
├── search.py           FTS5 検索
├── rag_bridge.py       ChromaDB 統合ヘルパ
├── api.py              Flask Blueprint (REST API)
└── frontend/
    ├── overlay.html    Wiki UI (オーバーレイ)
    ├── wiki.css        スタイル
    └── wiki.js         クライアント JS
```

## ライセンス・著作権

このモジュールは ai-news-app から派生しています。同梱の元プロジェクトの
ライセンスに従ってください。

## トラブルシューティング

- **「database is locked」**: WAL モード + 30 秒 busy_timeout を設定済み。
  それでも発生する場合はホスト側の長時間トランザクションを確認。
- **生成が遅い**: モデルを `qwen2.5:14b` 程度に変更、または `enable_predictions=False`。
- **Wikipedia 取得失敗**: User-Agent ヘッダは送信済み。社内 Proxy 越しの場合は
  `WikipediaClient` の `proxies` を環境変数で設定。
