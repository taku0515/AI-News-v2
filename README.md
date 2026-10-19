# AI News Curator — パーソナライズドニュースアプリ

## 概要
AIがあなた好みのニュースを選出・要約し、フィードバックで精度が向上するニュースアプリ。

## 機能
- 📡 RSS/Web からニュース自動取得（テクノロジー/AI、ビジネス/経済）
- 🤖 Ollama (llama3.1:8b) による日本語要約・スコアリング
- 👍👎 いいね/バッドでフィードバック → 次回の精度向上
- ⚡ 社会的に重要なニュースは自動で強調表示
- 🔍 深堀りボタン: AIが関連分析を提供
- 🔮 憶測ボタン: AIが今後の展開を推論
- 🌐 日本語/英語切替対応
- 📱 PWA対応（携帯のホーム画面に追加可能）

## セットアップ

### 1. 前提条件
```bash
# Python 3.10+
python --version

# Ollama インストール（https://ollama.ai）
ollama --version

# モデルダウンロード
ollama pull llama3.1:8b
```

### 2. Python依存関係
```bash
pip install flask feedparser requests
```

### 3. Ollama起動
```bash
ollama serve
```

### 4. アプリ起動
```bash
cd news-app
python run.py
```

### 5. アクセス
- PC: http://localhost:5001
- 待ち受けはこのPCの中だけ（127.0.0.1）。同じWiFi・社内ネットワークからは開けない（2026-10-19）
- 携帯: Tailscale Serve で橋渡しする（`tailscale serve --bg --https=<空きポート> http://127.0.0.1:5001`。Tailscale がオンの端末からだけ開ける）

### 6. 携帯のホーム画面に追加（PWA）
1. 携帯のブラウザで上記URLにアクセス
2. 「ホーム画面に追加」を選択
3. アプリアイコンとして使用可能

## 外出先からのアクセス
自宅PCをサーバーとして外出先からアクセスするには:

### Cloudflare Tunnel（推奨）
```bash
# cloudflared インストール後
cloudflared tunnel --url http://localhost:5000
```

### Tailscale
```bash
# Tailscale設定後、Tailscale IPでアクセス
```

## ファイル構成
```
news-app/
├── app.py          # メインバックエンド (Flask + Ollama + RSS)
├── run.py          # 起動スクリプト
├── news.db         # SQLiteデータベース（自動生成）
├── templates/
│   └── index.html  # フロントエンドUI (PWA)
├── static/
│   └── sw.js       # Service Worker
└── README.md
```

## 将来の拡張
- [ ] React Native によるネイティブアプリ化
- [ ] LINE Messaging API 連携（通知）
- [ ] Claude API 対応（高品質な要約・推論）
- [ ] カスタムRSSソース追加UI
- [ ] 記事の自動定期取得（cron / スケジューラ）
- [ ] ユーザー認証（複数ユーザー対応）
