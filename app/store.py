"""SQLite 数据访问与业务规则。

表结构
------
paper_types  卷型清单
answer_sheets 答卷清单（属于某卷型）
slot_rules  各卷型题位的评分细则编号（同号细则可跨卷型复用）
images  题图归属（某答卷某题位最多一图，一图只占一处），分数挂在图上
meta  数据版本号：每次已提交的更正/补分/建账 +1，分表带上该版本号

关键规则
--------
1. 更正整批校验：目标题位不存在、图不存在、目标答卷不存在、
   批内或库内目标位置冲突（含互换场景）→ 整批退回，库内无任何改动。
2. 新旧题位细则相同 → 分数随图走；细则不同 → 清空分数，新题位待评。
3. 补分必须带细则编号，且与图当前题位细则一致，否则整批退回。
4. 整场分表与 /images 在同一个显式只读事务内取版号并取数（同一份已提交快照）；
   卷内题位集齐且无待评分才给总分，否则 total_score 为 null。
5. 查库次数不随答卷数增长：分表固定为「版号 + 一次全量 LEFT JOIN」两条查询。
"""
from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from typing import Any, Iterable

from .errors import ConflictError, NotFoundError, RuleMismatchError

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO meta (id, version) VALUES (1, 0);

CREATE TABLE IF NOT EXISTS paper_types (
    paper_type TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS answer_sheets (
    sheet_code TEXT PRIMARY KEY,
    paper_type TEXT NOT NULL REFERENCES paper_types(paper_type)
);

CREATE TABLE IF NOT EXISTS slot_rules (
    paper_type TEXT NOT NULL REFERENCES paper_types(paper_type),
    slot TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    PRIMARY KEY (paper_type, slot)
);

CREATE TABLE IF NOT EXISTS images (
    image_id TEXT PRIMARY KEY,
    sheet_code TEXT NOT NULL REFERENCES answer_sheets(sheet_code),
    slot TEXT NOT NULL,
    rule_id TEXT NOT NULL,
    score INTEGER,
    CHECK (score IS NULL OR score >= 0)
);
-- 注：(卷型, 题位) 的合法性与 rule_id 一致性由应用层在写事务内校验
-- （slot_rules 的主键是 paper_type+slot，无法与 sheet_code 直接组成外键）

-- 每卷每题位最多一图
CREATE UNIQUE INDEX IF NOT EXISTS ux_images_sheet_slot
    ON images(sheet_code, slot);
"""

_NATURAL_RE = re.compile(r"(\d+)")


def natural_key(value: str) -> list[Any]:
    """Q2 排在 Q10 前的自然排序键。"""
    return [int(p) if p.isdigit() else p.lower() for p in _NATURAL_RE.split(value)]


# ---------------------------------------------------------------- 建库/版本

def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def get_version(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT version FROM meta WHERE id = 1").fetchone()
    return int(row["version"])


@contextmanager
def read_snapshot(conn: sqlite3.Connection):
    """显式只读事务：首次读取时固定一份已提交快照，事务内所有查询同源。

    WAL 模式下读事务不阻塞写者，调图/补分可并发提交；本事务看不到其后提交，
    因此版号、题图归属与分数一定来自同一份数据。
    """
    conn.execute("BEGIN")
    try:
        yield
    finally:
        conn.rollback()  # 只读事务，结束即释放快照，不写入


@contextmanager
def write_tx(conn: sqlite3.Connection):
    """立即取写锁的写事务，冲突时由 busy_timeout 等待，异常即回滚。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        conn.rollback()
        raise
    else:
        conn.commit()


def _bump_version(conn: sqlite3.Connection) -> int:
    conn.execute("UPDATE meta SET version = version + 1 WHERE id = 1")
    return get_version(conn)


# ---------------------------------------------------------------- 建账接口

def _require_no_rows(conn: sqlite3.Connection, table: str) -> None:
    if conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None:
        raise ConflictError(f"表 {table} 已有数据，整批拒绝（仅允许空表初始化）")


def load_paper_types(conn: sqlite3.Connection, items: Iterable[dict]) -> int:
    items = list(items)
    with write_tx(conn):
        _require_no_rows(conn, "paper_types")
        seen: set[str] = set()
        for it in items:
            if it["paper_type"] in seen:
                raise ConflictError("卷型编号重复", [it["paper_type"]])
            seen.add(it["paper_type"])
        conn.executemany(
            "INSERT INTO paper_types(paper_type, name) VALUES (:paper_type, :name)",
            items,
        )
        return _bump_version(conn)


def load_answer_sheets(conn: sqlite3.Connection, items: Iterable[dict]) -> int:
    items = list(items)
    with write_tx(conn):
        _require_no_rows(conn, "answer_sheets")
        seen: set[str] = set()
        missing: list[str] = []
        for it in items:
            if it["sheet_code"] in seen:
                raise ConflictError("答卷编号重复", [it["sheet_code"]])
            seen.add(it["sheet_code"])
            if conn.execute(
                "SELECT 1 FROM paper_types WHERE paper_type = ?",
                (it["paper_type"],),
            ).fetchone() is None:
                missing.append(it["paper_type"])
        if missing:
            raise NotFoundError("存在未知卷型", sorted(set(missing)))
        conn.executemany(
            "INSERT INTO answer_sheets(sheet_code, paper_type) VALUES (:sheet_code, :paper_type)",
            items,
        )
        return _bump_version(conn)


def load_slot_rules(conn: sqlite3.Connection, items: Iterable[dict]) -> int:
    items = list(items)
    with write_tx(conn):
        _require_no_rows(conn, "slot_rules")
        seen: set[tuple[str, str]] = set()
        missing: list[str] = []
        for it in items:
            key = (it["paper_type"], it["slot"])
            if key in seen:
                raise ConflictError("题位重复", [f"{it['paper_type']}/{it['slot']}"])
            seen.add(key)
            if conn.execute(
                "SELECT 1 FROM paper_types WHERE paper_type = ?",
                (it["paper_type"],),
            ).fetchone() is None:
                missing.append(it["paper_type"])
        if missing:
            raise NotFoundError("存在未知卷型", sorted(set(missing)))
        conn.executemany(
            "INSERT INTO slot_rules(paper_type, slot, rule_id) VALUES (:paper_type, :slot, :rule_id)",
            items,
        )
        return _bump_version(conn)


def load_images(conn: sqlite3.Connection, items: Iterable[dict]) -> int:
    """初始题图归属建账。位置/细则必须与 slot_rules 一致，冲突整批退回。"""
    items = list(items)
    with write_tx(conn):
        _require_no_rows(conn, "images")
        prepared: list[dict] = []
        seen_ids: set[str] = set()
        seen_slots: set[tuple[str, str]] = set()
        errors: list[str] = []
        for it in items:
            image_id = it["image_id"]
            sheet_code = it["sheet_code"]
            slot = it["slot"]
            rule_id = it["rule_id"]
            score = it.get("score")
            if image_id in seen_ids:
                errors.append(f"图号重复: {image_id}")
                continue
            seen_ids.add(image_id)
            sheet = conn.execute(
                "SELECT paper_type FROM answer_sheets WHERE sheet_code = ?",
                (sheet_code,),
            ).fetchone()
            if sheet is None:
                errors.append(f"未知答卷: {sheet_code}（图 {image_id}）")
                continue
            rule = conn.execute(
                "SELECT rule_id FROM slot_rules WHERE paper_type = ? AND slot = ?",
                (sheet["paper_type"], slot),
            ).fetchone()
            if rule is None:
                errors.append(
                    f"题位不存在: 卷型 {sheet['paper_type']} / {slot}（图 {image_id}）"
                )
                continue
            if (sheet_code, slot) in seen_slots:
                errors.append(f"题位已被占用: 答卷 {sheet_code} / {slot}（图 {image_id}）")
                continue
            seen_slots.add((sheet_code, slot))
            if rule["rule_id"] != rule_id:
                errors.append(
                    f"细则编号与题位不符: 图 {image_id} 上报 {rule_id}，"
                    f"题位细则 {rule['rule_id']}"
                )
                continue
            prepared.append(
                {
                    "image_id": image_id,
                    "sheet_code": sheet_code,
                    "slot": slot,
                    "rule_id": rule_id,
                    "score": score,
                }
            )
        if errors:
            raise ConflictError("题图建账校验失败，整批退回", errors)
        conn.executemany(
            "INSERT INTO images(image_id, sheet_code, slot, rule_id, score) "
            "VALUES (:image_id, :sheet_code, :slot, :rule_id, :score)",
            prepared,
        )
        return _bump_version(conn)


# ---------------------------------------------------------------- 题图更正

def correct_images(conn: sqlite3.Connection, moves: list[dict]) -> dict:
    """批量更正题图卷号与题位（允许互换）。任何一项不合法则整批退回。"""
    with write_tx(conn):
        # 1. 批内图号不得重复
        seen_images: set[str] = set()
        dup_images: list[str] = []
        for m in moves:
            if m["image_id"] in seen_images:
                dup_images.append(m["image_id"])
            seen_images.add(m["image_id"])
        if dup_images:
            raise ConflictError("同批更正中图号重复，整批退回", sorted(set(dup_images)))

        # 2. 目标位置必须是合法题位、答卷必须存在且卷型匹配
        errors: list[str] = []
        targets: dict[str, dict] = {}
        for m in moves:
            image_id = m["image_id"]
            sheet = conn.execute(
                "SELECT paper_type FROM answer_sheets WHERE sheet_code = ?",
                (m["new_sheet_code"],),
            ).fetchone()
            if sheet is None:
                errors.append(f"目标答卷不存在: {m['new_sheet_code']}（图 {image_id}）")
                continue
            rule = conn.execute(
                "SELECT rule_id FROM slot_rules WHERE paper_type = ? AND slot = ?",
                (sheet["paper_type"], m["new_slot"]),
            ).fetchone()
            if rule is None:
                errors.append(
                    f"目标题位不存在: 卷型 {sheet['paper_type']} / {m['new_slot']}（图 {image_id}）"
                )
                continue
            targets[image_id] = {
                "new_sheet_code": m["new_sheet_code"],
                "new_paper_type": sheet["paper_type"],
                "new_slot": m["new_slot"],
                "new_rule_id": rule["rule_id"],
            }

        # 3. 图必须存在，且记录当前归属
        current: dict[str, sqlite3.Row] = {}
        for image_id in seen_images:
            row = conn.execute(
                "SELECT i.*, a.paper_type FROM images i "
                "JOIN answer_sheets a ON a.sheet_code = i.sheet_code "
                "WHERE i.image_id = ?",
                (image_id,),
            ).fetchone()
            if row is None:
                errors.append(f"图不存在: {image_id}")
                continue
            current[image_id] = row
        if errors:
            raise NotFoundError("更正校验失败，整批退回", errors)

        # 4. 批内目标位置不得互相冲突
        batch_target_slots: dict[tuple[str, str], str] = {}
        for image_id, t in targets.items():
            key = (t["new_sheet_code"], t["new_slot"])
            if key in batch_target_slots:
                errors.append(
                    f"批内目标题位冲突: 答卷 {key[0]} / {key[1]} 同时分给图 "
                    f"{batch_target_slots[key]} 与 {image_id}"
                )
            else:
                batch_target_slots[key] = image_id

        # 5. 与库内未参与本批移动的图冲突检测（互换因此可以通过）
        moving = set(seen_images)
        for image_id, t in targets.items():
            occupant = conn.execute(
                "SELECT image_id FROM images WHERE sheet_code = ? AND slot = ?",
                (t["new_sheet_code"], t["new_slot"]),
            ).fetchone()
            if occupant is not None and occupant["image_id"] not in moving:
                errors.append(
                    f"目标题位已被其他图占用: 答卷 {t['new_sheet_code']} / "
                    f"{t['new_slot']} 由图 {occupant['image_id']} 占用（图 {image_id}）"
                )
        if errors:
            raise ConflictError("更正存在位置冲突，整批退回", errors)

        # 6. 全部校验通过：先摘后挂，保证互换不撞唯一约束。
        #    同细则分数随图走；细则不同清分，置为待评。
        conn.executemany(
            "DELETE FROM images WHERE image_id = ?",
            [(image_id,) for image_id in moving],
        )
        results: list[dict] = []
        new_rows: list[dict] = []
        for image_id in sorted(moving):
            old = current[image_id]
            t = targets[image_id]
            carried = old["rule_id"] == t["new_rule_id"]
            new_score = old["score"] if carried else None
            results.append(
                {
                    "image_id": image_id,
                    "old_paper_type": old["paper_type"],
                    "old_sheet_code": old["sheet_code"],
                    "old_slot": old["slot"],
                    "old_rule_id": old["rule_id"],
                    "new_paper_type": t["new_paper_type"],
                    "new_sheet_code": t["new_sheet_code"],
                    "new_slot": t["new_slot"],
                    "new_rule_id": t["new_rule_id"],
                    "score": new_score,
                    "score_carried": carried,
                }
            )
            new_rows.append(
                {
                    "image_id": image_id,
                    "sheet_code": t["new_sheet_code"],
                    "slot": t["new_slot"],
                    "rule_id": t["new_rule_id"],
                    "score": new_score,
                }
            )
        conn.executemany(
            "INSERT INTO images(image_id, sheet_code, slot, rule_id, score) "
            "VALUES (:image_id, :sheet_code, :slot, :rule_id, :score)",
            new_rows,
        )
        version = _bump_version(conn)
        return {"version": version, "moves": results}


# ---------------------------------------------------------------- 补分

def submit_scores(conn: sqlite3.Connection, items: list[dict]) -> dict:
    """补报分数：细则编号必须与图当前题位细则一致，否则整批退回。"""
    with write_tx(conn):
        errors: list[str] = []
        seen: set[str] = set()
        graded: list[dict] = []
        for it in items:
            image_id = it["image_id"]
            if image_id in seen:
                errors.append(f"同批补分中图号重复: {image_id}")
                continue
            seen.add(image_id)
            row = conn.execute(
                "SELECT rule_id FROM images WHERE image_id = ?",
                (image_id,),
            ).fetchone()
            if row is None:
                errors.append(f"图不存在: {image_id}")
                continue
            if row["rule_id"] != it["rule_id"]:
                errors.append(
                    f"细则编号与图当前题位不符: 图 {image_id} 上报 {it['rule_id']}，"
                    f"当前题位细则 {row['rule_id']}"
                )
                continue
            graded.append(
                {"image_id": image_id, "rule_id": it["rule_id"], "score": it["score"]}
            )
        if errors:
            raise RuleMismatchError("补分校验失败，整批退回", errors)
        conn.executemany(
            "UPDATE images SET rule_id = :rule_id, score = :score WHERE image_id = :image_id",
            graded,
        )
        version = _bump_version(conn)
        return {"version": version, "graded": graded}


# ---------------------------------------------------------------- 查询

def list_images(conn: sqlite3.Connection) -> list[dict]:
    with read_snapshot(conn):
        version = get_version(conn)
        rows = conn.execute(
            "SELECT i.image_id, i.sheet_code, a.paper_type, i.slot, i.rule_id, i.score "
            "FROM images i JOIN answer_sheets a ON a.sheet_code = i.sheet_code "
            "ORDER BY i.sheet_code, i.slot, i.image_id"
        ).fetchall()
    return [
        {
            "image_id": r["image_id"],
            "sheet_code": r["sheet_code"],
            "paper_type": r["paper_type"],
            "slot": r["slot"],
            "rule_id": r["rule_id"],
            "score": r["score"],
            "needs_grading": r["score"] is None,
            "version": version,
        }
        for r in rows
    ]


def list_sheets(conn: sqlite3.Connection) -> list[dict]:
    return [
        dict(r)
        for r in conn.execute(
            "SELECT sheet_code, paper_type FROM answer_sheets ORDER BY sheet_code"
        ).fetchall()
    ]


def get_score_table(conn: sqlite3.Connection) -> dict:
    """整场分表：一个只读快照内一次性取齐，查库次数与答卷数无关。

    固定两条查询（版号 + 全量 LEFT JOIN），与答卷数无关。answer_sheets 为左表：
    尚未配置题位的卷型也会列出（空 rows）；slot_rules 出题位、images 出图与分，
    无图的题位照列并标 needs_grading。每卷是否集齐、总分在内存中汇总；未集齐不给总分。
    """
    with read_snapshot(conn):
        version = get_version(conn)
        rows = conn.execute(
            "SELECT a.sheet_code, a.paper_type, r.slot, r.rule_id, "
            "       i.image_id, i.score "
            "FROM answer_sheets a "
            "LEFT JOIN slot_rules r ON r.paper_type = a.paper_type "
            "LEFT JOIN images i ON i.sheet_code = a.sheet_code AND i.slot = r.slot "
            "ORDER BY a.sheet_code, r.slot, i.image_id"
        ).fetchall()

    sheets: dict[str, dict] = {}
    for r in rows:
        sheet = sheets.get(r["sheet_code"])
        if sheet is None:
            sheet = sheets[r["sheet_code"]] = {
                "sheet_code": r["sheet_code"],
                "paper_type": r["paper_type"],
                "total_score": 0,
                "complete": True,
                "rows": [],
            }
        if r["slot"] is None:  # 卷型尚无题位：仍列答卷，空 rows 照出
            continue
        score = r["score"]
        needs_grading = r["image_id"] is None or score is None
        if needs_grading:
            sheet["complete"] = False
        else:
            sheet["total_score"] += score
        sheet["rows"].append(
            {
                "slot": r["slot"],
                "rule_id": r["rule_id"],
                "image_id": r["image_id"],
                "score": score,
                "needs_grading": needs_grading,
            }
        )

    result: list[dict] = []
    for sheet in sheets.values():
        # 按题位自然排序（Q2 在 Q10 前），稳定处理重名题位
        rows_sorted = sorted(
            sheet["rows"], key=lambda row: natural_key(row["slot"])
        )
        if not sheet["complete"]:
            sheet["total_score"] = None
        result.append(
            {
                "sheet_code": sheet["sheet_code"],
                "paper_type": sheet["paper_type"],
                "total_score": sheet["total_score"],
                "complete": sheet["complete"],
                "rows": rows_sorted,
            }
        )
    result.sort(key=lambda s: s["sheet_code"])
    return {"version": version, "sheets": result}
