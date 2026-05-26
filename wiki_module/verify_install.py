"""【移植後動作確認用】local-rag-chat 側で実行: Wikiモジュールが正しく組み込まれているか検証

使い方:
    python3 -m wiki_module.verify_install /path/to/app.db
"""
import sqlite3
import sys
import urllib.request
import json


def check_tables(db_path):
    print("\n[1] DBテーブル確認")
    conn = sqlite3.connect(db_path)
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    ).fetchall()}
    needed = ['wiki_entities', 'wiki_entity_documents', 'wiki_links',
              'wiki_fts', 'docs_wiki_processed', 'wiki_log', 'wiki_daily_digest']
    ok = True
    for t in needed:
        mark = '✓' if t in tables else '✗'
        if t not in tables:
            ok = False
        print(f"  {mark} {t}")
    if not ok:
        print("  → init_wiki() が呼ばれていない可能性。app.py の統合コードを確認してください。")
    conn.close()
    return ok


def check_endpoints(base_url):
    print(f"\n[2] エンドポイント疎通 ({base_url})")
    endpoints = [
        ('/wiki/api/stats', 'GET'),
        ('/wiki/api/entities?limit=1', 'GET'),
    ]
    for path, method in endpoints:
        try:
            req = urllib.request.Request(base_url + path, method=method)
            with urllib.request.urlopen(req, timeout=5) as r:
                if r.status == 200:
                    print(f"  ✓ {method} {path}")
                else:
                    print(f"  ✗ {method} {path} → HTTP {r.status}")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                print(f"  △ {method} {path} → 認証必要 (HTTP {e.code}) — ログインが必要なエンドポイント")
            else:
                print(f"  ✗ {method} {path} → HTTP {e.code}")
        except Exception as e:
            print(f"  ✗ {method} {path} → {e}")


def check_ollama(url="http://localhost:11434"):
    print(f"\n[3] Ollama 接続確認 ({url})")
    try:
        with urllib.request.urlopen(f"{url}/api/tags", timeout=3) as r:
            d = json.loads(r.read().decode())
            models = [m["name"] for m in d.get("models", [])]
            print(f"  ✓ Ollama 起動中、モデル数={len(models)}")
            print(f"    一部: {', '.join(models[:5])}")
    except Exception as e:
        print(f"  ✗ Ollama 接続失敗: {e}")


def main():
    db_path = sys.argv[1] if len(sys.argv) > 1 else "./data/app.db"
    base_url = sys.argv[2] if len(sys.argv) > 2 else "http://localhost:5000"
    print(f"=== wiki_module 動作確認 ===")
    print(f"DB:  {db_path}")
    print(f"URL: {base_url}")
    db_ok = check_tables(db_path)
    check_endpoints(base_url)
    check_ollama()
    print(f"\n=== 確認終了 ===")
    print("\n次のステップ:" if db_ok else "\nDBテーブルが揃っていません。先に Flask 再起動を。")
    print("  ① ブラウザで {0}/wiki/ を開く".format(base_url))
    print("  ② 「📥 取り込み」ボタンでバックフィル開始")
    print("  ③ 数分後にエンティティ一覧が埋まる")


if __name__ == "__main__":
    main()
