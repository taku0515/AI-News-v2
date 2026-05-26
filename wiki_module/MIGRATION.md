# 移植手順書 — wiki_module → local-rag-chat

Windows 上の `ai-news-app/wiki_module` を、Linux 上の `local-rag-chat` に組み込む完全手順。

```
[Windows PC]                    [Linux サーバ]
ai-news-app/                    local-rag-chat/
└─ wiki_module/  ────転送────→   └─ wiki_module/
                                   wiki_adapters.py  ←作成
                                   app.py  ←4行追加
```

---

## Phase 0: Windows 側で梱包

### ① ファイルを圧縮

Git Bash を開いて (`cd /path/to/ai-news-app`):

```bash
tar -czf wiki_module.tar.gz wiki_module/
ls -lh wiki_module.tar.gz
```

→ 50KB 程度のアーカイブができます。

### ② Linux に転送 (4 通り)

**方法 A: scp** (Linux サーバに SSH 可能な場合)
```bash
scp wiki_module.tar.gz user@linux-server:/tmp/
```

**方法 B: USB / ファイル共有**
- `wiki_module.tar.gz` を USB / 社内ファイル共有経由でコピー

**方法 C: Git 経由** (private リポジトリがある場合)
```bash
cd wiki_module/
git init && git add . && git commit -m "init"
git remote add origin <your repo>
git push -u origin main
# Linux 側で git clone
```

**方法 D: 直接コピー** (両方の環境にアクセスできるエディタを使っている場合)
- VSCode Remote SSH 等でフォルダごとドラッグ

---

## Phase 1: Linux サーバ側で展開

### ① 展開

```bash
cd /path/to/local-rag-chat
tar -xzf /tmp/wiki_module.tar.gz
ls wiki_module/
# adapters.py api.py briefing.py entity_extract.py ... 等が見えれば OK
```

### ② 権限確認

local-rag-chat を実行しているユーザで読めることを確認:
```bash
ls -la wiki_module/
# Flask 実行ユーザに r 権限があれば OK (chmod -R u+rX が必要なら実施)
```

### ③ Python 依存確認

```bash
# venv をアクティベートしてから
python3 -c "import requests, sqlite3, flask; print('OK')"
```
→ OK なら追加 install 不要。`requests` が無ければ:
```bash
pip install requests
```

---

## Phase 2: 既存DB のスキーマ調査

`LocalRagDocAdapter` の SQL を local-rag-chat の実テーブル名に合わせるため、
**既存 DB の構造を調べます**:

```bash
# local-rag-chat のディレクトリ内で
python3 wiki_module/inspect_db.py /path/to/your/local-rag-chat/data/app.db
```

出力例:
```
=== DB スキーマ調査 ===

【既存テーブル一覧】
  - users (12 行)
  - documents (245 行)         ← ★ ドキュメント本体
  - document_chunks (8,432 行) ← ★ チャンク
  - chat_sessions (38 行)
  ...

【ドキュメント本体候補】 ['documents']
【チャンク候補】       ['document_chunks']

──── テーブル: documents ────
  id           TEXT     NOT NULL  PK
  filename     TEXT     NOT NULL
  file_type    TEXT
  uploaded_at  TEXT
  uploader_id  TEXT
  collection   TEXT
  ...

──── テーブル: document_chunks ────
  document_id  TEXT     NOT NULL
  chunk_index  INTEGER  NOT NULL
  content      TEXT
  page_num     INTEGER
  ...
```

**この出力をメモしておきます**。次のステップで使います。

---

## Phase 3: アダプター実装

`local-rag-chat/wiki_adapters.py` を新規作成。
`wiki_module/INTEGRATION_EXAMPLE.py` をコピーして編集するのが楽です:

```bash
cp wiki_module/INTEGRATION_EXAMPLE.py wiki_adapters.py
nano wiki_adapters.py   # または vim / VSCode
```

### 編集ポイント (3 箇所)

#### 3-A. `LocalRagDocAdapter` の SQL を Phase 2 で調べた実テーブル名に合わせる

`INTEGRATION_EXAMPLE.py` のサンプルは仮の名前 `documents` / `document_chunks` を使っていますが、
Phase 2 の出力に合わせて書き換えてください。例えば実際のテーブルが `files` / `file_chunks` なら:

```python
def list_unprocessed(self, limit: int = 50):
    rows = conn.execute(
        "SELECT id, filename, file_type, uploaded_at "
        "FROM files "                                   # ← 実テーブル名
        "WHERE id NOT IN (SELECT document_id FROM docs_wiki_processed) "
        "ORDER BY uploaded_at DESC LIMIT ?",
        [limit]
    ).fetchall()
    return [DocMeta(id=r["id"], title=r["filename"], file_type=r["file_type"] or "unknown") for r in rows]

def get_text(self, doc_id):
    rows = conn.execute(
        "SELECT content FROM file_chunks "              # ← 実テーブル名
        "WHERE document_id=? ORDER BY chunk_index", [doc_id]
    ).fetchall()
    return "\n\n".join(r["content"] for r in rows)[:8000]
```

#### 3-B. `OllamaLLMAdapter` のモデル名を local-rag-chat で使うものに

```python
class OllamaLLMAdapter(LLMAdapter):
    def __init__(self, model: str = "qwen3.5:35b-a3b", url: str = "http://localhost:11434"):
```
社内RAGの推奨モデル `qwen3.5:35b-a3b` のままで OK。
別モデルを使うならここを変更。

#### 3-C. `ChromaRAGAdapter` の embedder 接続

local-rag-chat 側で既に `multilingual-e5-small` モデルがロードされているはずです。
そのインスタンスをそのまま渡します。`app.py` 内の embedder 変数名を確認してください。

---

## Phase 4: app.py に統合 (4 行追加)

`local-rag-chat/app.py` を開いて、**Flask アプリ初期化のあと**、
**他の Blueprint 登録の近く**に追加します:

```python
# ─── 既存コード ───
app = Flask(__name__)
# ... 他の Blueprint や設定 ...
chroma_client = chromadb.PersistentClient(...)
embed_model = SentenceTransformer('multilingual-e5-small')
# ...

# ─── Wiki モジュール統合 ★追加 ───
from wiki_adapters import init_wiki
wiki = init_wiki(
    app,
    db_path='./data/app.db',                                    # ← 実際のDBパス
    chroma_collection=chroma_client.get_collection('documents'),# ← 実際のコレクション名
    embedder=embed_model.encode,                                 # ← 既存の embedder
)
```

### よくあるパターン別の調整

| 状況 | 対応 |
|------|------|
| ChromaDB のコレクション名が違う | `'documents'` → 実際の名前 |
| embedder が SentenceTransformer 以外 | `embed_model.encode` を該当する関数に |
| RAG 統合を一旦オフにしたい | `chroma_collection=None, embedder=None` で OK |
| DB が複数 (ユーザDBと別) | `db_path` をドキュメント DB に向ける |

---

## Phase 5: テンプレート/UI 配置 (任意)

### 5-A. ヘッダにリンク追加 (推奨)

既存のチャット画面テンプレート (例: `templates/chat.html`) のヘッダ部分に:

```html
<a href="/wiki/" class="header-btn" target="_blank">📚 Wiki</a>
```

または既存のメニュー構成に合わせて配置。

### 5-B. 単独ページとしてアクセス

何も追加しなくても `http://server:port/wiki/` で直接アクセス可能。

---

## Phase 6: 起動と動作確認

### ① Flask を再起動

```bash
# systemd で動かしている場合
sudo systemctl restart local-rag-chat
# 直接実行している場合
# Ctrl+C → 起動コマンド再実行
```

起動ログに以下のようなエラーが出ていないか確認:
```
[NG] ImportError: No module named 'wiki_module'  → 配置場所が間違い
[NG] AttributeError: ... DocumentAdapter         → アダプタ実装ミス
[OK] * Running on http://0.0.0.0:5000           → 成功
```

### ② テーブル作成確認

```bash
python3 wiki_module/verify_install.py /path/to/app.db http://localhost:5000
```

期待出力:
```
[1] DBテーブル確認
  ✓ wiki_entities
  ✓ wiki_entity_documents
  ✓ wiki_links
  ✓ wiki_fts
  ✓ docs_wiki_processed
  ✓ wiki_log
  ✓ wiki_daily_digest

[2] エンドポイント疎通
  ✓ GET /wiki/api/stats
  ✓ GET /wiki/api/entities?limit=1
  または △ ログインが必要 (これでもOK、認証が効いている証拠)

[3] Ollama 接続確認
  ✓ Ollama 起動中、モデル数=N
```

### ③ ブラウザでアクセス

```
http://your-server:5000/wiki/
```

→ 「📚 社内 Wiki」画面が表示されればOK。  
最初は空っぽなので、まだエンティティはありません。

---

## Phase 7: 初回バックフィル (既存ドキュメントの取り込み)

### ① 取り込み開始

Wiki 画面の **「📥 取り込み」ボタン** をクリック。  
または curl で:
```bash
curl -X POST http://localhost:5000/wiki/api/backfill
```

バックグラウンドで処理されます。**1 ドキュメントあたり 5〜10 秒** (Ollama 速度依存)。
245 ドキュメントなら約 30 分〜1 時間。

### ② 進捗確認

```bash
curl http://localhost:5000/wiki/api/backfill/status
# {"running": true, "processed_total": 42, ...}
```

または Wiki 画面の上部の **「🔄 バックフィル中」** バッジで確認。

### ③ 取り込み完了後の確認

```bash
curl -s http://localhost:5000/wiki/api/stats | jq
# {"total": 850, "links": 3210, ...}
```

サイドバーに **人物 / 組織 / 製品・技術 / 事件・イベント** のグループが出ていればOK。

---

## Phase 8: 最初の Wiki ページ生成

サイドバーで何か気になるエンティティをクリック → 右側に表示されるページで **「🪄 Wiki を生成」**。

30〜90 秒後、要約 + 詳細マークダウンが表示されます。  
同時に ChromaDB にも投入されるので、これ以降のチャット質問でこの Wiki ページがヒットするようになります。

---

## Phase 9: 検証 — RAG 効果の確認

Wiki 生成前後で同じ質問を投げて、context にどう影響するかを比較:

```
質問例 (社内RAGチャット側で):
「Anthropic 社との契約の主な論点を教えて」

[Wiki 生成前]
→ Anthropic に関連する個別チャンク数件がヒット

[Wiki 生成後]
→ 個別チャンク + Anthropic Wiki ページ (統合要約) がヒット
  → LLM 回答がより包括的に
```

ログ確認 (ChromaDB のクエリ結果):
```python
result = collection.query(query_texts=["Anthropic との契約"], n_results=10)
# metadatas に source_type='wiki' が混じっているか確認
```

---

## トラブルシューティング

| 症状 | 原因 | 対処 |
|------|------|------|
| `wiki_entities not found` | テーブル未作成 | Flask 再起動。`init_wiki()` が呼ばれてない |
| 「取り込み」を押しても何も起きない | DocAdapter の SQL がエラー | Flask ログ確認、SQL を実テーブルに合わせる |
| `[Ollama接続エラー]` | Ollama 未起動 | `ollama serve` 確認 |
| 「database is locked」 | 既存システムが長時間書き込み中 | 通常は自動リトライ。それでも頻発するなら WAL モード確認 |
| Wiki ページが ChromaDB に入らない | `rag_adapter=None` のまま | `init_wiki()` の引数を確認 |
| 検索しても Wiki ヒットしない | ChromaDB のフィルタが効いている | metadata に `source_type='wiki'` で投入されているか確認 |
| UI に CSS が当たらない | static 配信パスの問題 | ブラウザ DevTools で 404 を確認、url_prefix を見直し |

---

## ロールバック (元に戻す)

何かあったら以下で安全にロールバック可能:

```bash
# ① app.py の init_wiki() 呼び出しをコメントアウト
# ② Flask 再起動
# ③ (任意) Wiki テーブルを消す
sqlite3 ./data/app.db <<EOF
DROP TABLE IF EXISTS wiki_entities;
DROP TABLE IF EXISTS wiki_entity_documents;
DROP TABLE IF EXISTS wiki_links;
DROP TABLE IF EXISTS wiki_fts;
DROP TABLE IF EXISTS docs_wiki_processed;
DROP TABLE IF EXISTS wiki_log;
DROP TABLE IF EXISTS wiki_daily_digest;
EOF

# ④ ChromaDB の Wiki エントリ削除 (任意)
python3 -c "
import chromadb
c = chromadb.PersistentClient('/path/to/chroma')
coll = c.get_collection('documents')
ids = coll.get(where={'source_type':'wiki'})['ids']
if ids: coll.delete(ids=ids)
print(f'削除: {len(ids)} 件')
"
```

既存データには影響なし。

---

## 想定工数

| Phase | 内容 | 所要時間 |
|-------|------|---------|
| 0 | Windows 側で梱包 | 5 分 |
| 1 | Linux 側で展開 | 5 分 |
| 2 | スキーマ調査 | 5 分 |
| 3 | アダプター実装 | **30〜60 分** ★ここが本番 |
| 4 | app.py 統合 | 10 分 |
| 5 | UI 配置 | 5 分 |
| 6 | 起動確認 | 5 分 |
| 7 | バックフィル | 30 分 (実行) |
| 8 | 最初のページ生成 | 5 分 |
| 9 | RAG 効果検証 | 30 分 |

**実作業 1.5〜2.5 時間** + バックフィル待ち時間。

---

## 困ったら

- Phase 2 の `inspect_db.py` 出力を見せてもらえれば、`LocalRagDocAdapter` 完成版を作れます
- `app.py` の該当部分 (Blueprint 登録周辺、ChromaDB 初期化部分) を見せてもらえれば、Phase 4 の追加位置を具体的に指定できます
