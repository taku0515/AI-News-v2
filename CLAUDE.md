# ai-news-app

## プロジェクト概要

このシステムは自分専用の秘書のように世間一般のニュースと自分に合ったニュースを収集し、私が興味を持ったことは更に深堀でき,
更に、１つ１つのバラバラなニュースもこういう観点では実はつながっている、これらのニュースから今後このようなことが想定されるなどを想定後、提案、教示してくれるシステムを目指しています。

## 動作確認・検証

コード変更後は必ず以下で動作確認し、エラーがあれば修正してから完了報告すること。

### 起動
- 依存インストール: `pip install -r requirements.txt`
- 別途 Ollama を起動しておく（モデル `llama3.1:8b`）。要約・スコアリング機能に必要
- アプリ起動: `python app.py`
  - デフォルトポートは **5001**（`PORT` 環境変数で変更可）
  - Windows は `start.bat` でも起動可（依存チェック・Ollama自動起動・ブラウザ起動を含む）
- ※ README の記述（ポート5000・run.py）は古く、現行コードと不一致。app.py / 5001 が正

### 起動確認（curl・認証不要）
全ルートは `@app.before_request` の認証で保護されており、`/login`・`/logout`・`/static`・`/favicon.ico` のみ認証不要。

```bash
# ログインページが 200 で返る
curl -i http://localhost:5001/login

# 未認証の API は 401 を返す（＝アプリ起動＋認証機構が動作している証拠）
curl -i http://localhost:5001/api/articles
# 期待: HTTP/1.1 401 UNAUTHORIZED  {"error": "Unauthorized"}
```

認証を要する API（`/api/articles`, `/api/stats`, `/api/briefing/today` など）を curl で叩くにはログイン後のセッションクッキーが必要。ブラウザで `/login` からログインするのが確実。

### DB / Ollama スモークチェック
`python _phase1_check.py` で SQLite スキーマ・AI処理済み記事件数・Ollama 接続をまとめて確認できる。

### テスト
自動テスト（tests/・pytest 設定）は存在しない。検証は上記の手動確認による。