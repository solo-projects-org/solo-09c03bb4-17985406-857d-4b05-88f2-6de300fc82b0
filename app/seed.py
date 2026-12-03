"""演示数据种子：卷型 A/B、各 3 个题位（细则 R1/R2 两卷共用，R3/R4 各自独立）、
两份答卷、6 张题图（含两处扫描串卷，见 README）。

幂等：images 表已有数据时直接跳过。
用法：python -m app.seed  （容器内入口或本地 venv 均可）
"""
from __future__ import annotations

from .db import connect
from . import store

PAPER_TYPES = [
    {"paper_type": "A", "name": "A卷"},
    {"paper_type": "B", "name": "B卷"},
]

ANSWER_SHEETS = [
    {"sheet_code": "S-A01", "paper_type": "A"},
    {"sheet_code": "S-B01", "paper_type": "B"},
]

SLOT_RULES = [
    {"paper_type": "A", "slot": "Q1", "rule_id": "R1"},
    {"paper_type": "A", "slot": "Q2", "rule_id": "R2"},
    {"paper_type": "A", "slot": "Q3", "rule_id": "R3"},
    {"paper_type": "B", "slot": "Q1", "rule_id": "R1"},
    {"paper_type": "B", "slot": "Q2", "rule_id": "R2"},
    {"paper_type": "B", "slot": "Q3", "rule_id": "R4"},
]

# 扫描串卷初始状态：
#   IMG-001/002 互相串到对方卷（题位 Q1，细则同为 R1，更正后分数应随图走）
#   IMG-003/004 互相串到对方卷的 Q2（A 卷 Q2=R2，B 卷 Q2=R2，同细则，带分）
#   IMG-005 在 A 卷 Q3（细则 R3）已评分；IMG-006 在 B 卷 Q3（细则 R4）待评
IMAGES = [
    {"image_id": "IMG-001", "sheet_code": "S-B01", "slot": "Q1", "rule_id": "R1", "score": 5},
    {"image_id": "IMG-002", "sheet_code": "S-A01", "slot": "Q1", "rule_id": "R1", "score": 3},
    {"image_id": "IMG-003", "sheet_code": "S-B01", "slot": "Q2", "rule_id": "R2", "score": 8},
    {"image_id": "IMG-004", "sheet_code": "S-A01", "slot": "Q2", "rule_id": "R2", "score": 6},
    {"image_id": "IMG-005", "sheet_code": "S-A01", "slot": "Q3", "rule_id": "R3", "score": 10},
    {"image_id": "IMG-006", "sheet_code": "S-B01", "slot": "Q3", "rule_id": "R4", "score": None},
]


def seed(db_path: str | None = None) -> None:
    with connect(db_path) as conn:
        store.init_db(conn)
        if conn.execute("SELECT 1 FROM images LIMIT 1").fetchone() is not None:
            print("images 表已有数据，跳过种子")
            return
        if conn.execute("SELECT 1 FROM paper_types LIMIT 1").fetchone() is None:
            v = store.load_paper_types(conn, PAPER_TYPES)
            print(f"paper_types 已写入，version={v}")
        if conn.execute("SELECT 1 FROM answer_sheets LIMIT 1").fetchone() is None:
            v = store.load_answer_sheets(conn, ANSWER_SHEETS)
            print(f"answer_sheets 已写入，version={v}")
        if conn.execute("SELECT 1 FROM slot_rules LIMIT 1").fetchone() is None:
            v = store.load_slot_rules(conn, SLOT_RULES)
            print(f"slot_rules 已写入，version={v}")
        v = store.load_images(conn, IMAGES)
        print(f"images 已写入，version={v}")


if __name__ == "__main__":
    seed()
