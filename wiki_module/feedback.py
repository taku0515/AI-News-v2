"""重要度学習

エンティティページの閲覧 / 👍👎 フィードバックを記録し、
importance を mentions_count + view_count + feedback_score の重み付け和で再計算する。

これにより「よく見られる」「ユーザに高評価された」エンティティが上位に表示される。
"""
from datetime import datetime


# importance = w_m * mentions + w_v * views + w_f * feedback
WEIGHT_MENTIONS = 1.0
WEIGHT_VIEWS = 0.8
WEIGHT_FEEDBACK = 5.0


def _recompute_importance(conn, entity_id: str):
    """importance を再計算して UPDATE。"""
    row = conn.execute(
        "SELECT mentions_count, view_count, feedback_score FROM wiki_entities WHERE id=?", [entity_id]
    ).fetchone()
    if not row:
        return
    imp = (
        (row["mentions_count"] or 0) * WEIGHT_MENTIONS +
        (row["view_count"] or 0) * WEIGHT_VIEWS +
        (row["feedback_score"] or 0) * WEIGHT_FEEDBACK
    )
    conn.execute("UPDATE wiki_entities SET importance=? WHERE id=?", [imp, entity_id])


def record_view(conn, entity_id: str):
    """ページ閲覧を記録 (view_count +1)。"""
    e = conn.execute("SELECT id FROM wiki_entities WHERE id=?", [entity_id]).fetchone()
    if not e:
        return
    conn.execute("UPDATE wiki_entities SET view_count=view_count+1 WHERE id=?", [entity_id])
    _recompute_importance(conn, entity_id)
    conn.execute("INSERT INTO wiki_log (ts, op, entity_id, detail) VALUES (?,'view',?,'')",
                 [datetime.now().isoformat(), entity_id])
    conn.commit()


def record_feedback(conn, entity_id: str, direction: str):
    """👍 (direction='up') または 👎 ('down') を記録。'none' で取り消し相当。
    feedback_score: 👍=+1, 👎=-1
    """
    e = conn.execute("SELECT id, feedback_score FROM wiki_entities WHERE id=?", [entity_id]).fetchone()
    if not e:
        return
    delta = 1 if direction == 'up' else (-1 if direction == 'down' else 0)
    conn.execute("UPDATE wiki_entities SET feedback_score=feedback_score+? WHERE id=?", [delta, entity_id])
    _recompute_importance(conn, entity_id)
    conn.execute("INSERT INTO wiki_log (ts, op, entity_id, detail) VALUES (?,'feedback',?,?)",
                 [datetime.now().isoformat(), entity_id, direction])
    conn.commit()
