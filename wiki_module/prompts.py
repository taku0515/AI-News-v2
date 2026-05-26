"""LLM プロンプトを 1 ファイルに集約。

ホスト環境に応じて文面を調整しやすいようここに分離。
"""

# ──────────────────────────────────────────
# エンティティ抽出
# ──────────────────────────────────────────
ENTITY_TYPES_JA = {"人物", "組織", "製品・技術", "事件・イベント"}
ENTITY_TYPES_EN_MAP = {
    "person": "人物",
    "organization": "組織",
    "company": "組織",
    "technology": "製品・技術",
    "product": "製品・技術",
    "event": "事件・イベント",
}


def extract_entities_prompt(doc_title: str, doc_excerpt: str, language: str = "ja") -> str:
    """ファイル単位でエンティティを抽出するプロンプト。"""
    if language == "ja":
        return (
            "以下の社内ドキュメントから、Wikiページ化する価値のある重要エンティティを抽出してください。\n"
            "対象タイプ: 人物 / 組織 / 製品・技術 / 事件・イベント\n\n"
            f"【ドキュメントタイトル】{doc_title}\n"
            f"【内容（抜粋）】\n{doc_excerpt}\n\n"
            "厳密にJSON形式のみで回答 (他のテキスト・コードブロック禁止):\n"
            '{"entities":[{"name":"正式名称","type":"人物|組織|製品・技術|事件・イベント","role":"このドキュメント内での役割を1文で"}]}\n'
            "ルール:\n"
            "- 最大10個まで、重要度の高い順\n"
            "- 一般名詞・曖昧な固有名詞は除外\n"
            "- 部署名・役職名そのものは「人物」ではない (人名がある場合のみ抽出)\n"
            "- 製品コード・型番は「製品・技術」として抽出可\n"
            "- 名前はドキュメントの表記をそのまま使用"
        )
    return (
        "Extract important entities from this internal document.\n"
        "Types: person / organization / technology / event\n\n"
        f"[Title] {doc_title}\n"
        f"[Excerpt]\n{doc_excerpt}\n\n"
        "Respond with strict JSON only (no other text, no code blocks):\n"
        '{"entities":[{"name":"canonical name","type":"person|organization|technology|event","role":"one-sentence role"}]}\n'
        "Rules:\n- Max 10, sorted by importance\n- Skip vague or generic terms\n- Use names as written"
    )


# ──────────────────────────────────────────
# ページ生成 (要約 + 詳細)
# ──────────────────────────────────────────
def generate_page_prompt(entity_name: str, entity_type: str, doc_block: str, n_docs: int, language: str = "ja") -> str:
    target = "200〜400字" if n_docs < 4 else ("400〜700字" if n_docs < 7 else "600〜1000字")
    if language == "ja":
        return (
            f"あなたは社内文書を一次情報とする百科事典ライターです。対象: 「{entity_name}」({entity_type})。\n"
            f"参考ドキュメント{n_docs}件のみを情報源とし、書かれた事実だけで解説ページを書いてください。\n\n"
            f"【参考ドキュメント】\n{doc_block}"
            "【絶対ルール (違反は失敗とみなす)】\n"
            "1. 参考ドキュメントに明記されていない事実・日付・数値・発言・関係は一切書かない。\n"
            "2. 推測・予想・比喩・一般論・決まり文句を禁止する。具体的には以下の表現を使わない:\n"
            "   「〜とされている」「〜と思われる」「〜が期待される」「〜だろう」「〜かもしれない」「多くの」「一部の」\n"
            "3. 情報が不足しているセクションは作らない。空白のまま何か書くのではなく、見出しごと省略する。\n"
            "4. 参考ドキュメントに登場しない人名・組織名・製品名・数値・日付を新たに出さない。\n"
            "5. 冗長な前置きを繰り返さない (毎段落で同じ枕詞を使わない)。\n"
            "6. 事実は複数ドキュメントで裏取りされたものを優先。単一ドキュメント由来の主張はその旨が伝わる書き方にする。\n"
            "7. 関連エンティティは [[エンティティ名]] のように二重角括弧で囲む (双方向リンク化される)。\n\n"
            "【出力形式】厳密にJSONのみ。コードブロック・前置き・末尾コメント禁止。改行はJSON文字列内で \\n にエスケープ:\n"
            '{"summary":"...","content_md":"..."}\n\n'
            "【summary の書式】\n"
            "- プレーンな散文(平文)で2〜3文、80〜150字。\n"
            "- 箇条書き・番号・Markdownは使わない。「1.」「2.」「-」「##」禁止。\n"
            "- 対象が何者かと、最も重要な事実1〜2点を述べる。\n\n"
            f"【content_md の書式】\n"
            f"- 目標 {target}。見出しは ## のみ。見出し前後に必ず空行。\n"
            "- 以下の候補見出しから、ドキュメントに該当内容がある場合だけ採用:\n"
            "  ## 概要 / ## 主な動向 / ## 関連プロジェクト / ## 関連人物・組織 / ## 経緯\n"
            "- 各セクションは冒頭に導入1〜2文を書いた後、箇条書きで詳細を列挙する (箇条書きのみも可)。\n"
            "- 箇条書きの先頭は必ず半角ハイフン `- ` で始める。`1.` `2.` のような番号付けは使わない。\n"
            "- 各項目は2〜3文 (合計60〜150字)。事実・日付・固有名詞・数値を具体的に書く。1文だけで終わらせない。\n"
        )
    return (
        f"You are an encyclopedia writer for an internal documentation system. Subject: '{entity_name}' ({entity_type}).\n"
        f"Use ONLY the {n_docs} documents below. Write strictly from facts stated in them.\n\n"
        f"[Documents]\n{doc_block}"
        "[Strict rules]\n"
        "1. Never include facts not in the documents.\n"
        "2. No speculation or hedging language.\n"
        "3. Omit sections with insufficient content.\n"
        "4. Wrap related entities in [[double brackets]] for cross-linking.\n\n"
        "[Output] Strict JSON only:\n"
        '{"summary":"...","content_md":"..."}\n\n'
        f"[content_md] Target {target}. Only ## headings.\n"
    )


# ──────────────────────────────────────────
# 今後の予想 (オプション機能)
# ──────────────────────────────────────────
def predictions_prompt(entity_name: str, entity_type: str, summary: str, content_md: str, doc_block: str, language: str = "ja") -> str:
    if language == "ja":
        return (
            f"あなたはアナリストです。以下の事実から、「{entity_name}」({entity_type})の今後の展開を予想してください。\n\n"
            f"【対象の概要】\n{summary}\n\n"
            f"【既知の動向】\n{content_md}\n\n"
            f"【参考ドキュメント】\n{doc_block}\n"
            "【出力ルール】\n"
            "- プレーンMarkdown。見出し (##) は使わない。\n"
            "- 箇条書きで3〜5項目。各項目は2〜3文 (80〜150字)。\n"
            "- 各行の先頭は半角ハイフン `- ` で始める。\n"
            "- 短期 (数ヶ月)・中期 (1年程度)・長期 (2年以上) の視点をバランスよく混ぜる。\n"
            "- 推測であることが伝わる表現を必ず使う: 「〜の可能性がある」「〜が想定される」「〜と考えられる」。\n"
            "- 断定表現や数値の具体予想は避ける。\n"
            "- 参考ドキュメントに根拠がない予想は書かない。\n\n"
            "出力はMarkdownテキストのみ。前置き・後書き・JSON禁止。"
        )
    return (
        f"You are an analyst. Predict future developments for '{entity_name}' ({entity_type}) based on the facts.\n\n"
        f"[Overview]\n{summary}\n\n[Known facts]\n{content_md}\n\n[Documents]\n{doc_block}\n"
        "Output 3-5 Markdown bullets, each 2-3 sentences. Use hedging language. Markdown only."
    )


# ──────────────────────────────────────────
# 日次ダイジェスト
# ──────────────────────────────────────────
def daily_digest_prompt(date_str: str, entity_block: str, language: str = "ja") -> str:
    if language == "ja":
        return (
            f"あなたは社内ナレッジ管理担当です。{date_str} に Wiki に追加または更新されたエンティティを元に、\n"
            "「昨日の Wiki 更新ダイジェスト」を書いてください。\n\n"
            f"【更新エンティティ一覧】\n{entity_block}\n\n"
            "【出力ルール】\n"
            "- Markdown形式のみ (JSON不要、コードブロック禁止)\n"
            "- 構成:\n\n"
            "## 📌 主な更新\n"
            "(3〜5文で全体の流れ。何が新しく取り込まれたか、どんなテーマが目立つか)\n\n"
            "## 🆕 新規追加エンティティ\n"
            "- **エンティティ名**: 1〜2文の紹介\n"
            "- 計3〜7項目\n\n"
            "## 📝 更新されたエンティティ\n"
            "- **エンティティ名**: 何が更新されたか (1〜2文)\n\n"
            "- 全体600〜900字程度\n"
            "- 推測表現禁止、事実のみ\n"
            "- エンティティ名は [[...]] で囲んで Wiki リンク化\n"
        )
    return (
        f"Write a daily Wiki update digest for {date_str} based on the entities below.\n\n"
        f"{entity_block}\n\n"
        "Markdown only. Sections: ## Highlights / ## New / ## Updated\n"
    )


# ──────────────────────────────────────────
# クロストピック解説 (エンティティ間の繋がり)
# ──────────────────────────────────────────
def crosstopic_prompt(name_a: str, summary_a: str, name_b: str, summary_b: str, language: str = "ja") -> str:
    if language == "ja":
        return (
            f"以下の2つのエンティティが社内ナレッジネットワーク上で「繋がっている」と検出されました。\n"
            "なぜ繋がっているのか、表層のキーワード一致を超えた**深い観点**で説明してください。\n\n"
            f"【エンティティA】{name_a}\n要約: {summary_a[:500]}\n\n"
            f"【エンティティB】{name_b}\n要約: {summary_b[:500]}\n\n"
            "【出力】Markdownのみ。JSON・コードブロック禁止。\n"
            "## 共通する観点\n(2〜3文で本質的な共通点)\n\n"
            "## それぞれの位置づけ\n- A: ...\n- B: ...\n\n"
            "## 統合的な示唆\n(両方を合わせて読むと何が見えるか。1〜3文)\n"
        )
    return (
        f"Explain why '{name_a}' and '{name_b}' are connected at a deep level.\n"
        f"A summary: {summary_a[:500]}\nB summary: {summary_b[:500]}\n"
        "Markdown sections: ## Common / ## Positioning / ## Insight\n"
    )
