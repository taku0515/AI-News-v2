"""今後の予想生成 (オプション機能)

法律・医療向けでは推奨 OFF。enable_predictions=True の場合のみ動作。
"""
import re
import time
import sqlite3
from datetime import datetime

from .prompts import predictions_prompt


def generate_predictions(conn, llm, doc_adapter, entity_id: str, language: str = "ja") -> str:
    """既知情報から「今後の予想」を生成。Markdown を返す。失敗時は空文字。"""
    e = conn.execute("SELECT * FROM wiki_entities WHERE id=?", [entity_id]).fetchone()
    if not e:
        return ""
    summary = e["summary"] or ""
    content_md = e["content_md"] or ""
    if not summary and not content_md:
        return ""

    # 関連ドキュメント (短く)
    doc_rows = conn.execute(
        "SELECT document_id FROM wiki_entity_documents WHERE entity_id=? ORDER BY mention_count DESC LIMIT 6",
        [entity_id]
    ).fetchall()
    doc_block = ""
    for i, r in enumerate(doc_rows, 1):
        meta = doc_adapter.get_meta(r["document_id"])
        if not meta:
            continue
        ex = doc_adapter.get_excerpt(r["document_id"], max_chars=400)
        doc_block += f"[ドキュメント{i}] {meta.title}\n  {ex}\n\n"

    prompt = predictions_prompt(e["canonical_name"], e["type"], summary, content_md, doc_block, language)
    try:
        result = llm.generate(prompt, max_retries=2)
        if not result or result.startswith("["):
            return ""
        text = result.strip()
        text = re.sub(r'^```(?:markdown)?\s*\n?', '', text)
        text = re.sub(r'\n?\s*```\s*$', '', text)
        text = text[:2000]
    except Exception as ex:
        print(f"[wiki/predictions] {entity_id}: {ex}")
        return ""

    # 保存
    now = datetime.now().isoformat()
    last_err = None
    for attempt in range(4):
        try:
            conn.execute(
                "UPDATE wiki_entities SET predictions=?, updated_at=? WHERE id=?",
                [text, now, entity_id]
            )
            conn.commit()
            break
        except sqlite3.OperationalError as oe:
            last_err = oe
            if "locked" in str(oe).lower() and attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    return text
