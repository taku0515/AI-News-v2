"""日次の Wiki 更新ダイジェスト

「昨日 (or 指定日) に追加・更新されたエンティティ」を LLM がまとめる。
社内ナレッジ管理者向けの「昨日何が増えた?」レポート。
"""
import json
import re
import time
import sqlite3
from datetime import datetime, timedelta

from .prompts import daily_digest_prompt


def generate_daily_digest(conn, llm, date_str: str = None, *, force: bool = False, language: str = "ja"):
    """指定日 (YYYY-MM-DD) のダイジェストを生成。force=False で既存返却。"""
    if not date_str:
        date_str = datetime.now().strftime("%Y-%m-%d")

    if not force:
        existing = conn.execute("SELECT * FROM wiki_daily_digest WHERE date=?", [date_str]).fetchone()
        if existing:
            d = dict(existing)
            d["cached"] = True
            return d

    # 対象期間 (date_str の前後 24h 含む安全幅)
    base_dt = datetime.strptime(date_str, "%Y-%m-%d")
    start = (base_dt - timedelta(days=1)).isoformat()
    end = (base_dt + timedelta(days=1)).isoformat()

    # 新規追加されたエンティティ (created_at が範囲内)
    new_rows = conn.execute(
        "SELECT id, type, canonical_name, summary, mentions_count "
        "FROM wiki_entities WHERE archived=0 AND created_at >= ? AND created_at < ? "
        "ORDER BY importance DESC, mentions_count DESC LIMIT 10",
        [start, end]
    ).fetchall()

    # 更新されたエンティティ (updated_at が範囲内かつ created_at は範囲外)
    upd_rows = conn.execute(
        "SELECT id, type, canonical_name, summary, mentions_count "
        "FROM wiki_entities WHERE archived=0 AND updated_at >= ? AND updated_at < ? "
        "AND (created_at < ? OR created_at IS NULL) "
        "ORDER BY importance DESC, mentions_count DESC LIMIT 10",
        [start, end, start]
    ).fetchall()

    if not new_rows and not upd_rows:
        # フォールバック: 直近の人気エンティティ TOP10
        new_rows = conn.execute(
            "SELECT id, type, canonical_name, summary, mentions_count "
            "FROM wiki_entities WHERE archived=0 "
            "ORDER BY updated_at DESC LIMIT 10"
        ).fetchall()

    if not new_rows and not upd_rows:
        return {"date": date_str, "content_md": "本日の更新はありません。", "entity_ids": "[]",
                "created_at": datetime.now().isoformat(), "metadata": "{}", "cached": False}

    # LLM プロンプト用ブロック
    entity_block = "## 新規追加\n"
    for e in new_rows:
        sm = (e["summary"] or "")[:120]
        entity_block += f"- {e['canonical_name']} ({e['type']}, 言及{e['mentions_count']}): {sm}\n"
    entity_block += "\n## 更新\n"
    for e in upd_rows:
        sm = (e["summary"] or "")[:120]
        entity_block += f"- {e['canonical_name']} ({e['type']}, 言及{e['mentions_count']}): {sm}\n"

    prompt = daily_digest_prompt(date_str, entity_block, language)
    result = llm.generate(prompt, max_retries=2)
    if not result or result.startswith("["):
        raise RuntimeError(result or "LLM応答なし")

    content = result.strip()
    content = re.sub(r'^```(?:markdown)?\s*\n?', '', content)
    content = re.sub(r'\n?\s*```\s*$', '', content)
    content = content[:6000]

    entity_ids_json = json.dumps([r["id"] for r in new_rows] + [r["id"] for r in upd_rows])
    metadata_json = json.dumps({"new_count": len(new_rows), "updated_count": len(upd_rows)})
    now = datetime.now().isoformat()

    last_err = None
    for attempt in range(4):
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT OR REPLACE INTO wiki_daily_digest (date, content_md, entity_ids, created_at, metadata) "
                "VALUES (?, ?, ?, ?, ?)",
                [date_str, content, entity_ids_json, now, metadata_json]
            )
            conn.commit()
            break
        except sqlite3.OperationalError as oe:
            last_err = oe
            if "locked" in str(oe).lower() and attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    return {"date": date_str, "content_md": content, "entity_ids": entity_ids_json,
            "created_at": now, "metadata": metadata_json, "cached": False}
