"""Wiki モジュール用テーブル定義 (DDL)

ホスト DB の既存テーブルとは独立した名前空間 (wiki_* / docs_wiki_*) を使用するため、
同じ SQLite ファイルに同居しても衝突しない。
"""

DDL = r"""
-- ────────────────────────────────────────────────
-- エンティティ本体
-- ────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS wiki_entities (
    id TEXT PRIMARY KEY,
    type TEXT NOT NULL,                  -- 人物|組織|製品・技術|事件・イベント
    canonical_name TEXT NOT NULL,
    aliases TEXT DEFAULT '[]',           -- JSON array
    summary TEXT DEFAULT '',             -- 100〜200字の要約
    content_md TEXT DEFAULT '',          -- LLM生成本文 Markdown
    predictions TEXT DEFAULT '',         -- 今後の予想 (オプション機能)
    web_context TEXT DEFAULT '',         -- Wikipedia から取得した補完情報
    web_url TEXT DEFAULT '',             -- Wikipedia 記事の URL
    web_fetched_at TEXT DEFAULT '',
    language TEXT DEFAULT 'ja',
    mentions_count INTEGER DEFAULT 0,    -- ドキュメント出現回数 (累積)
    view_count INTEGER DEFAULT 0,        -- 閲覧回数 (重要度学習用)
    feedback_score INTEGER DEFAULT 0,    -- 👍/👎 累積 (重要度学習用)
    importance REAL DEFAULT 0,           -- 総合重要度 (自動算出)
    archived INTEGER DEFAULT 0,          -- 上限超過時の自動アーカイブ
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_wiki_entities_type ON wiki_entities(type);
CREATE INDEX IF NOT EXISTS idx_wiki_entities_name ON wiki_entities(canonical_name);
CREATE INDEX IF NOT EXISTS idx_wiki_entities_importance ON wiki_entities(importance DESC);

-- ────────────────────────────────────────────────
-- エンティティ ↔ ドキュメント のマッピング
-- (host側のドキュメントID をそのまま参照)
-- ────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS wiki_entity_documents (
    entity_id TEXT NOT NULL,
    document_id TEXT NOT NULL,           -- ホスト側のドキュメントID
    mention_count INTEGER DEFAULT 1,
    added_at TEXT,
    PRIMARY KEY (entity_id, document_id)
);
CREATE INDEX IF NOT EXISTS idx_wed_doc ON wiki_entity_documents(document_id);

-- ────────────────────────────────────────────────
-- エンティティ間リンク (双方向)
-- ────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS wiki_links (
    from_entity TEXT NOT NULL,
    to_entity TEXT NOT NULL,
    anchor_text TEXT DEFAULT '',
    PRIMARY KEY (from_entity, to_entity)
);
CREATE INDEX IF NOT EXISTS idx_wl_to ON wiki_links(to_entity);

-- ────────────────────────────────────────────────
-- 全文検索 (FTS5)
-- ────────────────────────────────────────────────
CREATE VIRTUAL TABLE IF NOT EXISTS wiki_fts USING fts5(
    entity_id UNINDEXED,
    canonical_name,
    aliases,
    content_md,
    summary,
    tokenize='unicode61'
);

-- ────────────────────────────────────────────────
-- 処理済みドキュメント追跡 (重複処理防止)
-- ────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS docs_wiki_processed (
    document_id TEXT PRIMARY KEY,
    processed_at TEXT,
    status TEXT DEFAULT 'ok'             -- ok | failed | skipped
);

-- ────────────────────────────────────────────────
-- 操作ログ
-- ────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS wiki_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT,
    op TEXT,                             -- ingest|generate|web-fetch|view|feedback
    entity_id TEXT,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_wiki_log_ts ON wiki_log(ts DESC);

-- ────────────────────────────────────────────────
-- 日次更新ダイジェスト
-- ────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS wiki_daily_digest (
    date TEXT PRIMARY KEY,               -- YYYY-MM-DD
    content_md TEXT NOT NULL,
    entity_ids TEXT NOT NULL,            -- JSON array
    created_at TEXT,
    metadata TEXT DEFAULT '{}'
);
"""


def apply(conn):
    """既存の SQLite 接続にスキーマを適用する。"""
    conn.executescript(DDL)
    conn.commit()
