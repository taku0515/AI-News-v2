"""エンティティページ生成

複数の関連ドキュメントを集約し、LLM で要約 (summary) と詳細 (content_md) を生成。
[[エンティティ名]] 表記の双方向リンクも自動構築。
"""
import json
import re
import time
import sqlite3
from datetime import datetime

from .prompts import generate_page_prompt
from .entity_extract import _refresh_fts, _extract_wiki_links, entity_id_of


# ──────────────────────────────────────────
# LLM 応答パーサー (寛容に解析)
# ──────────────────────────────────────────
def _parse_response(result: str):
    """LLM 応答から summary と content_md を抽出。JSON 不完全/生 Markdown にも対応。"""
    text = (result or "").strip()
    text = re.sub(r'^```(?:json|markdown)?\s*\n?', '', text)
    text = re.sub(r'\n?\s*```\s*$', '', text)
    summary_out, content_md_out = "", ""

    # 厳密 JSON
    m = re.search(r'\{[\s\S]*\}', text)
    if m:
        try:
            data = json.loads(m.group())
            summary_out = (data.get("summary") or "").strip()
            content_md_out = (data.get("content_md") or "").strip()
            if '\\n' in summary_out:
                summary_out = summary_out.replace('\\n', '\n')
            if '\\n' in content_md_out:
                content_md_out = content_md_out.replace('\\n', '\n')
        except Exception:
            pass

    # 寛容抽出
    if not summary_out:
        m_sum = re.search(r'"summary"\s*:\s*"((?:[^"\\]|\\.)*)"', text)
        if m_sum:
            summary_out = m_sum.group(1).replace('\\n', '\n').replace('\\"', '"').strip()
    if not content_md_out:
        m_md = re.search(r'"content_md"\s*:\s*"(.*)', text, re.DOTALL)
        if m_md:
            raw = m_md.group(1)
            raw = re.sub(r'"\s*\}?\s*$', '', raw.rstrip())
            raw = raw.replace('\\n', '\n').replace('\\"', '"').replace('\\\\', '\\')
            content_md_out = raw.strip()

    # プレーン Markdown フォールバック
    if not content_md_out and not summary_out:
        cleaned = re.sub(r'^\s*\{\s*"[^"]+"\s*:\s*"?', '', text)
        cleaned = re.sub(r'"\s*\}\s*$', '', cleaned)
        content_md_out = cleaned.strip()

    # summary 自動生成
    if not summary_out and content_md_out:
        body = re.sub(r'^#+\s.*$', '', content_md_out, flags=re.MULTILINE).strip()
        first = re.split(r'(?<=[。．.!?！？])\s+', body)[:3]
        summary_out = "".join(first)[:250]

    return summary_out, content_md_out


# ──────────────────────────────────────────
# [[wiki link]] → wiki_links テーブルへの登録
# ──────────────────────────────────────────
def _index_wiki_links(conn, source_eid: str, content_md: str):
    """content_md 中の [[名前]] を解析して wiki_links テーブルに登録。
    対象エンティティが存在する場合のみリンク作成 (missing リンクは UI 側で別表示)。
    """
    targets = _extract_wiki_links(content_md)
    if not targets:
        return
    # 既存の生成系リンクのみ消す (anchor='generated')
    conn.execute("DELETE FROM wiki_links WHERE from_entity=? AND anchor_text='generated'", [source_eid])
    for name in targets:
        # まず canonical_name 完全一致を探す (任意のタイプ)
        row = conn.execute("SELECT id FROM wiki_entities WHERE canonical_name=? AND archived=0 LIMIT 1", [name]).fetchone()
        if not row:
            # alias 検索 (簡易)
            row = conn.execute("SELECT id FROM wiki_entities WHERE aliases LIKE ? AND archived=0 LIMIT 1",
                               [f'%"{name}"%']).fetchone()
        if row and row["id"] != source_eid:
            conn.execute(
                "INSERT OR IGNORE INTO wiki_links (from_entity, to_entity, anchor_text) VALUES (?,?,?)",
                [source_eid, row["id"], "generated"]
            )


# ──────────────────────────────────────────
# メイン: エンティティページ生成
# ──────────────────────────────────────────
def generate_entity_page(conn, llm, doc_adapter, entity_id: str, *, force: bool = False, language: str = "ja"):
    """関連ドキュメントを集約して、エンティティの summary と content_md を生成・保存。
    既に content_md がありかつ force=False なら既存値を返す。
    """
    e = conn.execute("SELECT * FROM wiki_entities WHERE id=?", [entity_id]).fetchone()
    if not e:
        raise ValueError(f"entity not found: {entity_id}")
    if not force and (e["content_md"] or "").strip():
        return {"summary": e["summary"] or "", "content_md": e["content_md"] or "", "cached": True}

    # 関連ドキュメント (最大10件)
    doc_rows = conn.execute(
        "SELECT document_id FROM wiki_entity_documents WHERE entity_id=? ORDER BY mention_count DESC LIMIT 10",
        [entity_id]
    ).fetchall()
    if not doc_rows:
        raise ValueError("関連ドキュメントが0件のため生成できません")

    ent_name = e["canonical_name"]
    ent_type = e["type"]
    lang = e["language"] or language

    # ドキュメント本文を結合
    doc_block = ""
    used_count = 0
    for i, r in enumerate(doc_rows, 1):
        meta = doc_adapter.get_meta(r["document_id"])
        if not meta:
            continue
        excerpt = doc_adapter.get_excerpt(r["document_id"], max_chars=800)
        if not excerpt.strip():
            continue
        used_count += 1
        doc_block += f"[ドキュメント{used_count}] ({meta.file_type}) {meta.title}\n  {excerpt}\n\n"
        if used_count >= 10:
            break

    if used_count == 0:
        raise ValueError("関連ドキュメントの本文取得に失敗しました")

    # LLM 呼び出し
    prompt = generate_page_prompt(ent_name, ent_type, doc_block, used_count, lang)
    result = llm.generate(prompt, max_retries=2)
    if not result or result.startswith("["):
        raise RuntimeError(result or "LLM応答なし")

    summary_out, content_md_out = _parse_response(result)
    if not summary_out and not content_md_out:
        raise RuntimeError("LLM応答の解析に失敗しました")

    summary_out = summary_out[:400]
    content_md_out = content_md_out[:4000]
    now = datetime.now().isoformat()

    # 書き込み (リトライ付き)
    last_err = None
    for attempt in range(4):
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE wiki_entities SET summary=?, content_md=?, updated_at=? WHERE id=?",
                [summary_out, content_md_out, now, entity_id]
            )
            _refresh_fts(conn, entity_id)
            _index_wiki_links(conn, entity_id, content_md_out)
            conn.execute(
                "INSERT INTO wiki_log (ts, op, entity_id, detail) VALUES (?,'generate',?,?)",
                [now, entity_id, f"summary={len(summary_out)}ch content_md={len(content_md_out)}ch"]
            )
            conn.commit()
            break
        except sqlite3.OperationalError as oe:
            last_err = oe
            if "locked" in str(oe).lower() and attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    else:
        raise last_err or RuntimeError("DB書き込みに失敗")

    return {"summary": summary_out, "content_md": content_md_out, "cached": False}
