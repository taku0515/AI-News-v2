"""ドキュメント → エンティティ抽出 → DB 取り込み

ファイル単位で LLM にドキュメント全体 (または抜粋) を渡し、エンティティを抽出する。
"""
import json
import re
import hashlib
from datetime import datetime
from typing import List, Optional

from .prompts import extract_entities_prompt, ENTITY_TYPES_JA, ENTITY_TYPES_EN_MAP


# ──────────────────────────────────────────
# ユーティリティ
# ──────────────────────────────────────────
def _normalize_name(s: str) -> str:
    return re.sub(r'\s+', ' ', (s or '').strip().lower())


def entity_id_of(type_label: str, canonical_name: str) -> str:
    """エンティティID生成 (タイプ + 正規化名 のハッシュ)"""
    return hashlib.md5(f"{type_label}:{_normalize_name(canonical_name)}".encode()).hexdigest()[:16]


def _refresh_fts(conn, eid: str):
    conn.execute("DELETE FROM wiki_fts WHERE entity_id=?", [eid])
    row = conn.execute(
        "SELECT id, canonical_name, aliases, content_md, summary FROM wiki_entities WHERE id=?", [eid]
    ).fetchone()
    if row:
        conn.execute(
            "INSERT INTO wiki_fts (entity_id, canonical_name, aliases, content_md, summary) VALUES (?,?,?,?,?)",
            [row["id"], row["canonical_name"], row["aliases"] or "", row["content_md"] or "", row["summary"] or ""]
        )


def _extract_wiki_links(content_md: str) -> List[str]:
    """content_md 中の [[名前]] / [[名前|表示]] を抽出"""
    if not content_md:
        return []
    return [m.group(1).split('|')[0].strip() for m in re.finditer(r'\[\[([^\]\n]+)\]\]', content_md)]


# ──────────────────────────────────────────
# LLM抽出本体
# ──────────────────────────────────────────
def call_extract(llm, doc_title: str, doc_excerpt: str, language: str = "ja") -> List[dict]:
    """LLM を呼んで [{name,type,role}, ...] を返す。失敗時は空リスト。"""
    prompt = extract_entities_prompt(doc_title, doc_excerpt, language)
    result = llm.generate(prompt, max_retries=1)
    if not result or result.startswith("["):
        return []
    try:
        m = re.search(r'\{[\s\S]*\}', result)
        if not m:
            return []
        data = json.loads(m.group())
        cleaned = []
        for e in data.get("entities", []) or []:
            if not isinstance(e, dict):
                continue
            name = (e.get("name") or "").strip()
            etype = (e.get("type") or "").strip()
            if etype in ENTITY_TYPES_EN_MAP:
                etype = ENTITY_TYPES_EN_MAP[etype]
            if not name or len(name) > 80 or etype not in ENTITY_TYPES_JA:
                continue
            cleaned.append({
                "name": name,
                "type": etype,
                "role": (e.get("role") or "")[:250]
            })
        return cleaned[:12]
    except Exception as ex:
        print(f"[wiki/extract] JSON parse error: {ex}: {result[:200]}")
        return []


# ──────────────────────────────────────────
# ドキュメント取り込みメイン
# ──────────────────────────────────────────
def ingest_document(conn, llm, doc_adapter, document_id: str, language: str = "ja", *, force: bool = False) -> int:
    """指定ドキュメントを取り込み、抽出したエンティティ数を返す。

    重複呼び出しは安全 (docs_wiki_processed でブロック)、force=True でスキップ無効化。
    """
    if not force:
        row = conn.execute("SELECT 1 FROM docs_wiki_processed WHERE document_id=?", [document_id]).fetchone()
        if row:
            return 0
    meta = doc_adapter.get_meta(document_id)
    if not meta:
        conn.execute("INSERT OR REPLACE INTO docs_wiki_processed (document_id, processed_at, status) VALUES (?,?, 'skipped')",
                     [document_id, datetime.now().isoformat()])
        conn.commit()
        return 0
    excerpt = doc_adapter.get_excerpt(document_id, max_chars=1500)
    if not excerpt or len(excerpt.strip()) < 30:
        conn.execute("INSERT OR REPLACE INTO docs_wiki_processed (document_id, processed_at, status) VALUES (?,?, 'skipped')",
                     [document_id, datetime.now().isoformat()])
        conn.commit()
        return 0

    try:
        entities = call_extract(llm, meta.title, excerpt, meta.language or language)
    except Exception as e:
        print(f"[wiki/extract] failed for {document_id}: {e}")
        conn.execute("INSERT OR REPLACE INTO docs_wiki_processed (document_id, processed_at, status) VALUES (?,?, 'failed')",
                     [document_id, datetime.now().isoformat()])
        conn.commit()
        return 0

    now = datetime.now().isoformat()
    upserted_ids = []
    for ent in entities:
        eid = entity_id_of(ent["type"], ent["name"])
        existing = conn.execute("SELECT id, aliases, importance, mentions_count FROM wiki_entities WHERE id=?", [eid]).fetchone()
        if existing:
            aliases = json.loads(existing["aliases"] or "[]")
            if ent["name"] not in aliases:
                aliases.append(ent["name"])
                aliases = list(dict.fromkeys(aliases))[:10]
            # mentions_count を増やす、importance も再計算 (後段の feedback.py で総合計算)
            conn.execute(
                "UPDATE wiki_entities SET mentions_count=mentions_count+1, updated_at=?, aliases=? WHERE id=?",
                [now, json.dumps(aliases, ensure_ascii=False), eid]
            )
        else:
            conn.execute(
                "INSERT INTO wiki_entities (id, type, canonical_name, aliases, summary, language, mentions_count, importance, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,1,?,?,?)",
                [eid, ent["type"], ent["name"], json.dumps([ent["name"]], ensure_ascii=False),
                 ent["role"][:200], meta.language or language, 10.0, now, now]
            )
        conn.execute(
            "INSERT OR IGNORE INTO wiki_entity_documents (entity_id, document_id, mention_count, added_at) VALUES (?,?,1,?)",
            [eid, document_id, now]
        )
        upserted_ids.append(eid)
        _refresh_fts(conn, eid)

    # ドキュメント内で抽出されたエンティティ間に共起リンクを張る
    for i in range(len(upserted_ids)):
        for j in range(i+1, len(upserted_ids)):
            conn.execute(
                "INSERT OR IGNORE INTO wiki_links (from_entity, to_entity, anchor_text) VALUES (?,?,?)",
                [upserted_ids[i], upserted_ids[j], "共起"]
            )
            conn.execute(
                "INSERT OR IGNORE INTO wiki_links (from_entity, to_entity, anchor_text) VALUES (?,?,?)",
                [upserted_ids[j], upserted_ids[i], "共起"]
            )

    conn.execute("INSERT OR REPLACE INTO docs_wiki_processed (document_id, processed_at, status) VALUES (?,?, 'ok')",
                 [document_id, now])
    conn.execute("INSERT INTO wiki_log (ts, op, entity_id, detail) VALUES (?,'ingest',?,?)",
                 [now, None, f"doc={document_id} extracted={len(upserted_ids)}"])
    conn.commit()
    return len(upserted_ids)


def soft_archive_if_needed(conn, max_entities: int = 2000) -> int:
    """エンティティが上限超過時、重要度・mentions の低い順に archived=1。"""
    total = conn.execute("SELECT COUNT(*) as c FROM wiki_entities WHERE archived=0").fetchone()["c"]
    if total <= max_entities:
        return 0
    excess = total - max_entities
    rows = conn.execute(
        "SELECT id FROM wiki_entities WHERE archived=0 "
        "ORDER BY importance ASC, mentions_count ASC, view_count ASC, updated_at ASC LIMIT ?", [excess]
    ).fetchall()
    for r in rows:
        conn.execute("UPDATE wiki_entities SET archived=1 WHERE id=?", [r["id"]])
    conn.commit()
    return len(rows)
