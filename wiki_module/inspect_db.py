"""【移植準備用】local-rag-chat 側で実行: 既存DB のスキーマを調査する

このスクリプトは local-rag-chat の Linux サーバ上で実行し、結果を確認することで
LocalRagDocAdapter の SQL を実際のテーブル構造に合わせて修正できる。

使い方:
    python3 inspect_db.py /path/to/local-rag-chat/data/app.db

出力:
    - 全テーブル一覧
    - documents 風テーブルのスキーマ詳細
    - chunks 風テーブルのスキーマ詳細
    - サンプル行 (機密保護のため列名と件数のみ)
"""
import sqlite3
import sys
import re


def main(db_path):
    print(f"=== DB スキーマ調査: {db_path} ===\n")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    # 全テーブル
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
        "AND name NOT LIKE 'wiki_%' AND name NOT LIKE 'docs_wiki_%' "
        "ORDER BY name"
    ).fetchall()]
    print("【既存テーブル一覧】")
    for t in tables:
        cnt = conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        print(f"  - {t} ({cnt} 行)")

    # 「ドキュメント本体」っぽいテーブルを推定
    doc_candidates = [t for t in tables if re.search(r'doc|file|document', t, re.I)]
    chunk_candidates = [t for t in tables if re.search(r'chunk|segment|paragraph', t, re.I)]

    print(f"\n【ドキュメント本体候補】 {doc_candidates}")
    print(f"【チャンク候補】       {chunk_candidates}")

    for t in doc_candidates + chunk_candidates:
        print(f"\n──── テーブル: {t} ────")
        cols = conn.execute(f"PRAGMA table_info({t})").fetchall()
        for c in cols:
            print(f"  {c[1]:<25} {c[2]:<15} {'NOT NULL' if c[3] else '':<10} {'PK' if c[5] else ''}")
        # サンプル1行 (機密のため列名のみ確認)
        sample = conn.execute(f"SELECT * FROM {t} LIMIT 1").fetchone()
        if sample:
            print(f"  サンプル列: {list(sample.keys())}")

    conn.close()
    print("\n=== 調査完了 ===")
    print("\n次のステップ:")
    print("  この出力を wiki_adapters.py の LocalRagDocAdapter の SQL 部分に反映してください。")
    print("  具体的には list_unprocessed / get_text / get_meta の SELECT 文を実テーブル名に合わせる。")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("使い方: python3 inspect_db.py /path/to/app.db")
        sys.exit(1)
    main(sys.argv[1])
