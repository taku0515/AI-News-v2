"""RAG (ChromaDB) との連携ヘルパー

Wiki ページが生成・更新された際、自動で RAG コレクションに投入する。
これにより通常のチャット検索でも Wiki ページがヒットするようになる。
"""
from datetime import datetime


def upsert_to_rag(conn, rag_adapter, entity_id: str):
    """エンティティの最新ページ内容を RAG に投入。"""
    if not rag_adapter:
        return
    e = conn.execute("SELECT * FROM wiki_entities WHERE id=?", [entity_id]).fetchone()
    if not e or not (e["content_md"] or e["summary"] or "").strip():
        return

    # Wiki ページ全文を組み立て (RAG検索ヒット時の文脈として優秀になるよう構造化)
    parts = [
        f"# {e['canonical_name']} ({e['type']})",
        "",
        e["summary"] or "",
        "",
    ]
    if e["content_md"]:
        parts.append(e["content_md"])
    if e["web_context"]:
        parts.append("\n## Wikipedia\n")
        parts.append(e["web_context"][:1500])
    content = "\n".join(parts).strip()

    metadata = {
        "source_type": "wiki",
        "entity_id": entity_id,
        "entity_type": e["type"],
        "canonical_name": e["canonical_name"],
        "mentions_count": e["mentions_count"] or 0,
        "importance": e["importance"] or 0,
        "updated_at": e["updated_at"] or "",
    }
    try:
        rag_adapter.upsert_wiki_page(
            entity_id=entity_id,
            title=f"{e['canonical_name']} ({e['type']})",
            content=content,
            metadata=metadata,
        )
        conn.execute("INSERT INTO wiki_log (ts, op, entity_id, detail) VALUES (?,'rag-upsert',?,?)",
                     [datetime.now().isoformat(), entity_id, f"chars={len(content)}"])
        conn.commit()
    except Exception as ex:
        print(f"[wiki/rag] upsert failed for {entity_id}: {ex}")


def remove_from_rag(conn, rag_adapter, entity_id: str):
    """エンティティが archived 化・削除された時の RAG 側除去。"""
    if not rag_adapter:
        return
    try:
        rag_adapter.remove_wiki_page(entity_id)
        conn.execute("INSERT INTO wiki_log (ts, op, entity_id, detail) VALUES (?,'rag-remove',?,'')",
                     [datetime.now().isoformat(), entity_id])
        conn.commit()
    except Exception as ex:
        print(f"[wiki/rag] remove failed for {entity_id}: {ex}")
