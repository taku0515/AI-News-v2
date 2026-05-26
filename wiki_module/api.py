"""Flask Blueprint: Wiki モジュールの REST API + ページ配信"""
import os
import json
import threading
import queue
from datetime import datetime
from flask import Blueprint, jsonify, request, render_template_string, send_from_directory

from . import entity_extract, page_generate, web_fetch, predictions as predictions_mod
from . import briefing, feedback, search, rag_bridge


def make_blueprint(wiki_module):
    """WikiModule インスタンスに紐づく Blueprint を作る。"""
    bp = Blueprint('wiki_module', __name__, url_prefix='/wiki')

    # ──────────────────────────────────────────
    # バックフィルワーカー (バックグラウンドで取り込み)
    # ──────────────────────────────────────────
    _backfill_queue = queue.Queue()
    _backfill_status = {"running": False, "processed_total": 0, "last_started": None, "last_finished": None}

    def _backfill_worker():
        while True:
            try:
                _backfill_queue.get(timeout=5)
                _backfill_status["running"] = True
                _backfill_status["last_started"] = datetime.now().isoformat()
                while True:
                    conn = wiki_module.get_conn()
                    try:
                        docs = wiki_module.doc_adapter.list_unprocessed(limit=15)
                    finally:
                        conn.close()
                    if not docs:
                        break
                    for d in docs:
                        try:
                            conn = wiki_module.get_conn()
                            try:
                                n = entity_extract.ingest_document(
                                    conn, wiki_module.llm_adapter, wiki_module.doc_adapter,
                                    d.id, language=wiki_module.config.get('language', 'ja')
                                )
                                _backfill_status["processed_total"] += 1
                                # ページ自動生成は別途トリガー (取り込みだけここで)
                            finally:
                                conn.close()
                        except Exception as ex:
                            print(f"[wiki/backfill] {d.id}: {ex}")
                    # アーカイブ判定
                    try:
                        conn = wiki_module.get_conn()
                        try:
                            entity_extract.soft_archive_if_needed(conn, wiki_module.config.get('max_entities', 2000))
                        finally:
                            conn.close()
                    except Exception as ex:
                        print(f"[wiki/archive] {ex}")
                _backfill_status["running"] = False
                _backfill_status["last_finished"] = datetime.now().isoformat()
            except queue.Empty:
                pass
            except Exception as ex:
                print(f"[wiki/backfill-worker] {ex}")
                _backfill_status["running"] = False

    threading.Thread(target=_backfill_worker, daemon=True).start()

    # ──────────────────────────────────────────
    # ヘルパー
    # ──────────────────────────────────────────
    def _conn():
        return wiki_module.get_conn()

    # ──────────────────────────────────────────
    # API: 一覧 / 統計
    # ──────────────────────────────────────────
    @bp.route('/api/entities')
    def api_entities():
        type_filter = request.args.get('type')
        limit = min(int(request.args.get('limit', 80)), 300)
        conn = _conn()
        try:
            sql = ("SELECT id, type, canonical_name, summary, mentions_count, view_count, importance "
                   "FROM wiki_entities WHERE archived=0")
            params = []
            if type_filter:
                sql += " AND type=?"
                params.append(type_filter)
            sql += " ORDER BY importance DESC, mentions_count DESC LIMIT ?"
            params.append(limit)
            rows = conn.execute(sql, params).fetchall()
            # タイプ別カウント
            counts = {}
            for r in conn.execute("SELECT type, COUNT(*) as c FROM wiki_entities WHERE archived=0 GROUP BY type").fetchall():
                counts[r["type"]] = r["c"]
            return jsonify({"entities": [dict(r) for r in rows], "type_counts": counts})
        finally:
            conn.close()

    @bp.route('/api/stats')
    def api_stats():
        conn = _conn()
        try:
            total = conn.execute("SELECT COUNT(*) as c FROM wiki_entities WHERE archived=0").fetchone()["c"]
            links = conn.execute("SELECT COUNT(*) as c FROM wiki_links").fetchone()["c"]
            unprocessed = len(wiki_module.doc_adapter.list_unprocessed(limit=500))
            pending_gen = conn.execute("SELECT COUNT(*) as c FROM wiki_entities WHERE archived=0 AND (content_md IS NULL OR content_md='')").fetchone()["c"]
            return jsonify({
                "total": total,
                "links": links,
                "unprocessed_documents": unprocessed,
                "pending_generation": pending_gen,
                "backfill": _backfill_status,
            })
        finally:
            conn.close()

    # ──────────────────────────────────────────
    # API: エンティティ詳細
    # ──────────────────────────────────────────
    @bp.route('/api/entity/<eid>')
    def api_entity(eid):
        conn = _conn()
        try:
            e = conn.execute("SELECT * FROM wiki_entities WHERE id=?", [eid]).fetchone()
            if not e:
                return jsonify({"error": "Not found"}), 404
            ent = dict(e)
            try:
                ent["aliases"] = json.loads(ent["aliases"] or "[]")
            except Exception:
                ent["aliases"] = []
            # 関連ドキュメント
            doc_rows = conn.execute(
                "SELECT document_id, mention_count, added_at FROM wiki_entity_documents "
                "WHERE entity_id=? ORDER BY mention_count DESC LIMIT 50", [eid]
            ).fetchall()
            docs = []
            for r in doc_rows:
                meta = wiki_module.doc_adapter.get_meta(r["document_id"])
                if meta:
                    docs.append({
                        "id": meta.id, "title": meta.title, "file_type": meta.file_type,
                        "source_path": meta.source_path,
                        "mention_count": r["mention_count"], "added_at": r["added_at"]
                    })
            ent["documents"] = docs
            # 関連エンティティ (双方向)
            rel = conn.execute(
                "SELECT DISTINCT w.id, w.type, w.canonical_name, w.mentions_count FROM wiki_links l "
                "JOIN wiki_entities w ON w.id=l.to_entity WHERE l.from_entity=? AND w.archived=0 "
                "ORDER BY w.mentions_count DESC LIMIT 30", [eid]
            ).fetchall()
            back = conn.execute(
                "SELECT DISTINCT w.id, w.type, w.canonical_name, w.mentions_count FROM wiki_links l "
                "JOIN wiki_entities w ON w.id=l.from_entity WHERE l.to_entity=? AND w.archived=0 "
                "ORDER BY w.mentions_count DESC LIMIT 30", [eid]
            ).fetchall()
            ent["related"] = [dict(r) for r in rel]
            ent["backlinks"] = [dict(r) for r in back]
            # 閲覧記録
            feedback.record_view(conn, eid)
            return jsonify(ent)
        finally:
            conn.close()

    # ──────────────────────────────────────────
    # API: ページ生成 (LLM)
    # ──────────────────────────────────────────
    @bp.route('/api/entity/<eid>/generate', methods=['POST'])
    def api_entity_generate(eid):
        force = request.args.get('force', '0') == '1'
        conn = _conn()
        try:
            try:
                res = page_generate.generate_entity_page(
                    conn, wiki_module.llm_adapter, wiki_module.doc_adapter,
                    eid, force=force, language=wiki_module.config.get('language', 'ja')
                )
            except ValueError as ve:
                return jsonify({"status": "error", "message": str(ve)}), 400

            # オプション: 予想生成
            if wiki_module.config.get('enable_predictions', False) and not res.get('cached'):
                try:
                    pred = predictions_mod.generate_predictions(
                        conn, wiki_module.llm_adapter, wiki_module.doc_adapter, eid,
                        language=wiki_module.config.get('language', 'ja')
                    )
                    res['predictions'] = pred
                except Exception as ex:
                    print(f"[wiki/api] predictions failed: {ex}")

            # RAG 統合
            if wiki_module.rag_adapter and wiki_module.config.get('rag_integration', True):
                rag_bridge.upsert_to_rag(conn, wiki_module.rag_adapter, eid)

            return jsonify({"status": "ok", **res})
        except Exception as e:
            print(f"[wiki/api] generate error: {e}")
            return jsonify({"status": "error", "message": str(e)}), 500
        finally:
            conn.close()

    # ──────────────────────────────────────────
    # API: Wikipedia 取得
    # ──────────────────────────────────────────
    @bp.route('/api/entity/<eid>/web-fetch', methods=['POST'])
    def api_entity_web_fetch(eid):
        if not wiki_module.config.get('enable_web_fetch', True):
            return jsonify({"status": "error", "message": "Web取得は無効化されています"}), 403
        force = request.args.get('force', '0') == '1'
        conn = _conn()
        try:
            res = web_fetch.fetch_web_context(conn, eid, force=force)
            if res.get('not_found'):
                return jsonify({"status": "not_found", "message": "Wikipedia該当なし"}), 200
            # RAG 反映
            if wiki_module.rag_adapter and wiki_module.config.get('rag_integration', True):
                rag_bridge.upsert_to_rag(conn, wiki_module.rag_adapter, eid)
            return jsonify({"status": "ok", **res})
        except ValueError as ve:
            return jsonify({"status": "error", "message": str(ve)}), 400
        except Exception as e:
            return jsonify({"status": "error", "message": str(e)}), 500
        finally:
            conn.close()

    # ──────────────────────────────────────────
    # API: 検索
    # ──────────────────────────────────────────
    @bp.route('/api/search')
    def api_search():
        q = request.args.get('q', '')
        limit = min(int(request.args.get('limit', 30)), 100)
        conn = _conn()
        try:
            return jsonify({"results": search.search(conn, q, limit)})
        finally:
            conn.close()

    # ──────────────────────────────────────────
    # API: 重要度フィードバック
    # ──────────────────────────────────────────
    @bp.route('/api/entity/<eid>/feedback', methods=['POST'])
    def api_feedback(eid):
        body = request.get_json(silent=True) or {}
        direction = body.get('direction', 'up')  # 'up'|'down'|'none'
        conn = _conn()
        try:
            feedback.record_feedback(conn, eid, direction)
            return jsonify({"status": "ok"})
        finally:
            conn.close()

    # ──────────────────────────────────────────
    # API: バックフィル
    # ──────────────────────────────────────────
    @bp.route('/api/backfill', methods=['POST'])
    def api_backfill():
        try:
            _backfill_queue.put_nowait('go')
            return jsonify({"status": "ok", "message": "バックフィルをキューに投入しました"})
        except Exception as e:
            return jsonify({"status": "error", "message": str(e)}), 500

    @bp.route('/api/backfill/status')
    def api_backfill_status():
        return jsonify(_backfill_status)

    # ──────────────────────────────────────────
    # API: 日次ダイジェスト
    # ──────────────────────────────────────────
    @bp.route('/api/digest')
    def api_digest():
        conn = _conn()
        try:
            res = briefing.generate_daily_digest(conn, wiki_module.llm_adapter,
                                                  language=wiki_module.config.get('language', 'ja'))
            # 関連エンティティ詳細を結合
            try:
                eids = json.loads(res.get('entity_ids') or '[]')
                if eids:
                    ph = ",".join(["?"] * len(eids))
                    rows = conn.execute(
                        f"SELECT id, type, canonical_name, summary, mentions_count FROM wiki_entities WHERE id IN ({ph})",
                        eids
                    ).fetchall()
                    res['entities'] = [dict(r) for r in rows]
            except Exception:
                pass
            return jsonify({"status": "ok", **res})
        except Exception as e:
            return jsonify({"status": "error", "message": str(e)}), 500
        finally:
            conn.close()

    @bp.route('/api/digest/generate', methods=['POST'])
    def api_digest_generate():
        force = request.args.get('force', '0') == '1'
        conn = _conn()
        try:
            res = briefing.generate_daily_digest(conn, wiki_module.llm_adapter, force=force,
                                                  language=wiki_module.config.get('language', 'ja'))
            return jsonify({"status": "ok", **res})
        except Exception as e:
            return jsonify({"status": "error", "message": str(e)}), 500
        finally:
            conn.close()

    # ──────────────────────────────────────────
    # 画面 (オーバーレイ HTML)
    # ──────────────────────────────────────────
    @bp.route('/')
    def index():
        path = os.path.join(os.path.dirname(__file__), 'frontend', 'overlay.html')
        with open(path, encoding='utf-8') as f:
            return render_template_string(f.read(), config=wiki_module.config)

    @bp.route('/static/<path:filename>')
    def static_files(filename):
        return send_from_directory(os.path.join(os.path.dirname(__file__), 'frontend'), filename)

    return bp
