#!/usr/bin/env python3
"""
AI News Curator v4 — カテゴリ・ソース追加対応
==============================================
起動: python app.py
アクセス: http://localhost:5001
"""

import sqlite3, json, re, hashlib, threading, time as _time, queue, secrets, struct
import os, sys, subprocess
from datetime import datetime, timedelta
from functools import wraps
from flask import Flask, jsonify, request, Response, session, redirect
import feedparser, requests

app = Flask(__name__)
DB_PATH = "news.db"

# ─── Default RSS Sources ──────────────────────────────────────
DEFAULT_SOURCES = [
    {"id":"ja_itmedia","name":"ITmedia AI+","url":"https://rss.itmedia.co.jp/rss/2.0/aiplus.xml","category":"tech","language":"ja"},
    {"id":"ja_gigazine","name":"GIGAZINE","url":"https://gigazine.net/news/rss_2.0/","category":"tech","language":"ja"},
    {"id":"ja_publickey","name":"Publickey","url":"https://www.publickey1.jp/atom.xml","category":"tech","language":"ja"},
    {"id":"ja_techcrunch","name":"TechCrunch JP","url":"https://jp.techcrunch.com/feed/","category":"tech","language":"ja"},
    {"id":"ja_hatena","name":"はてブ IT","url":"https://b.hatena.ne.jp/hotentry/it.rss","category":"tech","language":"ja"},
    {"id":"ja_nikkei","name":"日経ビジネス","url":"https://business.nikkei.com/rss/sns/nb.rdf","category":"business","language":"ja"},
    {"id":"ja_toyo","name":"東洋経済","url":"https://toyokeizai.net/list/feed/rss","category":"business","language":"ja"},
    {"id":"ja_diamond","name":"ダイヤモンド","url":"https://diamond.jp/feed/index.xml","category":"business","language":"ja"},
    {"id":"en_techcrunch","name":"TechCrunch","url":"https://techcrunch.com/feed/","category":"tech","language":"en"},
    {"id":"en_ars","name":"Ars Technica","url":"https://feeds.arstechnica.com/arstechnica/index","category":"tech","language":"en"},
    {"id":"en_verge","name":"The Verge","url":"https://www.theverge.com/rss/index.xml","category":"tech","language":"en"},
    {"id":"en_hn","name":"Hacker News","url":"https://hnrss.org/frontpage","category":"tech","language":"en"},
    {"id":"en_bloomberg","name":"Bloomberg","url":"https://feeds.bloomberg.com/markets/news.rss","category":"business","language":"en"},
    {"id":"en_reuters","name":"Reuters Business","url":"https://www.reutersagency.com/feed/?taxonomy=best-sectors&post_type=best","category":"business","language":"en"},
]

DEFAULT_CATEGORIES = [
    {"id":"tech","name":"Tech / AI","icon":"\U0001F4BB"},
    {"id":"business","name":"ビジネス / 経済","icon":"\U0001F4C8"},
]

# ─── Database ──────────────────────────────────────────────────
def get_db():
    # timeout: Python側の接続取得タイムアウト (秒)。バックグラウンドワーカーが長い書込を持っている時の並走用
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    # SQLiteエンジン側のロック待機タイムアウト (ミリ秒)
    conn.execute("PRAGMA busy_timeout=30000")
    return conn

def init_db():
    conn = get_db()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS articles (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT, ai_summary TEXT,
            url TEXT NOT NULL, source TEXT, category TEXT, language TEXT DEFAULT 'ja',
            published TEXT, fetched_at TEXT, relevance_score REAL DEFAULT 0,
            importance_score REAL DEFAULT 0, combined_score REAL DEFAULT 0,
            is_important_news INTEGER DEFAULT 0, feedback TEXT, deep_dive TEXT, speculation TEXT
        );
        CREATE TABLE IF NOT EXISTS user_profile (
            id INTEGER PRIMARY KEY DEFAULT 1, preferences TEXT DEFAULT '{}',
            feedback_history TEXT DEFAULT '[]', updated_at TEXT
        );
        CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS custom_categories (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, icon TEXT DEFAULT ''
        );
        CREATE TABLE IF NOT EXISTS rss_sources (
            id TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL,
            category TEXT NOT NULL, language TEXT DEFAULT 'ja',
            enabled INTEGER DEFAULT 1, is_default INTEGER DEFAULT 0
        );
        -- ─── LLM Wiki tables ───────────────────────────────────
        CREATE TABLE IF NOT EXISTS wiki_entities (
            id TEXT PRIMARY KEY,
            type TEXT NOT NULL,             -- 人物|企業|製品技術|事件イベント
            canonical_name TEXT NOT NULL,
            aliases TEXT DEFAULT '[]',      -- JSON array of alternate names
            content_md TEXT DEFAULT '',     -- AI-generated markdown page body
            summary TEXT DEFAULT '',        -- 1-line for index
            predictions TEXT DEFAULT '',    -- AI-generated speculative "今後の予想"
            web_context TEXT DEFAULT '',    -- Wikipedia等から取得した外部情報
            web_url TEXT DEFAULT '',        -- 取得元URL (Wikipedia)
            web_fetched_at TEXT DEFAULT '', -- 取得時刻
            language TEXT DEFAULT 'ja',
            mentions_count INTEGER DEFAULT 0,
            importance REAL DEFAULT 0,
            archived INTEGER DEFAULT 0,
            created_at TEXT,
            updated_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_wiki_entities_type ON wiki_entities(type);
        CREATE INDEX IF NOT EXISTS idx_wiki_entities_name ON wiki_entities(canonical_name);
        CREATE TABLE IF NOT EXISTS wiki_entity_articles (
            entity_id TEXT NOT NULL,
            article_id TEXT NOT NULL,
            mention_count INTEGER DEFAULT 1,
            added_at TEXT,
            PRIMARY KEY (entity_id, article_id)
        );
        CREATE INDEX IF NOT EXISTS idx_wea_article ON wiki_entity_articles(article_id);
        CREATE TABLE IF NOT EXISTS wiki_links (
            from_entity TEXT NOT NULL,
            to_entity TEXT NOT NULL,
            anchor_text TEXT DEFAULT '',
            PRIMARY KEY (from_entity, to_entity)
        );
        CREATE INDEX IF NOT EXISTS idx_wl_to ON wiki_links(to_entity);
        CREATE VIRTUAL TABLE IF NOT EXISTS wiki_fts USING fts5(
            entity_id UNINDEXED,
            canonical_name,
            aliases,
            content_md,
            summary,
            tokenize='unicode61'
        );
        CREATE TABLE IF NOT EXISTS wiki_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT,
            op TEXT,                        -- ingest|update|lint|query
            entity_id TEXT,
            detail TEXT
        );
        -- Track which articles have been processed for entity extraction
        CREATE TABLE IF NOT EXISTS articles_wiki_processed (
            article_id TEXT PRIMARY KEY,
            processed_at TEXT
        );
        -- ─── Daily Briefing & Cross-topic ──────────────────────
        CREATE TABLE IF NOT EXISTS daily_briefings (
            date TEXT PRIMARY KEY,           -- YYYY-MM-DD
            content_md TEXT NOT NULL,
            article_ids TEXT NOT NULL,       -- JSON array
            entity_ids TEXT NOT NULL,        -- JSON array
            created_at TEXT,
            metadata TEXT DEFAULT '{}'
        );
        CREATE TABLE IF NOT EXISTS crosstopic_analyses (
            id TEXT PRIMARY KEY,             -- hash of sorted(aid,bid)
            article_a TEXT NOT NULL,
            article_b TEXT NOT NULL,
            content_md TEXT NOT NULL,
            created_at TEXT
        );
    """)
    # マイグレーション: 既存DBに新規列が無い場合だけ追加
    try:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(wiki_entities)").fetchall()}
        if "predictions" not in cols:
            conn.execute("ALTER TABLE wiki_entities ADD COLUMN predictions TEXT DEFAULT ''")
        if "web_context" not in cols:
            conn.execute("ALTER TABLE wiki_entities ADD COLUMN web_context TEXT DEFAULT ''")
            conn.execute("ALTER TABLE wiki_entities ADD COLUMN web_url TEXT DEFAULT ''")
            conn.execute("ALTER TABLE wiki_entities ADD COLUMN web_fetched_at TEXT DEFAULT ''")
    except Exception as e:
        print(f"[Migration] wiki_entities columns: {e}")
    # マイグレーション: articles に埋め込み・重複列を追加
    try:
        acols = {row[1] for row in conn.execute("PRAGMA table_info(articles)").fetchall()}
        if "embedding" not in acols:
            conn.execute("ALTER TABLE articles ADD COLUMN embedding BLOB")           # float32ベクトル (struct)
        if "dup_of" not in acols:
            conn.execute("ALTER TABLE articles ADD COLUMN dup_of TEXT DEFAULT ''")    # 近似重複の代表記事id
        if "personal_score" not in acols:
            conn.execute("ALTER TABLE articles ADD COLUMN personal_score REAL DEFAULT 0")  # 好み類似度(0-100)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_articles_dupof ON articles(dup_of)")
    except Exception as e:
        print(f"[Migration] articles columns: {e}")
    # User profile
    if not conn.execute("SELECT id FROM user_profile WHERE id=1").fetchone():
        conn.execute("INSERT INTO user_profile (id,preferences,feedback_history,updated_at) VALUES (1,?,'[]',?)",
            [json.dumps({"liked_keywords":{},"disliked_keywords":{},"liked_sources":{},"disliked_sources":{},"liked_categories":{"tech":5,"business":5}}), datetime.now().isoformat()])
    # Default settings
    for k,v in {"language":"ja","ollama_url":"http://gb10:11434","ollama_model":"gemma4:26b",
                "auto_fetch_enabled":"true","auto_fetch_interval":"30",
                "auto_fetch_categories":json.dumps(["tech","business"]),
                "auto_fetch_languages":json.dumps(["ja"]),"ai_process_limit":"50",
                "wiki_enabled":"true","wiki_max_entities":"800",
                "embed_enabled":"true","embed_model":"nomic-embed-text","dup_threshold":"0.86",
                "gb10_yield_enabled":"true"}.items():
        conn.execute("INSERT OR IGNORE INTO settings (key,value) VALUES (?,?)",[k,v])
    # Auth: secret key (生成済みでなければ新規生成)
    if not conn.execute("SELECT value FROM settings WHERE key='secret_key'").fetchone():
        conn.execute("INSERT INTO settings (key,value) VALUES ('secret_key',?)",[secrets.token_hex(32)])
    # Auth: default password = "admin" (初回のみ)
    if not conn.execute("SELECT value FROM settings WHERE key='auth_password_hash'").fetchone():
        conn.execute("INSERT INTO settings (key,value) VALUES ('auth_password_hash',?)",
                     [hashlib.sha256(b"admin").hexdigest()])
    # Seed default categories
    for cat in DEFAULT_CATEGORIES:
        conn.execute("INSERT OR IGNORE INTO custom_categories (id,name,icon) VALUES (?,?,?)",[cat["id"],cat["name"],cat["icon"]])
    # Seed default sources
    for src in DEFAULT_SOURCES:
        conn.execute("INSERT OR IGNORE INTO rss_sources (id,name,url,category,language,enabled,is_default) VALUES (?,?,?,?,?,1,1)",
            [src["id"],src["name"],src["url"],src["category"],src["language"]])
    conn.commit(); conn.close()

init_db()

# ─── Secret key (DB から読み込み、セッションを永続化) ──────────────
_sk_conn = get_db()
_sk_row = _sk_conn.execute("SELECT value FROM settings WHERE key='secret_key'").fetchone()
app.secret_key = _sk_row["value"] if _sk_row else secrets.token_hex(32)
_sk_conn.close()

# ─── Helpers ───────────────────────────────────────────────────
def get_setting(key, default=""):
    conn = get_db()
    cur = conn.execute("SELECT value FROM settings WHERE key=?",[key])
    row = cur.fetchone(); conn.close()
    return row["value"] if row else default

def get_all_sources(conn=None):
    own = conn is not None
    if not own: conn = get_db()
    cur = conn.execute("SELECT * FROM rss_sources ORDER BY language, category, name")
    rows = [dict(r) for r in cur.fetchall()]
    if not own: conn.close()
    return rows

def get_all_categories(conn=None):
    own = conn is not None
    if not own: conn = get_db()
    cur = conn.execute("SELECT * FROM custom_categories ORDER BY id")
    rows = [dict(r) for r in cur.fetchall()]
    if not own: conn.close()
    return rows

# ─── GB10 の譲り合い（AIアニメ制作システムが優先。2026-10-19 社長決定） ─────────
# GB10 の Ollama は AIアニメ制作システムの動画づくり（夜間実行係）と同じ機械で動いている。動画が GB10 の GPU を使っている間に
# 要約を頼むと、モデルの読み込み・生成と動画の 14B が重なって GB10 が固まる（2026-10-17 夜、実際に固まり休みの間止まった）。
# 動画側が立てる札を `anime.py night busy` で確かめ、立っている間は GB10 に頼まない:
#   - 裏で動く要約・埋め込み・Wiki（ワーカー）は空くまで待つ（社長決定「GB10 が空くまで待つ」。質は gemma4:26b のまま）
#   - 画面からの操作（深掘り・チャット等）は待たせず、このPCの Ollama（fallback）で答える
# 札を確かめられない（GB10 に届かない等）ときは GB10 を使わない（優先は動画。分からないまま GB10 を使わない）。裏のワーカーは
# GB10_UNKNOWN_MAX_SEC までは待ち、それより長く確かめられなければ、これまでどおりこのPCの Ollama で続ける（無期限に止めない）。
# anime.py が無い・設定 gb10_yield_enabled が "true" でないときは確かめない（これまでどおり）。
ANIME_CLI = r"C:\AI\work\HOME\AIアニメ制作システム\anime.py"
GB10_CHECK_SEC = 20    # 確かめた結果を使い回す秒数（anime.py 側は15秒。動画側は札を立ててから45秒は外さない）
GB10_WAIT_SEC = 120    # 待つ間に確かめ直す間隔
GB10_UNKNOWN_MAX_SEC = 600  # 確かめられない状態がこれだけ続いたら、裏のワーカーも GB10 を使わずに次の Ollama へ
_gb10_gate = {"at": None, "busy": False, "reason": "", "unknown_since": None}
_gb10_lock = threading.Lock()
_bg = threading.local()  # 裏で動くワーカーの印（wait=True なら GB10 が空くまで待ってよい）

def gb10_busy():
    """(動画が GB10 を使っているか True/False・確かめられなければ None, 説明)。確かめている最中に別のスレッドから呼ばれたら、
    前の結果（無ければ None）。"""
    if get_setting("gb10_yield_enabled", "true") != "true" or not os.path.isfile(ANIME_CLI):
        return False, ""
    if not _gb10_lock.acquire(blocking=False):
        g = _gb10_gate
        return (g["busy"], g["reason"]) if g["at"] is not None else (None, "GB10 の空きを確かめています")
    try:
        now = _time.monotonic()
        if _gb10_gate["at"] is not None and now - _gb10_gate["at"] < GB10_CHECK_SEC:
            return _gb10_gate["busy"], _gb10_gate["reason"]
        busy, reason = None, "GB10 の空きを確かめられません"
        try:
            kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
            exe = sys.executable
            if os.path.basename(exe).lower() == "pythonw.exe" and os.path.isfile(os.path.join(os.path.dirname(exe), "python.exe")):
                exe = os.path.join(os.path.dirname(exe), "python.exe")  # 答えの1行を確実に読む（窓は CREATE_NO_WINDOW で出さない）
            r = subprocess.run([exe, ANIME_CLI, "night", "busy"], capture_output=True, timeout=90,
                               stdin=subprocess.DEVNULL, cwd=os.path.dirname(ANIME_CLI), **kw)
            lines = r.stdout.decode("utf-8", "replace").strip().splitlines()
            d = json.loads(lines[-1]) if lines else {}
            if isinstance(d, dict) and isinstance(d.get("busy"), bool):
                busy, reason = d["busy"], str(d.get("reason") or "")[:200]
            elif isinstance(d, dict):
                reason = f"GB10 の空きを確かめられません: {str(d.get('error') or '')[:150]}"
        except Exception as e:
            reason = f"GB10 の空きを確かめられません: {type(e).__name__}"
        now = _time.monotonic()
        unknown_since = (_gb10_gate["unknown_since"] or now) if busy is None else None
        _gb10_gate.update(at=now, busy=busy, reason=reason, unknown_since=unknown_since)
        return busy, reason
    finally:
        _gb10_lock.release()

def _gb10_unknown_too_long():
    since = _gb10_gate.get("unknown_since")
    return since is not None and _time.monotonic() - since >= GB10_UNKNOWN_MAX_SEC

def gb10_turn(url):
    """url（GB10 の Ollama）を今使ってよいか。GB10 以外の url は常に True。動画が使っている間、裏のワーカーは空くまで待って
    True、画面からの操作は False（次の Ollama＝このPC へ）。確かめられない状態が GB10_UNKNOWN_MAX_SEC 続いたら、裏のワーカーも
    False（これまでどおりこのPCの Ollama で続ける）。待つのはトランザクションの外だけ（呼ぶ側が先に commit する）。"""
    if url != get_setting("ollama_url", "http://gb10:11434"):
        return True
    busy, reason = gb10_busy()
    if busy is False:
        return True
    if not getattr(_bg, "wait", False) or (busy is None and _gb10_unknown_too_long()):
        return False
    print(f"[GB10] {'動画づくりが GB10 を使っているため' if busy else 'GB10 の空きを確かめられないため'}、待ちます（{reason}）", flush=True)
    while busy is not False:
        _time.sleep(GB10_WAIT_SEC)
        busy, reason = gb10_busy()
        if busy is None and _gb10_unknown_too_long():
            print(f"[GB10] {GB10_UNKNOWN_MAX_SEC // 60}分確かめられないため、このPCの Ollama で続けます（{reason}）", flush=True)
            return False
    print("[GB10] 空いたので続けます", flush=True)
    return True

# ─── Ollama ────────────────────────────────────────────────────
def ollama_generate(prompt, max_retries=2):
    # GB10(primary)優先 → 停止時はローカル(fallback)へ自動切替。動画が GB10 を使っている間は gb10_turn に従う
    primary  = (get_setting("ollama_url","http://gb10:11434"), get_setting("ollama_model","gemma4:26b"))
    fallback = (get_setting("ollama_fallback_url","http://localhost:11434"),
                get_setting("ollama_fallback_model","llama3.1:8b"))
    hosts = [primary] + ([fallback] if fallback != primary else [])
    last = "[AI応答なし]"
    for (url, model) in hosts:
        if not gb10_turn(url):
            continue  # 画面からの操作: 動画が GB10 を使っているので、このPCの Ollama で答える
        for attempt in range(max_retries):
            if attempt and not gb10_turn(url):
                break  # やり直しの前にも確かめる（その間に動画が使い始めたら GB10 に頼まない）
            try:
                payload = {"model": model, "prompt": prompt, "stream": False}
                # gpt-oss / qwen3 系は reasoning(think)で可視出力が空/汚れるため抑制。
                if "gpt-oss" in model or "qwen3" in model:
                    payload["think"] = False
                resp = requests.post(f"{url}/api/generate", json=payload, timeout=120)
                if resp.status_code == 200: return resp.json().get("response","").strip()
            except requests.exceptions.ConnectionError:
                last = "[Ollama未接続] GB10・ローカルとも応答なし。ollama serve を確認してください"
                break  # このホストは不通 → 次（フォールバック）へ
            except Exception as e:
                last = f"[AI処理エラー] {str(e)[:100]}"
                if attempt == max_retries-1: break
    return last

# ─── Embeddings (意味ベクトル) ─────────────────────────────────
def ollama_embed(text):
    """Ollamaで埋め込みベクトルを取得。GB10優先→ローカルfallback。失敗時はNone。"""
    if not text or not text.strip():
        return None
    model = get_setting("embed_model", "nomic-embed-text")
    hosts = [get_setting("ollama_url", "http://gb10:11434"),
             get_setting("ollama_fallback_url", "http://localhost:11434")]
    seen = set()
    for url in hosts:
        if url in seen: continue
        seen.add(url)
        if not gb10_turn(url):
            continue  # 画面からの検索: 動画が GB10 を使っているので、このPCの Ollama で埋め込む
        try:
            # /api/embed はモデルの文脈の長さを越える文を切り詰める（古い /api/embeddings は切り詰めずに HTTP 500。
            # nomic-embed-text は 3000 字で埋め込めなかった。2026-10-29）。向きは同じで長さが1にそろう（前のは約22）
            # ので、cosine はそのまま・平均を取る _centroid は1件ずつ長さをそろえてから足す
            resp = requests.post(f"{url}/api/embed",
                                 json={"model": model, "input": text[:2000]}, timeout=60)
            if resp.status_code == 200:
                vecs = resp.json().get("embeddings") or []
                if vecs and vecs[0]: return [float(x) for x in vecs[0]]
        except requests.exceptions.ConnectionError:
            continue  # このホストは不通 → 次へ
        except Exception as e:
            print(f"[Embed] {url}: {str(e)[:80]}")
    return None

def pack_vec(vec):
    return struct.pack(f"{len(vec)}f", *vec) if vec else None

def unpack_vec(blob):
    if not blob: return None
    return list(struct.unpack(f"{len(blob)//4}f", blob))

def cosine(a, b):
    if not a or not b or len(a) != len(b): return 0.0
    dot = s1 = s2 = 0.0
    for x, y in zip(a, b):
        dot += x*y; s1 += x*x; s2 += y*y
    if s1 == 0 or s2 == 0: return 0.0
    return dot / ((s1**0.5)*(s2**0.5))

def article_embed_text(title, ai_summary, summary=""):
    return f"{title or ''}\n{(ai_summary or summary or '')[:800]}".strip()

def store_embedding(conn, article_id, vec):
    """埋め込みを保存し、近似重複検出＋好み補正を行う。"""
    if not vec: return
    conn.execute("UPDATE articles SET embedding=? WHERE id=?", [pack_vec(vec), article_id])
    try:
        detect_duplicate(conn, article_id, vec)
    except Exception as e:
        print(f"[Dedup] {article_id}: {str(e)[:80]}")
    try:
        apply_personalization_one(conn, article_id, vec)
    except Exception as e:
        print(f"[Personalize] {article_id}: {str(e)[:80]}")

# ─── パーソナライズ (好み補正) ──────────────────────────────────
def _centroid(conn, feedback, limit=200):
    rows = conn.execute(
        "SELECT embedding FROM articles WHERE feedback=? AND embedding IS NOT NULL "
        "ORDER BY fetched_at DESC LIMIT ?", [feedback, limit]
    ).fetchall()
    vecs = [unpack_vec(r["embedding"]) for r in rows]
    # 長さを1にそろえてから足す（/api/embeddings の頃の埋め込みは長さ約22・/api/embed からは1。そろえないと古いものばかり効く）
    vecs = [[x/s for x in v] for v in vecs if (s := sum(x*x for x in v) ** 0.5) > 0]
    if not vecs: return None
    n = len(vecs[0]); acc = [0.0]*n
    for v in vecs:
        for i in range(n): acc[i] += v[i]
    return [x/len(vecs) for x in acc]

def get_pref_vector(conn):
    """好み(like)の重心から嫌い(dislike)の重心を差し引いた「嗜好ベクトル」。無ければNone。"""
    lp = _centroid(conn, "like")
    dp = _centroid(conn, "dislike")
    if lp is None and dp is None: return None
    if lp is None: return [-0.5*x for x in dp]
    if dp is None: return lp
    return [lp[i]-0.5*dp[i] for i in range(len(lp))]

def _personal_from(vec, pref):
    if not pref: return 0.0, 0.0
    c = cosine(vec, pref)
    return round((c+1)/2*100, 1), c*15.0   # (表示用0-100, 総合スコアへの加点±15)

def apply_personalization_one(conn, article_id, vec, pref="__auto__"):
    if pref == "__auto__": pref = get_pref_vector(conn)
    row = conn.execute("SELECT relevance_score,importance_score FROM articles WHERE id=?", [article_id]).fetchone()
    if not row: return
    base = 0.6*(row["relevance_score"] or 0) + 0.4*(row["importance_score"] or 0)
    personal, adj = _personal_from(vec, pref)
    conn.execute("UPDATE articles SET personal_score=?, combined_score=? WHERE id=?",
                 [personal, max(0.0, min(100.0, base+adj)), article_id])

def recompute_personalization():
    """全記事の combined_score を base(関心/重要) + 好み補正 で再計算する（冪等）。"""
    conn = get_db()
    pref = get_pref_vector(conn)
    rows = conn.execute("SELECT id,relevance_score,importance_score,embedding FROM articles WHERE embedding IS NOT NULL").fetchall()
    for r in rows:
        base = 0.6*(r["relevance_score"] or 0) + 0.4*(r["importance_score"] or 0)
        personal, adj = _personal_from(unpack_vec(r["embedding"]), pref)
        conn.execute("UPDATE articles SET personal_score=?, combined_score=? WHERE id=?",
                     [personal, max(0.0, min(100.0, base+adj)), r["id"]])
    conn.commit(); conn.close()
    return len(rows)

def detect_duplicate(conn, article_id, vec):
    """新記事のベクトルを既存の代表記事群と比較し、閾値以上なら dup_of を設定する。
    同じ出来事を複数ソースが報じたケースを1つに集約するための土台。"""
    thr = float(get_setting("dup_threshold", "0.86"))
    row = conn.execute("SELECT language FROM articles WHERE id=?", [article_id]).fetchone()
    if not row: return
    lang = row["language"]
    # 比較対象は「代表記事(dup_ofが空)・同言語・埋め込みあり・自分以外」の直近400件
    cands = conn.execute(
        "SELECT id, embedding FROM articles "
        "WHERE id!=? AND language=? AND embedding IS NOT NULL "
        "AND (dup_of IS NULL OR dup_of='') "
        "ORDER BY fetched_at DESC LIMIT 400", [article_id, lang]
    ).fetchall()
    best_id, best = None, thr
    for c in cands:
        sim = cosine(vec, unpack_vec(c["embedding"]))
        if sim >= best:
            best, best_id = sim, c["id"]
    if best_id:
        conn.execute("UPDATE articles SET dup_of=? WHERE id=?", [best_id, article_id])

def ai_summarize(title,content,language="ja"):
    if language=="ja": return ollama_generate(f"以下のニュース記事を3行以内で日本語で要約。重要ポイントを簡潔に。\n\nタイトル: {title}\n内容: {content[:1500]}\n\n要約:")
    return ollama_generate(f"Summarize in 3 lines or less.\n\nTitle: {title}\nContent: {content[:1500]}\n\nSummary:")

def ai_score_article(title,summary,user_prefs,language="ja"):
    ps = json.dumps(user_prefs,ensure_ascii=False)
    if language=="ja":
        prompt = f"ニュース評価AI。2軸で0-100点。\n1. relevance: ユーザー関心度\n2. importance: 社会的重要度\nユーザーの好み: {ps}\n記事: {title}\n要約: {summary[:500]}\nJSON形式のみ: {{\"relevance\": 数値, \"importance\": 数値}}"
    else:
        prompt = f"Score 0-100:\n1. relevance\n2. importance\nPrefs: {ps}\nTitle: {title}\nSummary: {summary[:500]}\nJSON only: {{\"relevance\":N,\"importance\":N}}"
    result = ollama_generate(prompt)
    try:
        m = re.search(r'\{[^}]+\}',result)
        if m:
            s = json.loads(m.group())
            return {"relevance":min(100,max(0,s.get("relevance",50))),"importance":min(100,max(0,s.get("importance",50)))}
    except: pass
    return {"relevance":50,"importance":50}

def ai_deep_dive(title,summary,language="ja"):
    if language=="ja": return ollama_generate(f"ニュースの深堀り分析:\nタイトル: {title}\n要約: {summary}\n\n1. 背景 2. 影響 3. 関連トピック 4. 注目ポイント\n各2-3文で。")
    return ollama_generate(f"Deep dive:\nTitle: {title}\nSummary: {summary}\n\n1. Background 2. Impact 3. Related 4. Key points\n2-3 sentences each.")

def ai_speculate(title,summary,language="ja"):
    if language=="ja": return ollama_generate(f"AIとして憶測:\nタイトル: {title}\n要約: {summary}\n\n1. 短期(1-3ヶ月) 2. 中期(3-12ヶ月) 3. 長期(1年+) 4. リスク\n各2-3文。")
    return ollama_generate(f"Speculate:\nTitle: {title}\nSummary: {summary}\n\n1. Short-term 2. Medium-term 3. Long-term 4. Risks\n2-3 sentences each.")

# ─── LLM Wiki: Entity Extraction ───────────────────────────────
ENTITY_TYPES = {"人物", "企業", "製品・技術", "事件・イベント"}
ENTITY_TYPES_EN_MAP = {"person": "人物", "company": "企業", "technology": "製品・技術", "event": "事件・イベント"}

def ai_extract_entities(title, summary, language="ja"):
    """記事からエンティティを抽出してJSONで返す。[{name,type,role}, ...]"""
    if language == "ja":
        prompt = (
            "以下のニュース記事から重要なエンティティを抽出してください。\n"
            "対象タイプ: 人物 / 企業 / 製品・技術 / 事件・イベント\n\n"
            f"タイトル: {title}\n"
            f"内容: {(summary or '')[:1000]}\n\n"
            "厳密にJSON形式のみで回答 (他のテキスト・コードブロック禁止):\n"
            '{"entities":[{"name":"正式名称","type":"人物|企業|製品・技術|事件・イベント","role":"記事中の役割を1文"}]}\n'
            "ルール:\n"
            "- 最大8個まで、重要度の高い順\n"
            "- 曖昧な固有名詞や一般名詞は除外\n"
            "- 名前は記事の表記をそのまま使用"
        )
    else:
        prompt = (
            "Extract important entities from this news article.\n"
            "Types: person / company / technology / event\n\n"
            f"Title: {title}\n"
            f"Content: {(summary or '')[:1000]}\n\n"
            "Respond with strict JSON only (no other text, no code blocks):\n"
            '{"entities":[{"name":"canonical name","type":"person|company|technology|event","role":"one-sentence role in article"}]}\n'
            "Rules:\n- Max 8, ordered by importance\n- Skip vague or generic terms\n- Use names as written in the article"
        )
    result = ollama_generate(prompt, max_retries=1)
    if not result or result.startswith("["):
        return []
    try:
        m = re.search(r'\{[\s\S]*\}', result)
        if not m:
            return []
        data = json.loads(m.group())
        ents = data.get("entities", []) or []
        cleaned = []
        for e in ents:
            if not isinstance(e, dict): continue
            name = (e.get("name") or "").strip()
            etype = (e.get("type") or "").strip()
            # English -> JA normalization
            if etype in ENTITY_TYPES_EN_MAP:
                etype = ENTITY_TYPES_EN_MAP[etype]
            if not name or len(name) > 80 or etype not in ENTITY_TYPES:
                continue
            cleaned.append({
                "name": name,
                "type": etype,
                "role": (e.get("role") or "")[:250]
            })
        return cleaned[:10]
    except Exception as ex:
        print(f"[ExtractEntities Parse Error] {ex}: {result[:200]}")
        return []

def _normalize_name(s):
    return re.sub(r'\s+', ' ', (s or '').strip().lower())

def _entity_id(type_label, canonical_name):
    return hashlib.md5(f"{type_label}:{_normalize_name(canonical_name)}".encode()).hexdigest()[:16]

def _refresh_entity_fts(conn, eid):
    conn.execute("DELETE FROM wiki_fts WHERE entity_id=?", [eid])
    row = conn.execute(
        "SELECT id, canonical_name, aliases, content_md, summary FROM wiki_entities WHERE id=?", [eid]
    ).fetchone()
    if row:
        conn.execute(
            "INSERT INTO wiki_fts (entity_id, canonical_name, aliases, content_md, summary) VALUES (?,?,?,?,?)",
            [row["id"], row["canonical_name"], row["aliases"] or "", row["content_md"] or "", row["summary"] or ""]
        )

def wiki_ingest_article(article_id):
    """記事を読み取り、エンティティを抽出してWikiに取り込む。重複実行は安全 (articles_wiki_processed でブロック)"""
    conn = get_db()
    art = conn.execute("SELECT id,title,ai_summary,summary,language,importance_score FROM articles WHERE id=?", [article_id]).fetchone()
    if not art:
        conn.close(); return 0
    if conn.execute("SELECT 1 FROM articles_wiki_processed WHERE article_id=?", [article_id]).fetchone():
        conn.close(); return 0
    # AI要約が未生成 or エラー文字列の場合はスキップ (次回再試行)
    ai_sum = art["ai_summary"] or ""
    if not ai_sum or ai_sum.startswith("["):
        conn.close(); return 0

    lang = art["language"] or "ja"
    summary_text = ai_sum or art["summary"] or ""
    try:
        entities = ai_extract_entities(art["title"], summary_text, lang)
    except Exception as e:
        print(f"[WikiIngest Error] extract failed for {article_id}: {e}")
        conn.close(); return 0

    now = datetime.now().isoformat()
    upserted = []
    art_importance = art["importance_score"] or 50
    for ent in entities:
        eid = _entity_id(ent["type"], ent["name"])
        existing = conn.execute("SELECT id, aliases, importance, mentions_count FROM wiki_entities WHERE id=?", [eid]).fetchone()
        if existing:
            aliases = json.loads(existing["aliases"] or "[]")
            if ent["name"] not in aliases:
                aliases.append(ent["name"])
                aliases = list(dict.fromkeys(aliases))[:10]
            new_imp = max(existing["importance"] or 0, art_importance)
            conn.execute(
                "UPDATE wiki_entities SET mentions_count=mentions_count+1, updated_at=?, aliases=?, importance=? WHERE id=?",
                [now, json.dumps(aliases, ensure_ascii=False), new_imp, eid]
            )
        else:
            conn.execute(
                "INSERT INTO wiki_entities (id,type,canonical_name,aliases,summary,language,mentions_count,importance,created_at,updated_at) "
                "VALUES (?,?,?,'[]',?,?,1,?,?,?)",
                [eid, ent["type"], ent["name"], ent["role"][:200], lang, art_importance, now, now]
            )
        conn.execute(
            "INSERT OR IGNORE INTO wiki_entity_articles (entity_id, article_id, mention_count, added_at) VALUES (?,?,1,?)",
            [eid, article_id, now]
        )
        upserted.append(eid)

    # 共起エンティティ同士を双方向リンク
    for i in range(len(upserted)):
        for j in range(len(upserted)):
            if i == j: continue
            conn.execute(
                "INSERT OR IGNORE INTO wiki_links (from_entity, to_entity, anchor_text) VALUES (?,?,?)",
                [upserted[i], upserted[j], ""]
            )

    for eid in upserted:
        _refresh_entity_fts(conn, eid)

    conn.execute("INSERT OR IGNORE INTO articles_wiki_processed (article_id, processed_at) VALUES (?,?)",
                 [article_id, now])
    conn.execute("INSERT INTO wiki_log (ts, op, detail) VALUES (?,'ingest',?)",
                 [now, f"article={article_id} entities={len(upserted)}"])
    conn.commit(); conn.close()
    return len(upserted)

def wiki_soft_archive_if_needed(max_entities=800):
    """エンティティが上限超過時、重要度・言及回数の低い順に archived=1 にする"""
    conn = get_db()
    total = conn.execute("SELECT COUNT(*) as c FROM wiki_entities WHERE archived=0").fetchone()["c"]
    if total <= max_entities:
        conn.close(); return 0
    excess = total - max_entities
    rows = conn.execute(
        "SELECT id FROM wiki_entities WHERE archived=0 "
        "ORDER BY importance ASC, mentions_count ASC, updated_at ASC LIMIT ?", [excess]
    ).fetchall()
    for r in rows:
        conn.execute("UPDATE wiki_entities SET archived=1 WHERE id=?", [r["id"]])
    conn.commit(); conn.close()
    return len(rows)

def _parse_wiki_gen_response(result):
    """LLM応答から summary と content_md を抽出。不完全JSON/生Markdownにも対応。"""
    text = (result or "").strip()
    # コードフェンス除去
    text = re.sub(r'^```(?:json|markdown)?\s*\n?', '', text)
    text = re.sub(r'\n?\s*```\s*$', '', text)

    summary_out = ""
    content_md_out = ""

    # 1. 厳密JSONパース試行
    m = re.search(r'\{[\s\S]*\}', text)
    if m:
        try:
            data = json.loads(m.group())
            summary_out = (data.get("summary") or "").strip()
            content_md_out = (data.get("content_md") or "").strip()
            # LLMが二重エスケープ (\\n) で返すケースへの安全網
            if '\\n' in summary_out:
                summary_out = summary_out.replace('\\n', '\n')
            if '\\n' in content_md_out:
                content_md_out = content_md_out.replace('\\n', '\n')
        except Exception:
            pass

    # 2. 寛容抽出: フィールド名アンカー (JSON破損時)
    if not summary_out:
        m_sum = re.search(r'"summary"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
        if m_sum:
            summary_out = m_sum.group(1).replace('\\n', '\n').replace('\\"', '"').strip()
    if not content_md_out:
        m_md = re.search(r'"content_md"\s*:\s*"(.*)', text, re.DOTALL)
        if m_md:
            raw = m_md.group(1)
            # 末尾の "}  や " を除去
            raw = re.sub(r'"\s*\}?\s*$', '', raw.rstrip())
            raw = raw.replace('\\n', '\n').replace('\\"', '"').replace('\\\\', '\\')
            content_md_out = raw.strip()

    # 3. JSONの痕跡なし → プレーンMarkdownとして扱う
    if not content_md_out and not summary_out:
        # JSONボイラープレート(中括弧・キー名)の残骸だけ除去
        cleaned = re.sub(r'^\s*\{\s*"[^"]+"\s*:\s*"?', '', text)
        cleaned = re.sub(r'"\s*\}\s*$', '', cleaned)
        content_md_out = cleaned.strip()

    # 4. summaryが空なら content_md の本文先頭から生成
    if not summary_out and content_md_out:
        body = re.sub(r'^#+\s.*$', '', content_md_out, flags=re.MULTILINE).strip()
        first = re.split(r'(?<=[。．.!?！？])\s+', body)[:3]
        summary_out = "".join(first)[:250]

    return summary_out, content_md_out


def wikipedia_lookup(name, lang="ja", timeout=8):
    """Wikipediaで名前を検索しトップ記事の要約を取得する。失敗時 None を返す。
    APIキー不要・無料。User-Agentは礼儀として送付。"""
    if not name or not name.strip():
        return None
    headers = {"User-Agent": "AI-News-Curator/1.0 (local app; entity enrichment)"}
    base = f"https://{lang}.wikipedia.org"
    try:
        # ① OpenSearch でトップ候補を引く
        r = requests.get(f"{base}/w/api.php", params={
            "action": "opensearch",
            "search": name,
            "limit": "3",
            "namespace": "0",
            "format": "json"
        }, headers=headers, timeout=timeout)
        r.raise_for_status()
        data = r.json()
        # data = [query, [titles], [descriptions], [urls]]
        if not isinstance(data, list) or len(data) < 4 or not data[1]:
            return None
        title = data[1][0]
        # ② REST API で要約取得
        r2 = requests.get(
            f"{base}/api/rest_v1/page/summary/{requests.utils.quote(title, safe='')}",
            headers=headers, timeout=timeout
        )
        if r2.status_code != 200:
            return None
        s = r2.json()
        return {
            "title": s.get("title", title),
            "description": s.get("description", "") or "",
            "extract": s.get("extract", "") or "",
            "url": (s.get("content_urls") or {}).get("desktop", {}).get("page", "") or f"{base}/wiki/{title}",
            "thumbnail": (s.get("thumbnail") or {}).get("source", "") or "",
        }
    except requests.exceptions.Timeout:
        print(f"[WikipediaLookup] timeout: {name}")
        return None
    except Exception as e:
        print(f"[WikipediaLookup] {name}: {e}")
        return None


def wiki_fetch_web_context(entity_id, force=False):
    """エンティティの外部情報(Wikipedia)を取得し DB に保存する。
    force=False で既に取得済みの場合はキャッシュを返す。"""
    conn = get_db()
    e = conn.execute("SELECT * FROM wiki_entities WHERE id=?", [entity_id]).fetchone()
    if not e:
        conn.close()
        raise ValueError(f"entity not found: {entity_id}")
    cols = e.keys()
    if not force and ("web_context" in cols) and (e["web_context"] or "").strip():
        result = {
            "extract": e["web_context"],
            "url": (e["web_url"] if "web_url" in cols else "") or "",
            "title": e["canonical_name"],
            "cached": True
        }
        conn.close()
        return result
    name = e["canonical_name"]
    lang = e["language"] or "ja"
    conn.close()
    info = wikipedia_lookup(name, lang)
    if not info or not info.get("extract"):
        return {"extract": "", "url": "", "title": name, "cached": False, "not_found": True}
    extract = info["extract"][:3000]
    desc = info.get("description") or ""
    combined = (f"_{desc}_\n\n" if desc else "") + extract
    now = datetime.now().isoformat()
    # 書き込み (ロック競合リトライ)
    last_err = None
    for attempt in range(4):
        try:
            conn = get_db()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "UPDATE wiki_entities SET web_context=?, web_url=?, web_fetched_at=?, updated_at=? WHERE id=?",
                    [combined, info.get("url", ""), now, now, entity_id]
                )
                conn.execute(
                    "INSERT INTO wiki_log (ts, op, detail) VALUES (?,'web-fetch',?)",
                    [now, f"{entity_id} ({name}) wikipedia title={info.get('title')} chars={len(combined)}"]
                )
                conn.commit()
                break
            finally:
                conn.close()
        except sqlite3.OperationalError as oe:
            last_err = oe
            if "locked" in str(oe).lower() and attempt < 3:
                _time.sleep(1.5 * (attempt + 1))
                continue
            raise
    return {
        "extract": combined,
        "url": info.get("url", ""),
        "title": info.get("title", name),
        "cached": False,
        "not_found": False
    }


def wiki_generate_predictions(ent_name, ent_type, summary_text, content_md_text, article_block, lang="ja"):
    """既知の事実を元にAIが『今後の予想』を書く。本体と違い、推測・仮定・展望表現を許可する。
    Markdownのみ返却 (JSON不要)。失敗時は空文字を返す (致命的エラーにしない)。"""
    if lang == "ja":
        prompt = (
            f"あなたはアナリストです。以下の事実から、「{ent_name}」({ent_type})の今後の展開を予想してください。\n\n"
            f"【対象の概要】\n{summary_text}\n\n"
            f"【既知の動向 (事実)】\n{content_md_text}\n\n"
            f"【参考記事 (要約のみ)】\n{article_block}\n"
            "【出力ルール】\n"
            "- プレーンMarkdown。見出し (## 等) は使わない。\n"
            "- 箇条書きで3〜5項目。各項目は2〜3文 (80〜150字)。\n"
            "- 各行の先頭は半角ハイフン `- ` で始める。\n"
            "- 短期 (数ヶ月)・中期 (1年程度)・長期 (2年以上) の視点をバランスよく混ぜる。\n"
            "- 各予想は事実から合理的に導かれるものにする。どの事実を根拠にしたかを軽く示す (例:「〜の発表を受け」「〜の動きから」)。\n"
            "- 推測であることが伝わる表現を必ず使う:「〜する可能性がある」「〜が想定される」「〜に向かうと考えられる」「〜なら〜も起こり得る」。\n"
            "- 断定表現 (「〜する」「〜である」の言い切り) や数値の具体予想は避ける。\n"
            "- 参考記事に全く根拠がない荒唐無稽な予想は書かない。\n\n"
            "出力はMarkdownテキストのみ。前置き・後書き・JSON・コードブロック禁止。"
        )
    else:
        prompt = (
            f"You are an analyst. Based on the facts below, predict future developments for '{ent_name}' ({ent_type}).\n\n"
            f"[Overview]\n{summary_text}\n\n"
            f"[Known facts]\n{content_md_text}\n\n"
            f"[Reference articles]\n{article_block}\n"
            "[Rules]\n"
            "- Plain Markdown. No ## headings.\n"
            "- 3-5 bullet items, each 2-3 sentences (80-150 chars). Start with `- `.\n"
            "- Mix short-term (months), medium-term (~1 year), long-term (2+ years) perspectives.\n"
            "- Ground each prediction in the facts. Briefly indicate the basis ('Given X', 'Building on Y').\n"
            "- Always use hedging language: 'may', 'is likely to', 'could lead to', 'if ... then ...'.\n"
            "- Avoid definitive claims or specific numeric forecasts.\n"
            "- No wild speculation unsupported by the articles.\n\n"
            "Output Markdown text only. No preamble, no JSON, no code blocks."
        )
    try:
        result = ollama_generate(prompt, max_retries=2)
        if not result or result.startswith("["):
            return ""
        # コードフェンス・前置きの軽いクリーンアップ
        text = result.strip()
        text = re.sub(r'^```(?:markdown)?\s*\n?', '', text)
        text = re.sub(r'\n?\s*```\s*$', '', text)
        # 先頭の空行を削除
        text = text.strip()
        # 長さ上限
        return text[:2000]
    except Exception as e:
        print(f"[WikiPredictions Error] {ent_name}: {e}")
        return ""


def wiki_generate_entity_page(entity_id, force=False):
    """関連記事を集約して、エンティティの概要(summary)と詳細本文(content_md)を LLM で生成する。
    force=False かつ content_md が既に存在する場合はスキップして既存値を返す。"""
    conn = get_db()
    e = conn.execute("SELECT * FROM wiki_entities WHERE id=?", [entity_id]).fetchone()
    if not e:
        conn.close()
        raise ValueError(f"entity not found: {entity_id}")
    if not force and e["content_md"]:
        result = {
            "summary": e["summary"] or "",
            "content_md": e["content_md"] or "",
            "predictions": (e["predictions"] if "predictions" in e.keys() else "") or "",
            "cached": True
        }
        conn.close()
        return result
    # 関連記事 (重要度+新しさ) 最大8件
    arts = conn.execute(
        "SELECT a.title, a.ai_summary, a.summary, a.source, a.published "
        "FROM wiki_entity_articles wea JOIN articles a ON a.id=wea.article_id "
        "WHERE wea.entity_id=? AND a.ai_summary IS NOT NULL AND a.ai_summary NOT LIKE '[%' "
        "ORDER BY a.importance_score DESC, a.published DESC LIMIT 10",
        [entity_id]
    ).fetchall()
    conn.close()
    if not arts:
        raise ValueError("関連記事(AI要約済み)が0件のため生成できません")

    ent_name = e["canonical_name"]
    ent_type = e["type"]
    lang = e["language"] or "ja"

    article_block = ""
    for i, a in enumerate(arts, 1):
        body = (a["ai_summary"] or a["summary"] or "")[:800]
        pub = (a["published"] or "")[:10]
        article_block += f"[記事{i}] ({a['source']}, {pub}) {a['title']}\n  {body}\n\n"

    n_arts = len(arts)
    target = "200〜400字" if n_arts < 4 else ("400〜700字" if n_arts < 7 else "600〜1000字")

    if lang == "ja":
        prompt = (
            f"あなたはニュースを一次情報とする百科事典ライターです。対象: 「{ent_name}」({ent_type})。\n"
            f"参考記事{n_arts}件のみを情報源とし、記事に書かれた事実だけで解説ページを書いてください。\n\n"
            f"【参考記事】\n{article_block}"
            "【絶対ルール (違反は失敗とみなす)】\n"
            "1. 参考記事に明記されていない事実・日付・数値・発言・人物関係は一切書かない。\n"
            "2. 推測・予想・比喩・一般論・決まり文句を禁止する。具体的には以下の表現を使わない:\n"
            "   「〜とされている」「〜と思われる」「〜が期待される」「〜だろう」「〜かもしれない」「多くの」「一部の」\n"
            "3. 情報が不足しているセクションは作らない。空白のまま何か書くのではなく、見出しごと省略する。\n"
            "4. 参考記事に登場しない人名・組織名・製品名・数値・日付を新たに出さない。\n"
            "5. 冗長な前置きを繰り返さない (例:「〜氏の政権期間中には」を毎段落で使わない)。\n"
            "6. 事実は複数記事で裏取りされたものを優先。単一記事由来の主張はその旨が伝わる書き方にする。\n\n"
            "【出力形式】厳密にJSONのみ。コードブロック・前置き・末尾コメント禁止。改行はJSON文字列内で \\n にエスケープ:\n"
            '{"summary":"...","content_md":"..."}\n\n'
            "【summary の書式】\n"
            "- プレーンな散文(平文)で2〜3文、80〜150字。\n"
            "- 箇条書き・番号・Markdownは使わない。「1.」「2.」「-」「##」禁止。\n"
            "- 対象が何者かと、最も重要な事実1〜2点を述べる。\n\n"
            f"【content_md の書式】\n"
            f"- 目標 {target}。見出しは ## のみ。見出し前後に必ず空行を入れる (段落区切りのため)。\n"
            "- 以下の候補見出しから、記事に該当内容がある場合だけ採用:\n"
            "  ## 主な動向 / ## 最近の発表・決定 / ## 関連製品・プロジェクト / ## 関連人物・組織 / ## 影響\n"
            "- 各セクションは冒頭に導入1〜2文を書いた後、箇条書きで詳細を列挙する (箇条書きのみも可)。\n"
            "- 箇条書きの先頭は必ず半角ハイフン `- ` で始める。`1.` `2.` のような番号付けは使わない。\n"
            "- 各項目は2〜3文 (合計60〜150字)。事実・日付・固有名詞・数値を具体的に書く。1文だけで終わらせない。\n"
            "- 箇条書きの各項目の間にも空行を入れる (読みやすさのため)。\n"
        )
    else:
        prompt = (
            f"You are an encyclopedia writer using news articles as the only source. Subject: '{ent_name}' ({ent_type}).\n"
            f"Use ONLY the {n_arts} articles below. Write strictly from facts stated in them.\n\n"
            f"[Articles]\n{article_block}"
            "[Strict rules]\n"
            "1. Never include facts, dates, numbers, quotes, or relationships not explicitly stated in the articles.\n"
            "2. No speculation, hedging, or generic phrases ('it is said', 'might', 'many experts believe', etc.).\n"
            "3. Omit entire sections if the articles lack content for them. Do not pad.\n"
            "4. Do not introduce new people, organizations, products, numbers, or dates.\n"
            "5. Do not repeat boilerplate prefixes across paragraphs.\n"
            "6. Prefer facts corroborated by multiple articles.\n\n"
            "[Output] Strict JSON only, no code block, no preamble. Escape newlines as \\n inside JSON strings.\n"
            '{"summary":"...","content_md":"..."}\n\n'
            "[summary]\n- 2-3 sentences in plain prose, 80-150 chars. No bullets, no markdown, no numbers like '1.'.\n"
            "- State what the subject is + the 1-2 most important facts.\n\n"
            f"[content_md] Target {target}.\n"
            "- Use ## for headings only. Put blank lines before/after each heading.\n"
            "- Candidate headings (include only if articles cover it):\n"
            "  ## Key Developments / ## Recent Announcements / ## Products & Projects / ## Related People & Orgs / ## Impact\n"
            "- Each section may open with a 1-2 sentence intro followed by bullets, or may be bullets only.\n"
            "- Bullets must start with `- ` (hyphen + space). Do NOT use '1.' '2.' numbering.\n"
            "- Each bullet is 2-3 sentences (60-150 chars) with concrete dates, names, and numbers. Never just one sentence.\n"
            "- Put a blank line between bullet items for readability.\n"
        )

    result = ollama_generate(prompt, max_retries=2)
    if not result or result.startswith("["):
        raise RuntimeError(result or "LLM応答なし")

    # 応答パース: JSON厳密 → 寛容抽出 → プレーンMarkdown の順にフォールバック
    summary_out, content_md_out = _parse_wiki_gen_response(result)
    if not summary_out and not content_md_out:
        print(f"[WikiGenerate] 応答解析に失敗: {result[:200]}")
        raise RuntimeError("LLM応答の解析に失敗しました")

    # 長さ上限 (DB肥大化防止)
    summary_out = summary_out[:400]
    content_md_out = content_md_out[:4000]

    # 予想セクションを追加生成 (失敗しても本体は残す)
    predictions_out = wiki_generate_predictions(
        ent_name, ent_type, summary_out, content_md_out, article_block, lang
    )

    # 書き込みはリトライ付きで1接続にまとめる (ロック競合耐性)
    now_iso = datetime.now().isoformat()
    last_err = None
    for attempt in range(4):
        try:
            conn = get_db()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "UPDATE wiki_entities SET summary=?, content_md=?, predictions=?, updated_at=? WHERE id=?",
                    [summary_out, content_md_out, predictions_out, now_iso, entity_id]
                )
                _refresh_entity_fts(conn, entity_id)
                conn.execute(
                    "INSERT INTO wiki_log (ts, op, detail) VALUES (?,'generate',?)",
                    [now_iso, f"{entity_id} ({ent_name}) summary={len(summary_out)}ch content_md={len(content_md_out)}ch predictions={len(predictions_out)}ch"]
                )
                conn.commit()
                break
            finally:
                conn.close()
        except sqlite3.OperationalError as oe:
            last_err = oe
            if "locked" in str(oe).lower() and attempt < 3:
                print(f"[WikiGenerate] DBロック衝突、リトライ {attempt+1}/3")
                _time.sleep(2 * (attempt + 1))
                continue
            raise
    else:
        raise last_err or RuntimeError("DB書き込みに失敗")
    return {"summary": summary_out, "content_md": content_md_out, "predictions": predictions_out, "cached": False}


def generate_daily_briefing(date_str=None, force=False):
    """指定日 (YYYY-MM-DD) のブリーフィングを生成。force=False なら既存をキャッシュ返却。"""
    if not date_str:
        date_str = datetime.now().strftime("%Y-%m-%d")

    conn = get_db()
    if not force:
        existing = conn.execute("SELECT * FROM daily_briefings WHERE date=?", [date_str]).fetchone()
        if existing:
            d = dict(existing)
            d["cached"] = True
            conn.close()
            return d

    # 過去24時間 (date_str前日 00:00 ~ date_str翌日 00:00 まで全部含む安全幅)
    base_dt = datetime.strptime(date_str, "%Y-%m-%d")
    start = (base_dt - timedelta(days=1)).isoformat()
    end = (base_dt + timedelta(days=1)).isoformat()

    arts = conn.execute(
        "SELECT id, title, ai_summary, source, category, combined_score, importance_score, relevance_score, published, url "
        "FROM articles WHERE ai_summary IS NOT NULL AND ai_summary NOT LIKE '[%' "
        "AND fetched_at >= ? AND fetched_at < ? "
        "ORDER BY combined_score DESC, importance_score DESC LIMIT 5",
        [start, end]
    ).fetchall()
    if not arts:
        # フォールバック: 最近のTOP5
        arts = conn.execute(
            "SELECT id, title, ai_summary, source, category, combined_score, importance_score, relevance_score, published, url "
            "FROM articles WHERE ai_summary IS NOT NULL AND ai_summary NOT LIKE '[%' "
            "ORDER BY fetched_at DESC LIMIT 5"
        ).fetchall()

    trending_entities = conn.execute(
        "SELECT we.id, we.canonical_name, we.type, we.mentions_count, we.summary, COUNT(*) as recent_mentions "
        "FROM wiki_entities we "
        "JOIN wiki_entity_articles wea ON wea.entity_id = we.id "
        "JOIN articles a ON a.id = wea.article_id "
        "WHERE a.fetched_at >= ? AND we.archived = 0 "
        "GROUP BY we.id "
        "ORDER BY recent_mentions DESC, we.mentions_count DESC LIMIT 5",
        [start]
    ).fetchall()

    profile_row = conn.execute("SELECT preferences FROM user_profile WHERE id=1").fetchone()
    prefs = json.loads(profile_row["preferences"]) if profile_row else {}
    conn.close()

    # プロンプト組み立て
    article_block = ""
    for i, a in enumerate(arts, 1):
        article_block += f"[#{i}] ({a['source']}) {a['title']}\n  要約: {(a['ai_summary'] or '')[:300]}\n  重要度{int(a['importance_score'] or 0)} 関心度{int(a['relevance_score'] or 0)}\n\n"

    entity_block = ""
    for e in trending_entities:
        sm = (e["summary"] or "")[:80]
        entity_block += f"- {e['canonical_name']} ({e['type']}): 直近言及{e['recent_mentions']}回 / 累計{e['mentions_count']}回 {sm}\n"

    liked = prefs.get("liked_keywords") or {}
    top_kw = sorted(liked.items(), key=lambda x: -x[1])[:5]
    pref_str = ", ".join([f"{k}({v})" for k, v in top_kw]) if top_kw else "(まだ十分なフィードバック蓄積なし)"

    prompt = (
        "あなたは個人専属のニュース秘書です。過去24時間に取り込んだニュースを元に、ユーザー向けの朝のブリーフィングを書いてください。\n\n"
        f"【ユーザーの関心傾向】\n{pref_str}\n\n"
        f"【過去24時間のTOP5記事】\n{article_block}"
        f"【話題のエンティティ】\n{entity_block}\n"
        "【出力ルール】\n"
        "- Markdown形式のみ (JSON不要、コードブロック禁止、前置き禁止)\n"
        "- 以下の構成で出力する:\n\n"
        "## 📌 今日のハイライト\n"
        "(3〜5文で全体像。何が起きたか、なぜ注目に値するか。事実ベース)\n\n"
        "## 🔥 注目記事\n"
        "- **記事タイトル**: 1〜2文の要約 (なぜ重要か含む)\n"
        "- 同じ形式で計5本まで\n\n"
        "## 🌐 動きのあるトピック\n"
        "- エンティティ名: 何が起きているか (1〜2文)\n"
        "- 計3〜5項目\n\n"
        "## 🔮 今日の見どころ\n"
        "(1〜3文で、これから注視したいポイント。推測語『〜かもしれない』『〜が想定される』はOK)\n\n"
        "【厳守】\n"
        "- 全体800〜1200字程度\n"
        "- 注目記事セクションでの要約は事実のみ。推測禁止\n"
        "- ユーザーの関心傾向に合致する話題には見出しに合わせて軽く触れる\n"
        "- 同じことを繰り返さない\n"
    )

    result = ollama_generate(prompt, max_retries=2)
    if not result or result.startswith("["):
        raise RuntimeError(result or "LLM応答なし")

    content = result.strip()
    content = re.sub(r'^```(?:markdown)?\s*\n?', '', content)
    content = re.sub(r'\n?\s*```\s*$', '', content)
    content = content[:6000]

    article_ids_json = json.dumps([a["id"] for a in arts])
    entity_ids_json = json.dumps([e["id"] for e in trending_entities])
    metadata_json = json.dumps({
        "article_count": len(arts),
        "entity_count": len(trending_entities),
        "model": get_setting("ollama_model", "llama3.1:8b"),
    })
    now = datetime.now().isoformat()

    # 保存 (リトライ付き)
    last_err = None
    for attempt in range(4):
        try:
            conn = get_db()
            try:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(
                    "INSERT OR REPLACE INTO daily_briefings (date, content_md, article_ids, entity_ids, created_at, metadata) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    [date_str, content, article_ids_json, entity_ids_json, now, metadata_json]
                )
                conn.commit()
                break
            finally:
                conn.close()
        except sqlite3.OperationalError as oe:
            last_err = oe
            if "locked" in str(oe).lower() and attempt < 3:
                _time.sleep(1.5 * (attempt + 1))
                continue
            raise
    return {
        "date": date_str,
        "content_md": content,
        "article_ids": article_ids_json,
        "entity_ids": entity_ids_json,
        "created_at": now,
        "metadata": metadata_json,
        "cached": False,
    }


def ai_chat(message, history, language="ja"):
    conn = get_db()
    arts = conn.execute(
        "SELECT title,ai_summary,summary,category,source,importance_score,feedback,published "
        "FROM articles WHERE ai_summary IS NOT NULL "
        "ORDER BY combined_score DESC, fetched_at DESC LIMIT 30"
    ).fetchall()
    stats = {
        "total":    conn.execute("SELECT COUNT(*) as c FROM articles").fetchone()["c"],
        "processed":conn.execute("SELECT COUNT(*) as c FROM articles WHERE ai_summary IS NOT NULL").fetchone()["c"],
        "liked":    conn.execute("SELECT COUNT(*) as c FROM articles WHERE feedback='like'").fetchone()["c"],
        "important":conn.execute("SELECT COUNT(*) as c FROM articles WHERE is_important_news=1").fetchone()["c"],
    }
    conn.close()

    ctx_lines = []
    for art in arts:
        imp = int(art["importance_score"] or 0)
        fb  = f"[{art['feedback']}]" if art["feedback"] else ""
        summ = (art["ai_summary"] or art["summary"] or "")[:160]
        ctx_lines.append(f"- [{art['category']}] {art['source']}: {art['title']} (重要度{imp}){fb}\n  {summ}")
    context = "\n".join(ctx_lines)

    hist_str = ""
    for m in history[-8:]:
        role_label = "ユーザー" if m["role"] == "user" else "アシスタント"
        hist_str += f"{role_label}: {m['content'][:300]}\n"

    if language == "ja":
        prompt = (
            f"あなたはAIニュースキュレーターシステムのアシスタントです。\n"
            f"以下のニュースデータベース（取得済み{stats['total']}件 / AI処理済み{stats['processed']}件 / 重要{stats['important']}件 / いいね{stats['liked']}件）を参照し、"
            f"ユーザーの質問に日本語で答えてください。\n"
            f"トレンド分析・将来予測・記事の解説・カテゴリ横断の考察など幅広く対応し、具体的かつ簡潔に3〜8文程度で答えてください。\n\n"
            f"【最新ニュース上位30件】\n{context}\n\n"
            + (f"【会話履歴】\n{hist_str}\n" if hist_str else "")
            + f"ユーザー: {message}\nアシスタント:"
        )
    else:
        prompt = (
            f"You are an AI news curator assistant.\n"
            f"Answer the user's questions based on the following news database "
            f"({stats['total']} fetched / {stats['processed']} AI-processed / {stats['important']} important / {stats['liked']} liked).\n"
            f"Provide trend analysis, future predictions, article explanations, and cross-category insights. "
            f"Be specific and concise, around 3-8 sentences.\n\n"
            f"[Latest News Top 30]\n{context}\n\n"
            + (f"[Conversation History]\n{hist_str}\n" if hist_str else "")
            + f"User: {message}\nAssistant:"
        )
    return ollama_generate(prompt, max_retries=2)

# ─── RSS Fetching ──────────────────────────────────────────────
def fetch_articles(language="ja",categories=None):
    conn = get_db()
    sources = get_all_sources(conn)
    if categories is None:
        categories = [c["id"] for c in get_all_categories(conn)]
    new_count = 0
    for src in sources:
        if not src["enabled"]: continue
        if src["language"] != language: continue
        if src["category"] not in categories: continue
        try:
            feed = feedparser.parse(src["url"])
            for entry in feed.entries[:10]:
                aid = hashlib.md5((entry.get("link","")+entry.get("title","")).encode()).hexdigest()
                if conn.execute("SELECT id FROM articles WHERE id=?",[aid]).fetchone(): continue
                title = entry.get("title","No title")
                summary = re.sub(r'<[^>]+>','',entry.get("summary",entry.get("description",""))or"")[:500]
                conn.execute("INSERT OR IGNORE INTO articles (id,title,summary,url,source,category,language,published,fetched_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    [aid,title,summary,entry.get("link",""),src["name"],src["category"],language,entry.get("published",datetime.now().isoformat()),datetime.now().isoformat()])
                new_count += 1
        except Exception as e: print(f"[RSS Error] {src['name']}: {e}")
    conn.commit(); conn.close()
    return new_count

def process_unscored_articles(limit=10):
    conn = get_db()
    language = get_setting("language","ja")
    cur = conn.execute("SELECT preferences FROM user_profile WHERE id=1")
    row = cur.fetchone()
    prefs = json.loads(row["preferences"]) if row else {}
    # NULL または過去のエラー文字列（[Ollama未接続] 等）を再処理対象に含める
    arts = conn.execute(
        "SELECT * FROM articles WHERE ai_summary IS NULL OR ai_summary LIKE '[%' "
        "ORDER BY fetched_at DESC LIMIT ?", [limit]
    ).fetchall()
    processed_ids = []
    success_count = 0
    embed_enabled = get_setting("embed_enabled","true") == "true"
    for art in arts:
        ai_sum = ai_summarize(art["title"],art["summary"] or "",language)
        sc = ai_score_article(art["title"],ai_sum,prefs,language)
        comb = sc["relevance"]*0.6+sc["importance"]*0.4
        imp = 1 if sc["importance"]>=70 else 0
        conn.execute("UPDATE articles SET ai_summary=?,relevance_score=?,importance_score=?,combined_score=?,is_important_news=? WHERE id=?",
            [ai_sum,sc["relevance"],sc["importance"],comb,imp,art["id"]])
        conn.commit()  # 1件ずつ確定（次の Ollama で GB10 の空きを待つ間に、書き込みのロックを持ち続けない）
        # Wiki ingestionに渡せる成功記事のみ蓄積 (エラー文字列は除外)
        if ai_sum and not ai_sum.startswith("["):
            processed_ids.append(art["id"])
            success_count += 1
            # 埋め込み生成 + 近似重複検出 (失敗しても要約は失わない)
            if embed_enabled:
                try:
                    vec = ollama_embed(article_embed_text(art["title"], ai_sum, art["summary"]))
                    if vec:
                        store_embedding(conn, art["id"], vec)
                        conn.commit()
                except Exception as e:
                    conn.rollback()  # 書きかけを戻す（次の記事で GB10 の空きを待つ間に、書き込みのロックを持ち続けない）
                    print(f"[Embed] {art['id']}: {str(e)[:80]}")
    conn.commit(); conn.close()
    # Wiki取り込みは別パスで実行 (失敗しても要約・スコアは失わない)
    if get_setting("wiki_enabled","true") == "true":
        for aid in processed_ids:
            try:
                wiki_ingest_article(aid)
            except Exception as e:
                print(f"[WikiIngest] {aid}: {e}")
        try:
            wiki_soft_archive_if_needed(int(get_setting("wiki_max_entities","800")))
        except Exception as e:
            print(f"[WikiArchive] {e}")
    # 成功件数も返す (ワーカーがOllama不通時のリトライ暴走を防ぐため)
    return {"total": len(arts), "success": success_count}

# ─── AI Processing Queue ───────────────────────────────────────
_ai_queue = queue.Queue()
ai_worker_status = {"running":False,"processed_total":0,"last_processed":None}

def ai_worker_loop():
    ai_worker_status["running"] = True
    _bg.wait = True  # 裏の要約: 動画が GB10 を使っている間は空くまで待つ（gb10_turn）
    while True:
        try:
            _ai_queue.get(timeout=5)  # sentinel: just a trigger signal
            limit = int(get_setting("ai_process_limit","50"))
            result = process_unscored_articles(limit=limit)
            total_in_batch = result["total"]
            success_in_batch = result["success"]
            if success_in_batch > 0:
                ai_worker_status["processed_total"] += success_in_batch
                ai_worker_status["last_processed"] = datetime.now().isoformat()
                print(f"[AIWorker] {success_in_batch}/{total_in_batch}件AI処理成功 (累計{ai_worker_status['processed_total']}件)")
            elif total_in_batch > 0:
                # バッチ全件が失敗した場合はOllama不通の可能性 → 暴走防止のため自動継続しない
                print(f"[AIWorker] {total_in_batch}件全失敗。Ollamaの状態を確認してください。自動継続を停止します。")
                continue
            # 未処理・エラー残があれば続けて処理 (UI表示ロジックと揃える)
            conn = get_db()
            remaining = conn.execute(
                "SELECT COUNT(*) as c FROM articles WHERE ai_summary IS NULL OR ai_summary LIKE '[%'"
            ).fetchone()["c"]
            conn.close()
            if remaining > 0:
                _ai_queue.put_nowait("continue")
        except queue.Empty:
            pass
        except Exception as e:
            print(f"[AIWorker Error] {e}")

threading.Thread(target=ai_worker_loop, daemon=True).start()

def trigger_ai_processing():
    """フェッチ後にAI処理キューへシグナルを投入する"""
    try:
        _ai_queue.put_nowait("fetch_done")
    except queue.Full:
        pass
    trigger_embed_backfill()  # 既存記事の埋め込み未生成分も並行して埋める

# ─── Wiki Backfill Queue (AI済み×Wiki未取り込み の記事用) ──────
_wiki_backfill_queue = queue.Queue()
wiki_backfill_status = {"running": False, "processed_total": 0, "last_started": None, "last_finished": None}

def wiki_backfill_worker_loop():
    """AI要約済みだが Wiki にまだ入っていない記事を小バッチで全件処理する。
    1件ずつ処理することでフロントからの進捗ポーリングがほぼリアルタイムに反映される。"""
    _bg.wait = True  # 裏の Wiki 取り込み: 動画が GB10 を使っている間は空くまで待つ（gb10_turn）
    while True:
        try:
            _wiki_backfill_queue.get(timeout=5)
            wiki_backfill_status["running"] = True
            wiki_backfill_status["last_started"] = datetime.now().isoformat()
            while True:
                conn = get_db()
                row = conn.execute(
                    "SELECT a.id FROM articles a "
                    "WHERE a.ai_summary IS NOT NULL AND a.ai_summary NOT LIKE '[%' "
                    "AND NOT EXISTS (SELECT 1 FROM articles_wiki_processed p WHERE p.article_id=a.id) "
                    "ORDER BY a.combined_score DESC, a.fetched_at DESC LIMIT 1"
                ).fetchone()
                conn.close()
                if not row:
                    break
                try:
                    wiki_ingest_article(row["id"])
                    wiki_backfill_status["processed_total"] += 1
                except Exception as e:
                    print(f"[WikiBackfillWorker] {row['id']}: {e}")
            try:
                wiki_soft_archive_if_needed(int(get_setting("wiki_max_entities","800")))
            except Exception as e:
                print(f"[WikiArchive] {e}")
            wiki_backfill_status["running"] = False
            wiki_backfill_status["last_finished"] = datetime.now().isoformat()
        except queue.Empty:
            pass
        except Exception as e:
            print(f"[WikiBackfillWorker Error] {e}")
            wiki_backfill_status["running"] = False

threading.Thread(target=wiki_backfill_worker_loop, daemon=True).start()

def trigger_wiki_backfill():
    """Wiki取り込みキューへシグナルを投入する"""
    try:
        _wiki_backfill_queue.put_nowait("trigger")
    except queue.Full:
        pass

# ─── Embedding Backfill Queue (AI済み×埋め込み未生成 の記事用) ──
_embed_queue = queue.Queue()
embed_status = {"running": False, "processed_total": 0, "last_finished": None}

def backfill_embeddings(limit=30):
    """AI要約済みだが埋め込みが無い記事を小バッチで生成する。Ollama不通なら中断。"""
    if get_setting("embed_enabled","true") != "true":
        return 0
    conn = get_db()
    rows = conn.execute(
        "SELECT id,title,ai_summary,summary FROM articles "
        "WHERE ai_summary IS NOT NULL AND ai_summary NOT LIKE '[%' AND embedding IS NULL "
        "ORDER BY fetched_at DESC LIMIT ?", [limit]
    ).fetchall()
    n = 0
    for r in rows:
        vec = ollama_embed(article_embed_text(r["title"], r["ai_summary"], r["summary"]))
        if vec:
            store_embedding(conn, r["id"], vec); n += 1
            conn.commit()  # 1件ずつ確定（次の埋め込みで GB10 の空きを待つ間に、書き込みのロックを持ち続けない）
        else:
            break  # 埋め込み取得失敗 (Ollama不通の可能性) → 暴走防止のため中断
    conn.commit(); conn.close()
    return n

def embed_backfill_worker_loop():
    _bg.wait = True  # 裏の埋め込み: 動画が GB10 を使っている間は空くまで待つ（gb10_turn）
    while True:
        try:
            _embed_queue.get(timeout=5)
            embed_status["running"] = True
            while True:
                n = backfill_embeddings(30)
                if n == 0: break
                embed_status["processed_total"] += n
            embed_status["running"] = False
            embed_status["last_finished"] = datetime.now().isoformat()
        except queue.Empty:
            pass
        except Exception as e:
            print(f"[EmbedBackfill Error] {e}")
            embed_status["running"] = False

threading.Thread(target=embed_backfill_worker_loop, daemon=True).start()

def trigger_embed_backfill():
    try:
        _embed_queue.put_nowait("trigger")
    except queue.Full:
        pass

# ─── Personalization Recompute Queue ─────────────────────────
_pers_queue = queue.Queue()
pers_status = {"running": False, "last_finished": None, "count": 0}

def pers_worker_loop():
    while True:
        try:
            _pers_queue.get(timeout=5)
            # 直後に溜まったシグナルはまとめて1回にする（デバウンス）
            try:
                while True: _pers_queue.get_nowait()
            except queue.Empty:
                pass
            pers_status["running"] = True
            pers_status["count"] = recompute_personalization()
            pers_status["running"] = False
            pers_status["last_finished"] = datetime.now().isoformat()
        except queue.Empty:
            pass
        except Exception as e:
            print(f"[Personalize Error] {e}")
            pers_status["running"] = False

threading.Thread(target=pers_worker_loop, daemon=True).start()

def trigger_personalize():
    try:
        _pers_queue.put_nowait("go")
    except queue.Full:
        pass

# ─── Scheduler ─────────────────────────────────────────────────
scheduler_status = {"running":False,"last_run":None,"next_run":None,"last_result":None}

def auto_fetch_loop():
    scheduler_status["running"] = True
    while True:
        interval = 30  # デフォルト値（例外時のフォールバックにも使う）
        try:
            enabled = get_setting("auto_fetch_enabled","true")=="true"
            interval = int(get_setting("auto_fetch_interval","30"))
            if not enabled:
                scheduler_status["running"]=False; scheduler_status["next_run"]=None
                _time.sleep(60); continue
            scheduler_status["running"]=True
            scheduler_status["next_run"]=(datetime.now()+timedelta(minutes=interval)).isoformat()
            langs = json.loads(get_setting("auto_fetch_languages",'["ja"]'))
            cats = json.loads(get_setting("auto_fetch_categories",'["tech","business"]'))
            total_new = sum(fetch_articles(l,cats) for l in langs)
            scheduler_status["last_run"]=datetime.now().isoformat()
            scheduler_status["last_result"]=f"{total_new}件取得, AI処理キューへ投入"
            if total_new>0: print(f"[Auto] {scheduler_status['last_result']}")
            trigger_ai_processing()
        except Exception as e:
            scheduler_status["last_result"]=f"Error: {str(e)[:80]}"
            print(f"[Auto Error] {e}")
        _time.sleep(interval * 60)  # 例外発生時も必ず待機する

threading.Thread(target=auto_fetch_loop,daemon=True).start()

# 起動時に未処理バックログがあればAI処理を即時開始
_startup_conn = get_db()
_backlog = _startup_conn.execute("SELECT COUNT(*) as c FROM articles WHERE ai_summary IS NULL").fetchone()["c"]
_startup_conn.close()
if _backlog > 0:
    print(f"[Startup] 未処理バックログ {_backlog}件 → AI処理キューへ投入")
    trigger_ai_processing()

# ═══════════════════════════════════════════════════════════════
LOGIN_HTML = """<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0,maximum-scale=1.0,user-scalable=no">
<meta name="theme-color" content="#080b10">
<title>AI News — ログイン</title>
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+JP:wght@400;500;700&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:'Noto Sans JP',-apple-system,sans-serif;background:#080b10;color:#d8e2e8;min-height:100dvh;display:flex;align-items:center;justify-content:center;padding:20px}
.card{width:100%;max-width:360px;background:linear-gradient(160deg,rgba(20,28,42,1),rgba(13,18,25,1));border:1px solid rgba(150,178,194,0.15);border-radius:16px;padding:36px 28px;box-shadow:0 8px 48px rgba(0,0,0,0.6),inset 0 1px 0 rgba(190,205,215,0.06)}
.logo{display:flex;align-items:center;gap:10px;margin-bottom:8px;justify-content:center}
.logo-dot{width:10px;height:10px;border-radius:50%;background:radial-gradient(circle at 35% 35%,#c8e8f8,#96b2be);box-shadow:0 0 12px rgba(150,178,190,0.7);animation:pulse 2s ease-in-out infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.5}}
.logo-text{font-weight:700;font-size:20px}
.subtitle{font-size:13px;color:#526070;text-align:center;margin-bottom:28px;margin-top:4px}
label{display:block;font-size:12px;font-weight:500;color:#8c9caa;text-transform:uppercase;letter-spacing:.5px;margin-bottom:6px}
input[type=password]{width:100%;padding:12px 14px;border-radius:10px;background:rgba(18,26,38,.8);border:1px solid rgba(150,178,194,.16);color:#d8e2e8;font-size:15px;font-family:inherit;outline:none;transition:border-color .2s,box-shadow .2s}
input[type=password]:focus{border-color:rgba(150,178,190,.38);box-shadow:0 0 0 3px rgba(150,178,190,.07)}
.btn{width:100%;margin-top:16px;padding:13px;border-radius:10px;background:linear-gradient(145deg,#96b2be,#82a4b2);border:none;color:#080b10;font-size:15px;font-weight:700;font-family:inherit;cursor:pointer;transition:all .2s;box-shadow:0 2px 14px rgba(150,178,190,.2)}
.btn:hover{opacity:.9;transform:translateY(-1px)}.btn:active{transform:scale(.98)}
.err{margin-top:14px;padding:10px 14px;border-radius:8px;background:rgba(224,88,120,.1);border:1px solid rgba(224,88,120,.25);color:#e05878;font-size:13px;text-align:center}
</style>
</head>
<body>
<div class="card">
  <div class="logo"><div class="logo-dot"></div><span class="logo-text">AI News</span></div>
  <div class="subtitle">パスワードを入力してください</div>
  <form method="POST" action="/login">
    <label>Password</label>
    <input type="password" name="password" autofocus placeholder="••••••••">
    <button class="btn" type="submit">ログイン →</button>
  </form>
  __ERROR_BLOCK__
</div>
</body>
</html>"""

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1.0,maximum-scale=1.0,user-scalable=no">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#0a0a0b">
<title>AI News Curator</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+JP:wght@300;400;500;700&family=JetBrains+Mono:wght@400;500&display=swap" rel="stylesheet">
<style>
:root{--bg:#080b10;--bg2:#0d1219;--bg3:#131a24;--bg4:#1a2435;--text:#d8e2e8;--text2:#8c9caa;--text3:#526070;--accent:#96b2be;--accent2:#82a4b2;--accent-dim:rgba(150,178,190,0.13);--like:#88b4c2;--like-bg:rgba(136,180,194,0.13);--dislike:#e05878;--dislike-bg:rgba(224,88,120,0.12);--important:#b06cf0;--important-bg:rgba(176,108,240,0.12);--dive:#92a8b8;--dive-bg:rgba(146,168,184,0.13);--spec:#b06cf0;--spec-bg:rgba(176,108,240,0.12);--metal-hi:rgba(190,205,215,0.06);--metal-border:rgba(150,178,194,0.15);--radius:14px;--radius-sm:8px;--font:'Noto Sans JP',-apple-system,sans-serif;--mono:'JetBrains Mono',monospace}
*{margin:0;padding:0;box-sizing:border-box}
body{font-family:var(--font);background:var(--bg);color:var(--text);min-height:100dvh;-webkit-font-smoothing:antialiased;overflow-x:hidden}
::-webkit-scrollbar{width:4px}::-webkit-scrollbar-thumb{background:linear-gradient(180deg,rgba(150,178,190,0.35),rgba(138,176,190,0.2));border-radius:4px}::-webkit-scrollbar-track{background:var(--bg)}
.header{position:sticky;top:0;z-index:100;background:rgba(8,11,16,0.92);backdrop-filter:blur(24px);-webkit-backdrop-filter:blur(24px);border-bottom:1px solid rgba(150,178,194,0.16);box-shadow:0 1px 0 rgba(190,205,215,0.04),0 4px 24px rgba(0,0,0,0.4);padding:12px 16px}
.header-top{display:flex;align-items:center;justify-content:space-between;margin-bottom:10px}
.logo{display:flex;align-items:center;gap:8px;font-weight:700;font-size:18px;letter-spacing:-0.5px}
.logo-dot{width:8px;height:8px;border-radius:50%;background:radial-gradient(circle at 35% 35%,#c8e8f8,var(--accent));box-shadow:0 0 10px rgba(150,178,190,0.7),0 0 24px rgba(150,178,190,0.3);animation:pulse 2s ease-in-out infinite}
.logo-dot.off{background:var(--text3);box-shadow:none;animation:none}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:0.5}}
.header-actions{display:flex;gap:8px;align-items:center}
.icon-btn{width:36px;height:36px;border-radius:10px;background:linear-gradient(145deg,var(--bg3),var(--bg2));border:1px solid var(--metal-border);color:var(--text2);display:flex;align-items:center;justify-content:center;cursor:pointer;transition:all 0.2s;font-size:16px;box-shadow:inset 0 1px 0 rgba(190,205,215,0.06)}
.icon-btn:hover{background:linear-gradient(145deg,var(--bg4),var(--bg3));color:var(--text);border-color:rgba(150,178,194,0.25);box-shadow:0 0 10px rgba(150,178,190,0.12),inset 0 1px 0 rgba(190,205,215,0.1)}
.lang-toggle{display:flex;background:var(--bg3);border-radius:8px;overflow:hidden;font-size:12px;font-weight:500}
.lang-btn{padding:6px 12px;border:none;background:none;color:var(--text3);cursor:pointer;transition:all 0.2s;font-family:var(--font)}
.lang-btn.active{background:var(--accent-dim);color:var(--accent)}
.header-row2{display:flex;gap:8px;align-items:center}
.tabs{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;flex:1}.tabs::-webkit-scrollbar{display:none}
.tab{padding:6px 14px;border-radius:20px;border:1px solid transparent;background:linear-gradient(145deg,var(--bg3),var(--bg2));color:var(--text2);font-size:13px;font-family:var(--font);white-space:nowrap;cursor:pointer;transition:all 0.2s}
.tab.active{background:linear-gradient(145deg,rgba(150,178,190,0.16),rgba(138,176,190,0.08));color:var(--accent);font-weight:500;border-color:rgba(150,178,190,0.22);box-shadow:0 0 10px rgba(150,178,190,0.1),inset 0 1px 0 rgba(190,205,215,0.08)}
.sort-wrap{position:relative}
.sort-btn{padding:6px 10px;border-radius:8px;border:none;background:var(--bg3);color:var(--text2);font-size:12px;font-family:var(--font);cursor:pointer;display:flex;align-items:center;gap:4px;white-space:nowrap}
.sort-menu{position:absolute;right:0;top:calc(100%+4px);background:linear-gradient(160deg,var(--bg3),var(--bg2));border:1px solid var(--metal-border);border-radius:10px;min-width:160px;z-index:110;display:none;box-shadow:0 8px 32px rgba(0,0,0,0.6),inset 0 1px 0 rgba(190,205,215,0.06)}
.sort-menu.open{display:block}
.sort-item{padding:10px 14px;font-size:13px;color:var(--text2);cursor:pointer;transition:background 0.15s;display:flex;align-items:center;gap:8px}
.sort-item:hover{background:rgba(150,178,194,0.1)}.sort-item.active{color:var(--accent)}
.sort-item.active::before{content:'';width:6px;height:6px;border-radius:50%;background:var(--accent)}
.main{padding:8px 12px 100px;max-width:640px;margin:0 auto}
.stats-bar{display:flex;gap:8px;padding:12px 0;flex-wrap:wrap;row-gap:8px}
.stat-chip{display:flex;align-items:center;gap:6px;padding:6px 12px;border-radius:20px;background:linear-gradient(145deg,var(--bg3),var(--bg2));font-size:12px;white-space:nowrap;color:var(--text2);border:1px solid var(--metal-border);box-shadow:inset 0 1px 0 rgba(190,205,215,0.05);max-width:100%;overflow:hidden;text-overflow:ellipsis}
.stat-chip.auto-chip{max-width:100%}
.stat-num{font-family:var(--mono);font-weight:500;color:var(--text)}
.auto-chip{cursor:pointer}.auto-chip.on{border-color:rgba(140,170,185,0.2);color:var(--accent)}
.card{background:linear-gradient(160deg,rgba(20,28,42,1) 0%,rgba(13,18,25,1) 100%);border:1px solid var(--metal-border);border-radius:var(--radius);margin-bottom:10px;overflow:hidden;transition:transform 0.2s,box-shadow 0.2s,border-color 0.2s;box-shadow:inset 0 1px 0 rgba(190,205,215,0.05)}.card:hover{box-shadow:0 0 20px rgba(150,178,190,0.1),inset 0 1px 0 rgba(190,205,215,0.08);border-color:rgba(150,178,194,0.22)}
.card:active{transform:scale(0.99)}.card.important{border-left:3px solid var(--important)}.card.liked{border-left:3px solid var(--like)}.card.disliked{opacity:0.5}
.card-header{padding:14px 14px 0}
.card-meta{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:6px}
.card-source{font-size:11px;font-weight:500;color:var(--accent);background:var(--accent-dim);padding:2px 8px;border-radius:4px}
.card-category{font-size:11px;color:var(--text3);text-transform:uppercase;letter-spacing:0.5px}
.card-time{font-size:11px;color:var(--text3)}
.card-title{font-size:15px;font-weight:500;line-height:1.5;padding:0 14px;margin-bottom:6px;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.card-title a{color:var(--text);text-decoration:none}.card-title a:hover{color:var(--accent)}
.card-summary{font-size:13px;line-height:1.7;color:var(--text2);padding:0 14px 10px;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.card-entities{display:flex;flex-wrap:wrap;gap:4px;padding:2px 14px 10px}
.ent-chip{display:inline-flex;align-items:center;padding:2px 8px;border-radius:10px;font-size:10.5px;cursor:pointer;transition:all 0.15s;font-family:var(--font);line-height:1.5;border:1px solid transparent;white-space:nowrap}
.ent-chip:hover{transform:translateY(-1px)}
.ent-chip.ent-人物{background:rgba(136,180,194,0.1);color:#88b4c2;border-color:rgba(136,180,194,0.22)}
.ent-chip.ent-人物:hover{background:rgba(136,180,194,0.2)}
.ent-chip.ent-企業{background:rgba(176,108,240,0.1);color:#b06cf0;border-color:rgba(176,108,240,0.22)}
.ent-chip.ent-企業:hover{background:rgba(176,108,240,0.2)}
.ent-chip.ent-製品・技術{background:rgba(146,168,184,0.1);color:#92a8b8;border-color:rgba(146,168,184,0.22)}
.ent-chip.ent-製品・技術:hover{background:rgba(146,168,184,0.2)}
.ent-chip.ent-事件・イベント{background:rgba(224,167,88,0.1);color:#e0a758;border-color:rgba(224,167,88,0.22)}
.ent-chip.ent-事件・イベント:hover{background:rgba(224,167,88,0.2)}
.card-scores{display:flex;gap:10px;padding:0 14px 8px;font-size:11px;font-family:var(--mono)}
.score{display:flex;align-items:center;gap:4px}
.score-bar{width:40px;height:4px;border-radius:2px;background:var(--bg4);overflow:hidden}
.score-fill{height:100%;border-radius:2px;transition:width 0.5s}
.score-relevance .score-fill{background:var(--accent)}.score-importance .score-fill{background:var(--important)}
.important-badge{display:inline-flex;align-items:center;gap:4px;font-size:11px;font-weight:500;color:var(--important);background:var(--important-bg);padding:2px 8px;border-radius:4px}
.dup-badge{display:inline-flex;align-items:center;gap:3px;font-size:11px;font-weight:500;color:var(--like);background:var(--like-bg);padding:2px 8px;border-radius:4px;cursor:default}
/* ── 意味検索バー ── */
.search-bar{display:flex;align-items:center;gap:8px;margin:0 0 12px;padding:2px 12px;background:linear-gradient(160deg,var(--bg3),var(--bg2));border:1px solid var(--metal-border);border-radius:var(--radius);box-shadow:inset 0 1px 0 rgba(190,205,215,0.05);transition:border-color 0.18s}
.search-bar:focus-within{border-color:rgba(150,178,190,0.35)}
.search-ico{color:var(--text3);font-size:14px}
.search-input{flex:1;background:transparent;border:none;outline:none;color:var(--text);font-family:var(--font);font-size:14px;padding:11px 0}
.search-input::placeholder{color:var(--text3)}
.search-input::-webkit-search-cancel-button{display:none}
.search-clear{background:none;border:none;color:var(--text3);cursor:pointer;font-size:14px;padding:4px 6px;border-radius:6px}
.search-clear:hover{color:var(--text);background:rgba(150,178,190,0.1)}
.search-result-head{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--text2);font-family:var(--mono);margin:0 2px 10px}
.search-sim{font-size:10px;font-family:var(--mono);color:var(--accent);background:var(--accent-dim);padding:1px 6px;border-radius:4px;flex:0 0 auto}
.rel-item{display:flex;align-items:center;gap:8px;padding:6px 0;border-bottom:1px solid rgba(150,178,194,0.08);font-size:13px;line-height:1.4}
.rel-item:last-child{border-bottom:none}
.rel-item a{color:var(--text);text-decoration:none;flex:1}
.rel-item a:hover{color:var(--accent)}
.rel-src{font-size:10px;color:var(--text3);flex:0 0 auto}
/* ── Trends strip (急上昇トピック) ── */
.trends-strip{margin:0 0 12px;padding:10px 12px;background:linear-gradient(160deg,var(--bg3),var(--bg2));border:1px solid var(--metal-border);border-radius:var(--radius);box-shadow:inset 0 1px 0 rgba(190,205,215,0.05)}
.trends-head{display:flex;align-items:center;gap:7px;font-size:12px;font-weight:600;color:var(--accent);font-family:var(--mono);letter-spacing:0.4px;margin-bottom:9px}
.trends-row{display:flex;gap:8px;overflow-x:auto;padding-bottom:3px;scrollbar-width:thin}
.trend-chip{flex:0 0 auto;display:flex;flex-direction:column;gap:3px;min-width:132px;max-width:200px;padding:8px 11px;border-radius:10px;background:rgba(140,170,185,0.06);border:1px solid var(--metal-border);cursor:pointer;transition:all 0.18s}
.trend-chip:hover{background:rgba(140,170,185,0.13);border-color:rgba(150,178,190,0.3);transform:translateY(-1px)}
.trend-name{font-size:13px;font-weight:600;color:var(--text);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.trend-meta{display:flex;align-items:center;gap:6px;font-size:10.5px;font-family:var(--mono);color:var(--text3)}
.trend-up{color:var(--like);font-weight:600}
.trend-new{color:var(--important);font-weight:600}
.card-actions{display:flex;border-top:1px solid rgba(150,178,194,0.1)}
.action-btn{flex:1;padding:10px 8px;background:none;border:none;border-right:1px solid rgba(150,178,194,0.1);color:var(--text3);font-size:12px;font-family:var(--font);cursor:pointer;transition:all 0.2s;display:flex;align-items:center;justify-content:center;gap:5px}
.action-btn:last-child{border-right:none}.action-btn:hover{background:rgba(255,255,255,0.03)}
.action-btn.like-btn:hover,.action-btn.like-btn.active{color:var(--like);background:var(--like-bg)}
.action-btn.dislike-btn:hover,.action-btn.dislike-btn.active{color:var(--dislike);background:var(--dislike-bg)}
.action-btn.dive-btn:hover{color:var(--dive);background:var(--dive-bg)}
.action-btn.spec-btn:hover{color:var(--spec);background:var(--spec-bg)}
.expanded-panel{max-height:0;overflow:hidden;transition:max-height 0.4s ease;background:var(--bg3)}
.expanded-panel.open{max-height:600px;overflow-y:auto}
.panel-content{padding:14px;font-size:13px;line-height:1.8;color:var(--text2);white-space:pre-wrap}
.panel-label{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:1px;margin-bottom:8px}
.panel-label.dive{color:var(--dive)}.panel-label.spec{color:var(--spec)}
.panel-loading{display:flex;align-items:center;gap:8px;padding:20px 14px;color:var(--text3);font-size:13px}
.spinner{width:16px;height:16px;border:2px solid var(--bg4);border-top-color:var(--accent);border-radius:50%;animation:spin 0.8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.fetch-bar{position:fixed;bottom:16px;left:50%;transform:translateX(-50%);z-index:90}
.fetch-btn{padding:12px 28px;border-radius:50px;background:var(--accent);color:#0a0a0b;font-family:var(--font);font-size:14px;font-weight:700;border:none;cursor:pointer;box-shadow:0 4px 24px rgba(140,170,185,0.3);transition:all 0.2s;display:flex;align-items:center;gap:8px}
.fetch-btn:hover{transform:translateY(-2px)}.fetch-btn:active{transform:scale(0.97)}.fetch-btn:disabled{opacity:0.5;pointer-events:none}
.modal-overlay{position:fixed;inset:0;z-index:200;background:rgba(0,0,0,0.6);backdrop-filter:blur(8px);display:none;align-items:flex-end;justify-content:center}
.modal-overlay.open{display:flex}
.modal{background:var(--bg2);border-radius:20px 20px 0 0;width:100%;max-width:640px;max-height:85dvh;overflow-y:auto;padding:20px;animation:slideUp 0.3s ease}
@keyframes slideUp{from{transform:translateY(100%)}to{transform:translateY(0)}}
.modal h2{font-size:18px;font-weight:700;margin-bottom:16px}
.modal-close{float:right;background:var(--bg4);border:none;color:var(--text);width:32px;height:32px;border-radius:8px;cursor:pointer;font-size:16px}
.stabs{display:flex;gap:4px;margin-bottom:16px;border-bottom:1px solid rgba(255,255,255,0.06);padding-bottom:8px;overflow-x:auto}
.stab{padding:6px 14px;border:none;border-radius:8px 8px 0 0;background:none;color:var(--text3);font-size:13px;font-family:var(--font);cursor:pointer;white-space:nowrap}
.stab.active{background:var(--bg3);color:var(--accent);font-weight:500}
.stab-panel{display:none}.stab-panel.active{display:block}
.form-group{margin-bottom:16px}
.form-label{font-size:12px;font-weight:500;color:var(--text2);text-transform:uppercase;letter-spacing:0.5px;margin-bottom:6px;display:block}
.form-input,.form-select{width:100%;padding:10px 14px;border-radius:var(--radius-sm);background:var(--bg3);border:1px solid rgba(150,178,194,0.14);color:var(--text);font-family:var(--mono);font-size:14px;outline:none}
.form-input:focus,.form-select:focus{border-color:var(--accent)}
.form-select{cursor:pointer;appearance:none;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='12' height='12' fill='%239a9894'%3E%3Cpath d='M6 8L1 3h10z'/%3E%3C/svg%3E");background-repeat:no-repeat;background-position:right 12px center}
.form-select option{background:var(--bg2);color:var(--text)}
.toggle-row{display:flex;align-items:center;justify-content:space-between;padding:10px 0;border-bottom:1px solid rgba(150,178,194,0.1)}
.toggle-row:last-child{border:none}
.toggle-label{font-size:13px;color:var(--text)}.toggle-sub{font-size:11px;color:var(--text3);margin-top:2px}
.toggle{position:relative;width:44px;height:24px;flex-shrink:0}
.toggle input{opacity:0;width:0;height:0}
.toggle-track{position:absolute;inset:0;background:var(--bg4);border-radius:12px;cursor:pointer;transition:background 0.2s}
.toggle input:checked+.toggle-track{background:var(--accent)}
.toggle-thumb{position:absolute;top:2px;left:2px;width:20px;height:20px;border-radius:50%;background:#fff;transition:transform 0.2s;pointer-events:none}
.toggle input:checked~.toggle-thumb{transform:translateX(20px)}
.source-item{display:flex;align-items:center;justify-content:space-between;padding:8px 12px;background:var(--bg3);border-radius:8px;margin-bottom:6px;font-size:13px}
.source-name{color:var(--text)}.source-cat{font-size:11px;color:var(--text3);margin-left:8px}
.source-actions{display:flex;gap:6px;align-items:center}
.del-btn{width:28px;height:28px;border-radius:6px;border:1px solid rgba(248,113,113,0.3);background:none;color:var(--dislike);font-size:14px;cursor:pointer;display:flex;align-items:center;justify-content:center;transition:all 0.2s}
.del-btn:hover{background:var(--dislike-bg)}
.del-btn.default{opacity:0.3;pointer-events:none}
/* Add form row */
.add-form{display:flex;gap:6px;flex-wrap:wrap;padding:10px;background:var(--bg3);border-radius:10px;margin-bottom:12px}
.add-form .form-input,.add-form .form-select{flex:1;min-width:100px;padding:8px 10px;font-size:12px}
.add-form .add-btn{padding:8px 16px;border-radius:8px;background:var(--accent);color:#0a0a0b;font-family:var(--font);font-size:12px;font-weight:600;border:none;cursor:pointer;white-space:nowrap}
.add-form .add-btn:hover{opacity:0.9}
.toast{position:fixed;top:20px;left:50%;transform:translateX(-50%);z-index:300;padding:10px 20px;border-radius:10px;background:var(--bg3);color:var(--text);font-size:13px;box-shadow:0 8px 32px rgba(0,0,0,0.4);opacity:0;transition:opacity 0.3s;pointer-events:none}
.toast.show{opacity:1}
.empty-state{text-align:center;padding:60px 20px;color:var(--text3)}
.empty-icon{font-size:48px;margin-bottom:12px;opacity:0.3}.empty-text{font-size:14px;line-height:1.6}
.shimmer{background:linear-gradient(90deg,var(--bg3) 25%,var(--bg4) 50%,var(--bg3) 75%);background-size:200% 100%;animation:shimmer 1.5s infinite;border-radius:var(--radius-sm);height:160px}
@keyframes shimmer{to{background-position:-200% 0}}
.save-row{display:flex;gap:8px;margin-top:16px}.save-row .fetch-btn{flex:1;justify-content:center}
.section-title{font-size:12px;font-weight:600;color:var(--text2);text-transform:uppercase;letter-spacing:1px;margin:16px 0 8px;padding-bottom:4px;border-bottom:1px solid rgba(255,255,255,0.06)}
/* ── 3D Graph ── */
#graph-overlay{display:none;position:fixed;inset:0;z-index:200;background:#000;flex-direction:column}
#graph-overlay.open{display:flex}
#graph-container{flex:1;width:100%;position:relative}
.graph-header{display:flex;align-items:center;justify-content:space-between;padding:10px 16px;background:rgba(0,0,0,0.7);backdrop-filter:blur(12px);border-bottom:1px solid rgba(140,170,185,0.15);position:absolute;top:0;left:0;right:0;z-index:10}
.graph-title{font-size:14px;font-weight:600;color:var(--accent);letter-spacing:1px;font-family:var(--mono)}
.graph-controls{display:flex;gap:8px;align-items:center}
.graph-ctrl-btn{background:rgba(140,170,185,0.1);border:1px solid rgba(140,170,185,0.25);color:var(--accent);padding:5px 12px;border-radius:6px;font-size:12px;cursor:pointer;font-family:var(--mono)}
.graph-ctrl-btn:hover{background:rgba(140,170,185,0.2)}
.graph-ctrl-btn.close{border-color:rgba(248,113,113,0.4);color:#f87171;background:rgba(248,113,113,0.08)}
.graph-ctrl-btn.close:hover{background:rgba(248,113,113,0.18)}
.graph-tabs{display:inline-flex;background:rgba(140,170,185,0.06);border:1px solid rgba(140,170,185,0.18);border-radius:8px;padding:2px;gap:1px}
.graph-tab{background:transparent;border:none;color:var(--text2);padding:4px 10px;font-size:11px;font-family:var(--mono);cursor:pointer;border-radius:6px;font-weight:500;letter-spacing:0.3px;transition:all 0.15s}
.graph-tab:hover{color:var(--text)}
.graph-tab.active{background:linear-gradient(145deg,rgba(150,178,190,0.25),rgba(130,164,178,0.12));color:var(--accent);box-shadow:inset 0 1px 0 rgba(190,205,215,0.1)}
@media(max-width:900px){.graph-controls{flex-wrap:wrap;gap:6px}.graph-tab{padding:3px 7px;font-size:10px}}
.graph-legend{position:absolute;bottom:16px;left:16px;z-index:10;display:flex;flex-direction:column;gap:6px;pointer-events:none}
.legend-item{display:flex;align-items:center;gap:6px;font-size:11px;color:rgba(170,186,200,0.6);font-family:var(--mono)}
.legend-dot{width:10px;height:10px;border-radius:50%}
.graph-tooltip{position:absolute;background:rgba(9,11,15,0.95);border:1px solid rgba(140,170,185,0.3);border-radius:8px;padding:8px 12px;font-size:12px;color:var(--text);max-width:280px;pointer-events:none;z-index:20;display:none;line-height:1.5}
.graph-stats{position:absolute;top:52px;right:16px;z-index:10;font-size:11px;color:rgba(140,170,185,0.55);font-family:var(--mono);text-align:right;line-height:1.8;pointer-events:none}
.graph-loading{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;flex-direction:column;gap:12px;color:var(--accent);font-family:var(--mono);font-size:14px}
.graph-loading-ring{width:40px;height:40px;border:2px solid rgba(140,170,185,0.2);border-top-color:var(--accent);border-radius:50%;animation:spin 0.8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
/* ── Chat ── */
#chat-overlay{display:none;position:fixed;inset:0;z-index:250;flex-direction:column;background:rgba(6,8,13,0.97)}
#chat-overlay.open{display:flex}
.chat-header{display:flex;align-items:center;justify-content:space-between;padding:14px 16px;border-bottom:1px solid rgba(150,178,194,0.15);background:rgba(0,0,0,0.45);backdrop-filter:blur(16px)}
.chat-title{font-size:14px;font-weight:600;color:var(--accent);letter-spacing:0.5px;font-family:var(--mono);display:flex;align-items:center;gap:8px}
.chat-dot{width:7px;height:7px;border-radius:50%;background:var(--accent);box-shadow:0 0 8px rgba(150,178,190,0.8);animation:pulse 2s ease-in-out infinite}
.chat-messages{flex:1;overflow-y:auto;padding:16px 14px;display:flex;flex-direction:column;gap:10px}
.chat-msg-row{display:flex;flex-direction:column}.chat-msg-row.user{align-items:flex-end}.chat-msg-row.ai{align-items:flex-start}
.chat-bubble{max-width:88%;padding:10px 14px;font-size:13px;line-height:1.75;white-space:pre-wrap;word-break:break-word}
.chat-bubble.user{background:linear-gradient(145deg,rgba(150,178,190,0.18),rgba(130,164,178,0.1));border:1px solid rgba(150,178,190,0.22);color:var(--text);border-radius:14px 14px 4px 14px}
.chat-bubble.ai{background:linear-gradient(160deg,rgba(20,28,42,0.95),rgba(13,18,25,0.95));border:1px solid rgba(150,178,194,0.13);color:var(--text2);border-radius:4px 14px 14px 14px;box-shadow:inset 0 1px 0 rgba(190,205,215,0.04)}
.chat-bubble.thinking{color:var(--text3);font-style:italic;background:none;border-color:rgba(150,178,194,0.08)}
.chat-time{font-size:10px;color:var(--text3);margin-top:3px;font-family:var(--mono);padding:0 4px}
.chat-suggestions{display:flex;flex-wrap:wrap;gap:6px;padding:10px 14px 6px}
.chat-sugg{padding:7px 13px;border-radius:20px;background:rgba(150,178,190,0.06);border:1px solid rgba(150,178,190,0.14);color:var(--text2);font-size:12px;cursor:pointer;transition:all 0.18s;font-family:var(--font);line-height:1.3}
.chat-sugg:hover{background:rgba(150,178,190,0.13);color:var(--text);border-color:rgba(150,178,190,0.26)}
.chat-footer{padding:10px 14px 14px;border-top:1px solid rgba(150,178,194,0.1);display:flex;gap:8px;align-items:flex-end;background:rgba(0,0,0,0.25)}
.chat-input{flex:1;background:rgba(18,26,38,0.8);border:1px solid rgba(150,178,194,0.16);border-radius:12px;padding:10px 14px;color:var(--text);font-family:var(--font);font-size:14px;resize:none;outline:none;max-height:110px;min-height:44px;line-height:1.5}
.chat-input:focus{border-color:rgba(150,178,190,0.32);box-shadow:0 0 0 2px rgba(150,178,190,0.06)}
.chat-send-btn{width:44px;height:44px;border-radius:12px;background:linear-gradient(145deg,var(--accent),var(--accent2));border:none;color:#080b10;font-size:18px;cursor:pointer;flex-shrink:0;transition:all 0.2s;display:flex;align-items:center;justify-content:center;box-shadow:0 2px 12px rgba(150,178,190,0.2)}.chat-send-btn:hover{opacity:0.88;transform:translateY(-1px)}.chat-send-btn:disabled{opacity:0.35;pointer-events:none;transform:none}
.chat-float-btn{position:fixed;bottom:84px;right:16px;width:50px;height:50px;border-radius:50%;background:linear-gradient(145deg,var(--bg3),var(--bg2));border:1px solid var(--metal-border);color:var(--text2);font-size:22px;cursor:pointer;z-index:90;box-shadow:0 4px 20px rgba(0,0,0,0.4),inset 0 1px 0 rgba(190,205,215,0.08);display:flex;align-items:center;justify-content:center;transition:all 0.2s}
.chat-float-btn:hover{color:var(--accent);border-color:rgba(150,178,190,0.3);box-shadow:0 0 18px rgba(150,178,190,0.18),inset 0 1px 0 rgba(190,205,215,0.12)}
.chat-empty{display:flex;flex-direction:column;align-items:center;justify-content:center;flex:1;gap:12px;color:var(--text3);padding:20px}
.chat-empty-icon{font-size:40px;opacity:0.4}.chat-empty-text{font-size:13px;line-height:1.6;text-align:center;max-width:260px}
</style>
</head>
<body>
<header class="header">
  <div class="header-top">
    <div class="logo"><div class="logo-dot" id="auto-dot"></div><span>AI News</span></div>
    <div class="header-actions">
      <div class="lang-toggle">
        <button class="lang-btn active" data-lang="ja" onclick="setLanguage('ja')">JP</button>
        <button class="lang-btn" data-lang="en" onclick="setLanguage('en')">EN</button>
      </div>
      <button class="icon-btn" onclick="openBriefing()" title="今日のブリーフィング (秘書からの朝の報告)" style="padding:5px;width:34px;height:34px;display:flex;align-items:center;justify-content:center;font-size:16px">📰</button>
      <button class="icon-btn" onclick="openWiki()" title="LLM Wiki (エンティティ百科事典)" style="padding:5px;width:34px;height:34px;display:flex;align-items:center;justify-content:center;font-size:16px">📚</button>
      <button class="icon-btn graph-icon-btn" onclick="openGraph()" title="ナレッジネットワーク図 (2D/3D)" style="padding:5px;width:34px;height:34px;display:flex;align-items:center;justify-content:center;">
        <svg width="22" height="22" viewBox="0 0 22 22" fill="none" xmlns="http://www.w3.org/2000/svg">
          <!-- edges -->
          <line x1="11" y1="4" x2="18" y2="10" stroke="#8ab0be" stroke-width="0.9" stroke-opacity="0.6"/>
          <line x1="11" y1="4" x2="4"  y2="10" stroke="#8ab0be" stroke-width="0.9" stroke-opacity="0.6"/>
          <line x1="11" y1="4" x2="11" y2="14" stroke="#8ab0be" stroke-width="0.9" stroke-opacity="0.5"/>
          <line x1="18" y1="10" x2="11" y2="18" stroke="#b06cf0" stroke-width="0.9" stroke-opacity="0.55"/>
          <line x1="4"  y1="10" x2="11" y2="18" stroke="#8ab0be" stroke-width="0.9" stroke-opacity="0.55"/>
          <line x1="18" y1="10" x2="11" y2="14" stroke="#8ab0be" stroke-width="0.9" stroke-opacity="0.4"/>
          <line x1="4"  y1="10" x2="11" y2="14" stroke="#8ab0be" stroke-width="0.9" stroke-opacity="0.4"/>
          <!-- glow circles -->
          <circle cx="11" cy="4"  r="3.5" fill="#8ab0be" fill-opacity="0.15"/>
          <circle cx="18" cy="10" r="3"   fill="#b06cf0" fill-opacity="0.12"/>
          <circle cx="4"  cy="10" r="2.5" fill="#8ab0be" fill-opacity="0.12"/>
          <circle cx="11" cy="14" r="2.5" fill="#8b9dc9" fill-opacity="0.12"/>
          <circle cx="11" cy="18" r="3"   fill="#8ab0be" fill-opacity="0.12"/>
          <!-- core nodes -->
          <circle cx="11" cy="4"  r="2.2" fill="#8ab0be"/>
          <circle cx="18" cy="10" r="1.8" fill="#b06cf0"/>
          <circle cx="4"  cy="10" r="1.5" fill="#8ab0be" fill-opacity="0.85"/>
          <circle cx="11" cy="14" r="1.5" fill="#8b9dc9" fill-opacity="0.85"/>
          <circle cx="11" cy="18" r="1.8" fill="#8ab0be" fill-opacity="0.9"/>
        </svg>
      </button>
      <button class="icon-btn" onclick="openSettings()">&#9881;</button>
      <button class="icon-btn" onclick="location.href='/logout'" title="ログアウト" style="font-size:14px">&#x23FB;</button>
    </div>
  </div>
  <div class="header-row2">
    <div class="tabs" id="filter-tabs"></div>
    <div class="sort-wrap">
      <button class="sort-btn" onclick="toggleSortMenu()">&#8693; <span id="sort-label">新着</span></button>
      <div class="sort-menu" id="sort-menu">
        <div class="sort-item" data-sort="combined" onclick="setSort('combined','総合')">総合スコア順</div>
        <div class="sort-item active" data-sort="newest" onclick="setSort('newest','新着')">新しい順</div>
        <div class="sort-item" data-sort="importance" onclick="setSort('importance','重要度')">重要度が高い順</div>
        <div class="sort-item" data-sort="relevance" onclick="setSort('relevance','関心度')">関心度が高い順</div>
      </div>
    </div>
  </div>
</header>
<div class="main">
  <div class="search-bar">
    <span class="search-ico">&#128269;</span>
    <input id="search-input" class="search-input" type="search" placeholder="意味で検索（例: 半導体の輸出規制の影響）" autocomplete="off">
    <button class="search-clear" id="search-clear" onclick="clearSearch()" style="display:none">&#10005;</button>
  </div>
  <div class="stats-bar" id="stats-bar"></div>
  <div class="trends-strip" id="trends-strip" style="display:none">
    <div class="trends-head">&#128200; 急上昇トピック <span style="color:var(--text3);font-weight:400">— 直近の兆し</span></div>
    <div class="trends-row" id="trends-row"></div>
  </div>
  <div id="articles-container"></div>
  <div class="empty-state" id="empty-state" style="display:none">
    <div class="empty-icon">&#128225;</div>
    <div class="empty-text">まだ記事がありません<br>「ニュースを取得」ボタンを押すか<br>自動取得をONにしてお待ちください</div>
  </div>
</div>
<div class="fetch-bar">
  <button class="fetch-btn" id="fetch-btn" onclick="fetchNews()">
    <span>&#128225;</span><span id="fetch-label">ニュースを取得</span>
  </button>
</div>
<div class="modal-overlay" id="settings-modal">
  <div class="modal">
    <button class="modal-close" onclick="closeSettings()">&#10005;</button>
    <h2>&#9881; 設定</h2>
    <div class="stabs">
      <button class="stab active" onclick="showStab('general',this)">一般</button>
      <button class="stab" onclick="showStab('auto',this)">自動取得</button>
      <button class="stab" onclick="showStab('sources',this)">ソース管理</button>
      <button class="stab" onclick="showStab('profile',this)">プロファイル</button>
      <button class="stab" onclick="showStab('security',this)">セキュリティ</button>
    </div>
    <!-- General -->
    <div class="stab-panel active" id="stab-general">
      <div class="form-group"><label class="form-label">Ollama URL</label><input class="form-input" id="set-ollama-url" value="http://localhost:11434"></div>
      <div class="form-group"><label class="form-label">Ollama Model</label><input class="form-input" id="set-ollama-model" value="llama3.1:8b"></div>
      <div class="form-group"><label class="form-label">AI処理件数 (1回あたり)</label>
        <select class="form-select" id="set-ai-limit"><option value="5">5件</option><option value="10" selected>10件</option><option value="20">20件</option><option value="50">50件</option></select></div>
      <div class="section-title">エラー修復</div>
      <div style="font-size:12px;color:var(--text3);margin-bottom:10px">Ollamaが未起動の状態でAI処理が走りエラー文字列が保存された場合、リセットして再処理します</div>
      <button class="fetch-btn" style="width:100%;justify-content:center" onclick="resetErrors()">エラー要約をリセットして再処理</button>
    </div>
    <!-- Auto Fetch -->
    <div class="stab-panel" id="stab-auto">
      <div class="toggle-row"><div><div class="toggle-label">自動取得</div><div class="toggle-sub">バックグラウンドで定期取得</div></div>
        <label class="toggle"><input type="checkbox" id="set-auto-enabled" checked><span class="toggle-track"></span><span class="toggle-thumb"></span></label></div>
      <div class="form-group" style="margin-top:14px"><label class="form-label">取得間隔</label>
        <select class="form-select" id="set-auto-interval"><option value="15">15分</option><option value="30" selected>30分</option><option value="60">1時間</option><option value="360">6時間</option><option value="720">12時間</option><option value="1440">1日</option></select></div>
      <div class="section-title">取得カテゴリ</div>
      <div id="auto-categories"></div>
      <div class="section-title" style="margin-top:16px">カテゴリを追加</div>
      <div class="add-form">
        <input class="form-input" id="new-cat-id" placeholder="ID (例: science)">
        <input class="form-input" id="new-cat-name" placeholder="表示名 (例: 科学)">
        <button class="add-btn" onclick="addCategory()">追加</button>
      </div>
      <div class="section-title">取得言語</div>
      <div class="toggle-row"><div class="toggle-label">日本語</div><label class="toggle"><input type="checkbox" id="set-lang-ja" checked><span class="toggle-track"></span><span class="toggle-thumb"></span></label></div>
      <div class="toggle-row"><div class="toggle-label">English</div><label class="toggle"><input type="checkbox" id="set-lang-en"><span class="toggle-track"></span><span class="toggle-thumb"></span></label></div>
      <div class="section-title">スケジューラ状態</div>
      <div id="scheduler-status" style="font-size:12px;color:var(--text3);font-family:var(--mono);line-height:1.8"></div>
    </div>
    <!-- Sources -->
    <div class="stab-panel" id="stab-sources">
      <div class="section-title">RSSソースを追加</div>
      <div class="add-form">
        <input class="form-input" id="new-src-name" placeholder="ソース名" style="min-width:120px">
        <input class="form-input" id="new-src-url" placeholder="RSS URL" style="min-width:180px">
        <select class="form-select" id="new-src-cat" style="min-width:100px"></select>
        <select class="form-select" id="new-src-lang" style="min-width:60px"><option value="ja">JP</option><option value="en">EN</option></select>
        <button class="add-btn" onclick="addSource()">追加</button>
      </div>
      <div class="section-title">登録済みソース</div>
      <div id="sources-list"></div>
    </div>
    <!-- Profile -->
    <div class="stab-panel" id="stab-profile">
      <div id="profile-info" style="font-size:13px;color:var(--text2);line-height:1.7"></div>
    </div>
    <!-- Security -->
    <div class="stab-panel" id="stab-security">
      <div class="section-title">パスワード変更</div>
      <div class="form-group"><label class="form-label">現在のパスワード</label><input class="form-input" type="password" id="sec-cur-pw" placeholder="現在のパスワード"></div>
      <div class="form-group"><label class="form-label">新しいパスワード</label><input class="form-input" type="password" id="sec-new-pw" placeholder="4文字以上"></div>
      <div class="form-group"><label class="form-label">新しいパスワード（確認）</label><input class="form-input" type="password" id="sec-new-pw2" placeholder="もう一度入力"></div>
      <div class="save-row"><button class="fetch-btn" onclick="changePassword()">パスワードを変更</button></div>
    </div>
    <div class="save-row" id="settings-save-row"><button class="fetch-btn" onclick="saveSettings()">設定を保存</button></div>
  </div>
</div>
<div class="toast" id="toast"></div>

<script>
let currentLanguage='ja',currentFilter='all',currentCategory='all',currentSort='newest';
let allCategories=[],allSources=[],currentPage=1,totalArticlesLoaded=false;

async function api(p,o={}){const r=await fetch(p,{headers:{'Content-Type':'application/json'},...o,body:o.body?JSON.stringify(o.body):undefined});return r.json()}
function toast(m){const t=document.getElementById('toast');t.textContent=m;t.classList.add('show');setTimeout(()=>t.classList.remove('show'),2500)}
function escHtml(s){if(!s)return'';const d=document.createElement('div');d.textContent=s;return d.innerHTML}
function formatTimeAgo(ds){try{const d=new Date(ds),n=new Date(),s=(n-d)/1000;if(s<60)return'今';if(s<3600)return Math.floor(s/60)+'分前';if(s<86400)return Math.floor(s/3600)+'時間前';if(s<604800)return Math.floor(s/86400)+'日前';return d.toLocaleDateString('ja-JP')}catch{return''}}

// Build dynamic filter tabs from categories
async function loadCategories(){
  const data=await api('/api/categories');
  allCategories=data.categories||[];
  buildTabs();
}
function buildTabs(){
  const t=document.getElementById('filter-tabs');
  let html=`<button class="tab ${currentFilter==='all'&&currentCategory==='all'?'active':''}" data-filter="all" onclick="setFilter('all')">すべて</button>`;
  html+=`<button class="tab ${currentFilter==='important'?'active':''}" data-filter="important" onclick="setFilter('important')">&#128308; 重要</button>`;
  allCategories.forEach(c=>{
    html+=`<button class="tab ${currentCategory===c.id?'active':''}" data-filter="${c.id}" onclick="setFilter('${c.id}')">${escHtml(c.name)}</button>`;
  });
  html+=`<button class="tab ${currentFilter==='liked'?'active':''}" data-filter="liked" onclick="setFilter('liked')">&#128077; いいね済</button>`;
  t.innerHTML=html;
}
function setLanguage(lang){currentLanguage=lang;document.querySelectorAll('.lang-btn').forEach(b=>b.classList.toggle('active',b.dataset.lang===lang));document.getElementById('fetch-label').textContent=lang==='ja'?'ニュースを取得':'Fetch News';loadArticles();loadTrends()}
function setFilter(f){
  const catIds=allCategories.map(c=>c.id);
  if(catIds.includes(f)){currentCategory=f;currentFilter='all'}
  else{currentFilter=f;currentCategory='all'}
  currentPage=1;buildTabs();loadArticles();
}
function toggleSortMenu(){document.getElementById('sort-menu').classList.toggle('open')}
function setSort(v,l){currentSort=v;currentPage=1;document.getElementById('sort-label').textContent=l;document.querySelectorAll('.sort-item').forEach(i=>i.classList.toggle('active',i.dataset.sort===v));document.getElementById('sort-menu').classList.remove('open');loadArticles()}
document.addEventListener('click',e=>{if(!e.target.closest('.sort-wrap'))document.getElementById('sort-menu').classList.remove('open')});

let lastArticleIds='';
async function loadArticles(showLoading=true){
  if(typeof searchMode!=='undefined'&&searchMode)return; // 検索表示中は自動更新で上書きしない
  const c=document.getElementById('articles-container'),em=document.getElementById('empty-state');
  if(showLoading)c.innerHTML=Array(3).fill(0).map(()=>'<div class="card"><div class="shimmer"></div></div>').join('');
  const p=new URLSearchParams({language:currentLanguage,category:currentCategory,filter:currentFilter,sort:currentSort,page:currentPage,per_page:10});
  const data=await api('/api/articles?'+p);const arts=data.articles||[];
  if(!arts.length&&currentPage===1){c.innerHTML='';em.style.display='block';lastArticleIds='';renderPager(0);return}

  const newIds=arts.map(a=>a.id+':'+(a.feedback||'')).join(',');
  if(!showLoading&&newIds===lastArticleIds)return;
  lastArticleIds=newIds;
  em.style.display='none';c.innerHTML=arts.map(a=>renderCard(a)).join('');
  renderPager(data.total_pages||1);
}
function renderPager(totalPages){
  let el=document.getElementById('pager');
  if(!el){el=document.createElement('div');el.id='pager';el.style.cssText='display:flex;gap:6px;justify-content:center;align-items:center;padding:16px 0;flex-wrap:wrap;';document.getElementById('articles-container').after(el);}
  const s='padding:8px 14px;border-radius:8px;border:1px solid var(--bg4);background:var(--bg3);color:var(--text);cursor:pointer;';
  const ds='padding:8px 14px;border-radius:8px;border:1px solid var(--bg4);background:var(--bg2);color:var(--text3);cursor:default;';
  const hasPrev=currentPage>1,hasNext=currentPage<totalPages;
  el.innerHTML=`
    <button onclick="goPage(1)" style="${hasPrev?s:ds}" ${hasPrev?'':' disabled'}>|← 最初</button>
    <button onclick="goPage(${currentPage-1})" style="${hasPrev?s:ds}" ${hasPrev?'':' disabled'}>← 前へ</button>
    <span style="padding:8px 12px;color:var(--text2)">${currentPage} / ${totalPages}ページ</span>
    <button onclick="goPage(${currentPage+1})" style="${hasNext?s:ds}" ${hasNext?'':' disabled'}>次へ →</button>
    <button onclick="goPage(${totalPages})" style="${hasNext?s:ds}" ${hasNext?'':' disabled'}>最後 →|</button>
  `;
}
function goPage(p){currentPage=p;window.scrollTo({top:0,behavior:'smooth'});loadArticles();}
function changePage(dir){goPage(currentPage+dir);}
function renderCard(a){
  const isI=a.is_important_news,fb=a.feedback||'';
  const fc=fb==='like'?'liked':fb==='dislike'?'disliked':'';
  const cat=allCategories.find(c=>c.id===a.category);
  const catLabel=cat?cat.name:(a.category||'').toUpperCase();
  const r=Math.round(a.relevance_score||0),im=Math.round(a.importance_score||0);
  const ents=(a.entities||[]).slice(0,6);
  const entChips = ents.length ? `<div class="card-entities">${ents.map(e=>
    `<span class="ent-chip ent-${escHtml(e.type)}" onclick="event.stopPropagation();openWiki('${escHtml(e.id)}')" title="${escHtml(e.type)}">${escHtml(e.name)}</span>`
  ).join('')}</div>` : '';
  return `<div class="card ${isI?'important':''} ${fc}" id="card-${a.id}">
    <div class="card-header"><div class="card-meta">
      <span class="card-source">${escHtml(a.source||'')}</span><span class="card-category">${escHtml(catLabel)}</span>
      ${isI?'<span class="important-badge">\u26A1 重要</span>':''}
      <span class="card-time">${a.published?formatTimeAgo(a.published):''}</span>
      ${a.dup_count?`<span class="dup-badge" title="${escHtml((a.dup_sources||[]).join(' / '))}">\u{1F5C2} +${a.dup_count} 他ソース</span>`:''}
    </div></div>
    <div class="card-title"><a href="${escHtml(a.url)}" target="_blank" rel="noopener">${escHtml(a.title)}</a></div>
    <div class="card-summary">${escHtml((a.ai_summary&&!a.ai_summary.startsWith('['))?a.ai_summary:a.summary||'')}</div>
    ${entChips}
    <div class="card-scores">
      <div class="score score-relevance"><span style="color:var(--accent)">関心</span><div class="score-bar"><div class="score-fill" style="width:${r}%"></div></div><span>${r}</span></div>
      <div class="score score-importance"><span style="color:var(--important)">重要</span><div class="score-bar"><div class="score-fill" style="width:${im}%"></div></div><span>${im}</span></div>
      ${a.personal_score?`<div class="score" title="あなたの好み(いいね/バッド)への近さ"><span style="color:var(--like)">推し</span><div class="score-bar"><div class="score-fill" style="width:${Math.round(a.personal_score)}%;background:var(--like)"></div></div><span>${Math.round(a.personal_score)}</span></div>`:''}
    </div>
    <div class="expanded-panel" id="dive-${a.id}"><div class="panel-content"><div class="panel-label dive">\u{1F50D} 深堀り分析</div><div id="dive-text-${a.id}">${a.deep_dive?escHtml(a.deep_dive):''}</div></div></div>
    <div class="expanded-panel" id="spec-${a.id}"><div class="panel-content"><div class="panel-label spec">\u{1F52E} AI憶測</div><div id="spec-text-${a.id}">${a.speculation?escHtml(a.speculation):''}</div></div></div>
    <div class="expanded-panel" id="rel-${a.id}"><div class="panel-content"><div class="panel-label" style="color:var(--like)">\u{1F517} 関連記事</div><div id="rel-text-${a.id}"></div></div></div>
    <div class="card-actions">
      <button class="action-btn like-btn ${fb==='like'?'active':''}" onclick="feedback('${a.id}','like')">\u{1F44D} いいね</button>
      <button class="action-btn dislike-btn ${fb==='dislike'?'active':''}" onclick="feedback('${a.id}','dislike')">\u{1F44E} バッド</button>
      <button class="action-btn dive-btn" onclick="deepDive('${a.id}')">\u{1F50D} 深堀り</button>
      <button class="action-btn spec-btn" onclick="speculate('${a.id}')">\u{1F52E} 憶測</button>
      <button class="action-btn" onclick="showRelated('${a.id}')" style="color:var(--like)">\u{1F517} 関連</button>
    </div></div>`;
}
async function showRelated(id){
  const p=document.getElementById('rel-'+id),t=document.getElementById('rel-text-'+id);
  if(p.classList.contains('open')){p.classList.remove('open');return;}
  document.querySelectorAll('.expanded-panel.open').forEach(x=>x.classList.remove('open'));
  p.classList.add('open');
  if(t.dataset.loaded){return;}
  t.innerHTML='<div class="panel-loading"><div class="spinner"></div>関連を検索中...</div>';
  try{
    const d=await api('/api/related?id='+encodeURIComponent(id));
    const arts=d.articles||[];
    if(d.error){t.innerHTML=`<span style="color:var(--text3)">${escHtml(d.error)}</span>`;return;}
    if(!arts.length){t.innerHTML='<span style="color:var(--text3)">意味的に近い記事は見つかりませんでした</span>';return;}
    t.innerHTML=arts.map(a=>`<div class="rel-item">
      <span class="search-sim">${Math.round((a.similarity||0)*100)}%</span>
      <a href="${escHtml(a.url)}" target="_blank" rel="noopener">${escHtml(a.title)}</a>
      <span class="rel-src">${escHtml(a.source||'')}</span>
    </div>`).join('');
    t.dataset.loaded='1';
  }catch(e){t.innerHTML='<span style="color:var(--dislike)">エラー: '+escHtml(e.message)+'</span>';}
}
async function feedback(id,type){
  const c=document.getElementById('card-'+id);if(!c)return;
  const lb=c.querySelector('.like-btn'),db=c.querySelector('.dislike-btn');
  // 同じボタンを再押し → トグルOFF（取り消し）
  const already=(type==='like'&&lb.classList.contains('active'))||(type==='dislike'&&db.classList.contains('active'));
  const send=already?'none':type;
  await api('/api/feedback',{method:'POST',body:{article_id:id,feedback:send}});
  c.classList.remove('liked','disliked');
  lb.classList.remove('active');db.classList.remove('active');
  if(send!=='none'){
    c.classList.add(send==='like'?'liked':'disliked');
    (send==='like'?lb:db).classList.add('active');
    toast(send==='like'?'\u{1F44D} 学習に反映':'\u{1F44E} 学習に反映');
  }else{
    toast('\u274C フィードバックを取り消しました');
  }
  loadStats();
}
async function deepDive(id){const p=document.getElementById('dive-'+id),t=document.getElementById('dive-text-'+id);if(p.classList.contains('open')){p.classList.remove('open');return}document.querySelectorAll('.expanded-panel.open').forEach(x=>x.classList.remove('open'));p.classList.add('open');if(t.textContent.trim())return;t.innerHTML='<div class="panel-loading"><div class="spinner"></div>AIが分析中...</div>';const d=await api('/api/deep-dive',{method:'POST',body:{article_id:id}});t.textContent=d.deep_dive||'エラー'}
async function speculate(id){const p=document.getElementById('spec-'+id),t=document.getElementById('spec-text-'+id);if(p.classList.contains('open')){p.classList.remove('open');return}document.querySelectorAll('.expanded-panel.open').forEach(x=>x.classList.remove('open'));p.classList.add('open');if(t.textContent.trim())return;t.innerHTML='<div class="panel-loading"><div class="spinner"></div>AIが憶測中...</div>';const d=await api('/api/speculate',{method:'POST',body:{article_id:id}});t.textContent=d.speculation||'エラー'}
async function fetchNews(){const b=document.getElementById('fetch-btn'),l=document.getElementById('fetch-label');b.disabled=true;l.textContent='取得中...';try{const d=await api('/api/fetch',{method:'POST',body:{language:currentLanguage}});toast(`${d.new_articles}件取得、${d.processed}件AI処理`);loadArticles();loadStats()}catch(e){toast('エラー: '+e.message)}finally{b.disabled=false;l.textContent=currentLanguage==='ja'?'ニュースを取得':'Fetch News'}}
async function loadStats(){const d=await api('/api/stats');const sc=await api('/api/scheduler');const dot=document.getElementById('auto-dot');dot.classList.toggle('off',!sc.running);const al=sc.running?`\u{1F504} ${sc.last_result||'待機中'}`:`\u23F8 OFF`;document.getElementById('stats-bar').innerHTML=`<div class="stat-chip">\u{1F4F0} <span class="stat-num">${d.total}</span> 記事</div><div class="stat-chip">\u{1F916} <span class="stat-num">${d.processed}</span> AI済</div><div class="stat-chip">\u{1F44D} <span class="stat-num">${d.liked}</span></div><div class="stat-chip">\u{1F44E} <span class="stat-num">${d.disliked}</span></div><div class="stat-chip">\u26A1 <span class="stat-num">${d.important}</span> 重要</div><div class="stat-chip auto-chip ${sc.running?'on':''}" title="${al}" onclick="openSettings();showStab('auto',document.querySelectorAll('.stab')[1])">${al}</div>`}

async function loadTrends(){
  try{
    const d=await api(`/api/trends?language=${currentLanguage}&days=3&limit=12`);
    const strip=document.getElementById('trends-strip'), row=document.getElementById('trends-row');
    const ts=(d&&d.trends)||[];
    if(!ts.length){strip.style.display='none';return;}
    row.innerHTML=ts.map(t=>{
      const tag=t.emerging?'<span class="trend-new">NEW</span>':`<span class="trend-up">↑${t.delta>0?'+'+t.delta:t.delta}</span>`;
      const arts=(t.articles||[]).map(a=>escHtml(a.title)).join('\n');
      return `<div class="trend-chip" title="${escHtml(arts)}" onclick="openWiki('${escHtml(t.id)}')">
        <div class="trend-name">${escHtml(t.name)}</div>
        <div class="trend-meta">${tag}<span>直近 ${t.recent}件</span></div>
      </div>`;
    }).join('');
    strip.style.display='';
  }catch(e){/* トレンドは補助表示なので失敗しても無視 */}
}

// === 意味検索 ===
let searchMode=false;
async function runSearch(){
  const q=document.getElementById('search-input').value.trim();
  if(!q){clearSearch();return;}
  searchMode=true;
  document.getElementById('search-clear').style.display='';
  const c=document.getElementById('articles-container');
  const pager=document.getElementById('pager'); if(pager)pager.style.display='none';
  document.getElementById('empty-state').style.display='none';
  document.getElementById('trends-strip').style.display='none';
  c.innerHTML=Array(3).fill(0).map(()=>'<div class="card"><div class="shimmer"></div></div>').join('');
  try{
    const d=await api(`/api/search?language=${currentLanguage}&q=${encodeURIComponent(q)}`);
    const arts=d.articles||[];
    if(d.error){c.innerHTML=`<div class="search-result-head">${escHtml(d.error)}</div>`;return;}
    if(!arts.length){c.innerHTML=`<div class="search-result-head">「${escHtml(q)}」に一致する記事はありません</div>`;return;}
    const head=`<div class="search-result-head">\u{1F50D} 「${escHtml(q)}」の意味検索結果 · ${arts.length}件</div>`;
    c.innerHTML=head+arts.map(a=>renderCard(a)).join('');
  }catch(e){c.innerHTML=`<div class="search-result-head">検索エラー: ${escHtml(e.message)}</div>`;}
}
function clearSearch(){
  searchMode=false;
  document.getElementById('search-input').value='';
  document.getElementById('search-clear').style.display='none';
  const pager=document.getElementById('pager'); if(pager)pager.style.display='';
  currentPage=1;loadArticles();loadTrends();
}
(function initSearch(){
  const el=document.getElementById('search-input');
  if(!el)return;
  let t=null;
  el.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();runSearch();}});
  el.addEventListener('input',()=>{ if(!el.value.trim()&&searchMode){clearSearch();return;} });
})();

// === Settings ===
function showStab(id,el){document.querySelectorAll('.stab-panel').forEach(p=>p.classList.remove('active'));document.querySelectorAll('.stab').forEach(s=>s.classList.remove('active'));document.getElementById('stab-'+id).classList.add('active');if(el)el.classList.add('active');const sr=document.getElementById('settings-save-row');if(sr)sr.style.display=id==='security'?'none':'';}
async function resetErrors(){
  const d=await api('/api/reset-errors',{method:'POST'});
  toast(d.message||'リセット完了');closeSettings();loadStats();
}
async function changePassword(){
  const cur=document.getElementById('sec-cur-pw').value;
  const nw=document.getElementById('sec-new-pw').value;
  const nw2=document.getElementById('sec-new-pw2').value;
  if(!cur||!nw||!nw2){toast('すべての項目を入力してください');return}
  if(nw!==nw2){toast('新しいパスワードが一致しません');return}
  if(nw.length<4){toast('パスワードは4文字以上にしてください');return}
  const d=await api('/api/change-password',{method:'POST',body:{current:cur,new:nw}});
  if(d.error){toast('エラー: '+d.error);return}
  toast('パスワードを変更しました');
  document.getElementById('sec-cur-pw').value='';document.getElementById('sec-new-pw').value='';document.getElementById('sec-new-pw2').value='';
}

async function openSettings(){
  document.getElementById('settings-modal').classList.add('open');
  const s=await api('/api/settings');
  document.getElementById('set-ollama-url').value=s.ollama_url||'http://localhost:11434';
  document.getElementById('set-ollama-model').value=s.ollama_model||'llama3.1:8b';
  document.getElementById('set-ai-limit').value=s.ai_process_limit||'10';
  document.getElementById('set-auto-enabled').checked=s.auto_fetch_enabled!=='false';
  document.getElementById('set-auto-interval').value=s.auto_fetch_interval||'30';
  const fetchCats=JSON.parse(s.auto_fetch_categories||'["tech","business"]');
  const langs=JSON.parse(s.auto_fetch_languages||'["ja"]');
  document.getElementById('set-lang-ja').checked=langs.includes('ja');
  document.getElementById('set-lang-en').checked=langs.includes('en');
  // Categories for auto-fetch
  const catsData=await api('/api/categories');allCategories=catsData.categories||[];
  const acDiv=document.getElementById('auto-categories');
  acDiv.innerHTML=allCategories.map(c=>`<div class="toggle-row"><div class="toggle-label">${escHtml(c.name)}</div><div class="source-actions">${c.is_default?'':`<button class="del-btn" onclick="delCategory('${c.id}')" title="削除">&#10005;</button>`}<label class="toggle"><input type="checkbox" data-cat-id="${c.id}" ${fetchCats.includes(c.id)?'checked':''}><span class="toggle-track"></span><span class="toggle-thumb"></span></label></div></div>`).join('');
  // Scheduler
  const sc=await api('/api/scheduler');
  document.getElementById('scheduler-status').innerHTML=`状態: ${sc.running?'<span style="color:var(--accent)">稼働中</span>':'<span style="color:var(--dislike)">停止</span>'}<br>前回: ${sc.last_run?new Date(sc.last_run).toLocaleString('ja-JP'):'未実行'}<br>結果: ${sc.last_result||'—'}<br>次回: ${sc.next_run?new Date(sc.next_run).toLocaleString('ja-JP'):'—'}`;
  // Sources
  const srcData=await api('/api/sources');allSources=srcData.sources||[];
  const sl=document.getElementById('sources-list');
  sl.innerHTML=allSources.map(src=>`<div class="source-item"><div><span class="source-name">${escHtml(src.name)}</span><span class="source-cat">${src.language.toUpperCase()} / ${escHtml(src.category)}</span></div><div class="source-actions">${src.is_default?'':`<button class="del-btn" onclick="delSource('${src.id}')" title="削除">&#10005;</button>`}<label class="toggle"><input type="checkbox" data-src-id="${src.id}" ${src.enabled?'checked':''}><span class="toggle-track"></span><span class="toggle-thumb"></span></label></div></div>`).join('');
  // Category select for source add form
  document.getElementById('new-src-cat').innerHTML=allCategories.map(c=>`<option value="${c.id}">${escHtml(c.name)}</option>`).join('');
  // Profile
  const pr=await api('/api/profile');const pf=pr.preferences||{};
  const lk=Object.entries(pf.liked_keywords||{}).sort((a,b)=>b[1]-a[1]).slice(0,10);
  const dk=Object.entries(pf.disliked_keywords||{}).sort((a,b)=>b[1]-a[1]).slice(0,5);
  const ls=Object.entries(pf.liked_sources||{}).sort((a,b)=>b[1]-a[1]).slice(0,5);
  document.getElementById('profile-info').innerHTML=`<div style="margin-bottom:12px"><strong style="color:var(--like)">好みのキーワード:</strong><br>${lk.length?lk.map(([k,v])=>`<span style="background:var(--like-bg);color:var(--like);padding:2px 8px;border-radius:4px;margin:2px;display:inline-block;font-size:12px">${escHtml(k)} (${v})</span>`).join(''):'まだデータなし'}</div><div style="margin-bottom:12px"><strong style="color:var(--accent)">好みのソース:</strong><br>${ls.length?ls.map(([k,v])=>`<span style="background:var(--accent-dim);color:var(--accent);padding:2px 8px;border-radius:4px;margin:2px;display:inline-block;font-size:12px">${escHtml(k)} (${v})</span>`).join(''):'まだデータなし'}</div><div><strong style="color:var(--dislike)">苦手なキーワード:</strong><br>${dk.length?dk.map(([k,v])=>`<span style="background:var(--dislike-bg);color:var(--dislike);padding:2px 8px;border-radius:4px;margin:2px;display:inline-block;font-size:12px">${escHtml(k)} (${v})</span>`).join(''):'まだデータなし'}</div>`;
}
function closeSettings(){document.getElementById('settings-modal').classList.remove('open')}

async function saveSettings(){
  const cats=[];document.querySelectorAll('[data-cat-id]').forEach(el=>{if(el.checked)cats.push(el.dataset.catId)});
  const langs=[];if(document.getElementById('set-lang-ja').checked)langs.push('ja');if(document.getElementById('set-lang-en').checked)langs.push('en');
  // Save source enabled states
  const srcUpdates=[];document.querySelectorAll('[data-src-id]').forEach(el=>srcUpdates.push({id:el.dataset.srcId,enabled:el.checked}));
  await api('/api/sources/toggle',{method:'POST',body:{updates:srcUpdates}});
  await api('/api/settings',{method:'POST',body:{ollama_url:document.getElementById('set-ollama-url').value,ollama_model:document.getElementById('set-ollama-model').value,ai_process_limit:document.getElementById('set-ai-limit').value,auto_fetch_enabled:document.getElementById('set-auto-enabled').checked?'true':'false',auto_fetch_interval:document.getElementById('set-auto-interval').value,auto_fetch_categories:JSON.stringify(cats),auto_fetch_languages:JSON.stringify(langs)}});
  toast('設定を保存しました');closeSettings();loadStats();loadCategories();
}

// Add/Delete category
async function addCategory(){
  const id=document.getElementById('new-cat-id').value.trim().toLowerCase().replace(/[^a-z0-9_]/g,'');
  const name=document.getElementById('new-cat-name').value.trim();
  if(!id||!name){toast('IDと表示名を入力してください');return}
  const d=await api('/api/categories',{method:'POST',body:{id,name}});
  if(d.error){toast(d.error);return}
  toast(`カテゴリ「${name}」を追加`);
  document.getElementById('new-cat-id').value='';document.getElementById('new-cat-name').value='';
  openSettings();loadCategories();
}
async function delCategory(id){
  if(!confirm('このカテゴリを削除しますか？'))return;
  await api(`/api/categories/${id}`,{method:'DELETE'});
  toast('カテゴリを削除');openSettings();loadCategories();
}
// Add/Delete source
async function addSource(){
  const name=document.getElementById('new-src-name').value.trim();
  const url=document.getElementById('new-src-url').value.trim();
  const cat=document.getElementById('new-src-cat').value;
  const lang=document.getElementById('new-src-lang').value;
  if(!name||!url){toast('ソース名とURLを入力してください');return}
  const d=await api('/api/sources',{method:'POST',body:{name,url,category:cat,language:lang}});
  if(d.error){toast(d.error);return}
  toast(`ソース「${name}」を追加`);
  document.getElementById('new-src-name').value='';document.getElementById('new-src-url').value='';
  openSettings();
}
async function delSource(id){
  if(!confirm('このソースを削除しますか？'))return;
  await api(`/api/sources/${id}`,{method:'DELETE'});
  toast('ソースを削除');openSettings();
}

// Init
loadCategories().then(()=>{loadArticles();loadStats();loadTrends()});
document.getElementById('settings-modal').addEventListener('click',e=>{if(e.target===e.currentTarget)closeSettings()});
setInterval(()=>{loadArticles(false);loadStats();loadTrends()},120000);
</script>

<!-- Chat Float Button -->
<button class="chat-float-btn" onclick="openChat()" title="AIチャット">💬</button>

<!-- Chat Overlay -->
<div id="chat-overlay">
  <div class="chat-header">
    <div class="chat-title"><div class="chat-dot"></div>AI ニュースアシスタント</div>
    <div style="display:flex;gap:8px;align-items:center">
      <button onclick="clearChat()" style="background:rgba(150,178,190,0.08);border:1px solid rgba(150,178,190,0.18);color:var(--text3);padding:5px 11px;border-radius:7px;font-size:11px;cursor:pointer;font-family:var(--font)">クリア</button>
      <button onclick="closeChat()" style="background:rgba(248,113,113,0.08);border:1px solid rgba(248,113,113,0.25);color:#f87171;width:32px;height:32px;border-radius:8px;font-size:14px;cursor:pointer">✕</button>
    </div>
  </div>
  <div class="chat-messages" id="chat-messages"></div>
  <div class="chat-suggestions" id="chat-suggestions"></div>
  <div class="chat-footer">
    <textarea class="chat-input" id="chat-input" placeholder="ニュースについて質問する…（Shift+Enterで改行）" rows="1"></textarea>
    <button class="chat-send-btn" id="chat-send-btn" onclick="sendChatMessage()">↑</button>
  </div>
</div>

<!-- 3D Graph Overlay -->
<div id="graph-overlay">
  <div id="graph-container">
    <div class="graph-header">
      <span class="graph-title">&#11835; KNOWLEDGE NETWORK</span>
      <div class="graph-controls">
        <select id="graph-lang-sel" class="graph-ctrl-btn" style="appearance:none;cursor:pointer" onchange="reloadGraph()">
          <option value="ja">JP</option><option value="en">EN</option>
        </select>
        <!-- 2D/3D 切替 -->
        <div class="graph-tabs" id="graph-mode-tabs">
          <button class="graph-tab" data-mode="2d" onclick="setGraphMode('2d')">2D</button>
          <button class="graph-tab active" data-mode="3d" onclick="setGraphMode('3d')">3D</button>
        </div>
        <!-- 軸タブ -->
        <div class="graph-tabs" id="graph-axis-tabs">
          <button class="graph-tab active" data-axis="relevance" onclick="setGraphAxis('relevance')">関心度</button>
          <button class="graph-tab" data-axis="importance" onclick="setGraphAxis('importance')">重要度</button>
        </div>
        <!-- ソート -->
        <div class="graph-tabs" id="graph-sort-tabs">
          <button class="graph-tab active" data-sort="score" onclick="setGraphSort('score')">得点</button>
          <button class="graph-tab" data-sort="date" onclick="setGraphSort('date')">最新</button>
        </div>
        <!-- TOP-N -->
        <div class="graph-tabs" id="graph-top-tabs">
          <button class="graph-tab" data-top="10" onclick="setGraphTop(10)">10</button>
          <button class="graph-tab active" data-top="15" onclick="setGraphTop(15)">15</button>
          <button class="graph-tab" data-top="30" onclick="setGraphTop(30)">30</button>
        </div>
        <button class="graph-ctrl-btn" id="graph-catbg-btn" onclick="toggleCatBg()" title="トピック(ハブ)ごとに背面を色分けして島状に表示">🎨 トピック背景</button>
        <button class="graph-ctrl-btn" onclick="gZoomFit()">全体表示</button>
        <button class="graph-ctrl-btn" id="graph-reset-btn" onclick="gClosePanel()" style="display:none">← 戻る</button>
        <button class="graph-ctrl-btn close" onclick="closeGraph()">✕ 閉じる</button>
      </div>
    </div>
    <div class="graph-stats" id="graph-stats"></div>
    <div class="graph-legend">
      <div class="legend-item"><div style="width:8px;height:8px;border-radius:50%;background:#9aa6c4;border:1px solid rgba(8,11,16,0.5)"></div>関連記事</div>
      <div class="legend-item"><div style="width:15px;height:15px;border-radius:50%;background:#7f8cc0;border:1px solid rgba(8,11,16,0.5)"></div>トピック (ハブ)</div>
      <div class="legend-item"><div style="width:22px;height:1px;background:rgba(150,170,190,0.7)"></div>関連リンク</div>
      <div class="legend-item">色 = トピックごとの島</div>
      <div class="legend-item" style="opacity:0.75">ホバーでつながり強調</div>
    </div>
    <div class="graph-tooltip" id="graph-tooltip"></div>
    <div class="graph-loading" id="graph-loading"><div class="graph-loading-ring"></div>ネットワークを構築中...</div>
    <!-- 接続詳細パネル（キャンバス上オーバーレイ） -->
    <div id="graph-panel" style="display:none;position:absolute;top:52px;left:50%;right:14px;bottom:14px;background:rgba(8,11,16,0.88);backdrop-filter:blur(24px);-webkit-backdrop-filter:blur(24px);border:1px solid rgba(140,170,185,0.18);border-radius:12px;overflow-y:auto;z-index:15;padding:16px;opacity:0;transition:opacity 0.25s ease;box-shadow:0 8px 40px rgba(0,0,0,0.5),inset 0 1px 0 rgba(190,205,215,0.05)">
    </div>
  </div>
</div>

<script>
// ── ナレッジグラフ・レンダラー (Canvas2D / 2D・3D両対応, トピック=ハブ単位で色分け) ──
const CAT_COLOR={'tech':'#8ab0be','business':'#b06cf0'};
function catColor(c){return CAT_COLOR[c]||'#8b9dc9'}
const CAT_LABEL={'tech':'Tech / AI','business':'ビジネス / 経済','other':'その他'};
function catLabel(c){return CAT_LABEL[c]||(c||'その他');}
// ハブ(トピック)ごとの識別色: 彩度を落とした大人っぽいくすみ配色 (ダーク背景で調和)
const HUB_PALETTE=['#7fa0c0','#cf9b86','#84b5a0','#b29ac4','#c9b079','#7eaeb8','#c48a9e','#9aae7e','#8f93c4','#caa06f','#6fb39b','#bb8fb0','#a6b0bd','#c0907a'];
const G_BG_TOP='#0e141d', G_BG_BOT='#070a0e'; // アプリのダークテーマに合わせた背景
// node.id → 所属クラスタ(ハブ)id
function gClusterId(n){return n.kind==='hub'?n.id:(n.hub_id||n.id);}
let gClusterColorMap={};   // hubId → 色
let gHubTitleMap={};       // hubId → 短縮タイトル
function gNodeColor(n){return gClusterColorMap[gClusterId(n)]||'#8b9dc9';}
function gShortTitle(t,len){t=(t||'').replace(/^\[[^\]]*\]\s*/,'').replace(/[「」『』]/g,'');return t.length>len?t.slice(0,len)+'…':t;}
// ハブごとの色・ラベルを構築 (buildGraphから呼ぶ)
function gBuildClusters(hubs){
  gClusterColorMap={};gHubTitleMap={};
  hubs.forEach((h,i)=>{
    gClusterColorMap[h.id]=HUB_PALETTE[i%HUB_PALETTE.length];
    gHubTitleMap[h.id]=gShortTitle(h.title,14);
  });
}

let gCanvas=null,gCtx=null,gAnimId=null;
let gNodes=[],gLinks=[],gNodeMap={};
let gDeg={},gAdj={};          // 次数・隣接マップ (ノードサイズと隣接ハイライト用)
let gMode='3d';              // '2d' | '3d'
let gRotX=0.3,gRotY=0,gZoom=1;
let gPanX=0,gPanY=0;         // 2Dモードのパン量 (ワールド座標)
let gDragging=false,gLastMX=0,gLastMY=0,gMoved=false;
let gAutoRotate=true,gHovered=null;
let gSelectedNode=null;
let gDimLerp=0;              // フォーカス時の減光遷移 0..1 (滑らかに)
let gCatBg=true;            // 同カテゴリの背面クラウド表示 ON/OFF
let gSim2DSettled=false;    // 2Dレイアウトが収束済みか (収束後は固定して揺れを止める)
// クラスター型ネットワークの設定
let gClusterCfg={axis:'relevance', sort:'score', top:15};
let gTime=0;                 // フレーム累積時間 (秒)
function toggleCatBg(){
  gCatBg=!gCatBg;
  const b=document.getElementById('graph-catbg-btn');
  if(b){b.style.opacity=gCatBg?'1':'0.45';}
}
function setGraphMode(m){
  if(gMode===m)return;
  gMode=m;
  document.querySelectorAll('#graph-mode-tabs .graph-tab').forEach(b=>b.classList.toggle('active',b.dataset.mode===m));
  gZoomFit();
  if(gMode==='2d') gInit2DLayout();
}
function setGraphAxis(v){gClusterCfg.axis=v;document.querySelectorAll('#graph-axis-tabs .graph-tab').forEach(b=>b.classList.toggle('active',b.dataset.axis===v));reloadGraph();}
function setGraphSort(v){gClusterCfg.sort=v;document.querySelectorAll('#graph-sort-tabs .graph-tab').forEach(b=>b.classList.toggle('active',b.dataset.sort===v));reloadGraph();}
function setGraphTop(v){gClusterCfg.top=v;document.querySelectorAll('#graph-top-tabs .graph-tab').forEach(b=>b.classList.toggle('active',+b.dataset.top===v));reloadGraph();}
function gZoomFit(){gZoom=1;gRotX=0.3;gRotY=0;gPanX=0;gPanY=0;}
// 色変換: '#8ab0be' or 'rgb(...)' → 'rgba(r,g,b,a)'
function gHexRgba(hex, a){
  if(!hex) return `rgba(140,170,185,${a})`;
  if(hex.startsWith('rgba')) return hex;
  if(hex.startsWith('rgb(')) return hex.replace('rgb(', 'rgba(').replace(')', `,${a})`);
  const h=hex.replace('#','');
  const r=parseInt(h.slice(0,2),16), g=parseInt(h.slice(2,4),16), b=parseInt(h.slice(4,6),16);
  return `rgba(${r},${g},${b},${a})`;
}
// 3D透視投影
function proj3D(x,y,z,cx,cy){
  const cy_=Math.cos(gRotY),sy_=Math.sin(gRotY);
  const x1=x*cy_-z*sy_,z1=x*sy_+z*cy_;
  const cx_=Math.cos(gRotX),sx_=Math.sin(gRotX);
  const y1=y*cx_-z1*sx_,z2=y*sx_+z1*cx_;
  const fov=700,s=(fov/(fov+z2))*gZoom;
  return{sx:cx+x1*s,sy:cy+y1*s,scale:s,depth:z2};
}
// ノード半径 (Obsidian流: 次数=接続数を主軸に、重要度を少し加味)
function gNodeBaseR(n){
  const deg=gDeg[n.id]||0;
  return (n.kind==='hub'?5:3) + Math.sqrt(deg)*1.7 + (n.importance||0)/100*2;
}
// 隣接マップ構築
function gBuildAdjacency(){
  gDeg={};gAdj={};
  gNodes.forEach(n=>{gDeg[n.id]=0;gAdj[n.id]=new Set();});
  gLinks.forEach(l=>{
    if(gDeg[l._s.id]==null||gDeg[l._t.id]==null)return;
    gDeg[l._s.id]++;gDeg[l._t.id]++;
    gAdj[l._s.id].add(l._t.id);gAdj[l._t.id].add(l._s.id);
  });
}
// 2Dフォースレイアウトの初期化 (ハブを面状に散布 → 収束させて固定。円形ではなく有機的に)
function gInit2DLayout(){
  // ハブを黄金角スパイラルで初期配置 (横長に散らして円形対称を崩す)
  const hubIds=gNodes.filter(n=>n.kind==='hub').map(n=>n.id);
  const seed={};
  hubIds.forEach((id,i)=>{
    const t=i*2.399963229;            // 黄金角
    const rad=46*Math.sqrt(i+0.6);
    seed[id]={x:Math.cos(t)*rad*1.4, y:Math.sin(t)*rad*0.8};
  });
  gNodes.forEach((n,i)=>{
    const s=seed[gClusterId(n)]||{x:0,y:0};
    const jx=((i*131)%47-23), jy=((i*197)%43-21);
    n._x2=s.x+jx; n._y2=s.y+jy;
    n._vx=0;n._vy=0;
  });
  // 表示前にシミュレーションを回し切って静止状態にする (描画中に揺れないように)
  gSim2DSettled=false;
  for(let i=0;i<700;i++) gStep2D(1);
  gNodes.forEach(n=>{n._vx=0;n._vy=0;});
  gSim2DSettled=true;
}
// 2Dフォースシミュレーション (反発 + リンクばね + クラスタ凝集[動的重心] + 弱い中央重力)
// 固定アンカーを使わないので全体が円形にならず、適度な距離で面を埋める有機的配置になる
function gStep2D(dt){
  const h=Math.min(dt,1.5);
  const rep=1100, spring=0.03, springLen=34, cohesion=0.05, grav=0.0025, damp=0.85, vmax=8;
  const ns=gNodes, N=ns.length;
  // 各クラスタの動的重心を算出 (ここへ凝集させて島を保つ)
  const cc={};
  ns.forEach(n=>{const c=gClusterId(n);const o=cc[c]||(cc[c]={x:0,y:0,n:0});o.x+=n._x2;o.y+=n._y2;o.n++;});
  Object.values(cc).forEach(o=>{o.x/=o.n;o.y/=o.n;});
  for(let i=0;i<N;i++){
    const a=ns[i];let fx=0,fy=0;
    for(let j=0;j<N;j++){
      if(i===j)continue;const b=ns[j];
      let dx=a._x2-b._x2,dy=a._y2-b._y2,d2=dx*dx+dy*dy;if(d2<1)d2=1;
      const d=Math.sqrt(d2),f=rep/d2;fx+=dx/d*f;fy+=dy/d*f;
    }
    // 自クラスタの重心へ凝集 (島をまとめる) + ごく弱い中央重力 (飛散防止のみ)
    const o=cc[gClusterId(a)];
    if(o){fx+=(o.x-a._x2)*cohesion;fy+=(o.y-a._y2)*cohesion;}
    fx-=a._x2*grav;fy-=a._y2*grav;
    a._fx=fx;a._fy=fy;
  }
  // クラスタ間配置は「ハブ間リンクの構造」で決める → 円形でなく連結に沿った有機的な形に
  gLinks.forEach(l=>{
    const a=l._s,b=l._t;let dx=b._x2-a._x2,dy=b._y2-a._y2;const d=Math.max(1,Math.hypot(dx,dy));
    const same=gClusterId(a)===gClusterId(b);
    const k=same?spring:spring*0.8;             // ハブ間リンクをしっかり効かせる
    const rest=same?springLen:springLen*2.6;    // 別クラスタ間は適度な距離を保つ
    const f=(d-rest)*k,ux=dx/d,uy=dy/d;
    a._fx+=ux*f;a._fy+=uy*f;b._fx-=ux*f;b._fy-=uy*f;
  });
  ns.forEach(n=>{
    n._vx=Math.max(-vmax,Math.min(vmax,(n._vx+n._fx*h)*damp));
    n._vy=Math.max(-vmax,Math.min(vmax,(n._vy+n._fy*h)*damp));
    n._x2+=n._vx*h;n._y2+=n._vy*h;
  });
}
// 凸包 (Andrew's monotone chain)。点群を時計回りの外周点列に
function gConvexHull(pts){
  if(pts.length<3) return pts.slice();
  const p=pts.slice().sort((a,b)=>a.x-b.x||a.y-b.y);
  const cross=(o,a,b)=>(a.x-o.x)*(b.y-o.y)-(a.y-o.y)*(b.x-o.x);
  const lo=[];
  for(const pt of p){while(lo.length>=2&&cross(lo[lo.length-2],lo[lo.length-1],pt)<=0)lo.pop();lo.push(pt);}
  const up=[];
  for(let i=p.length-1;i>=0;i--){const pt=p[i];while(up.length>=2&&cross(up[up.length-2],up[up.length-1],pt)<=0)up.pop();up.push(pt);}
  lo.pop();up.pop();
  return lo.concat(up);
}
// 凸包を重心から外側へ pad 拡張 (領域に余白を持たせる)
function gExpandHull(hull,cx,cy,pad){
  return hull.map(h=>{const dx=h.x-cx,dy=h.y-cy,d=Math.max(1,Math.hypot(dx,dy));return {x:h.x+dx/d*pad,y:h.y+dy/d*pad};});
}
// 外周点列を角丸の閉曲線としてパス化 (中点を経由する二次ベジェ)
function gPathSmoothClosed(ctx,pts){
  ctx.beginPath();
  const n=pts.length;
  const m0x=(pts[0].x+pts[n-1].x)/2, m0y=(pts[0].y+pts[n-1].y)/2;
  ctx.moveTo(m0x,m0y);
  for(let i=0;i<n;i++){
    const cur=pts[i], nx=pts[(i+1)%n];
    const mx=(cur.x+nx.x)/2, my=(cur.y+nx.y)/2;
    ctx.quadraticCurveTo(cur.x,cur.y,mx,my);
  }
  ctx.closePath();
}

async function openGraph(){
  document.getElementById('graph-overlay').classList.add('open');
  document.body.style.overflow='hidden';
  if(!gCanvas) await buildGraph();
}
function closeGraph(){
  document.getElementById('graph-overlay').classList.remove('open');
  document.body.style.overflow='';
  if(gAnimId){cancelAnimationFrame(gAnimId);gAnimId=null;}
}
async function reloadGraph(){
  if(!document.getElementById('graph-overlay').classList.contains('open'))return;
  if(gAnimId){cancelAnimationFrame(gAnimId);gAnimId=null;}
  if(gCanvas){gCanvas.remove();gCanvas=null;}
  await buildGraph();
}

async function buildGraph(){
  const loading=document.getElementById('graph-loading');
  loading.style.display='flex';
  loading.innerHTML='<div class="graph-loading-ring"></div>データ取得中...';
  const lang=document.getElementById('graph-lang-sel').value;
  try{
    const cfg=gClusterCfg;
    const data=await api(`/api/graph-cluster?language=${lang}&axis=${cfg.axis}&sort=${cfg.sort}&top=${cfg.top}`);
    const hubs=data.hubs||[], sats=data.satellites||[], links=data.links||[];
    gNodes=[...hubs, ...sats];
    gLinks=links;
    if(!gNodes.length){loading.innerHTML='<div style="color:var(--text2)">表示できる記事がありません（AI処理済みの記事が必要です）</div>';return;}
    const nHub=hubs.length, nSat=sats.length, nHH=links.filter(l=>l.type==='hub-hub').length;
    document.getElementById('graph-stats').textContent=`ハブ${nHub} · 関連${nSat} · ハブ間リンク${nHH}`;
    const container=document.getElementById('graph-container');
    const W=container.clientWidth,H=container.clientHeight;
    // サーバ正規化座標 → 3Dワールド座標。ハブ中心を中央へ寄せてクラスタを密集・重ねる
    const R=Math.min(W,H)*0.40;
    const HUBC=0.36; // ハブ円の収縮率 (小さいほど島が中央に密集)
    const hubPos={};
    hubs.forEach(h=>{hubPos[h.id]={x:h.x||0,y:h.y||0,z:h.z||0};});
    gNodes.forEach(n=>{
      if(n.kind==='hub'){
        n._x=(n.x||0)*HUBC*R; n._y=(n.y||0)*HUBC*R; n._z=(n.z||0)*HUBC*R;
      } else {
        const hp=hubPos[n.hub_id]||{x:0,y:0,z:0};
        // ハブ中心は収縮、サテライトのハブ周りオフセットは保持
        n._x=(hp.x*HUBC+((n.x||0)-hp.x))*R;
        n._y=(hp.y*HUBC+((n.y||0)-hp.y))*R;
        n._z=(hp.z*HUBC+((n.z||0)-hp.z))*R;
      }
    });
    gNodeMap={};gNodes.forEach(n=>gNodeMap[n.id]=n);
    gLinks.forEach(l=>{l._s=gNodeMap[l.source];l._t=gNodeMap[l.target];});
    gLinks=gLinks.filter(l=>l._s&&l._t);
    gBuildClusters(hubs);
    gBuildAdjacency();
    gInit2DLayout();
    // Canvas生成
    gCanvas=document.createElement('canvas');
    gCanvas.style.cssText='position:absolute;inset:0;width:100%;height:100%;display:block';
    gCanvas.width=W;gCanvas.height=H;
    container.appendChild(gCanvas);
    gCtx=gCanvas.getContext('2d');
    gTime=0;
    gZoomFit();gAutoRotate=true;gHovered=null;
    // ── マウス操作 (3D:ドラッグで回転 / 2D:ドラッグでパン) ──
    gCanvas.addEventListener('mousedown',e=>{
      gDragging=true;gMoved=false;gLastMX=e.clientX;gLastMY=e.clientY;
    });
    window.addEventListener('mouseup',()=>gDragging=false);
    gCanvas.addEventListener('mousemove',e=>{
      if(gDragging){
        const dx=e.clientX-gLastMX, dy=e.clientY-gLastMY;
        if(Math.abs(dx)>1||Math.abs(dy)>1) gMoved=true;
        if(gMode==='2d'){
          gPanX+=dx/gZoom; gPanY+=dy/gZoom;
        } else if(!gSelectedNode){
          if(gMoved) gAutoRotate=false;
          gRotY+=dx*0.006; gRotX+=dy*0.004;
        }
        gLastMX=e.clientX;gLastMY=e.clientY;
      }
      gUpdateHover(e);
    });
    gCanvas.addEventListener('wheel',e=>{gZoom*=e.deltaY>0?0.92:1.09;gZoom=Math.max(0.2,Math.min(6,gZoom));e.preventDefault();},{passive:false});

    // ── タッチ操作 (スマホ対応) ──
    gCanvas.style.touchAction='none';
    let gTouchMoved=false, gPinchStartDist=0, gPinchStartZoom=1, gTouchStartX=0, gTouchStartY=0;
    gCanvas.addEventListener('touchstart',e=>{
      e.preventDefault();
      if(e.touches.length===1){
        gDragging=true; gTouchMoved=false;
        gTouchStartX=gLastMX=e.touches[0].clientX;
        gTouchStartY=gLastMY=e.touches[0].clientY;
      } else if(e.touches.length===2){
        gDragging=false;
        gPinchStartDist=Math.hypot(e.touches[0].clientX-e.touches[1].clientX, e.touches[0].clientY-e.touches[1].clientY);
        gPinchStartZoom=gZoom;
      }
    },{passive:false});
    gCanvas.addEventListener('touchmove',e=>{
      e.preventDefault();
      if(e.touches.length===1&&gDragging){
        const dx=e.touches[0].clientX-gLastMX, dy=e.touches[0].clientY-gLastMY;
        if(Math.abs(e.touches[0].clientX-gTouchStartX)>6||Math.abs(e.touches[0].clientY-gTouchStartY)>6) gTouchMoved=true;
        if(gMode==='2d'){
          gPanX+=dx/gZoom; gPanY+=dy/gZoom;
        } else if(!gSelectedNode){
          if(gTouchMoved) gAutoRotate=false;
          gRotY+=dx*0.006; gRotX+=dy*0.004;
        }
        gLastMX=e.touches[0].clientX; gLastMY=e.touches[0].clientY;
      } else if(e.touches.length===2){
        const dist=Math.hypot(e.touches[0].clientX-e.touches[1].clientX, e.touches[0].clientY-e.touches[1].clientY);
        gZoom=Math.max(0.2,Math.min(6, gPinchStartZoom*dist/gPinchStartDist));
        gTouchMoved=true;
      }
      if(e.touches.length===1) gUpdateHover({clientX:e.touches[0].clientX,clientY:e.touches[0].clientY});
    },{passive:false});
    gCanvas.addEventListener('touchend',e=>{
      e.preventDefault();
      gDragging=false;
      if(!gTouchMoved&&e.changedTouches.length===1&&e.touches.length===0){
        const t=e.changedTouches[0];
        gUpdateHover({clientX:t.clientX,clientY:t.clientY});
        if(gHovered){gOpenPanel(gHovered);}
        else if(gSelectedNode){gClosePanel();}
        else if(gMode==='3d'){gAutoRotate=!gAutoRotate;}
      }
    },{passive:false});

    gCanvas.addEventListener('click',e=>{
      if(gMoved)return; // ドラッグ後のクリックは無視
      gUpdateHover(e);
      if(gHovered){
        gOpenPanel(gHovered);
      } else if(gSelectedNode){
        gClosePanel(); // 空白クリックで選択解除
      } else if(gMode==='3d'){
        gAutoRotate=!gAutoRotate; // 空白クリックで自動回転トグル
      }
    });
    loading.style.display='none';
    if(gAnimId)cancelAnimationFrame(gAnimId);
    gRenderLoop();
  }catch(e){loading.innerHTML=`<div style="color:#f87171">エラー: ${escHtml(e.message)}</div>`;}
}

function gUpdateHover(e){
  if(!gCanvas)return;
  const rect=gCanvas.getBoundingClientRect(),mx=e.clientX-rect.left,my=e.clientY-rect.top;
  const cx=gCanvas.width/2,cy=gCanvas.height/2;
  const mScale=window.innerWidth<=768?0.7:1;
  let best=null,bestD=9999;
  gNodes.forEach(n=>{
    let sx,sy,scale;
    if(gMode==='2d'){sx=cx+(n._x2+gPanX)*gZoom;sy=cy+(n._y2+gPanY)*gZoom;scale=gZoom;}
    else{const p=proj3D(n._x,n._y,n._z,cx,cy);sx=p.sx;sy=p.sy;scale=p.scale;}
    const r=Math.max(2,gNodeBaseR(n)*mScale*scale);
    const d=Math.hypot(sx-mx,sy-my);
    if(d<r+8&&d<bestD){bestD=d;best=n;}
  });
  gHovered=best;
  const tip=document.getElementById('graph-tooltip');
  if(best){
    const col=gNodeColor(best);
    tip.style.cssText=`display:block;position:absolute;left:${Math.min(e.clientX+14,window.innerWidth-300)}px;top:${Math.min(e.clientY-10,window.innerHeight-130)}px;background:rgba(9,11,15,0.95);border:1px solid ${col}55;border-radius:8px;padding:8px 12px;font-size:12px;color:var(--text);max-width:280px;pointer-events:none;z-index:20;line-height:1.5`;
    const kindLabel=best.kind==='hub'?`<span style="background:rgba(255,255,255,0.12);padding:1px 6px;border-radius:3px;color:#fff;margin-right:6px">HUB${best.rank?' '+best.rank:''}</span>`:'';
    tip.innerHTML=`<div style="font-size:10px;margin-bottom:4px;font-family:var(--mono);display:flex;align-items:center">${kindLabel}<span style="color:${col}">${escHtml(best.source||'').toUpperCase()}</span><span style="color:var(--text3);margin-left:6px">${best.category||''}</span></div><div style="font-weight:500">${escHtml(best.title||'')}</div><div style="color:var(--text2);font-size:11px;margin-top:4px">重要度 ${Math.round(best.importance||0)}  関心度 ${Math.round(best.relevance||0)}</div>`;
    gCanvas.style.cursor='pointer';
  }else{tip.style.display='none';gCanvas.style.cursor='default';}
}

let gLastT=0;
function gRenderLoop(t=0){
  if(!document.getElementById('graph-overlay').classList.contains('open')){gAnimId=null;return;}
  const dt=Math.min((t-gLastT)/16,3);gLastT=t;
  gTime+=dt*0.016;
  const W=gCanvas.width,H=gCanvas.height,cx=W/2,cy=H/2;
  const mScale=window.innerWidth<=768?0.7:1;

  // 背景 (白系のやさしいグラデ)
  const bgGrad=gCtx.createRadialGradient(cx,cy*0.85,0,cx,cy,Math.max(W,H)*0.85);
  bgGrad.addColorStop(0,G_BG_TOP);
  bgGrad.addColorStop(1,G_BG_BOT);
  gCtx.fillStyle=bgGrad;
  gCtx.fillRect(0,0,W,H);

  // ── プロジェクション ──
  let proj;
  if(gMode==='2d'){
    if(!gSim2DSettled) gStep2D(dt); // 収束前のみ更新。収束後は固定して揺れを止める
    proj=gNodes.map(n=>({sx:cx+(n._x2+gPanX)*gZoom, sy:cy+(n._y2+gPanY)*gZoom, scale:gZoom, depth:0, n}));
  } else {
    if(gAutoRotate&&!gSelectedNode)gRotY+=0.0016*dt;
    proj=gNodes.map(n=>({...proj3D(n._x,n._y,n._z,cx,cy),n})).sort((a,b)=>a.depth-b.depth);
  }
  const pmap={};proj.forEach(p=>pmap[p.n.id]=p);

  // ── フォーカス集合 (選択 or ホバー + その隣接) ──
  const focusId=(gSelectedNode&&gSelectedNode.id)||(gHovered&&gHovered.id)||null;
  const hi=focusId?new Set([focusId,...(gAdj[focusId]||[])]):null;
  // 減光遷移 (フォーカス時は他を滑らかに暗く)
  const targetDim=focusId?1:0;
  gDimLerp+=(targetDim-gDimLerp)*Math.min(1,0.18*dt);
  const dimAmt=gDimLerp;

  // ── 背面クラスタ領域 (ハブ=トピック単位。きれいな円のソフトauraで色分け) ──
  const labelPills=[]; // クラスタ名ピルを最前面に描くため後でまとめて描画
  if(gCatBg){
    const fade=1-dimAmt*0.55; // フォーカス中は領域を少し落ち着かせる
    const groups={};
    proj.forEach(p=>{const c=gClusterId(p.n);(groups[c]=groups[c]||[]).push(p);});
    Object.keys(groups).forEach(cid=>{
      const ptsP=groups[cid];
      const col=gClusterColorMap[cid]||'#9aa6c4';
      // 領域の重心
      let gx=0,gy=0;
      ptsP.forEach(p=>{gx+=p.sx;gy+=p.sy;});
      gx/=ptsP.length;gy/=ptsP.length;
      // 半径は「平均距離」基準 (外れノードで巨大化しない=きれいな円)
      let md=0;ptsP.forEach(p=>{md+=Math.hypot(p.sx-gx,p.sy-gy);});
      md/=ptsP.length;
      const rr=Math.max(34, md*1.7+26);
      // きれいな円のソフトaura (ダーク背景で映える控えめな塗り)
      const rg=gCtx.createRadialGradient(gx,gy,0,gx,gy,rr);
      rg.addColorStop(0,gHexRgba(col,0.22*fade));
      rg.addColorStop(0.75,gHexRgba(col,0.11*fade));
      rg.addColorStop(1,gHexRgba(col,0));
      gCtx.fillStyle=rg;
      gCtx.beginPath();gCtx.arc(gx,gy,rr,0,Math.PI*2);gCtx.fill();
      // クラスタ名ピルは後でまとめて (重なり順を最前面に)
      const label=gHubTitleMap[cid];
      if(label) labelPills.push({label,gx,gy,col,fade});
    });
  }

  // ── エッジ (Obsidian風: 細線。2Dはなだらかな曲線で上質に) ──
  gCtx.lineCap='round';
  // フォーカス中は接続線を最後に描いて最前面へ (たどりやすく)
  const edgeOrder=focusId
    ? gLinks.map((l,li)=>[l,li]).sort((a,b)=>((hi&&(a[0]._s.id===focusId||a[0]._t.id===focusId))?1:0)-((hi&&(b[0]._s.id===focusId||b[0]._t.id===focusId))?1:0))
    : gLinks.map((l,li)=>[l,li]);
  edgeOrder.forEach(([l,li])=>{
    const s=pmap[l._s.id],t=pmap[l._t.id];if(!s||!t)return;
    const isHH=l.type==='hub-hub';
    const active=hi&&(l._s.id===focusId||l._t.id===focusId);
    const w=l.weight||1;
    let col,alpha,lw;
    if(active){
      // フォーカス中の接続線: 接続元クラスタ色で強調
      const fc=gNodeColor(l._s.kind==='hub'?l._s:l._t);
      const m=fc.replace('#','');
      col=`${parseInt(m.slice(0,2),16)},${parseInt(m.slice(2,4),16)},${parseInt(m.slice(4,6),16)}`;
      alpha=0.9; lw=(isHH?2.0:1.6)+Math.min(w*0.14,1.4);
    } else {
      // 安静時はスチール系の線 (ダーク背景でたどれる濃さ)。強さ(weight)で太さ可変
      col=isHH?'150,178,200':'130,150,172';
      const baseA=isHH?0.45:0.26;
      alpha=baseA*(1-dimAmt*0.8); // フォーカス中は非接続を減光
      lw=(isHH?1.3:0.8)+Math.min(w*0.13,1.2);
    }
    if(gMode==='3d'){const f=Math.max(0.5,Math.min(1,1-((s.depth+t.depth)*0.5)/650));alpha*=f;}
    gCtx.strokeStyle=`rgba(${col},${alpha})`;
    gCtx.lineWidth=lw;
    gCtx.beginPath();gCtx.moveTo(s.sx,s.sy);
    if(gMode==='2d'){
      // 中点を垂直方向へ少しずらした二次ベジェ (リンク毎に符号を変えて自然に)
      const dx=t.sx-s.sx, dy=t.sy-s.sy, len=Math.max(1,Math.hypot(dx,dy));
      const off=len*0.12*((li%2)?1:-1);
      const mx=(s.sx+t.sx)/2+(-dy/len)*off, my=(s.sy+t.sy)/2+(dx/len)*off;
      gCtx.quadraticCurveTo(mx,my,t.sx,t.sy);
    } else {
      gCtx.lineTo(t.sx,t.sy);
    }
    gCtx.stroke();
  });

  // ── ノード (トピック色のフラットな円、次数でサイズ) ──
  proj.forEach(({sx,sy,scale,depth,n})=>{
    const col=gNodeColor(n);
    const isFocus=focusId===n.id;
    const isInHi=hi&&hi.has(n.id);
    const r=Math.max(1.3, gNodeBaseR(n)*mScale*scale);
    const fog=gMode==='3d'?Math.max(0.45,Math.min(1,1-depth/700)):1;
    const dimmed=hi&&!isInHi;
    gCtx.globalAlpha=(dimmed?(1-dimAmt*0.72):1)*fog;
    // コア (上方向にわずかなシェーンで質感)
    const cg=gCtx.createRadialGradient(sx-r*0.4,sy-r*0.5,0,sx,sy,r*1.15);
    cg.addColorStop(0,gHexRgba(col,1));
    cg.addColorStop(1,gHexRgba(col,0.8));
    gCtx.fillStyle=cg;
    // 2Dはやわらかいドロップシャドウで浮遊感
    if(gMode==='2d'&&!dimmed){gCtx.shadowColor='rgba(0,0,0,0.45)';gCtx.shadowBlur=Math.max(3,r*0.7);gCtx.shadowOffsetY=Math.max(1,r*0.22);}
    gCtx.beginPath();gCtx.arc(sx,sy,r,0,Math.PI*2);gCtx.fill();
    gCtx.shadowColor='transparent';gCtx.shadowBlur=0;gCtx.shadowOffsetY=0;
    // 暗いリム (ダーク背景・色面から円を分離)
    if(r>=2.2){
      gCtx.strokeStyle='rgba(6,9,14,0.55)';
      gCtx.lineWidth=Math.min(1.3,r*0.2);
      gCtx.beginPath();gCtx.arc(sx,sy,r-gCtx.lineWidth*0.5,0,Math.PI*2);gCtx.stroke();
    }
    // フォーカスノードに濃い色のリング
    if(isFocus){
      gCtx.strokeStyle=gHexRgba(col,1);
      gCtx.lineWidth=Math.max(1.5,r*0.24);
      gCtx.beginPath();gCtx.arc(sx,sy,r+Math.max(3,r*0.6),0,Math.PI*2);gCtx.stroke();
    }
    gCtx.globalAlpha=1;
  });

  // ── ラベル ──
  // 個別ノードのタイトルは「ホバー/選択した時にその接続先だけ」表示 (普段はクラスタ名のみ)
  const taken=[];
  const hit=(x1,y1,x2,y2)=>taken.some(o=>!(x2<o.x1||x1>o.x2||y2<o.y1||y1>o.y2));
  if(hi){
    gCtx.textAlign='center';gCtx.textBaseline='top';
    const cands=proj.filter(p=>hi.has(p.n.id))
      .map(p=>({p,r:Math.max(1.3,gNodeBaseR(p.n)*mScale*p.scale),pr:(p.n.id===focusId?1e9:0)+(gDeg[p.n.id]||0)}))
      .sort((a,b)=>b.pr-a.pr);
    cands.forEach(({p,r})=>{
      const n=p.n, sx=p.sx, sy=p.sy;
      const labelText=gShortTitle(n.title,18);
      const isFocus=n.id===focusId;
      const fs=isFocus?13:11;
      gCtx.font=`${isFocus?'600 ':''}${fs}px "Noto Sans JP",sans-serif`;
      const tw=gCtx.measureText(labelText).width;
      const lx=sx, ly=sy+r+3;
      const x1=lx-tw/2-3, y1=ly-1, x2=lx+tw/2+3, y2=ly+fs+2;
      if(!isFocus && hit(x1,y1,x2,y2)) return;
      taken.push({x1,y1,x2,y2});
      // 暗いフチ取り＋明るい文字 (ダーク背景・色面どちらでも読める)
      gCtx.lineWidth=3;gCtx.strokeStyle='rgba(6,9,14,0.9)';
      gCtx.strokeText(labelText,lx,ly);
      gCtx.fillStyle='rgba(226,232,240,0.98)';
      gCtx.fillText(labelText,lx,ly);
    });
    gCtx.textAlign='left';gCtx.textBaseline='alphabetic';
  }

  // ── クラスタ名ピル (角丸・トピック色・最前面) ──
  gCtx.textAlign='center';gCtx.textBaseline='middle';
  gCtx.font='600 12px "Noto Sans JP",sans-serif';
  labelPills.forEach(({label,gx,gy,col,fade})=>{
    const tw=gCtx.measureText(label).width, padX=10, bh=22;
    const bw=tw+padX*2, bx=gx-bw/2, by=gy-bh/2;
    gCtx.globalAlpha=Math.max(0.35,fade);
    gCtx.beginPath();
    if(gCtx.roundRect){gCtx.roundRect(bx,by,bw,bh,11);}else{gCtx.rect(bx,by,bw,bh);}
    gCtx.fillStyle=gHexRgba(col,0.92);gCtx.fill();
    gCtx.strokeStyle='rgba(255,255,255,0.65)';gCtx.lineWidth=1;gCtx.stroke();
    gCtx.fillStyle='#ffffff';
    gCtx.fillText(label,gx,gy+0.5);
    gCtx.globalAlpha=1;
  });
  gCtx.textAlign='left';gCtx.textBaseline='alphabetic';

  gAnimId=requestAnimationFrame(gRenderLoop);
}

// ── パネル ──
function gOpenPanel(node){
  gSelectedNode=node;
  document.getElementById('graph-reset-btn').style.display='';
  document.getElementById('graph-tooltip').style.display='none';
  if(gMode==='3d')gAutoRotate=false;
  const connected=gLinks.filter(l=>l._s.id===node.id||l._t.id===node.id).sort((a,b)=>b.weight-a.weight);
  const col=catColor(node.category);
  const summary=node.ai_summary||node.summary||'';
  let html=`
    <div style="border-bottom:1px solid rgba(140,170,185,0.1);padding-bottom:14px;margin-bottom:14px">
      <div style="display:flex;gap:6px;align-items:center;margin-bottom:8px;flex-wrap:wrap">
        <span style="color:${col};font-size:10px;font-family:var(--mono);background:${col}18;border:1px solid ${col}33;border-radius:4px;padding:2px 7px">${escHtml(node.source||'')}</span>
        <span style="color:var(--text3);font-size:10px">${node.category||''}</span>
        <span style="color:var(--text3);font-size:10px;margin-left:auto">${node.published?formatTimeAgo(node.published):''}</span>
      </div>
      <div style="font-weight:700;font-size:14px;line-height:1.55;margin-bottom:10px;color:#fff">${escHtml(node.title||'')}</div>
      <div style="font-size:12px;color:var(--text2);line-height:1.75;margin-bottom:12px">${escHtml(summary)||'<span style="color:var(--text3)">要約なし</span>'}</div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:6px;margin-bottom:6px">
        <div style="background:rgba(140,170,185,0.06);border:1px solid rgba(140,170,185,0.15);border-radius:6px;padding:7px;text-align:center">
          <div style="color:var(--text3);font-size:10px;margin-bottom:2px">重要度</div>
          <div style="color:#8ab0be;font-size:18px;font-family:var(--mono);font-weight:700">${Math.round(node.importance||0)}</div>
        </div>
        <div style="background:rgba(176,108,240,0.06);border:1px solid rgba(176,108,240,0.15);border-radius:6px;padding:7px;text-align:center">
          <div style="color:var(--text3);font-size:10px;margin-bottom:2px">関心度</div>
          <div style="color:#b06cf0;font-size:18px;font-family:var(--mono);font-weight:700">${Math.round(node.relevance||0)}</div>
        </div>
      </div>
      <a href="${escHtml(node.url||'')}" target="_blank" rel="noopener" style="display:block;text-align:center;padding:7px;border-radius:7px;border:1px solid ${col}44;background:${col}0d;color:${col};font-size:12px;text-decoration:none;margin-top:8px">↗ 記事を開く</a>
      <!-- アクションボタン -->
      <div style="display:grid;grid-template-columns:1fr 1fr 1fr 1fr;gap:5px;margin-top:8px">
        <button id="g-like-btn" onclick="gNodeFeedback('${escHtml(node.id)}','like')" style="padding:7px 4px;border-radius:7px;border:1px solid ${node.feedback==='like'?'rgba(136,180,194,0.5)':'rgba(136,180,194,0.2)'};background:${node.feedback==='like'?'rgba(136,180,194,0.18)':'rgba(136,180,194,0.06)'};color:${node.feedback==='like'?'#88b4c2':'var(--text3)'};font-size:11px;cursor:pointer;transition:all 0.2s">👍 いいね</button>
        <button id="g-dislike-btn" onclick="gNodeFeedback('${escHtml(node.id)}','dislike')" style="padding:7px 4px;border-radius:7px;border:1px solid ${node.feedback==='dislike'?'rgba(224,88,120,0.5)':'rgba(224,88,120,0.2)'};background:${node.feedback==='dislike'?'rgba(224,88,120,0.18)':'rgba(224,88,120,0.06)'};color:${node.feedback==='dislike'?'#e05878':'var(--text3)'};font-size:11px;cursor:pointer;transition:all 0.2s">👎 バッド</button>
        <button onclick="gNodeDeepDive('${escHtml(node.id)}')" style="padding:7px 4px;border-radius:7px;border:1px solid rgba(143,168,184,0.25);background:rgba(143,168,184,0.07);color:#92a8b8;font-size:11px;cursor:pointer;transition:all 0.2s">🔍 深堀り</button>
        <button onclick="gNodeSpeculate('${escHtml(node.id)}')" style="padding:7px 4px;border-radius:7px;border:1px solid rgba(176,108,240,0.25);background:rgba(176,108,240,0.07);color:#b06cf0;font-size:11px;cursor:pointer;transition:all 0.2s">🔮 憶測</button>
      </div>
      <!-- 深堀り結果 -->
      <div id="g-dive-box" style="display:${node.deep_dive?'block':'none'};margin-top:8px;padding:10px;background:rgba(143,168,184,0.06);border:1px solid rgba(143,168,184,0.15);border-radius:7px;font-size:12px;color:var(--text2);line-height:1.7">
        <div style="color:#92a8b8;font-size:10px;font-family:var(--mono);margin-bottom:5px;letter-spacing:0.5px">🔍 深堀り分析</div>
        <div id="g-dive-text">${escHtml(node.deep_dive||'')}</div>
      </div>
      <!-- 憶測結果 -->
      <div id="g-spec-box" style="display:${node.speculation?'block':'none'};margin-top:8px;padding:10px;background:rgba(176,108,240,0.06);border:1px solid rgba(176,108,240,0.15);border-radius:7px;font-size:12px;color:var(--text2);line-height:1.7">
        <div style="color:#b06cf0;font-size:10px;font-family:var(--mono);margin-bottom:5px;letter-spacing:0.5px">🔮 AI憶測</div>
        <div id="g-spec-text">${escHtml(node.speculation||'')}</div>
      </div>
    </div>
    <div style="font-size:10px;color:var(--text3);font-family:var(--mono);margin-bottom:8px;letter-spacing:0.5px">CONNECTED · ${connected.length}</div>`;
  connected.slice(0,8).forEach((l,i)=>{
    const other=l._s.id===node.id?l._t:l._s;
    const ocol=catColor(other.category);
    const isHH=l.type==='hub-hub';
    const linkBadge=isHH?`<span style="background:rgba(176,140,232,0.18);border:1px solid rgba(176,140,232,0.4);border-radius:3px;padding:1px 6px;font-size:9px;color:#c2a5ee;font-family:var(--mono);margin-right:5px">HUB↔HUB</span>`:'';
    const kwHtml=(l.keywords||[]).map(k=>`<span style="background:rgba(140,170,185,0.07);border:1px solid rgba(140,170,185,0.16);border-radius:3px;padding:1px 5px;font-size:10px;color:#8ab0be;font-family:var(--mono)">${escHtml(k)}</span>`).join(' ');
    html+=`<div id="gconn-${i}" style="background:rgba(${isHH?'176,140,232,0.04':'255,255,255,0.02'});border:1px solid rgba(${isHH?'176,140,232,0.2':'255,255,255,0.05'});border-radius:8px;padding:10px;margin-bottom:7px">
      <div style="font-size:10px;font-family:var(--mono);margin-bottom:3px;display:flex;align-items:center">${linkBadge}<span style="color:${ocol}">${escHtml(other.source||'')}</span></div>
      <div style="font-size:12px;font-weight:500;line-height:1.4;margin-bottom:5px">${escHtml(other.title||'')}</div>
      <div style="margin-bottom:6px;display:flex;flex-wrap:wrap;gap:3px">${kwHtml}</div>
      <div id="gconn-analysis-${i}" style="display:none;font-size:12px;color:var(--text2);line-height:1.6;margin-bottom:6px;padding:7px;background:rgba(0,0,0,0.3);border-radius:5px"></div>
      <div style="display:flex;gap:5px">
        <button onclick="gConnCrossTopic(${i},'${escHtml(node.id)}','${escHtml(other.id)}')" style="flex:1;padding:5px;border-radius:5px;border:1px solid rgba(176,140,232,0.35);background:rgba(176,140,232,0.08);color:#c2a5ee;font-size:11px;cursor:pointer" title="2つのトピックがなぜ繋がっているかLLMが解説">🔗 つながり</button>
        <button onclick="gConnDeepDive(${i},'${escHtml(node.id)}','${escHtml(other.id)}')" style="flex:1;padding:5px;border-radius:5px;border:1px solid rgba(139,157,201,0.3);background:rgba(139,157,201,0.07);color:#8b9dc9;font-size:11px;cursor:pointer">🔍 深堀り</button>
        <button onclick="gConnSpeculate(${i},'${escHtml(node.id)}','${escHtml(other.id)}')" style="flex:1;padding:5px;border-radius:5px;border:1px solid rgba(176,108,240,0.3);background:rgba(176,108,240,0.07);color:#b06cf0;font-size:11px;cursor:pointer">🔮 予測</button>
      </div>
    </div>`;
  });
  const panel=document.getElementById('graph-panel');
  panel.innerHTML=html;
  panel.style.display='block';
  // フェードイン
  requestAnimationFrame(()=>requestAnimationFrame(()=>panel.style.opacity='1'));
}
async function gNodeFeedback(id,type){
  const lb=document.getElementById('g-like-btn'),db=document.getElementById('g-dislike-btn');
  if(!lb||!db)return;
  const n=gNodeMap[id];
  const cur=(n&&n.feedback)||'';
  const send=(cur===type)?'none':type;
  await api('/api/feedback',{method:'POST',body:{article_id:id,feedback:send}});
  // ノードデータ更新
  if(n)n.feedback=send==='none'?'':send;
  // ボタン見た目更新
  const likeOn=send==='like',dislikeOn=send==='dislike';
  lb.style.border=`1px solid rgba(136,180,194,${likeOn?0.5:0.2})`;
  lb.style.background=`rgba(136,180,194,${likeOn?0.18:0.06})`;
  lb.style.color=likeOn?'#88b4c2':'var(--text3)';
  db.style.border=`1px solid rgba(224,88,120,${dislikeOn?0.5:0.2})`;
  db.style.background=`rgba(224,88,120,${dislikeOn?0.18:0.06})`;
  db.style.color=dislikeOn?'#e05878':'var(--text3)';
  toast(send==='none'?'\u274C フィードバックを取り消し':send==='like'?'\u{1F44D} 学習に反映':'\u{1F44E} 学習に反映');
  loadStats();
}
async function gNodeDeepDive(id){
  const box=document.getElementById('g-dive-box'),txt=document.getElementById('g-dive-text');
  if(!box||!txt)return;
  // トグル: 既に内容があれば閉じる
  if(box.style.display==='block'&&txt.textContent.trim()){box.style.display='none';return;}
  box.style.display='block';
  txt.innerHTML='<span style="color:var(--text3)">AIが分析中...</span>';
  try{
    const d=await api('/api/deep-dive',{method:'POST',body:{article_id:id}});
    const res=d.deep_dive||'エラー';
    txt.textContent=res;
    const n=gNodeMap[id];if(n)n.deep_dive=res;
  }catch(e){txt.textContent='エラー: '+e.message;}
}
async function gNodeSpeculate(id){
  const box=document.getElementById('g-spec-box'),txt=document.getElementById('g-spec-text');
  if(!box||!txt)return;
  if(box.style.display==='block'&&txt.textContent.trim()){box.style.display='none';return;}
  box.style.display='block';
  txt.innerHTML='<span style="color:var(--text3)">AIが憶測中...</span>';
  try{
    const d=await api('/api/speculate',{method:'POST',body:{article_id:id}});
    const res=d.speculation||'エラー';
    txt.textContent=res;
    const n=gNodeMap[id];if(n)n.speculation=res;
  }catch(e){txt.textContent='エラー: '+e.message;}
}

function gClosePanel(){
  const panel=document.getElementById('graph-panel');
  panel.style.opacity='0';
  setTimeout(()=>panel.style.display='none', 220);
  document.getElementById('graph-reset-btn').style.display='none';
  gSelectedNode=null;
  if(gMode==='3d')gAutoRotate=true;
}
async function gConnCrossTopic(idx,aid,bid){
  const btn=document.querySelector(`#gconn-${idx} button:nth-of-type(1)`);
  const box=document.getElementById(`gconn-analysis-${idx}`);
  if(!btn||!box)return;
  const orig=btn.textContent;
  btn.disabled=true;btn.textContent='解説中...';
  box.style.display='block';box.innerHTML='<span class="spin"></span> AIが2つのトピックの本質的なつながりを分析中...';
  try{
    const d=await api('/api/graph-ai',{method:'POST',body:{type:'crosstopic',aid,bid}});
    const md=wikiRenderMarkdown(d.result||'');
    const cachedNote=d.cached?'<span style="color:var(--text3);font-size:10px;margin-left:6px">(キャッシュ)</span>':'';
    box.innerHTML=`<div style="color:#c2a5ee;font-size:10px;margin-bottom:4px;font-family:var(--mono)">🔗 トピック間のつながり${cachedNote}</div>${md}`;
    btn.textContent='🔗 再解説';btn.disabled=false;
  }catch(e){
    box.textContent='エラー: '+e.message;
    btn.disabled=false;btn.textContent=orig;
  }
}
async function gConnDeepDive(idx,aid,bid){
  const btn=document.querySelector(`#gconn-${idx} button:nth-of-type(2)`);
  const box=document.getElementById(`gconn-analysis-${idx}`);
  if(!btn||!box)return;
  btn.disabled=true;btn.textContent='分析中...';
  box.style.display='block';box.textContent='AIが分析中...';
  const nodeA=gNodeMap[aid],nodeB=gNodeMap[bid];
  const prompt=`以下の2つのニュース記事がなぜ関連しているかを分析し、背景・共通点・影響を3-5文で説明してください。\n\n記事A: ${nodeA?.title||aid}\n記事B: ${nodeB?.title||bid}`;
  try{
    const d=await api('/api/graph-ai',{method:'POST',body:{type:'deepdive',aid,bid,prompt}});
    box.innerHTML=`<div style="color:#8b9dc9;font-size:10px;margin-bottom:4px;font-family:var(--mono)">🔍 深堀り分析</div>${escHtml(d.result||'')}`;
    btn.textContent='🔍 再分析';btn.disabled=false;
  }catch(e){box.textContent='エラー: '+e.message;btn.disabled=false;btn.textContent='🔍 深堀り';}
}
async function gConnSpeculate(idx,aid,bid){
  const btn=document.querySelector(`#gconn-${idx} button:nth-of-type(3)`);
  const box=document.getElementById(`gconn-analysis-${idx}`);
  if(!btn||!box)return;
  btn.disabled=true;btn.textContent='予測中...';
  box.style.display='block';box.textContent='AIが予測中...';
  const nodeA=gNodeMap[aid],nodeB=gNodeMap[bid];
  const prompt=`以下の2つの関連ニュースから、今後の展開・影響・リスクを短期/中期/長期で予測してください。\n\n記事A: ${nodeA?.title||aid}\n記事B: ${nodeB?.title||bid}`;
  try{
    const d=await api('/api/graph-ai',{method:'POST',body:{type:'speculate',aid,bid,prompt}});
    box.innerHTML=`<div style="color:#b06cf0;font-size:10px;margin-bottom:4px;font-family:var(--mono)">🔮 今後の予測</div>${escHtml(d.result||'')}`;
    btn.textContent='🔮 再予測';btn.disabled=false;
  }catch(e){box.textContent='エラー: '+e.message;btn.disabled=false;btn.textContent='🔮 予測';}
}

document.addEventListener('keydown',e=>{if(e.key==='Escape')closeGraph();});
window.addEventListener('resize',()=>{
  if(gCanvas&&document.getElementById('graph-overlay').classList.contains('open')){
    const c=document.getElementById('graph-container');
    gCanvas.width=c.clientWidth;gCanvas.height=c.clientHeight;
  }
});
</script>

<script>
// ── Chat ──────────────────────────────────────────────────────
let chatMsgs=[], chatBusy=false;

const CHAT_SUGGS_JA=[
  '最近のトレンドは？',
  '重要なニュースをまとめて',
  'AI・テクノロジー分野の動向は？',
  '今後1年の予測を教えて',
  'いいねした記事を分析して',
  'ビジネス・経済の注目トピックは？',
];
const CHAT_SUGGS_EN=[
  "What are the recent trends?",
  "Summarize important news",
  "What's happening in AI & tech?",
  "Predict what happens next",
  "Analyze my liked articles",
];

function openChat(){
  document.getElementById('chat-overlay').classList.add('open');
  document.body.style.overflow='hidden';
  if(!chatMsgs.length) renderChatEmpty();
  renderChatSuggs();
  setTimeout(()=>document.getElementById('chat-input').focus(),200);
}
function closeChat(){
  document.getElementById('chat-overlay').classList.remove('open');
  document.body.style.overflow='';
}
function clearChat(){
  chatMsgs=[];
  renderChatEmpty();
  renderChatSuggs();
}

function renderChatEmpty(){
  document.getElementById('chat-messages').innerHTML=`
    <div class="chat-empty">
      <div class="chat-empty-icon">🤖</div>
      <div class="chat-empty-text">取得したニュースデータをもとに、<br>トレンド分析・将来予測・<br>関連記事の解説などお気軽にどうぞ。</div>
    </div>`;
}
function renderChatSuggs(){
  const el=document.getElementById('chat-suggestions');
  if(chatMsgs.length){el.innerHTML='';return;}
  const suggs=currentLanguage==='ja'?CHAT_SUGGS_JA:CHAT_SUGGS_EN;
  el.innerHTML=suggs.map(s=>`<button class="chat-sugg" onclick="chatSugg(this)">${escHtml(s)}</button>`).join('');
}
function chatSugg(btn){
  document.getElementById('chat-input').value=btn.textContent;
  sendChatMessage();
}

function renderChatMessages(){
  const el=document.getElementById('chat-messages');
  if(!chatMsgs.length){renderChatEmpty();return;}
  el.innerHTML=chatMsgs.map(m=>`
    <div class="chat-msg-row ${m.role}">
      <div class="chat-bubble ${m.role}${m.thinking?' thinking':''}">${escHtml(m.content)}</div>
      ${m.time?`<div class="chat-time">${m.time}</div>`:''}
    </div>`).join('');
  el.scrollTop=el.scrollHeight;
}

async function sendChatMessage(){
  const inp=document.getElementById('chat-input');
  const msg=inp.value.trim();
  if(!msg||chatBusy)return;
  inp.value='';inp.style.height='';

  const now=new Date().toLocaleTimeString('ja-JP',{hour:'2-digit',minute:'2-digit'});
  chatMsgs.push({role:'user',content:msg,time:now});
  chatMsgs.push({role:'ai',content:currentLanguage==='ja'?'考え中…':'Thinking…',time:'',thinking:true});
  renderChatMessages();
  document.getElementById('chat-suggestions').innerHTML='';
  chatBusy=true;
  document.getElementById('chat-send-btn').disabled=true;

  try{
    // 直近6往復（12メッセージ）をhistoryとして送る（thinkingバブルは除く）
    const history=chatMsgs.slice(0,-1).filter(m=>!m.thinking).slice(-12)
      .map(m=>({role:m.role,content:m.content}));
    const d=await api('/api/chat',{method:'POST',body:{message:msg,history,language:currentLanguage}});
    chatMsgs.pop(); // thinking除去
    const aiTime=new Date().toLocaleTimeString('ja-JP',{hour:'2-digit',minute:'2-digit'});
    chatMsgs.push({role:'ai',content:d.response||'応答を取得できませんでした',time:aiTime});
  }catch(e){
    chatMsgs.pop();
    chatMsgs.push({role:'ai',content:'エラー: '+e.message,time:''});
  }finally{
    chatBusy=false;
    document.getElementById('chat-send-btn').disabled=false;
    renderChatMessages();
  }
}

// textarea自動リサイズ＆Enterキー送信
(function(){
  function initChatInput(){
    const inp=document.getElementById('chat-input');
    if(!inp)return;
    inp.addEventListener('input',()=>{inp.style.height='auto';inp.style.height=Math.min(inp.scrollHeight,110)+'px';});
    inp.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();sendChatMessage();}});
  }
  if(document.readyState==='loading') document.addEventListener('DOMContentLoaded',initChatInput);
  else initChatInput();
})();

// ── 汎用リサイズハンドル ───────────────────────────────────
// 対象要素の指定した側(side)にドラッグ可能な縦バーを追加し、幅をlocalStorageに保存する
(function(){
  const style = document.createElement('style');
  style.textContent = `
    .drag-resize-handle{transition:background 0.15s}
    .drag-resize-handle .grip{position:absolute;left:50%;top:50%;transform:translate(-50%,-50%);width:2px;height:40px;background:rgba(150,178,194,0.28);border-radius:2px;transition:all 0.15s;pointer-events:none}
    .drag-resize-handle:hover{background:rgba(150,178,194,0.07)}
    .drag-resize-handle:hover .grip{background:rgba(150,178,194,0.7);height:56px}
    .drag-resize-handle.active{background:rgba(150,178,194,0.12)}
    .drag-resize-handle.active .grip{background:var(--accent);height:60px}
  `;
  document.head.appendChild(style);

  window.makeResizable = function(opts){
    const {target, side='left', min=200, max=900, storageKey, anchor} = opts;
    const el = typeof target === 'string' ? document.querySelector(target) : target;
    if (!el || el.dataset.resizableInit) return;
    el.dataset.resizableInit = '1';
    if (getComputedStyle(el).position === 'static') el.style.position = 'relative';

    // anchor: 反対側のオフセットをautoにしてwidth固定に切替 (absoluteパネル向け)
    const lockAnchor = () => {
      if (anchor === 'right'){ el.style.left = 'auto'; }
      else if (anchor === 'left'){ el.style.right = 'auto'; }
    };

    const handle = document.createElement('div');
    handle.className = 'drag-resize-handle';
    handle.style.cssText = `position:absolute;${side}:0;top:0;bottom:0;width:8px;cursor:ew-resize;z-index:100;background:transparent;user-select:none`;
    handle.innerHTML = '<span class="grip"></span>';
    handle.title = 'ドラッグで幅を調整';

    if (storageKey){
      const saved = parseInt(localStorage.getItem(storageKey));
      if (saved && saved >= min && saved <= max){
        lockAnchor();
        el.style.width = saved + 'px';
      }
    }
    el.appendChild(handle);

    handle.addEventListener('mousedown', (e)=>{
      e.preventDefault();
      handle.classList.add('active');
      document.body.style.userSelect = 'none';
      document.body.style.cursor = 'ew-resize';
      const startX = e.clientX;
      const startW = el.offsetWidth;
      lockAnchor();
      const onMove = (ev)=>{
        const delta = side === 'left' ? (startX - ev.clientX) : (ev.clientX - startX);
        const w = Math.max(min, Math.min(max, startW + delta));
        el.style.width = w + 'px';
      };
      const onUp = ()=>{
        handle.classList.remove('active');
        document.body.style.userSelect = '';
        document.body.style.cursor = '';
        document.removeEventListener('mousemove', onMove);
        document.removeEventListener('mouseup', onUp);
        if (storageKey) localStorage.setItem(storageKey, el.offsetWidth);
      };
      document.addEventListener('mousemove', onMove);
      document.addEventListener('mouseup', onUp);
    });
  };

  function initResizables(){
    makeResizable({target:'#wiki-right', side:'left', min:220, max:640, storageKey:'wiki-right-width'});
    makeResizable({target:'#graph-panel', side:'left', min:300, max:900, storageKey:'graph-panel-width', anchor:'right'});
  }
  if(document.readyState==='loading') document.addEventListener('DOMContentLoaded', initResizables);
  else initResizables();
})();

document.addEventListener('keydown',e=>{
  if(e.key==='Escape'&&document.getElementById('chat-overlay').classList.contains('open'))closeChat();
});
</script>

<!-- ═══════════════════════ Daily Briefing Overlay ═══════════════════════ -->
<style>
#briefing-overlay{display:none;position:fixed;inset:0;z-index:235;background:rgba(6,8,13,0.97);flex-direction:column;backdrop-filter:blur(8px)}
#briefing-overlay.open{display:flex}
.briefing-header{display:flex;align-items:center;gap:10px;padding:14px 18px;border-bottom:1px solid rgba(150,178,194,0.14);background:rgba(0,0,0,0.4)}
.briefing-title{font-size:14px;font-weight:600;color:var(--accent);font-family:var(--mono);letter-spacing:0.8px;display:flex;align-items:center;gap:8px}
.briefing-title::before{content:'';width:7px;height:7px;border-radius:50%;background:var(--accent);box-shadow:0 0 8px rgba(150,178,190,0.8);animation:pulse 2s ease-in-out infinite}
.briefing-date{color:var(--text2);font-size:12px;font-family:var(--mono)}
.briefing-actions{margin-left:auto;display:flex;gap:8px}
.briefing-body{flex:1;overflow-y:auto;padding:24px max(20px,calc(50% - 380px)) 80px}
.briefing-content{max-width:760px;margin:0 auto}
.briefing-md{font-size:14.5px;line-height:1.9;color:var(--text)}
.briefing-md h2{font-size:18px;color:#fff;margin:30px 0 14px;padding-bottom:8px;border-bottom:1px solid rgba(150,178,194,0.18);font-weight:600;display:flex;align-items:center;gap:8px}
.briefing-md h2:first-child{margin-top:0}
.briefing-md p{margin-bottom:14px}
.briefing-md ul{margin:10px 0 18px 20px;padding:0}
.briefing-md li{margin-bottom:10px;line-height:1.85;padding-left:4px}
.briefing-md li::marker{color:var(--accent)}
.briefing-md strong{color:#fff;font-weight:600}
.briefing-md em{color:var(--accent)}
.briefing-related{margin-top:30px;padding-top:20px;border-top:1px solid rgba(150,178,194,0.12)}
.briefing-related h3{font-size:13px;color:var(--text3);text-transform:uppercase;letter-spacing:1.2px;margin-bottom:14px;font-weight:600}
.briefing-art-card{display:flex;gap:10px;align-items:flex-start;padding:12px 14px;margin-bottom:10px;background:rgba(150,178,194,0.04);border:1px solid rgba(150,178,194,0.12);border-radius:9px;transition:all 0.15s;cursor:pointer}
.briefing-art-card:hover{background:rgba(150,178,194,0.1);border-color:rgba(150,178,190,0.3)}
.briefing-art-rank{font-family:var(--mono);font-weight:700;color:var(--accent);font-size:13px;min-width:24px;text-align:center}
.briefing-art-body{flex:1;min-width:0}
.briefing-art-title{font-size:13.5px;font-weight:500;color:var(--text);line-height:1.5;margin-bottom:4px}
.briefing-art-meta{font-size:11px;color:var(--text3);font-family:var(--mono);display:flex;gap:10px}
.briefing-empty{display:flex;flex-direction:column;align-items:center;justify-content:center;height:60vh;color:var(--text3);gap:14px;text-align:center}
.briefing-empty-icon{font-size:48px;opacity:0.4}
.briefing-loading{display:flex;flex-direction:column;align-items:center;justify-content:center;height:60vh;color:var(--text2);gap:14px}
.briefing-loading-ring{width:32px;height:32px;border:3px solid rgba(150,178,190,0.2);border-top-color:var(--accent);border-radius:50%;animation:spin 0.8s linear infinite}
</style>

<div id="briefing-overlay">
  <div class="briefing-header">
    <div class="briefing-title">朝のブリーフィング</div>
    <span class="briefing-date" id="briefing-date">—</span>
    <div class="briefing-actions">
      <button class="wiki-tb-btn" id="briefing-regen-btn" onclick="regenerateBriefing()" title="ブリーフィングを再生成">🔄 再生成</button>
      <button class="wiki-close" onclick="closeBriefing()">✕</button>
    </div>
  </div>
  <div class="briefing-body">
    <div class="briefing-content" id="briefing-content"></div>
  </div>
</div>

<script>
async function openBriefing(){
  document.getElementById('briefing-overlay').classList.add('open');
  document.body.style.overflow='hidden';
  await loadBriefing(false);
}
function closeBriefing(){
  document.getElementById('briefing-overlay').classList.remove('open');
  document.body.style.overflow='';
}
async function regenerateBriefing(){
  const btn=document.getElementById('briefing-regen-btn');
  if(!btn)return;
  const orig=btn.innerHTML;
  btn.disabled=true; btn.innerHTML='<span class="spin"></span> 生成中...';
  try{
    await api('/api/briefing/generate?force=1', {method:'POST'});
    await loadBriefing(true);
    toast('✨ ブリーフィングを再生成しました');
  }catch(e){
    toast('再生成に失敗: '+e.message);
  }finally{
    btn.disabled=false; btn.innerHTML=orig;
  }
}
async function loadBriefing(force){
  const c=document.getElementById('briefing-content');
  c.innerHTML='<div class="briefing-loading"><div class="briefing-loading-ring"></div>ブリーフィングを準備しています...</div>';
  try{
    const d=await api('/api/briefing/today');
    if(d.status!=='ok'){
      c.innerHTML=`<div class="briefing-empty"><div class="briefing-empty-icon">📭</div><div>${escHtml(d.message||'生成に失敗しました')}</div><button class="wiki-tb-btn" onclick="regenerateBriefing()">再生成する</button></div>`;
      return;
    }
    document.getElementById('briefing-date').textContent=d.date||'';
    const md=wikiRenderMarkdown(d.content_md||'');
    let html=`<div class="briefing-md">${md}</div>`;
    if(d.articles&&d.articles.length){
      html+=`<div class="briefing-related"><h3>📑 元になった記事</h3>`;
      d.articles.forEach((a,i)=>{
        const col=catColor(a.category||'other');
        html+=`<div class="briefing-art-card" onclick="window.open('${escHtml(a.url||'#')}','_blank')">
          <div class="briefing-art-rank">${i+1}</div>
          <div class="briefing-art-body">
            <div class="briefing-art-title">${escHtml(a.title||'')}</div>
            <div class="briefing-art-meta">
              <span style="color:${col}">${escHtml((a.source||'').toUpperCase())}</span>
              <span>重要度 ${Math.round(a.importance_score||0)}</span>
              <span>関心度 ${Math.round(a.relevance_score||0)}</span>
              ${a.published?`<span>${formatTimeAgo(a.published)}</span>`:''}
            </div>
          </div>
        </div>`;
      });
      html+=`</div>`;
    }
    if(d.entities&&d.entities.length){
      html+=`<div class="briefing-related"><h3>🌐 注目エンティティ</h3>`;
      d.entities.forEach(e=>{
        html+=`<div class="briefing-art-card" onclick="closeBriefing();setTimeout(()=>openWiki('${escHtml(e.id)}'),100)">
          <div class="briefing-art-rank" style="color:#b06cf0">${e.mentions_count||0}</div>
          <div class="briefing-art-body">
            <div class="briefing-art-title">${escHtml(e.canonical_name||'')}</div>
            <div class="briefing-art-meta">
              <span>${escHtml(e.type||'')}</span>
              ${e.summary?`<span style="color:var(--text2)">${escHtml((e.summary||'').slice(0,60))}</span>`:''}
            </div>
          </div>
        </div>`;
      });
      html+=`</div>`;
    }
    c.innerHTML=html;
  }catch(e){
    c.innerHTML=`<div class="briefing-empty"><div class="briefing-empty-icon">⚠️</div><div>エラー: ${escHtml(e.message)}</div><button class="wiki-tb-btn" onclick="loadBriefing(true)">再試行</button></div>`;
  }
}
</script>

<!-- ═══════════════════════ LLM Wiki Overlay ═══════════════════════ -->
<style>
#wiki-overlay{display:none;position:fixed;inset:0;z-index:240;background:rgba(6,8,13,0.98);flex-direction:column}
#wiki-overlay.open{display:flex}
.wiki-header{display:flex;align-items:center;gap:10px;padding:12px 16px;border-bottom:1px solid rgba(150,178,194,0.14);background:rgba(0,0,0,0.4);backdrop-filter:blur(16px);flex-shrink:0}
.wiki-title{font-size:14px;font-weight:600;color:var(--accent);font-family:var(--mono);letter-spacing:0.8px;display:flex;align-items:center;gap:7px}
.wiki-title::before{content:'';width:7px;height:7px;border-radius:50%;background:var(--accent);box-shadow:0 0 8px rgba(150,178,190,0.8);animation:pulse 2s ease-in-out infinite}
.wiki-search{flex:1;max-width:420px;position:relative}
.wiki-search input{width:100%;padding:8px 32px 8px 30px;background:rgba(18,26,38,0.85);border:1px solid rgba(150,178,194,0.18);border-radius:10px;color:var(--text);font-family:var(--font);font-size:13px;outline:none}
.wiki-search input:focus{border-color:rgba(150,178,190,0.4);box-shadow:0 0 0 2px rgba(150,178,190,0.07)}
.wiki-search .ico{position:absolute;left:10px;top:50%;transform:translateY(-50%);color:var(--text3);font-size:12px;pointer-events:none}
.wiki-close{background:rgba(248,113,113,0.09);border:1px solid rgba(248,113,113,0.3);color:#f87171;width:32px;height:32px;border-radius:8px;cursor:pointer;font-size:13px}
.wiki-body{flex:1;display:flex;overflow:hidden;min-height:0}
.wiki-sidebar{width:260px;flex-shrink:0;border-right:1px solid rgba(150,178,194,0.12);overflow-y:auto;padding:10px 8px;background:rgba(8,11,16,0.3)}
.wiki-type-group{margin-bottom:6px}
.wiki-type-header{padding:8px 10px;font-size:12.5px;font-weight:600;letter-spacing:0.5px;color:var(--text);display:flex;align-items:center;gap:6px;cursor:pointer;border-radius:6px;user-select:none}
.wiki-type-header:hover{background:rgba(150,178,194,0.08)}
.wiki-type-header.active{color:var(--accent)}
.wiki-type-caret{display:inline-block;font-size:10px;color:var(--text2);transition:transform 0.15s;width:10px;flex-shrink:0}
.wiki-type-group.open .wiki-type-caret{transform:rotate(90deg)}
.wiki-type-count{font-family:var(--mono);font-weight:500;color:var(--text2);font-size:11px;margin-left:auto}
.wiki-entity-list{display:none;padding:3px 0 8px}
.wiki-type-group.open .wiki-entity-list{display:block}
.wiki-entity-item{padding:7px 12px 7px 26px;font-size:13.5px;color:var(--text);cursor:pointer;border-radius:5px;display:flex;align-items:center;justify-content:space-between;gap:8px;transition:all 0.15s;line-height:1.45}
.wiki-entity-item:hover{background:rgba(150,178,194,0.1);color:var(--text)}
.wiki-entity-item.active{background:rgba(150,178,190,0.18);color:var(--accent);font-weight:500}
.wiki-entity-item .wmc{font-family:var(--mono);font-size:11px;color:var(--text2);flex-shrink:0}
.wiki-entity-item.active .wmc{color:var(--accent)}
.wiki-main{flex:1;overflow-y:auto;padding:22px 28px 60px;min-width:0}
.wiki-right{width:300px;flex-shrink:0;border-left:1px solid rgba(150,178,194,0.12);overflow-y:auto;padding:18px 16px 40px;background:rgba(8,11,16,0.3)}
.wiki-empty{display:flex;flex-direction:column;align-items:center;justify-content:center;height:100%;color:var(--text3);gap:12px;padding:20px;text-align:center}
.wiki-empty-icon{font-size:44px;opacity:0.4}
.wiki-page h1.wiki-h1{font-size:26px;font-weight:700;color:var(--text);margin-bottom:6px;line-height:1.3}
.wiki-page .wiki-meta-row{display:flex;gap:8px;align-items:center;margin-bottom:20px;flex-wrap:wrap}
.wiki-type-badge{font-size:11px;font-weight:600;padding:3px 10px;border-radius:4px;letter-spacing:0.5px}
.wiki-type-badge.人物{background:rgba(136,180,194,0.14);color:#88b4c2;border:1px solid rgba(136,180,194,0.28)}
.wiki-type-badge.企業{background:rgba(176,108,240,0.14);color:#b06cf0;border:1px solid rgba(176,108,240,0.28)}
.wiki-type-badge.製品・技術{background:rgba(146,168,184,0.14);color:#92a8b8;border:1px solid rgba(146,168,184,0.28)}
.wiki-type-badge.事件・イベント{background:rgba(224,167,88,0.14);color:#e0a758;border:1px solid rgba(224,167,88,0.28)}
.wiki-stat{font-size:11px;color:var(--text3);font-family:var(--mono)}
.wiki-section{margin-bottom:26px}
.wiki-section h2{font-size:13px;font-weight:600;color:var(--accent);text-transform:uppercase;letter-spacing:1.2px;margin-bottom:10px;padding-bottom:6px;border-bottom:1px solid rgba(150,178,194,0.1)}
.wiki-section p{font-size:14px;line-height:1.75;color:var(--text2)}
.wiki-md{font-size:14px;line-height:1.85;color:var(--text2)}
.wiki-md h1,.wiki-md h2,.wiki-md h3{color:var(--text);font-weight:600}
.wiki-md h1{font-size:21px;margin:26px 0 12px}
.wiki-md h2{font-size:17px;margin:28px 0 14px;padding-bottom:6px;border-bottom:1px solid rgba(150,178,194,0.18)}
.wiki-md h3{font-size:15px;margin:20px 0 10px}
.wiki-md h1:first-child,.wiki-md h2:first-child,.wiki-md h3:first-child{margin-top:4px}
.wiki-md p{margin:0 0 14px;line-height:1.85}
.wiki-md ul,.wiki-md ol{margin:10px 0 18px 24px;padding:0}
.wiki-md li{margin-bottom:10px;line-height:1.8;padding-left:4px}
.wiki-md li:last-child{margin-bottom:0}
.wiki-md ol li::marker{color:var(--accent);font-weight:600}
.wiki-md ul li::marker{color:var(--accent)}
/* 今後の予想 (AI推測セクション) — 紫系の差し色で本体の事実記述と視覚的に分離 */
.wiki-predictions{background:linear-gradient(145deg,rgba(176,108,240,0.05),rgba(150,90,210,0.02));border:1px solid rgba(176,108,240,0.22);border-radius:10px;padding:16px 20px;margin-top:24px}
.wiki-predictions h2{color:#c58af5;border-bottom-color:rgba(176,108,240,0.3);display:flex;align-items:center;gap:10px;margin-top:0}
.wiki-predictions .ai-badge{font-size:10px;padding:2px 8px;background:rgba(176,108,240,0.2);color:#c58af5;border:1px solid rgba(176,108,240,0.4);border-radius:10px;font-weight:500;letter-spacing:0.5px;text-transform:none}
.wiki-pred-note{font-size:11.5px;color:var(--text3);background:rgba(176,108,240,0.06);border-left:2px solid rgba(176,108,240,0.4);padding:8px 12px;margin:10px 0 14px;border-radius:0 4px 4px 0;line-height:1.6}
/* Web情報 (Wikipedia) セクション — シアン系で本体・予想と区別 */
.wiki-webinfo{background:linear-gradient(145deg,rgba(136,180,194,0.05),rgba(120,165,180,0.02));border:1px solid rgba(136,180,194,0.22);border-radius:10px;padding:16px 20px;margin-top:24px}
.wiki-webinfo h2{color:#88b4c2;border-bottom-color:rgba(136,180,194,0.3);display:flex;align-items:center;gap:10px;margin-top:0}
.wiki-webinfo .web-badge{font-size:10px;padding:2px 8px;background:rgba(136,180,194,0.2);color:#88b4c2;border:1px solid rgba(136,180,194,0.4);border-radius:10px;font-weight:500;letter-spacing:0.3px;text-transform:none}
.wiki-web-meta{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:10px 0 14px;font-size:12px}
.wiki-web-link{color:#88b4c2;background:rgba(136,180,194,0.08);border:1px solid rgba(136,180,194,0.25);padding:5px 12px;border-radius:6px;text-decoration:none;font-weight:500;transition:all 0.15s}
.wiki-web-link:hover{background:rgba(136,180,194,0.18);border-color:rgba(136,180,194,0.5)}
/* 操作ボタン行 */
.wiki-action-row{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:18px}
.wiki-search-links{display:inline-flex;gap:4px;margin-left:6px}
.wiki-search-links a{display:inline-flex;align-items:center;justify-content:center;width:28px;height:28px;border-radius:6px;background:rgba(150,178,194,0.08);border:1px solid rgba(150,178,194,0.2);color:var(--text2);text-decoration:none;font-size:11px;font-weight:600;font-family:var(--mono);transition:all 0.15s}
.wiki-search-links a:hover{background:rgba(150,178,194,0.18);color:var(--accent);border-color:rgba(150,178,194,0.4);transform:translateY(-1px)}
.wiki-md strong{color:var(--text)}
.wiki-md em{color:var(--accent)}
.wiki-md code{background:rgba(150,178,194,0.1);padding:1px 5px;border-radius:3px;font-family:var(--mono);font-size:12.5px;color:var(--accent)}
.wiki-md a{color:var(--accent);text-decoration:none}.wiki-md a:hover{text-decoration:underline}
.wiki-link{color:var(--accent);background:rgba(150,178,190,0.08);border-bottom:1px dashed rgba(150,178,190,0.35);padding:0 3px;border-radius:3px;cursor:pointer;text-decoration:none}
.wiki-link:hover{background:rgba(150,178,190,0.17);border-bottom-color:var(--accent)}
.wiki-link.missing{color:var(--text3);border-bottom-style:dotted}
.wiki-related-chip{display:inline-flex;align-items:center;gap:5px;padding:5px 10px;margin:3px 4px 3px 0;border-radius:6px;background:rgba(150,178,194,0.06);border:1px solid rgba(150,178,194,0.15);font-size:12px;color:var(--text2);cursor:pointer;transition:all 0.15s;font-family:var(--font)}
.wiki-related-chip:hover{background:rgba(150,178,194,0.14);border-color:rgba(150,178,190,0.35);color:var(--text)}
.wiki-related-chip .tb{font-size:9px;text-transform:uppercase;opacity:0.7;letter-spacing:0.5px;padding:1px 5px;border-radius:3px;background:rgba(150,178,194,0.12)}
.wiki-article{padding:10px 12px;margin-bottom:8px;background:rgba(150,178,194,0.04);border:1px solid rgba(150,178,194,0.1);border-radius:8px;transition:all 0.15s}
.wiki-article:hover{background:rgba(150,178,194,0.09);border-color:rgba(150,178,190,0.25)}
.wiki-article .src{font-size:10px;color:var(--accent);font-family:var(--mono);margin-bottom:3px;letter-spacing:0.5px}
.wiki-article .ttl{font-size:13px;font-weight:500;line-height:1.45;margin-bottom:4px}
.wiki-article .ttl a{color:var(--text);text-decoration:none}.wiki-article .ttl a:hover{color:var(--accent)}
.wiki-article .sm{font-size:11.5px;color:var(--text3);line-height:1.55;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.wiki-article .tm{font-size:10px;color:var(--text3);font-family:var(--mono);margin-top:4px}
.wiki-sr-label{font-size:11px;font-weight:600;color:var(--text3);text-transform:uppercase;letter-spacing:1px;margin-bottom:8px;padding-bottom:5px;border-bottom:1px solid rgba(150,178,194,0.1)}
.wiki-search-results{position:absolute;top:100%;left:0;right:0;margin-top:5px;background:rgba(13,18,25,0.98);border:1px solid rgba(150,178,194,0.2);border-radius:10px;max-height:350px;overflow-y:auto;box-shadow:0 8px 32px rgba(0,0,0,0.6);z-index:50;display:none}
.wiki-search-results.open{display:block}
.wiki-sr-item{padding:9px 14px;border-bottom:1px solid rgba(150,178,194,0.07);cursor:pointer;font-size:13px;color:var(--text);display:flex;align-items:center;justify-content:space-between;gap:10px}
.wiki-sr-item:last-child{border:none}
.wiki-sr-item:hover{background:rgba(150,178,194,0.08)}
.wiki-sr-item .nm{display:flex;align-items:center;gap:7px}
.wiki-sr-item .tp{font-size:9px;padding:1px 6px;border-radius:3px;text-transform:uppercase;letter-spacing:0.5px;background:rgba(150,178,194,0.1);color:var(--text2)}
.wiki-toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:10px 14px;background:rgba(13,18,25,0.6);border-bottom:1px solid rgba(150,178,194,0.12);flex-shrink:0}
.wiki-tb-btn{display:inline-flex;align-items:center;gap:6px;padding:7px 13px;border-radius:8px;background:linear-gradient(145deg,rgba(150,178,190,0.14),rgba(130,164,178,0.07));border:1px solid rgba(150,178,190,0.25);color:var(--accent);font-family:var(--font);font-size:12px;font-weight:500;cursor:pointer;transition:all 0.15s;white-space:nowrap}
.wiki-tb-btn:hover{background:linear-gradient(145deg,rgba(150,178,190,0.25),rgba(130,164,178,0.14));box-shadow:0 0 12px rgba(150,178,190,0.15);transform:translateY(-1px)}
.wiki-tb-btn:disabled{opacity:0.45;pointer-events:none}
.wiki-tb-btn.primary{background:linear-gradient(145deg,rgba(176,108,240,0.2),rgba(150,90,210,0.1));border-color:rgba(176,108,240,0.4);color:#c58af5}
.wiki-tb-btn.primary:hover{background:linear-gradient(145deg,rgba(176,108,240,0.3),rgba(150,90,210,0.18));box-shadow:0 0 14px rgba(176,108,240,0.2)}
.wiki-tb-btn.ai{background:linear-gradient(145deg,rgba(224,167,88,0.18),rgba(200,140,60,0.08));border-color:rgba(224,167,88,0.4);color:#e8b260}
.wiki-tb-btn.ai:hover{background:linear-gradient(145deg,rgba(224,167,88,0.28),rgba(200,140,60,0.15));box-shadow:0 0 14px rgba(224,167,88,0.2)}
.wiki-tb-btn .spin{display:inline-block;width:10px;height:10px;border:2px solid currentColor;border-right-color:transparent;border-radius:50%;animation:spin 0.7s linear infinite;vertical-align:middle}
.wiki-tb-info{flex:1;display:flex;gap:12px;align-items:center;font-size:11px;color:var(--text3);font-family:var(--mono);letter-spacing:0.3px;min-width:0}
.wiki-tb-info .pill{padding:3px 9px;border-radius:10px;background:rgba(150,178,194,0.08);border:1px solid rgba(150,178,194,0.14);color:var(--text2);white-space:nowrap}
.wiki-tb-info .pill.warn{background:rgba(224,167,88,0.1);border-color:rgba(224,167,88,0.3);color:#e8b260}
.wiki-tb-info .pill b{color:var(--accent);font-weight:600;margin-right:3px}
.wiki-backfill-bar{background:rgba(176,108,240,0.06);border:1px solid rgba(176,108,240,0.2);border-radius:8px;padding:10px 12px;font-size:12px;color:var(--text2);margin-bottom:14px;display:flex;align-items:center;justify-content:space-between;gap:10px}
.wiki-backfill-btn{padding:5px 12px;border-radius:6px;background:rgba(176,108,240,0.18);border:1px solid rgba(176,108,240,0.35);color:#b06cf0;font-size:11px;font-family:var(--font);cursor:pointer;white-space:nowrap}
.wiki-backfill-btn:hover{background:rgba(176,108,240,0.28)}.wiki-backfill-btn:disabled{opacity:0.5;pointer-events:none}
@media(max-width:768px){
  .wiki-sidebar{width:200px;padding:8px 5px}
  .wiki-right{display:none}
  .wiki-right.mobile-open{display:block;position:absolute;right:0;top:56px;bottom:0;width:82%;z-index:5;box-shadow:-8px 0 32px rgba(0,0,0,0.5)}
  .wiki-main{padding:16px 14px 50px}
  .wiki-page h1.wiki-h1{font-size:21px}
  .wiki-entity-item{font-size:12px;padding:5px 8px 5px 14px}
  .wiki-type-header{padding:6px 8px;font-size:10px}
}
@media(max-width:500px){
  .wiki-sidebar{width:150px}
}
</style>

<div id="wiki-overlay">
  <div class="wiki-header">
    <div class="wiki-title">LLM WIKI</div>
    <div class="wiki-search">
      <span class="ico">🔍</span>
      <input type="text" id="wiki-search-input" placeholder="エンティティを検索..." autocomplete="off">
      <div class="wiki-search-results" id="wiki-search-results"></div>
    </div>
    <div style="margin-left:auto;display:flex;gap:8px;align-items:center">
      <button class="wiki-close" onclick="closeWiki()">✕</button>
    </div>
  </div>
  <div class="wiki-toolbar">
    <button class="wiki-tb-btn primary" id="wiki-btn-backfill" onclick="wikiBackfillAll(this)" title="AI処理済みだがWikiに未取り込みの記事を処理">
      📥 <span>取り込み開始</span>
    </button>
    <button class="wiki-tb-btn ai" id="wiki-btn-aiprocess" onclick="wikiTriggerAI(this)" title="未処理記事のAI要約+スコアリング+Wiki取り込みをキュー起動">
      🤖 <span>AI読込</span>
    </button>
    <button class="wiki-tb-btn" id="wiki-btn-reload" onclick="wikiReload(this)" title="エンティティ一覧を再取得">
      🔄 <span>更新</span>
    </button>
    <div class="wiki-tb-info" id="wiki-tb-info">
      <span class="pill"><b id="wiki-tb-total">0</b>エンティティ</span>
      <span class="pill"><b id="wiki-tb-links">0</b>リンク</span>
      <span class="pill" id="wiki-tb-unprocessed-pill" style="display:none"><b id="wiki-tb-unprocessed">0</b>AI未処理</span>
      <span class="pill" id="wiki-tb-pending-pill" style="display:none"><b id="wiki-tb-pending">0</b>Wiki未取り込み</span>
    </div>
  </div>
  <div class="wiki-body">
    <aside class="wiki-sidebar" id="wiki-sidebar"></aside>
    <main class="wiki-main" id="wiki-main">
      <div class="wiki-empty" id="wiki-empty">
        <div class="wiki-empty-icon">📖</div>
        <div>左のサイドバーからエンティティを選択、<br>または上部で検索してください</div>
      </div>
      <div class="wiki-page" id="wiki-page" style="display:none"></div>
    </main>
    <aside class="wiki-right" id="wiki-right"></aside>
  </div>
</div>

<script>
// ── LLM Wiki ──────────────────────────────────────────────────
let wikiEntities=[], wikiTypeCounts={}, wikiCurrent=null, wikiSearchTimer=null, wikiNameIndex={};
const WIKI_TYPES = ['人物','企業','製品・技術','事件・イベント'];
const WIKI_TYPE_ICONS = {'人物':'👤','企業':'🏢','製品・技術':'⚙️','事件・イベント':'📅'};

async function openWiki(entityId){
  document.getElementById('wiki-overlay').classList.add('open');
  document.body.style.overflow='hidden';
  await wikiLoadEntities();
  await wikiLoadStats();
  if(entityId) wikiOpenEntity(entityId);
}
function closeWiki(){
  document.getElementById('wiki-overlay').classList.remove('open');
  document.body.style.overflow='';
}

async function wikiLoadStats(){
  try{
    const s = await api('/api/wiki/stats');
    document.getElementById('wiki-tb-total').textContent = s.total || 0;
    document.getElementById('wiki-tb-links').textContent = s.links || 0;
    // Wiki未取り込み pill + 取り込み開始ボタンの活性制御
    const pend = s.pending_articles || 0;
    const pendPill = document.getElementById('wiki-tb-pending-pill');
    if(pend > 0){
      document.getElementById('wiki-tb-pending').textContent = pend;
      pendPill.style.display = '';
      pendPill.classList.add('warn');
    } else {
      pendPill.style.display = 'none';
    }
    const backfillBtn = document.getElementById('wiki-btn-backfill');
    if(backfillBtn && !backfillBtn.dataset.busy){
      backfillBtn.disabled = (pend === 0);
      backfillBtn.title = pend === 0
        ? 'すべての記事がWiki化済みです'
        : `AI処理済み${pend}件をWikiに取り込みます`;
    }
    // AI未処理 pill + AI読込ボタンの活性制御
    const unp = s.unprocessed_articles || 0;
    const unpPill = document.getElementById('wiki-tb-unprocessed-pill');
    if(unp > 0){
      document.getElementById('wiki-tb-unprocessed').textContent = unp;
      unpPill.style.display = '';
      unpPill.classList.add('warn');
    } else {
      unpPill.style.display = 'none';
    }
    const aiBtn = document.getElementById('wiki-btn-aiprocess');
    if(aiBtn && !aiBtn.dataset.busy){
      aiBtn.disabled = (unp === 0);
      aiBtn.title = unp === 0
        ? 'すべての記事がAI処理済みです'
        : `未処理${unp}件のAI要約+スコアリング+Wiki取り込みをキュー起動`;
    }
    return s;
  }catch(e){ console.warn('wikiLoadStats',e); return {}; }
}

// ボタンラベル更新ヘルパー: "処理中 · 残りN件"
function wikiSetBusyLabel(btn, remaining){
  const label = btn.querySelector('span');
  if(!label) return;
  if(remaining != null && remaining > 0){
    label.innerHTML = `<span class="spin"></span> 処理中 · 残り${remaining}件`;
  } else {
    label.innerHTML = '<span class="spin"></span> 処理中';
  }
}

// 取り込み開始: バックグラウンドワーカーへ投入 + 残り件数をポーリング表示
async function wikiBackfillAll(btn){
  const label = btn.querySelector('span');
  const origLabel = label ? label.textContent : '取り込み開始';
  btn.dataset.busy = '1';
  btn.disabled = true;
  if(label) label.innerHTML = '<span class="spin"></span> 起動中';

  let pollTimer = null;
  let ticks = 0;
  let zeroStreak = 0;
  let lastPending = null;

  const finish = async (msg) => {
    if(pollTimer) clearTimeout(pollTimer);
    pollTimer = null;
    delete btn.dataset.busy;
    if(label) label.textContent = origLabel;
    if(msg) toast(msg);
    await wikiLoadEntities();
    await wikiLoadStats();
  };

  const tick = async () => {
    if(!document.getElementById('wiki-overlay').classList.contains('open')){
      if(pollTimer) clearTimeout(pollTimer);
      pollTimer = null;
      delete btn.dataset.busy;
      if(label) label.textContent = origLabel;
      return;
    }
    ticks++;
    try{
      const s = await wikiLoadStats();
      const pend = s.pending_articles || 0;
      wikiSetBusyLabel(btn, pend);
      if(pend === 0){
        zeroStreak++;
        if(zeroStreak >= 2){
          const delta = (lastPending != null ? lastPending : pend);
          await finish(`🎉 Wiki取り込みが完了しました`);
          return;
        }
      } else {
        zeroStreak = 0;
        lastPending = pend;
      }
    }catch(e){ console.warn('backfill poll error',e); }
    const delay = ticks >= 20 ? 60000 : 10000;  // 0〜5分: 10秒間隔、以降: 60秒
    pollTimer = setTimeout(tick, delay);
  };

  try{
    const d = await api('/api/wiki/backfill-async', {method:'POST'});
    toast(d.message || 'Wiki取り込みを開始しました');
    pollTimer = setTimeout(tick, 1500);  // 1.5秒後に初回ポーリング
  }catch(e){
    toast('エラー: '+e.message);
    delete btn.dataset.busy;
    btn.disabled = false;
    if(label) label.textContent = origLabel;
  }
}

// AI読込: 未処理記事のAI処理をキューへ投入 (サーバー側で非同期実行)
// 完了までポーリングして残り件数をリアルタイム表示
async function wikiTriggerAI(btn){
  const label = btn.querySelector('span');
  const origLabel = label ? label.textContent : 'AI読込';
  btn.dataset.busy = '1';
  btn.disabled = true;
  if(label) label.innerHTML = '<span class="spin"></span> 起動中';

  let pollTimer = null;
  let ticks = 0;          // 経過ポーリング回数
  let zeroStreak = 0;     // 連続で残数0を観測した回数 (1回だとバックグラウンドで追加処理中の可能性)

  const finish = async (msg) => {
    if(pollTimer) clearTimeout(pollTimer);
    pollTimer = null;
    delete btn.dataset.busy;
    if(label) label.textContent = origLabel;
    if(msg) toast(msg);
    await wikiLoadEntities();
    await wikiLoadStats();
  };

  const tick = async () => {
    // オーバーレイが閉じられた場合は監視停止 (サーバーは処理継続)
    if(!document.getElementById('wiki-overlay').classList.contains('open')){
      if(pollTimer) clearTimeout(pollTimer);
      pollTimer = null;
      delete btn.dataset.busy;
      if(label) label.textContent = origLabel;
      return;
    }
    ticks++;
    try{
      const s = await wikiLoadStats();
      const unp = s.unprocessed_articles || 0;
      const pend = s.pending_articles || 0;
      // ボタンに残り件数を表示 (未処理 + Wiki未取り込み の合計)
      wikiSetBusyLabel(btn, unp + pend);
      if(unp === 0 && pend === 0){
        zeroStreak++;
        if(zeroStreak >= 2){  // 2回連続で0なら確実に完了
          await finish('🎉 AI処理が完了しました');
          return;
        }
      } else {
        zeroStreak = 0;
      }
    }catch(e){ console.warn('wiki poll error',e); }
    // 5分経過後はポーリング間隔を 15s → 60s に伸ばす
    const delay = ticks >= 20 ? 60000 : 15000;
    pollTimer = setTimeout(tick, delay);
  };

  try{
    const d = await api('/api/trigger-ai', {method:'POST'});
    toast(d.message || 'AI処理を開始しました');
    // 初回は 2 秒後にポーリング開始 (サーバー側のキュー投入が走る猶予)
    pollTimer = setTimeout(tick, 2000);
  }catch(e){
    toast('エラー: '+e.message);
    delete btn.dataset.busy;
    btn.disabled = false;
    if(label) label.textContent = origLabel;
  }
}

async function wikiReload(btn){
  const label = btn.querySelector('span');
  const orig = label ? label.textContent : '更新';
  btn.disabled = true;
  if(label) label.innerHTML = '<span class="spin"></span>';
  try{
    await wikiLoadEntities();
    await wikiLoadStats();
    toast('更新しました');
  }finally{
    btn.disabled = false;
    if(label) label.textContent = orig;
  }
}

async function wikiLoadEntities(){
  const d = await api('/api/wiki/entities?limit=500');
  wikiEntities = d.entities || [];
  wikiTypeCounts = d.type_counts || {};
  wikiNameIndex = {};
  wikiEntities.forEach(e => {
    wikiNameIndex[e.canonical_name.toLowerCase()] = e.id;
    try{
      const al = JSON.parse(e.aliases||'[]');
      al.forEach(a => { wikiNameIndex[a.toLowerCase()] = e.id; });
    }catch{}
  });
  wikiRenderSidebar();
}

function wikiRenderSidebar(){
  const sb = document.getElementById('wiki-sidebar');
  const byType = {};
  WIKI_TYPES.forEach(t => byType[t] = []);
  wikiEntities.forEach(e => { if(byType[e.type]) byType[e.type].push(e); });
  let html = '';
  WIKI_TYPES.forEach(t => {
    const list = byType[t];
    const count = wikiTypeCounts[t] || list.length;
    html += `<div class="wiki-type-group">
      <div class="wiki-type-header" onclick="wikiToggleType(this)">
        <span class="wiki-type-caret">▸</span>
        <span>${WIKI_TYPE_ICONS[t]} ${escHtml(t)}</span>
        <span class="wiki-type-count">${count}</span>
      </div>
      <div class="wiki-entity-list">`;
    if(list.length === 0){
      html += `<div class="wiki-entity-item" style="cursor:default;color:var(--text3);font-style:italic">まだデータなし</div>`;
    } else {
      list.slice(0, 80).forEach(e => {
        html += `<div class="wiki-entity-item" data-eid="${escHtml(e.id)}" onclick="wikiOpenEntity('${escHtml(e.id)}')">
          <span>${escHtml(e.canonical_name)}</span>
          <span class="wmc">${e.mentions_count}</span>
        </div>`;
      });
    }
    html += `</div></div>`;
  });
  sb.innerHTML = html;
}
function wikiToggleType(h){ h.parentElement.classList.toggle('open'); }

async function wikiWebFetch(eid, isRefetch){
  const btn = document.getElementById('wiki-btn-webfetch');
  if(!btn) return;
  const origHtml = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span class="spin"></span> 取得中...';
  try{
    const url = '/api/wiki/entity/' + encodeURIComponent(eid) + '/web-fetch' + (isRefetch ? '?force=1' : '');
    const res = await api(url, {method:'POST'});
    if(res.status === 'not_found'){
      toast('Wikipediaに該当記事が見つかりませんでした');
      btn.disabled = false;
      btn.innerHTML = origHtml;
      return;
    }
    if(res.status !== 'ok'){
      toast('取得失敗: ' + (res.message || 'unknown'));
      btn.disabled = false;
      btn.innerHTML = origHtml;
      return;
    }
    toast(res.cached ? '既存のWeb情報を表示しました' : '🌐 Wikipediaから取得しました');
    // 再描画
    const e = await api('/api/wiki/entity/' + encodeURIComponent(eid));
    if(!e.error){
      wikiCurrent = e;
      wikiRenderPage(e);
      wikiRenderRight(e);
    }
  }catch(err){
    toast('エラー: ' + err.message);
    btn.disabled = false;
    btn.innerHTML = origHtml;
  }
}

async function wikiGeneratePage(eid, isRegenerate){
  const btn = document.getElementById('wiki-btn-generate');
  if(!btn) return;
  const origHtml = btn.innerHTML;
  btn.disabled = true;
  btn.innerHTML = '<span class="spin"></span> 生成中 (予想含め60〜120秒)';
  try{
    const url = '/api/wiki/entity/' + encodeURIComponent(eid) + '/generate' + (isRegenerate ? '?force=1' : '');
    const res = await api(url, {method:'POST'});
    if(res.status !== 'ok'){
      toast('生成失敗: ' + (res.message || 'unknown'));
      btn.disabled = false;
      btn.innerHTML = origHtml;
      return;
    }
    toast(res.cached ? '既存本文を表示しました' : '✨ Wiki本文を生成しました');
    // 再読込して描画更新
    const e = await api('/api/wiki/entity/' + encodeURIComponent(eid));
    if(!e.error){
      wikiCurrent = e;
      wikiRenderPage(e);
      wikiRenderRight(e);
    }
  }catch(err){
    toast('エラー: ' + err.message);
    btn.disabled = false;
    btn.innerHTML = origHtml;
  }
}

async function wikiOpenEntity(eid){
  document.querySelectorAll('.wiki-entity-item').forEach(el => el.classList.toggle('active', el.dataset.eid === eid));
  // Remove backfill bar when opening a page
  const bar = document.getElementById('wiki-backfill-inline');
  if(bar) bar.remove();
  document.getElementById('wiki-empty').style.display = 'none';
  const page = document.getElementById('wiki-page');
  page.style.display = 'block';
  page.innerHTML = '<div style="color:var(--text3);font-size:13px;padding:40px 0;text-align:center">読み込み中...</div>';
  document.getElementById('wiki-right').innerHTML = '';
  try{
    const e = await api('/api/wiki/entity/' + encodeURIComponent(eid));
    if(e.error){ page.innerHTML = `<div style="color:var(--dislike)">${escHtml(e.error)}</div>`; return; }
    wikiCurrent = e;
    wikiRenderPage(e);
    wikiRenderRight(e);
  }catch(err){
    page.innerHTML = `<div style="color:var(--dislike)">エラー: ${escHtml(err.message)}</div>`;
  }
}

function wikiRenderPage(e){
  const aliases = (e.aliases||[]).filter(a => a !== e.canonical_name);
  const page = document.getElementById('wiki-page');
  const roleContent = e.summary ? wikiRenderMarkdown(e.summary) : '<span style="color:var(--text3)">まだ要約なし</span>';
  const bodyMd = e.content_md ? wikiRenderMarkdown(e.content_md) : '';
  let html = `
    <h1 class="wiki-h1">${escHtml(e.canonical_name)}</h1>
    <div class="wiki-meta-row">
      <span class="wiki-type-badge ${e.type}">${WIKI_TYPE_ICONS[e.type]||''} ${escHtml(e.type)}</span>
      <span class="wiki-stat">言及 ${e.mentions_count}件</span>
      <span class="wiki-stat">重要度 ${Math.round(e.importance||0)}</span>
      ${e.updated_at ? `<span class="wiki-stat">更新 ${formatTimeAgo(e.updated_at)}</span>` : ''}
    </div>`;
  if(aliases.length){
    html += `<div style="margin-bottom:18px;font-size:12px;color:var(--text3)"><b>別名:</b> ${aliases.map(escHtml).join(' · ')}</div>`;
  }
  // 操作ボタン (Wiki生成 + Web情報取得)
  const hasBody = !!e.content_md;
  const hasWeb = !!e.web_context;
  const canGenerate = (e.mentions_count || 0) >= 1;
  const enc = escHtml(e.canonical_name);
  // 外部検索URL生成
  const qEnc = encodeURIComponent(e.canonical_name);
  if(canGenerate){
    const btnLabel = hasBody ? '🔄 Wiki本文を再生成' : '🪄 Wiki本文を生成';
    const webLabel = hasWeb ? '🔄 Web情報を再取得' : '🌐 Web情報を取得';
    html += `<div class="wiki-action-row">
      <button class="wiki-tb-btn ai" id="wiki-btn-generate" onclick="wikiGeneratePage('${escHtml(e.id)}', ${hasBody})">${btnLabel}</button>
      <button class="wiki-tb-btn" id="wiki-btn-webfetch" onclick="wikiWebFetch('${escHtml(e.id)}', ${hasWeb})" title="Wikipediaから自動取得">${webLabel}</button>
      <span class="wiki-search-links">
        <a href="https://www.google.com/search?q=${qEnc}" target="_blank" rel="noopener" title="Googleで検索">G</a>
        <a href="https://x.com/search?q=${qEnc}" target="_blank" rel="noopener" title="Xで検索">X</a>
        <a href="https://ja.wikipedia.org/wiki/${qEnc}" target="_blank" rel="noopener" title="Wikipediaで検索">W</a>
      </span>
    </div>`;
  }
  html += `<div class="wiki-section"><h2>概要</h2><div class="wiki-md">${roleContent}</div></div>`;
  if(bodyMd){
    html += `<div class="wiki-section"><h2>詳細</h2><div class="wiki-md">${bodyMd}</div></div>`;
  }
  // Web情報 (Wikipedia から取得した外部情報)
  if(e.web_context){
    const webMd = wikiRenderMarkdown(e.web_context);
    const fetchedAt = e.web_fetched_at ? formatTimeAgo(e.web_fetched_at) : '';
    html += `<div class="wiki-section wiki-webinfo">
      <h2>🌐 Web上の情報 <span class="web-badge">Wikipedia</span></h2>
      <div class="wiki-web-meta">
        ${e.web_url ? `<a href="${escHtml(e.web_url)}" target="_blank" rel="noopener" class="wiki-web-link">📄 Wikipedia全文を読む →</a>` : ''}
        ${fetchedAt ? `<span class="wiki-stat">取得 ${fetchedAt}</span>` : ''}
      </div>
      <div class="wiki-md">${webMd}</div>
    </div>`;
  }
  // 今後の予想 (AI推測セクション — 本体とは視覚的に区別)
  if(e.predictions){
    const predMd = wikiRenderMarkdown(e.predictions);
    html += `<div class="wiki-section wiki-predictions">
      <h2>🔮 今後の予想 <span class="ai-badge">AI予想</span></h2>
      <div class="wiki-pred-note">以下は既知の事実をもとに AI が推測した展望です。実際の展開を保証するものではありません。</div>
      <div class="wiki-md">${predMd}</div>
    </div>`;
  }
  // 関連エンティティ
  const relAll = [...(e.related||[]), ...(e.backlinks||[])];
  const seenRel = new Set();
  const relUniq = relAll.filter(r => { if(seenRel.has(r.id)) return false; seenRel.add(r.id); return true; });
  if(relUniq.length){
    html += `<div class="wiki-section"><h2>関連エンティティ (${relUniq.length})</h2><div>`;
    relUniq.slice(0, 40).forEach(r => {
      html += `<span class="wiki-related-chip" onclick="wikiOpenEntity('${escHtml(r.id)}')">
        <span class="tb">${escHtml(r.type)}</span>${escHtml(r.canonical_name)}
        <span style="color:var(--text3);font-size:10px">${r.mentions_count}</span>
      </span>`;
    });
    html += `</div></div>`;
  }
  page.innerHTML = html;
}

function wikiRenderRight(e){
  const right = document.getElementById('wiki-right');
  const backs = e.backlinks || [];
  const arts = e.articles || [];
  let html = '';
  if(backs.length){
    html += `<div class="wiki-sr-label">🔗 バックリンク (${backs.length})</div><div style="margin-bottom:20px">`;
    backs.slice(0, 20).forEach(b => {
      html += `<div class="wiki-entity-item" style="padding:6px 10px;margin-bottom:2px" onclick="wikiOpenEntity('${escHtml(b.id)}')">
        <span>${escHtml(b.canonical_name)}</span>
        <span class="wmc">${b.mentions_count}</span>
      </div>`;
    });
    html += `</div>`;
  }
  html += `<div class="wiki-sr-label">📰 関連記事 (${arts.length})</div>`;
  if(!arts.length){
    html += `<div style="font-size:12px;color:var(--text3);padding:6px">記事なし</div>`;
  } else {
    arts.slice(0, 30).forEach(a => {
      const summ = (a.ai_summary && !a.ai_summary.startsWith('[')) ? a.ai_summary : (a.summary||'');
      html += `<div class="wiki-article">
        <div class="src">${escHtml(a.source||'')}</div>
        <div class="ttl"><a href="${escHtml(a.url||'')}" target="_blank" rel="noopener">${escHtml(a.title||'')}</a></div>
        <div class="sm">${escHtml(summ.substring(0,140))}</div>
        <div class="tm">${a.published ? formatTimeAgo(a.published) : ''}</div>
      </div>`;
    });
  }
  right.innerHTML = html;
}

// Minimal Markdown renderer with [[wiki links]] support
function wikiRenderMarkdown(md){
  if(!md) return '';
  // LLM二重エスケープで \n (2文字) が残るケースをテキストとして吸収
  let h = md.replace(/\\n/g, '\n').replace(/\\t/g, '  ');
  // 見出しの前に空行がない場合でも段落分割されるよう、## の直前に空行を挿入
  h = h.replace(/([^\n])\n(#{1,3} )/g, '$1\n\n$2');
  h = h.replace(/(#{1,3} .+)\n([^\n#])/g, '$1\n\n$2');
  // Escape HTML
  h = h.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;');
  // Code spans (protect from other rules)
  const codeSpans = [];
  h = h.replace(/`([^`]+)`/g, (m, c) => { codeSpans.push(c); return `\uE000CS${codeSpans.length-1}\uE001`; });
  // Headers
  h = h.replace(/^### (.+)$/gm, '<h3>$1</h3>');
  h = h.replace(/^## (.+)$/gm, '<h2>$1</h2>');
  h = h.replace(/^# (.+)$/gm, '<h1>$1</h1>');
  // Wiki links [[Name]] or [[Name|Display]]
  h = h.replace(/\[\[([^\]|\n]+?)(?:\|([^\]\n]+))?\]\]/g, (m, name, disp) => {
    const nm = name.trim();
    const eid = wikiNameIndex[nm.toLowerCase()];
    const label = (disp||nm).trim();
    if(eid) return `<a class="wiki-link" data-eid="${escHtml(eid)}" onclick="wikiOpenEntity('${escHtml(eid)}');return false;" href="#">${escHtml(label)}</a>`;
    return `<a class="wiki-link missing" title="未作成のエンティティ">${escHtml(label)}</a>`;
  });
  // Normal links [text](url)
  h = h.replace(/\[([^\]\n]+)\]\(([^)\n]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  // Bold / italic
  h = h.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
  h = h.replace(/(?<!\*)\*([^*\n]+)\*(?!\*)/g, '<em>$1</em>');
  // 箇条書き: ハイフン/アスタリスク
  h = h.replace(/^[-*] (.+)$/gm, '<li class="md-ul">$1</li>');
  // 番号付きリスト (1. 2. ...) も li として扱う (専用クラスで後でolに包む)
  h = h.replace(/^\d+\.\s+(.+)$/gm, '<li class="md-ol">$1</li>');
  // 連続するli を ul/ol で包む
  h = h.replace(/(<li class="md-ul">[\s\S]+?<\/li>)(?=(?:\n(?!<li class="md-ul">))|$)/g, '<ul>$1</ul>');
  h = h.replace(/(<li class="md-ol">[\s\S]+?<\/li>)(?=(?:\n(?!<li class="md-ol">))|$)/g, '<ol>$1</ol>');
  // Paragraphs (空行区切り)
  h = h.split(/\n\n+/).map(block => {
    const t = block.trim();
    if(!t) return '';
    if(/^<(h[1-6]|ul|ol|pre|blockquote)/.test(t)) return t;
    return '<p>' + t.replace(/\n/g, '<br>') + '</p>';
  }).join('\n');
  // Restore code spans
  h = h.replace(/\uE000CS(\d+)\uE001/g, (m, i) => `<code>${escHtml(codeSpans[+i])}</code>`);
  return h;
}

// ── Search ──
document.addEventListener('input', e => {
  if(e.target.id !== 'wiki-search-input') return;
  const q = e.target.value.trim();
  clearTimeout(wikiSearchTimer);
  if(!q){ document.getElementById('wiki-search-results').classList.remove('open'); return; }
  wikiSearchTimer = setTimeout(() => wikiDoSearch(q), 200);
});
document.addEventListener('click', e => {
  const box = document.getElementById('wiki-search-results');
  if(!box) return;
  if(!e.target.closest('.wiki-search')) box.classList.remove('open');
});

async function wikiDoSearch(q){
  try{
    const d = await api('/api/wiki/search?q=' + encodeURIComponent(q));
    const box = document.getElementById('wiki-search-results');
    const results = d.results || [];
    if(!results.length){
      box.innerHTML = '<div class="wiki-sr-item" style="color:var(--text3);cursor:default">一致なし</div>';
      box.classList.add('open');
      return;
    }
    box.innerHTML = results.slice(0,20).map(r => `
      <div class="wiki-sr-item" onclick="wikiOpenEntity('${escHtml(r.id)}');wikiCloseSearch()">
        <div class="nm"><span class="tp">${escHtml(r.type)}</span>${escHtml(r.canonical_name)}</div>
        <span style="color:var(--text3);font-size:11px;font-family:var(--mono)">${r.mentions_count}</span>
      </div>`).join('');
    box.classList.add('open');
  }catch(err){ console.warn('wiki search',err); }
}
function wikiCloseSearch(){
  const box = document.getElementById('wiki-search-results');
  if(box) box.classList.remove('open');
  const inp = document.getElementById('wiki-search-input');
  if(inp) inp.value = '';
}

document.addEventListener('keydown', e => {
  if(e.key==='Escape' && document.getElementById('wiki-overlay').classList.contains('open')){
    const box = document.getElementById('wiki-search-results');
    if(box && box.classList.contains('open')){ box.classList.remove('open'); return; }
    closeWiki();
  }
});
</script>

</body>
</html>"""

# ─── Auth ──────────────────────────────────────────────────────
@app.before_request
def check_auth():
    if request.endpoint in ("login", "logout", "static", "favicon"):
        return None
    if not session.get("logged_in"):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Unauthorized"}), 401
        return redirect("/login")

@app.route("/favicon.ico")
def favicon():
    # 透明な 1x1 PNG を返して 404 を抑止
    return Response(
        b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89'
        b'\x00\x00\x00\rIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82',
        mimetype="image/png"
    )

# ─── Routes ────────────────────────────────────────────────────
@app.route("/login", methods=["GET","POST"])
def login():
    error_block = ""
    if request.method == "POST":
        pw = request.form.get("password","")
        stored_hash = get_setting("auth_password_hash","")
        if hashlib.sha256(pw.encode()).hexdigest() == stored_hash:
            session["logged_in"] = True
            session.permanent = True
            return redirect("/")
        error_block = '<div class="err">パスワードが違います</div>'
    return Response(LOGIN_HTML.replace("__ERROR_BLOCK__", error_block), mimetype="text/html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect("/login")

@app.route("/api/change-password", methods=["POST"])
def api_change_password():
    data = request.json
    current = data.get("current","")
    new_pw  = data.get("new","")
    stored_hash = get_setting("auth_password_hash","")
    if hashlib.sha256(current.encode()).hexdigest() != stored_hash:
        return jsonify({"error":"現在のパスワードが違います"}), 400
    if len(new_pw) < 4:
        return jsonify({"error":"パスワードは4文字以上必要です"}), 400
    conn = get_db()
    conn.execute("INSERT OR REPLACE INTO settings (key,value) VALUES ('auth_password_hash',?)",
                 [hashlib.sha256(new_pw.encode()).hexdigest()])
    conn.commit(); conn.close()
    return jsonify({"status":"ok"})

@app.route("/")
def index():
    return Response(INDEX_HTML, mimetype="text/html")

@app.route("/api/articles")
def api_articles():
    language=request.args.get("language",get_setting("language","ja"))
    category=request.args.get("category","all")
    page=int(request.args.get("page",1))
    per_page=int(request.args.get("per_page",10))
    filt=request.args.get("filter","all")
    sort=request.args.get("sort","newest")
    collapse=request.args.get("collapse","1")!="0"  # 近似重複を集約 (デフォルトON)
    conn=get_db()
    base_q="SELECT * FROM articles WHERE language=?";p=[language]
    if category!="all": base_q+=" AND category=?";p.append(category)
    if filt=="important": base_q+=" AND is_important_news=1"
    elif filt=="liked": base_q+=" AND feedback='like'"
    if collapse: base_q+=" AND (dup_of IS NULL OR dup_of='')"  # 代表記事のみ表示
    total=conn.execute(base_q.replace("SELECT *","SELECT COUNT(*)",1),p).fetchone()[0]
    order={"combined":"combined_score DESC,fetched_at DESC","newest":"fetched_at DESC","importance":"importance_score DESC,fetched_at DESC","relevance":"relevance_score DESC,fetched_at DESC"}.get(sort,"combined_score DESC,fetched_at DESC")
    base_q+=f" ORDER BY {order} LIMIT {per_page} OFFSET {(page-1)*per_page}"
    arts=[dict(r) for r in conn.execute(base_q,p).fetchall()]
    for a in arts: a.pop("embedding",None)  # BLOBはJSON化不可なので除去
    # 重複記事の集約情報 (代表ごとに、同じ出来事を報じた別ソースを付加)
    if arts and collapse:
        rep_ids=[a["id"] for a in arts]
        ph=",".join(["?"]*len(rep_ids))
        dup_rows=conn.execute(f"SELECT dup_of,source,url,title FROM articles WHERE dup_of IN ({ph})",rep_ids).fetchall()
        dups_by_rep={}
        for r in dup_rows: dups_by_rep.setdefault(r["dup_of"],[]).append({"source":r["source"],"url":r["url"],"title":r["title"]})
        for a in arts:
            ds=dups_by_rep.get(a["id"],[])
            a["dup_count"]=len(ds)
            a["dup_sources"]=sorted({a["source"]}|{d["source"] for d in ds if d["source"]})
            a["dup_articles"]=ds[:6]
    # 各記事にエンティティチップを付加
    if arts:
        aids = [a["id"] for a in arts]
        placeholders = ",".join(["?"]*len(aids))
        ent_rows = conn.execute(
            f"SELECT wea.article_id, e.id, e.type, e.canonical_name "
            f"FROM wiki_entity_articles wea JOIN wiki_entities e ON e.id=wea.entity_id "
            f"WHERE wea.article_id IN ({placeholders}) AND e.archived=0 "
            f"ORDER BY e.mentions_count DESC", aids
        ).fetchall()
        ent_by_art = {}
        for r in ent_rows:
            ent_by_art.setdefault(r["article_id"], []).append(
                {"id": r["id"], "type": r["type"], "name": r["canonical_name"]}
            )
        for a in arts:
            a["entities"] = ent_by_art.get(a["id"], [])[:8]
    conn.close()
    import math
    return jsonify({"articles":arts,"page":page,"total":total,"total_pages":math.ceil(total/per_page)})

# 記事カード描画で使うカラムだけ抜き出す (embedding BLOBは除外)
_CARD_COLS = ("id","title","ai_summary","summary","source","category","url",
              "published","importance_score","relevance_score","is_important_news","feedback","personal_score")

def _attach_entities(conn, arts):
    if not arts: return
    aids=[a["id"] for a in arts]
    ph=",".join(["?"]*len(aids))
    rows=conn.execute(
        f"SELECT wea.article_id, e.id, e.type, e.canonical_name FROM wiki_entity_articles wea "
        f"JOIN wiki_entities e ON e.id=wea.entity_id WHERE wea.article_id IN ({ph}) AND e.archived=0 "
        f"ORDER BY e.mentions_count DESC", aids
    ).fetchall()
    by_art={}
    for r in rows: by_art.setdefault(r["article_id"],[]).append({"id":r["id"],"type":r["type"],"name":r["canonical_name"]})
    for a in arts: a["entities"]=by_art.get(a["id"],[])[:8]

@app.route("/api/search")
def api_search():
    """意味検索: クエリを埋め込み、記事ベクトルとのcosine類似度で上位を返す。"""
    q=request.args.get("q","").strip()
    lang=request.args.get("language",get_setting("language","ja"))
    limit=min(int(request.args.get("limit",20)),50)
    if not q:
        return jsonify({"articles":[],"query":q})
    qv=ollama_embed(q)
    if not qv:
        return jsonify({"articles":[],"query":q,"error":"意味検索には埋め込みが必要です（Ollamaで nomic-embed-text を pull してください）"})
    conn=get_db()
    rows=conn.execute(
        "SELECT id,title,ai_summary,summary,source,category,url,published,importance_score,"
        "relevance_score,is_important_news,feedback,embedding FROM articles "
        "WHERE language=? AND embedding IS NOT NULL AND (dup_of IS NULL OR dup_of='')", [lang]
    ).fetchall()
    scored=[]
    for r in rows:
        sim=cosine(qv, unpack_vec(r["embedding"]))
        if sim>=0.3:  # 明らかに無関係な尾を除外
            scored.append((sim,r))
    scored.sort(key=lambda x:-x[0])
    out=[]
    for sim,r in scored[:limit]:
        d={k:r[k] for k in _CARD_COLS}
        d["similarity"]=round(sim,3)
        out.append(d)
    _attach_entities(conn, out)
    conn.close()
    return jsonify({"articles":out,"query":q})

@app.route("/api/related")
def api_related():
    """指定記事に意味的に近い記事を返す（過去記事との“つながり”提示用）。"""
    aid=request.args.get("id","")
    limit=min(int(request.args.get("limit",6)),12)
    conn=get_db()
    base=conn.execute("SELECT embedding,language FROM articles WHERE id=?",[aid]).fetchone()
    if not base or not base["embedding"]:
        conn.close(); return jsonify({"articles":[],"error":"この記事には埋め込みがありません"})
    bv=unpack_vec(base["embedding"]); lang=base["language"]
    rows=conn.execute(
        "SELECT id,title,source,category,url,published,embedding FROM articles "
        "WHERE language=? AND embedding IS NOT NULL AND id!=? AND (dup_of IS NULL OR dup_of='')",
        [lang, aid]
    ).fetchall()
    scored=[]
    for r in rows:
        scored.append((cosine(bv, unpack_vec(r["embedding"])), r))
    scored.sort(key=lambda x:-x[0])
    out=[]
    for sim,r in scored[:limit]:
        if sim<0.45: break  # 関連が薄いものは出さない
        out.append({"id":r["id"],"title":r["title"],"source":r["source"],"url":r["url"],
                    "category":r["category"],"published":r["published"],"similarity":round(sim,3)})
    conn.close()
    return jsonify({"articles":out})

@app.route("/api/fetch", methods=["POST"])
def api_fetch():
    lang=request.json.get("language",get_setting("language","ja"))
    n=fetch_articles(lang)
    trigger_ai_processing()
    return jsonify({"new_articles":n,"processed":0,"message":"AI処理をバックグラウンドで開始しました"})

@app.route("/api/feedback", methods=["POST"])
def api_feedback():
    data=request.json;aid=data.get("article_id");fb=data.get("feedback")
    if not aid or fb not in("like","dislike","none"):return jsonify({"error":"Invalid"}),400
    conn=get_db()
    # "none" はフィードバック取り消し
    if fb=="none":
        conn.execute("UPDATE articles SET feedback=NULL WHERE id=?",[aid])
        conn.commit();conn.close()
        trigger_personalize()  # 好みが変わったので総合スコアを再計算
        return jsonify({"status":"ok"})
    conn.execute("UPDATE articles SET feedback=? WHERE id=?",[fb,aid])
    art=conn.execute("SELECT title,source,category FROM articles WHERE id=?",[aid]).fetchone()
    if art:
        prefs=json.loads(conn.execute("SELECT preferences FROM user_profile WHERE id=1").fetchone()["preferences"])
        kws=[k for k in re.findall(r'[\w]+',art["title"]) if len(k)>2]
        pk="liked_keywords" if fb=="like" else "disliked_keywords";sk="liked_sources" if fb=="like" else "disliked_sources"
        for kw in kws[:5]:prefs[pk][kw]=prefs[pk].get(kw,0)+1
        prefs[sk][art["source"]]=prefs[sk].get(art["source"],0)+1
        cat=art["category"]
        if fb=="like":prefs["liked_categories"][cat]=prefs["liked_categories"].get(cat,5)+1
        else:prefs["liked_categories"][cat]=max(0,prefs["liked_categories"].get(cat,5)-1)
        conn.execute("UPDATE user_profile SET preferences=?,updated_at=? WHERE id=1",[json.dumps(prefs,ensure_ascii=False),datetime.now().isoformat()])
    conn.commit();conn.close()
    trigger_personalize()  # 好みが変わったので総合スコアを再計算
    return jsonify({"status":"ok"})

@app.route("/api/deep-dive", methods=["POST"])
def api_deep_dive():
    aid=request.json.get("article_id");conn=get_db();art=conn.execute("SELECT * FROM articles WHERE id=?",[aid]).fetchone()
    if not art:conn.close();return jsonify({"error":"Not found"}),404
    if art["deep_dive"]:conn.close();return jsonify({"deep_dive":art["deep_dive"]})
    r=ai_deep_dive(art["title"],art["ai_summary"] or art["summary"] or "",art["language"] or "ja")
    conn.execute("UPDATE articles SET deep_dive=? WHERE id=?",[r,aid]);conn.commit();conn.close()
    return jsonify({"deep_dive":r})

@app.route("/api/speculate", methods=["POST"])
def api_speculate():
    aid=request.json.get("article_id");conn=get_db();art=conn.execute("SELECT * FROM articles WHERE id=?",[aid]).fetchone()
    if not art:conn.close();return jsonify({"error":"Not found"}),404
    if art["speculation"]:conn.close();return jsonify({"speculation":art["speculation"]})
    r=ai_speculate(art["title"],art["ai_summary"] or art["summary"] or "",art["language"] or "ja")
    conn.execute("UPDATE articles SET speculation=? WHERE id=?",[r,aid]);conn.commit();conn.close()
    return jsonify({"speculation":r})

SETTINGS_SECRET_KEYS = {"secret_key", "auth_password_hash"}  # 画面に返さない
# 画面（設定）から書けるのはこれだけ（2026-10-19 監査 M1: 任意のキーを書けると、GB10 の譲り合い〔gb10_yield_enabled〕・
# 送り先〔ollama_fallback_url〕・パスワードのハッシュ・セッションの鍵まで書き換えられた）。gb10_yield_enabled は DB を直接直す運用
SETTINGS_WRITABLE = {"ollama_url", "ollama_model", "ai_process_limit", "auto_fetch_enabled", "auto_fetch_interval",
                     "auto_fetch_categories", "auto_fetch_languages"}
OLLAMA_URL_RE = re.compile(r"http://(gb10|localhost|127\.0\.0\.1):11434/?")

@app.route("/api/settings", methods=["GET","POST"])
def api_settings():
    conn=get_db()
    if request.method=="GET":
        s={r["key"]:r["value"] for r in conn.execute("SELECT key,value FROM settings").fetchall()
           if r["key"] not in SETTINGS_SECRET_KEYS};conn.close();return jsonify(s)
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        conn.close(); return jsonify({"error": "JSON のオブジェクトで送ってください"}), 400
    ignored = sorted(str(k)[:40] for k in body if k not in SETTINGS_WRITABLE)
    for k,v in body.items():
        if k not in SETTINGS_WRITABLE or not isinstance(v, (str, int, float)) or isinstance(v, bool):
            continue
        v = str(v)[:2000]
        if k == "ollama_url" and not OLLAMA_URL_RE.fullmatch(v):
            conn.close(); return jsonify({"error": "Ollama URL は http://gb10:11434 か http://localhost:11434 だけです"}), 400
        conn.execute("INSERT OR REPLACE INTO settings (key,value) VALUES (?,?)",[k,v])
    conn.commit();conn.close();return jsonify({"status":"ok", **({"ignored": ignored} if ignored else {})})

@app.route("/api/categories", methods=["GET","POST"])
def api_categories():
    conn=get_db()
    if request.method=="GET":
        cats=get_all_categories(conn)
        # Mark defaults
        for c in cats:c["is_default"]=1 if c["id"] in [x["id"] for x in DEFAULT_CATEGORIES] else 0
        conn.close();return jsonify({"categories":cats})
    d=request.json
    cid=d.get("id","").strip().lower();name=d.get("name","").strip()
    if not cid or not name:return jsonify({"error":"IDと名前が必要です"}),400
    if conn.execute("SELECT id FROM custom_categories WHERE id=?",[cid]).fetchone():conn.close();return jsonify({"error":"このIDは既に使われています"}),400
    conn.execute("INSERT INTO custom_categories (id,name,icon) VALUES (?,?,?)",[cid,name,d.get("icon","")])
    conn.commit();conn.close();return jsonify({"status":"ok","id":cid})

@app.route("/api/categories/<cid>", methods=["DELETE"])
def api_delete_category(cid):
    if cid in [c["id"] for c in DEFAULT_CATEGORIES]:return jsonify({"error":"デフォルトカテゴリは削除できません"}),400
    conn=get_db();conn.execute("DELETE FROM custom_categories WHERE id=?",[cid]);conn.commit();conn.close()
    return jsonify({"status":"ok"})

@app.route("/api/sources", methods=["GET","POST"])
def api_sources():
    conn=get_db()
    if request.method=="GET":
        srcs=get_all_sources(conn);conn.close();return jsonify({"sources":srcs})
    d=request.json;name=d.get("name","").strip();url=d.get("url","").strip()
    cat=d.get("category","tech");lang=d.get("language","ja")
    if not name or not url:return jsonify({"error":"名前とURLが必要です"}),400
    sid=hashlib.md5((lang+cat+url).encode()).hexdigest()[:12]
    if conn.execute("SELECT id FROM rss_sources WHERE url=?",[url]).fetchone():conn.close();return jsonify({"error":"このURLは既に登録済みです"}),400
    conn.execute("INSERT INTO rss_sources (id,name,url,category,language,enabled,is_default) VALUES (?,?,?,?,?,1,0)",[sid,name,url,cat,lang])
    conn.commit();conn.close();return jsonify({"status":"ok","id":sid})

@app.route("/api/sources/<sid>", methods=["DELETE"])
def api_delete_source(sid):
    conn=get_db()
    src=conn.execute("SELECT is_default FROM rss_sources WHERE id=?",[sid]).fetchone()
    if src and src["is_default"]:conn.close();return jsonify({"error":"デフォルトソースは削除できません（無効化は可能）"}),400
    conn.execute("DELETE FROM rss_sources WHERE id=?",[sid]);conn.commit();conn.close()
    return jsonify({"status":"ok"})

@app.route("/api/sources/toggle", methods=["POST"])
def api_toggle_sources():
    updates=request.json.get("updates",[]);conn=get_db()
    for u in updates:conn.execute("UPDATE rss_sources SET enabled=? WHERE id=?",[1 if u["enabled"] else 0,u["id"]])
    conn.commit();conn.close();return jsonify({"status":"ok"})

@app.route("/api/profile")
def api_profile():
    conn=get_db();r=conn.execute("SELECT preferences,updated_at FROM user_profile WHERE id=1").fetchone();conn.close()
    return jsonify({"preferences":json.loads(r["preferences"]),"updated_at":r["updated_at"]}) if r else jsonify({"preferences":{},"updated_at":None})

@app.route("/api/stats")
def api_stats():
    conn=get_db();r=lambda q:conn.execute(q).fetchone()["c"]
    s={"total":r("SELECT COUNT(*)as c FROM articles"),"processed":r("SELECT COUNT(*)as c FROM articles WHERE ai_summary IS NOT NULL"),"liked":r("SELECT COUNT(*)as c FROM articles WHERE feedback='like'"),"disliked":r("SELECT COUNT(*)as c FROM articles WHERE feedback='dislike'"),"important":r("SELECT COUNT(*)as c FROM articles WHERE is_important_news=1"),
       "embedded":r("SELECT COUNT(*)as c FROM articles WHERE embedding IS NOT NULL"),
       "duplicates":r("SELECT COUNT(*)as c FROM articles WHERE dup_of IS NOT NULL AND dup_of!=''")}
    conn.close();return jsonify(s)

@app.route("/api/scheduler")
def api_scheduler():
    return jsonify(scheduler_status)

@app.route("/api/personalize/recompute", methods=["POST"])
def api_personalize_recompute():
    trigger_personalize()
    return jsonify({"status":"started", **pers_status})

@app.route("/api/embeddings/backfill", methods=["POST"])
def api_embed_backfill():
    trigger_embed_backfill()
    return jsonify({"status":"started", **embed_status})

@app.route("/api/trends")
def api_trends():
    """エンティティ言及の時系列から急上昇トピック(兆し)を検出する。
    直近 days 日 vs その前 days 日 を比較し、増加が大きい順に返す。"""
    lang = request.args.get("language", get_setting("language","ja"))
    days = max(1, min(int(request.args.get("days", 3)), 30))
    limit = min(int(request.args.get("limit", 12)), 40)
    now = datetime.now()
    recent_cut = (now - timedelta(days=days)).isoformat()
    prev_cut = (now - timedelta(days=days*2)).isoformat()
    conn = get_db()
    rows = conn.execute(
        "SELECT e.id, e.canonical_name, e.type, "
        "  SUM(CASE WHEN a.fetched_at >= ? THEN 1 ELSE 0 END) AS recent, "
        "  SUM(CASE WHEN a.fetched_at >= ? AND a.fetched_at < ? THEN 1 ELSE 0 END) AS prev "
        "FROM wiki_entity_articles wea "
        "JOIN wiki_entities e ON e.id = wea.entity_id "
        "JOIN articles a ON a.id = wea.article_id "
        "WHERE e.archived=0 AND a.language=? AND a.fetched_at >= ? "
        "GROUP BY e.id "
        "HAVING recent >= 2 "
        "ORDER BY (recent - prev) DESC, recent DESC LIMIT ?",
        [recent_cut, prev_cut, recent_cut, lang, prev_cut, limit]
    ).fetchall()
    trends = []
    for r in rows:
        recent, prev = r["recent"] or 0, r["prev"] or 0
        # 代表的な直近記事を数件添える
        arts = conn.execute(
            "SELECT a.id, a.title FROM wiki_entity_articles wea "
            "JOIN articles a ON a.id=wea.article_id "
            "WHERE wea.entity_id=? AND a.fetched_at >= ? "
            "AND (a.dup_of IS NULL OR a.dup_of='') "
            "ORDER BY a.fetched_at DESC LIMIT 3", [r["id"], recent_cut]
        ).fetchall()
        trends.append({
            "id": r["id"], "name": r["canonical_name"], "type": r["type"],
            "recent": recent, "prev": prev, "delta": recent - prev,
            "emerging": prev == 0,  # 新規に浮上したトピック
            "articles": [{"id": a["id"], "title": a["title"]} for a in arts],
        })
    conn.close()
    return jsonify({"trends": trends, "days": days})

@app.route("/api/graph")
def api_graph():
    import math as _math
    lang = request.args.get("language", get_setting("language","ja"))
    limit = min(int(request.args.get("limit", 100)), 300)
    min_shared = max(1, int(request.args.get("min_shared", 2)))
    conn = get_db()
    arts = conn.execute(
        "SELECT id,title,ai_summary,summary,category,source,importance_score,relevance_score,"
        "url,published,feedback,deep_dive,speculation "
        "FROM articles WHERE language=? AND ai_summary IS NOT NULL "
        "ORDER BY combined_score DESC, fetched_at DESC LIMIT ?", [lang, limit]
    ).fetchall()
    conn.close()

    STOP_EN = {'the','and','for','with','this','that','from','have','are','was','were','been',
               'has','had','not','but','what','all','when','your','can','will','more','also',
               'into','than','then','some','its','they','their','about','which','there','these',
               'those','would','could','should','after','before','over','such','each','just',
               'like','through','news','said','says','year','years','new','two','three'}
    def extract_kw(text):
        if not text: return set()
        en_words = {w.lower() for w in re.findall(r'[a-zA-Z]{4,}', text) if w.lower() not in STOP_EN}
        ja_words = set(re.findall(r'[\u30a0-\u30ff]{3,}|[\u4e00-\u9fff]{2,}', text))
        return en_words | ja_words

    nodes, kw_map = [], {}
    for art in arts:
        text = (art["title"] or "") + " " + (art["ai_summary"] or art["summary"] or "")
        kw_map[art["id"]] = extract_kw(text)
        nodes.append({"id":art["id"],"title":art["title"],"category":art["category"] or "other",
                       "source":art["source"],"importance":art["importance_score"] or 0,
                       "relevance":art["relevance_score"] or 0,"url":art["url"],"published":art["published"],
                       "ai_summary":art["ai_summary"] or art["summary"] or "",
                       "feedback":art["feedback"] or "","deep_dive":art["deep_dive"] or "",
                       "speculation":art["speculation"] or ""})

    ids = [a["id"] for a in arts]
    links = []
    for i in range(len(ids)):
        for j in range(i+1, len(ids)):
            shared = kw_map[ids[i]] & kw_map[ids[j]]
            if len(shared) >= min_shared:
                links.append({"source":ids[i],"target":ids[j],"weight":len(shared),"keywords":list(shared)[:5]})
    # 重みの高い上位300本に絞る（描画パフォーマンス確保）
    links.sort(key=lambda x: x["weight"], reverse=True)
    links = links[:300]
    return jsonify({"nodes":nodes,"links":links})

@app.route("/api/graph-cluster")
def api_graph_cluster():
    """ハブ＆サテライト方式のクラスター型ネットワーク。
    axis: relevance|importance (どのスコア軸でハブを選ぶか)
    sort: score|date (得点順 or 最新順)
    top:  3|5|10|15 (ハブ数)
    sat_per_hub: ハブあたりのサテライト最大数 (デフォルト6)
    """
    import math as _math
    import random as _random
    lang = request.args.get("language", get_setting("language","ja"))
    axis = request.args.get("axis", "relevance")
    sort_by = request.args.get("sort", "score")
    top_n = int(request.args.get("top", 15))
    if top_n not in (10, 15, 30): top_n = 15
    sat_per_hub = max(3, min(int(request.args.get("sat_per_hub", 6)), 12))

    score_col = "importance_score" if axis == "importance" else "relevance_score"
    order_clause = "published DESC, fetched_at DESC" if sort_by == "date" else f"{score_col} DESC, fetched_at DESC"

    conn = get_db()
    # ① ハブを取得 (TOP-N)
    hubs_rows = conn.execute(
        f"SELECT id,title,ai_summary,summary,category,source,importance_score,relevance_score,"
        f"url,published,feedback,deep_dive,speculation "
        f"FROM articles WHERE language=? AND ai_summary IS NOT NULL AND ai_summary NOT LIKE '[%' "
        f"ORDER BY {order_clause} LIMIT ?", [lang, top_n]
    ).fetchall()
    if not hubs_rows:
        conn.close()
        return jsonify({"hubs": [], "satellites": [], "links": []})
    hub_ids = [h["id"] for h in hubs_rows]
    placeholders = ",".join(["?"] * len(hub_ids))
    # ② サテライト候補プール (ハブ以外、AI処理済み、上位150件)
    cand_rows = conn.execute(
        f"SELECT id,title,ai_summary,summary,category,source,importance_score,relevance_score,"
        f"url,published,feedback,deep_dive,speculation "
        f"FROM articles WHERE language=? AND ai_summary IS NOT NULL AND ai_summary NOT LIKE '[%' "
        f"AND id NOT IN ({placeholders}) "
        f"ORDER BY combined_score DESC, fetched_at DESC LIMIT 150",
        [lang, *hub_ids]
    ).fetchall()
    conn.close()

    STOP_EN = {'the','and','for','with','this','that','from','have','are','was','were','been',
               'has','had','not','but','what','all','when','your','can','will','more','also',
               'into','than','then','some','its','they','their','about','which','there','these',
               'those','would','could','should','after','before','over','such','each','just',
               'like','through','news','said','says','year','years','new','two','three'}
    def extract_kw(text):
        if not text: return set()
        en = {w.lower() for w in re.findall(r'[a-zA-Z]{4,}', text) if w.lower() not in STOP_EN}
        ja = set(re.findall(r'[゠-ヿ]{3,}|[一-鿿]{2,}', text))
        return en | ja

    def row_to_node(r, kind, rank=None):
        return {
            "id": r["id"], "title": r["title"], "kind": kind,
            "category": r["category"] or "other", "source": r["source"],
            "importance": r["importance_score"] or 0, "relevance": r["relevance_score"] or 0,
            "url": r["url"], "published": r["published"],
            "ai_summary": r["ai_summary"] or r["summary"] or "",
            "feedback": r["feedback"] or "", "deep_dive": r["deep_dive"] or "",
            "speculation": r["speculation"] or "",
            "rank": rank,
        }

    hub_kw = {h["id"]: extract_kw((h["title"] or "") + " " + (h["ai_summary"] or h["summary"] or "")) for h in hubs_rows}
    cand_kw = {c["id"]: extract_kw((c["title"] or "") + " " + (c["ai_summary"] or c["summary"] or "")) for c in cand_rows}

    # ③ 各候補を最も関連の強いハブに割り当て (overlap >= 2)
    assigned = {h["id"]: [] for h in hubs_rows}  # hub_id -> list of (cand_id, overlap)
    sat_links = []  # (hub_id, sat_id, weight)
    for c in cand_rows:
        best_hub = None
        best_overlap = 0
        for h in hubs_rows:
            ov = len(hub_kw[h["id"]] & cand_kw[c["id"]])
            if ov > best_overlap:
                best_overlap = ov
                best_hub = h["id"]
        if best_hub and best_overlap >= 2:
            if len(assigned[best_hub]) < sat_per_hub:
                assigned[best_hub].append((c["id"], best_overlap))
                sat_links.append({"source": best_hub, "target": c["id"], "weight": best_overlap, "type": "hub-sat"})
    # サテライトを実際に出現したものだけに限定
    used_sat_ids = {sid for hid, lst in assigned.items() for (sid, _) in lst}
    cand_by_id = {c["id"]: c for c in cand_rows}
    satellites_out = []
    # ④ 配置: ハブを円周上に等間隔、サテライトはハブ周りに球状散布
    R_HUB = 1.0
    R_SAT_BASE = 0.36
    hubs_out = []
    for i, h in enumerate(hubs_rows):
        a = 2 * _math.pi * i / len(hubs_rows)
        hub_node = row_to_node(h, "hub", rank=i+1)
        hub_node["x"] = R_HUB * _math.cos(a)
        hub_node["y"] = 0.0
        hub_node["z"] = R_HUB * _math.sin(a)
        hubs_out.append(hub_node)
        # サテライト配置 (再現性のため article id でシード)
        rng = _random.Random(h["id"])
        sats = assigned[h["id"]]
        for j, (sid, ov) in enumerate(sats):
            cand = cand_by_id[sid]
            # 球面ランダム配置 (上下方向は控えめ)
            phi = rng.uniform(0, _math.pi)
            theta = rng.uniform(0, 2 * _math.pi)
            r = R_SAT_BASE * (0.55 + rng.random() * 0.5)
            sat_node = row_to_node(cand, "sat")
            sat_node["x"] = hub_node["x"] + r * _math.sin(phi) * _math.cos(theta)
            sat_node["y"] = hub_node["y"] + r * _math.cos(phi) * 0.55
            sat_node["z"] = hub_node["z"] + r * _math.sin(phi) * _math.sin(theta)
            sat_node["hub_id"] = h["id"]
            satellites_out.append(sat_node)

    # ⑤ ハブ間リンク (共通キーワードが3個以上)
    hub_hub_links = []
    for i in range(len(hubs_rows)):
        for j in range(i+1, len(hubs_rows)):
            ov = len(hub_kw[hubs_rows[i]["id"]] & hub_kw[hubs_rows[j]["id"]])
            if ov >= 3:
                hub_hub_links.append({
                    "source": hubs_rows[i]["id"], "target": hubs_rows[j]["id"],
                    "weight": ov, "type": "hub-hub"
                })

    return jsonify({
        "hubs": hubs_out,
        "satellites": satellites_out,
        "links": sat_links + hub_hub_links,
        "axis": axis, "sort": sort_by, "top": top_n,
    })


@app.route("/api/graph-ai", methods=["POST"])
def api_graph_ai():
    data = request.json
    aid, bid = data.get("aid"), data.get("bid")
    ai_type = data.get("type","deepdive")
    force = bool(data.get("force"))
    # crosstopic はキャッシュチェック
    if ai_type == "crosstopic" and aid and bid:
        cache_id = hashlib.md5(("|".join(sorted([aid, bid]))).encode()).hexdigest()[:24]
        if not force:
            conn = get_db()
            cached = conn.execute("SELECT content_md, created_at FROM crosstopic_analyses WHERE id=?", [cache_id]).fetchone()
            conn.close()
            if cached:
                return jsonify({"result": cached["content_md"], "cached": True, "created_at": cached["created_at"]})
    conn = get_db()
    a = conn.execute("SELECT title,ai_summary,summary,language FROM articles WHERE id=?",[aid]).fetchone()
    b = conn.execute("SELECT title,ai_summary,summary FROM articles WHERE id=?",[bid]).fetchone()
    conn.close()
    if not a or not b: return jsonify({"error":"記事が見つかりません"}),404
    lang = a["language"] or "ja"
    ta = a["title"]; tb = b["title"]
    sa = a["ai_summary"] or a["summary"] or ""
    sb = b["ai_summary"] or b["summary"] or ""
    if ai_type == "crosstopic":
        # ハブ間のつながり解説 (3Dネットワークのハブ間リンク用)
        if lang=="ja":
            prompt = (
                "以下は3Dニュースネットワーク上で「つながりがある」と検出された2つのトピック記事です。\n"
                "なぜこの2つが繋がっているのか、表層のキーワード一致を超えた**深い観点**で説明してください。\n\n"
                f"【トピックA】{ta}\n要約: {sa[:500]}\n\n"
                f"【トピックB】{tb}\n要約: {sb[:500]}\n\n"
                "【出力ルール】Markdownのみ。JSON・コードブロック禁止。\n"
                "## 共通する観点\n"
                "(2〜3文で本質的な共通点。業界・技術・地政学・経済原理など、抽象度を上げた視点から)\n\n"
                "## それぞれの位置づけ\n"
                "- A: この大きな流れの中での A の立ち位置 (1〜2文)\n"
                "- B: この大きな流れの中での B の立ち位置 (1〜2文)\n\n"
                "## 統合的な示唆\n"
                "(両方を合わせて読むと何が見えるか。1〜3文。推測表現OK)\n"
            )
        else:
            prompt = (
                "These two topic articles were detected as 'connected' on a news network. Explain the connection at a deeper level, beyond surface keyword overlap.\n\n"
                f"[Topic A] {ta}\nSummary: {sa[:500]}\n\n"
                f"[Topic B] {tb}\nSummary: {sb[:500]}\n\n"
                "Output Markdown only. Sections:\n## Common Perspective\n## Positioning\n- A: ...\n- B: ...\n## Integrated Insight\n"
            )
        result = ollama_generate(prompt, max_retries=2)
        if result and not result.startswith("["):
            content = result.strip()
            content = re.sub(r'^```(?:markdown)?\s*\n?', '', content)
            content = re.sub(r'\n?\s*```\s*$', '', content)
            content = content[:3000]
            cache_id = hashlib.md5(("|".join(sorted([aid, bid]))).encode()).hexdigest()[:24]
            try:
                conn = get_db()
                conn.execute(
                    "INSERT OR REPLACE INTO crosstopic_analyses (id, article_a, article_b, content_md, created_at) VALUES (?,?,?,?,?)",
                    [cache_id, aid, bid, content, datetime.now().isoformat()]
                )
                conn.commit(); conn.close()
            except Exception as ex:
                print(f"[CrossTopic Cache] {ex}")
            return jsonify({"result": content, "cached": False})
        return jsonify({"result": result or "", "cached": False})
    if ai_type == "deepdive":
        if lang=="ja":
            prompt = f"以下の2つのニュース記事がなぜ関連しているかを分析してください。\n背景・共通点・相互の影響を3〜5文で説明してください。\n\n記事A「{ta}」\n要約: {sa[:400]}\n\n記事B「{tb}」\n要約: {sb[:400]}\n\n分析:"
        else:
            prompt = f"Analyze why these two news articles are related. Explain background, commonalities, and mutual impact in 3-5 sentences.\n\nArticle A: {ta}\nSummary: {sa[:400]}\n\nArticle B: {tb}\nSummary: {sb[:400]}\n\nAnalysis:"
    else:
        if lang=="ja":
            prompt = f"以下の2つの関連ニュースから今後の展開を予測してください。\n短期(1-3ヶ月)・中期(3-12ヶ月)・長期(1年+)の各視点で2〜3文ずつ。\n\n記事A「{ta}」\n記事B「{tb}」\n\n予測:"
        else:
            prompt = f"Based on these two related news articles, predict future developments.\nShort-term (1-3 months), Medium-term (3-12 months), Long-term (1+ year), 2-3 sentences each.\n\nArticle A: {ta}\nArticle B: {tb}\n\nPrediction:"
    result = ollama_generate(prompt)
    return jsonify({"result": result})

@app.route("/api/trigger-ai", methods=["POST"])
def api_trigger_ai():
    """未処理の記事に対して AI 要約+スコアリング+Wiki取り込みをキューで実行"""
    trigger_ai_processing()
    return jsonify({"status":"ok","message":"AI処理キューに投入しました"})

@app.route("/api/reset-errors", methods=["POST"])
def api_reset_errors():
    conn = get_db()
    r = conn.execute(
        "UPDATE articles SET ai_summary=NULL, relevance_score=0, importance_score=0, combined_score=0 "
        "WHERE ai_summary LIKE '[%'"
    )
    count = r.rowcount
    conn.commit(); conn.close()
    trigger_ai_processing()
    return jsonify({"reset": count, "message": f"{count}件をリセットしAI処理を再開しました"})

@app.route("/api/chat", methods=["POST"])
def api_chat():
    data = request.json
    message = (data.get("message") or "").strip()
    if not message:
        return jsonify({"error": "メッセージが空です"}), 400
    history  = data.get("history", [])
    language = data.get("language", get_setting("language", "ja"))
    response = ai_chat(message, history, language)
    return jsonify({"response": response})

# ─── LLM Wiki API ──────────────────────────────────────────────
@app.route("/api/wiki/entities")
def api_wiki_entities():
    etype = request.args.get("type","").strip()
    q = request.args.get("q","").strip()
    limit = min(int(request.args.get("limit", 500)), 1000)
    include_archived = request.args.get("include_archived","false") == "true"
    conn = get_db()
    where = []
    params = []
    if etype and etype in ENTITY_TYPES:
        where.append("type=?"); params.append(etype)
    if not include_archived:
        where.append("archived=0")
    if q:
        where.append("(canonical_name LIKE ? OR aliases LIKE ?)")
        params.extend([f"%{q}%", f"%{q}%"])
    wsql = ("WHERE " + " AND ".join(where)) if where else ""
    rows = conn.execute(
        f"SELECT id,type,canonical_name,aliases,summary,mentions_count,importance,updated_at,archived "
        f"FROM wiki_entities {wsql} ORDER BY mentions_count DESC, importance DESC LIMIT ?",
        params + [limit]
    ).fetchall()
    ents = [dict(r) for r in rows]
    # Stats by type
    stats = {}
    for r in conn.execute("SELECT type, COUNT(*) as c FROM wiki_entities WHERE archived=0 GROUP BY type").fetchall():
        stats[r["type"]] = r["c"]
    total = conn.execute("SELECT COUNT(*) as c FROM wiki_entities WHERE archived=0").fetchone()["c"]
    conn.close()
    return jsonify({"entities": ents, "type_counts": stats, "total": total})

@app.route("/api/wiki/entity/<eid>")
def api_wiki_entity(eid):
    conn = get_db()
    e = conn.execute("SELECT * FROM wiki_entities WHERE id=?", [eid]).fetchone()
    if not e:
        conn.close(); return jsonify({"error":"Not found"}), 404
    ent = dict(e)
    try: ent["aliases"] = json.loads(ent["aliases"] or "[]")
    except: ent["aliases"] = []
    # 関連記事 (新しい順)
    arts = conn.execute(
        "SELECT a.id,a.title,a.url,a.source,a.category,a.published,a.ai_summary,a.summary,a.importance_score "
        "FROM wiki_entity_articles wea JOIN articles a ON a.id=wea.article_id "
        "WHERE wea.entity_id=? ORDER BY a.published DESC, a.fetched_at DESC LIMIT 50",
        [eid]
    ).fetchall()
    articles = [dict(a) for a in arts]
    # 双方向リンク (このエンティティから・このエンティティへ)
    rel_rows = conn.execute(
        "SELECT DISTINCT w.id,w.type,w.canonical_name,w.mentions_count FROM wiki_links l "
        "JOIN wiki_entities w ON w.id=l.to_entity WHERE l.from_entity=? AND w.archived=0 "
        "ORDER BY w.mentions_count DESC LIMIT 50", [eid]
    ).fetchall()
    related = [dict(r) for r in rel_rows]
    # バックリンク (このエンティティへ向かうリンク)
    back_rows = conn.execute(
        "SELECT DISTINCT w.id,w.type,w.canonical_name,w.mentions_count FROM wiki_links l "
        "JOIN wiki_entities w ON w.id=l.from_entity WHERE l.to_entity=? AND w.archived=0 "
        "ORDER BY w.mentions_count DESC LIMIT 50", [eid]
    ).fetchall()
    backlinks = [dict(r) for r in back_rows]
    conn.close()
    ent["articles"] = articles
    ent["related"] = related
    ent["backlinks"] = backlinks
    return jsonify(ent)

@app.route("/api/briefing/today")
def api_briefing_today():
    try:
        result = generate_daily_briefing()
        # 関連記事/エンティティの詳細を結合
        conn = get_db()
        try:
            art_ids = json.loads(result.get("article_ids") or "[]")
            ent_ids = json.loads(result.get("entity_ids") or "[]")
            articles = []
            if art_ids:
                ph = ",".join(["?"]*len(art_ids))
                rows = conn.execute(
                    f"SELECT id,title,source,category,url,importance_score,relevance_score,published "
                    f"FROM articles WHERE id IN ({ph})", art_ids
                ).fetchall()
                # 順序を保つ
                by_id = {r["id"]: dict(r) for r in rows}
                articles = [by_id[i] for i in art_ids if i in by_id]
            entities = []
            if ent_ids:
                ph2 = ",".join(["?"]*len(ent_ids))
                rows = conn.execute(
                    f"SELECT id,canonical_name,type,mentions_count,summary "
                    f"FROM wiki_entities WHERE id IN ({ph2})", ent_ids
                ).fetchall()
                by_id = {r["id"]: dict(r) for r in rows}
                entities = [by_id[i] for i in ent_ids if i in by_id]
        finally:
            conn.close()
        result["articles"] = articles
        result["entities"] = entities
        return jsonify({"status": "ok", **result})
    except Exception as e:
        print(f"[Briefing Error] {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/briefing/generate", methods=["POST"])
def api_briefing_generate():
    force = request.args.get("force", "0") == "1"
    try:
        result = generate_daily_briefing(force=force)
        return jsonify({"status": "ok", **result})
    except Exception as e:
        print(f"[Briefing Error] {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/wiki/entity/<eid>/web-fetch", methods=["POST"])
def api_wiki_entity_web_fetch(eid):
    """エンティティ名でWikipediaを検索し、要約を取得して保存する。
    ?force=1 で再取得 (上書き)。"""
    force = request.args.get("force", "0") == "1"
    try:
        res = wiki_fetch_web_context(eid, force=force)
        if res.get("not_found"):
            return jsonify({"status": "not_found", "message": "Wikipediaで該当する記事が見つかりませんでした"}), 200
        return jsonify({"status": "ok", **res})
    except ValueError as ve:
        return jsonify({"status": "error", "message": str(ve)}), 400
    except Exception as e:
        print(f"[WebFetch Error] {eid}: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/wiki/entity/<eid>/generate", methods=["POST"])
def api_wiki_entity_generate(eid):
    """関連記事を元にエンティティの概要+本文をLLMで生成する (同期実行)。
    ?force=1 で既存content_mdを上書きする。"""
    force = request.args.get("force", "0") == "1"
    try:
        res = wiki_generate_entity_page(eid, force=force)
        return jsonify({"status": "ok", **res})
    except ValueError as ve:
        return jsonify({"status": "error", "message": str(ve)}), 400
    except Exception as e:
        print(f"[WikiGenerate Error] {eid}: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/api/wiki/search")
def api_wiki_search():
    q = (request.args.get("q","") or "").strip()
    limit = min(int(request.args.get("limit", 30)), 100)
    if not q:
        return jsonify({"results": []})
    conn = get_db()
    results = []
    try:
        # FTS5 search
        safe_q = q.replace('"','')
        rows = conn.execute(
            "SELECT w.id,w.type,w.canonical_name,w.summary,w.mentions_count "
            "FROM wiki_fts f JOIN wiki_entities w ON w.id=f.entity_id "
            "WHERE wiki_fts MATCH ? AND w.archived=0 "
            "ORDER BY w.mentions_count DESC LIMIT ?",
            [f'"{safe_q}"*', limit]
        ).fetchall()
        results = [dict(r) for r in rows]
    except Exception as e:
        print(f"[WikiSearch FTS Error] {e}")
    # Fallback: LIKE search
    if not results:
        like = f"%{q}%"
        rows = conn.execute(
            "SELECT id,type,canonical_name,summary,mentions_count FROM wiki_entities "
            "WHERE archived=0 AND (canonical_name LIKE ? OR aliases LIKE ? OR summary LIKE ?) "
            "ORDER BY mentions_count DESC LIMIT ?",
            [like, like, like, limit]
        ).fetchall()
        results = [dict(r) for r in rows]
    conn.close()
    return jsonify({"results": results, "query": q})

@app.route("/api/wiki/stats")
def api_wiki_stats():
    conn = get_db()
    total = conn.execute("SELECT COUNT(*) as c FROM wiki_entities WHERE archived=0").fetchone()["c"]
    archived = conn.execute("SELECT COUNT(*) as c FROM wiki_entities WHERE archived=1").fetchone()["c"]
    links = conn.execute("SELECT COUNT(*) as c FROM wiki_links").fetchone()["c"]
    processed = conn.execute("SELECT COUNT(*) as c FROM articles_wiki_processed").fetchone()["c"]
    # Wiki未取り込み (AI要約済みだが Wiki にまだ入っていない)
    pending = conn.execute(
        "SELECT COUNT(*) as c FROM articles a WHERE a.ai_summary IS NOT NULL AND a.ai_summary NOT LIKE '[%' "
        "AND NOT EXISTS (SELECT 1 FROM articles_wiki_processed p WHERE p.article_id=a.id)"
    ).fetchone()["c"]
    # AI未処理 (AI要約が NULL、またはエラー文字列が保存されている)
    unprocessed = conn.execute(
        "SELECT COUNT(*) as c FROM articles WHERE ai_summary IS NULL OR ai_summary LIKE '[%'"
    ).fetchone()["c"]
    by_type = {r["type"]: r["c"] for r in conn.execute(
        "SELECT type, COUNT(*) as c FROM wiki_entities WHERE archived=0 GROUP BY type").fetchall()}
    conn.close()
    return jsonify({
        "total": total, "archived": archived, "links": links,
        "processed_articles": processed, "pending_articles": pending,
        "unprocessed_articles": unprocessed,
        "by_type": by_type
    })

@app.route("/api/wiki/backfill-async", methods=["POST"])
def api_wiki_backfill_async():
    """バックフィルをキューに投入して即座に返す (フロントはポーリングで進捗確認)"""
    trigger_wiki_backfill()
    return jsonify({"status": "ok", "message": "Wiki取り込みを開始しました", "running": wiki_backfill_status["running"]})

@app.route("/api/wiki/backfill", methods=["POST"])
def api_wiki_backfill():
    """AI要約済みだがまだWiki取り込みされていない記事をバッチ処理する。"""
    limit = min(int(request.json.get("limit", 20) if request.is_json else 20), 100)
    conn = get_db()
    rows = conn.execute(
        "SELECT a.id FROM articles a WHERE a.ai_summary IS NOT NULL AND a.ai_summary NOT LIKE '[%' "
        "AND NOT EXISTS (SELECT 1 FROM articles_wiki_processed p WHERE p.article_id=a.id) "
        "ORDER BY a.combined_score DESC, a.fetched_at DESC LIMIT ?", [limit]
    ).fetchall()
    conn.close()
    aids = [r["id"] for r in rows]
    total_entities = 0
    for aid in aids:
        try:
            total_entities += wiki_ingest_article(aid)
        except Exception as e:
            print(f"[WikiBackfill] {aid}: {e}")
    try:
        wiki_soft_archive_if_needed(int(get_setting("wiki_max_entities","800")))
    except Exception as e:
        print(f"[WikiArchive] {e}")
    return jsonify({"processed": len(aids), "entities_added": total_entities,
                    "message": f"{len(aids)}記事を処理、{total_entities}エンティティを反映"})

@app.route("/api/wiki/graph")
def api_wiki_graph():
    """エンティティ層のグラフデータ (ノード=エンティティ、エッジ=共起リンク)"""
    limit = min(int(request.args.get("limit", 200)), 500)
    etype = request.args.get("type","").strip()
    conn = get_db()
    where = ["archived=0"]
    params = []
    if etype and etype in ENTITY_TYPES:
        where.append("type=?"); params.append(etype)
    rows = conn.execute(
        f"SELECT id,type,canonical_name,summary,mentions_count,importance "
        f"FROM wiki_entities WHERE {' AND '.join(where)} "
        f"ORDER BY mentions_count DESC, importance DESC LIMIT ?", params + [limit]
    ).fetchall()
    nodes = [dict(r) for r in rows]
    ids = {n["id"] for n in nodes}
    links = []
    if ids:
        placeholders = ",".join(["?"]*len(ids))
        id_list = list(ids)
        link_rows = conn.execute(
            f"SELECT from_entity, to_entity FROM wiki_links "
            f"WHERE from_entity IN ({placeholders}) AND to_entity IN ({placeholders})",
            id_list + id_list
        ).fetchall()
        seen = set()
        for l in link_rows:
            pair = tuple(sorted([l["from_entity"], l["to_entity"]]))
            if pair in seen: continue
            seen.add(pair)
            links.append({"source": pair[0], "target": pair[1]})
    conn.close()
    return jsonify({"nodes": nodes, "links": links})

if __name__=="__main__":
    print("""
 ╔═══════════════════════════════════════════════════════╗
 ║  AI News Curator v4 — カテゴリ・ソース追加対応         ║
 ╠═══════════════════════════════════════════════════════╣
 ║  http://localhost:5001                               ║
 ║  Ollama: http://localhost:11434 (共有)                ║
 ╚═══════════════════════════════════════════════════════╝
""")
    import os as _os
    _port = int(_os.environ.get("PORT", 5001))
    # このPCの中だけで待ち受ける（2026-10-19 社長指示「社内ネットワークからは覗けないように」）。
    # 携帯からは Tailscale Serve の https://he-0754.tail58c80d.ts.net:8446 で開く（127.0.0.1:5001 への橋渡し。0.0.0.0 に戻さない）
    app.run(host="127.0.0.1",port=_port,debug=False,use_reloader=False)
