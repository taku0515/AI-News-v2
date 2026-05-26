"""FTS5 全文検索"""
import re


def search(conn, query: str, limit: int = 30):
    """エンティティを FTS5 で検索。canonical_name / aliases / summary / content_md を対象。"""
    q = (query or "").strip()
    if not q:
        return []
    # FTS5 のクエリ文字列をエスケープ
    safe = re.sub(r'[\'"^$()*+?\[\]{}|\\]', ' ', q)
    safe = ' '.join(t for t in safe.split() if t)
    if not safe:
        return []
    try:
        rows = conn.execute(
            "SELECT wf.entity_id as eid, we.canonical_name, we.type, we.summary, we.mentions_count, we.importance "
            "FROM wiki_fts wf "
            "JOIN wiki_entities we ON we.id = wf.entity_id "
            "WHERE wiki_fts MATCH ? AND we.archived = 0 "
            "ORDER BY we.importance DESC, rank LIMIT ?",
            [safe, limit]
        ).fetchall()
        return [dict(r) for r in rows]
    except Exception as e:
        print(f"[wiki/search] {e}")
        # フォールバック: LIKE 検索
        like = f"%{q}%"
        rows = conn.execute(
            "SELECT id as eid, canonical_name, type, summary, mentions_count, importance "
            "FROM wiki_entities WHERE archived=0 AND (canonical_name LIKE ? OR aliases LIKE ? OR summary LIKE ?) "
            "ORDER BY importance DESC LIMIT ?",
            [like, like, like, limit]
        ).fetchall()
        return [dict(r) for r in rows]
