"""Wikipedia API による外部情報取得

社内文書だけでは説明不足な固有名詞 (一般的な企業名・技術用語等) を補完するため、
Wikipedia REST API から要約を自動取得する。
"""
import time
import sqlite3
from datetime import datetime
import requests


def wikipedia_lookup(name: str, lang: str = "ja", timeout: int = 8):
    """Wikipedia で名前検索 → トップ候補の要約を取得。失敗時 None。"""
    if not name or not name.strip():
        return None
    headers = {"User-Agent": "wiki_module/1.0 (internal RAG enrichment)"}
    base = f"https://{lang}.wikipedia.org"
    try:
        # ① OpenSearch でトップ候補
        r = requests.get(f"{base}/w/api.php", params={
            "action": "opensearch", "search": name,
            "limit": "3", "namespace": "0", "format": "json"
        }, headers=headers, timeout=timeout)
        r.raise_for_status()
        data = r.json()
        if not isinstance(data, list) or len(data) < 4 or not data[1]:
            return None
        title = data[1][0]
        # ② REST summary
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
        print(f"[wiki/web] timeout: {name}")
        return None
    except Exception as e:
        print(f"[wiki/web] {name}: {e}")
        return None


def fetch_web_context(conn, entity_id: str, *, force: bool = False):
    """エンティティの web_context を取得して保存。
    force=False で既存があればキャッシュを返す。
    """
    e = conn.execute("SELECT * FROM wiki_entities WHERE id=?", [entity_id]).fetchone()
    if not e:
        raise ValueError(f"entity not found: {entity_id}")
    if not force and (e["web_context"] or "").strip():
        return {
            "extract": e["web_context"],
            "url": e["web_url"] or "",
            "title": e["canonical_name"],
            "cached": True
        }
    name = e["canonical_name"]
    lang = e["language"] or "ja"

    info = wikipedia_lookup(name, lang)
    if not info or not info.get("extract"):
        return {"extract": "", "url": "", "title": name, "cached": False, "not_found": True}

    extract = info["extract"][:3000]
    desc = info.get("description") or ""
    combined = (f"_{desc}_\n\n" if desc else "") + extract
    now = datetime.now().isoformat()

    last_err = None
    for attempt in range(4):
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "UPDATE wiki_entities SET web_context=?, web_url=?, web_fetched_at=?, updated_at=? WHERE id=?",
                [combined, info.get("url", ""), now, now, entity_id]
            )
            conn.execute(
                "INSERT INTO wiki_log (ts, op, entity_id, detail) VALUES (?,'web-fetch',?,?)",
                [now, entity_id, f"wikipedia title={info.get('title')} chars={len(combined)}"]
            )
            conn.commit()
            break
        except sqlite3.OperationalError as oe:
            last_err = oe
            if "locked" in str(oe).lower() and attempt < 3:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise
    return {"extract": combined, "url": info.get("url", ""), "title": info.get("title", name), "cached": False, "not_found": False}
