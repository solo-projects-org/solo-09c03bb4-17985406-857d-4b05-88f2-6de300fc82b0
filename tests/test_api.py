"""端到端自测：建账 → 更正（互换/冲突/随分/清分）→ 补分（含退回）→ 整场分表。"""
from __future__ import annotations

import os
import tempfile

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(monkeypatch):
    tmpdir = tempfile.mkdtemp()
    monkeypatch.setenv("GRADING_DB", os.path.join(tmpdir, "test.db"))
    # 延迟导入，确保 GRADING_DB 环境变量先生效
    from app.main import app

    with TestClient(app) as c:
        yield c


def _bootstrap(client: TestClient) -> None:
    assert client.post("/admin/paper-types", json=[
        {"paper_type": "A", "name": "A卷"},
        {"paper_type": "B", "name": "B卷"},
    ]).status_code == 201
    assert client.post("/admin/answer-sheets", json=[
        {"sheet_code": "S-A01", "paper_type": "A"},
        {"sheet_code": "S-B01", "paper_type": "B"},
    ]).status_code == 201
    assert client.post("/admin/slot-rules", json=[
        {"paper_type": "A", "slot": "Q1", "rule_id": "R1"},
        {"paper_type": "A", "slot": "Q2", "rule_id": "R2"},
        {"paper_type": "A", "slot": "Q3", "rule_id": "R3"},
        {"paper_type": "B", "slot": "Q1", "rule_id": "R1"},
        {"paper_type": "B", "slot": "Q2", "rule_id": "R2"},
        {"paper_type": "B", "slot": "Q3", "rule_id": "R4"},
    ]).status_code == 201
    r = client.post("/admin/images", json=[
        {"image_id": "IMG-001", "sheet_code": "S-B01", "slot": "Q1", "rule_id": "R1", "score": 5},
        {"image_id": "IMG-002", "sheet_code": "S-A01", "slot": "Q1", "rule_id": "R1", "score": 3},
        {"image_id": "IMG-003", "sheet_code": "S-B01", "slot": "Q2", "rule_id": "R2", "score": 8},
        {"image_id": "IMG-004", "sheet_code": "S-A01", "slot": "Q2", "rule_id": "R2", "score": 6},
        {"image_id": "IMG-005", "sheet_code": "S-A01", "slot": "Q3", "rule_id": "R3", "score": 10},
        {"image_id": "IMG-006", "sheet_code": "S-B01", "slot": "Q3", "rule_id": "R4", "score": None},
    ])
    assert r.status_code == 201, r.text


# ---------------------------------------------------------------- 建账校验

def test_bootstrap_and_health(client):
    _bootstrap(client)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["version"] == 4


def test_admin_rejects_duplicate_init(client):
    _bootstrap(client)
    r = client.post("/admin/paper-types", json=[{"paper_type": "C", "name": "C卷"}])
    assert r.status_code == 409
    assert r.json()["error"] == "conflict"


def test_image_init_rule_mismatch_rejected(client):
    client.post("/admin/paper-types", json=[{"paper_type": "A", "name": "A卷"}])
    client.post("/admin/answer-sheets", json=[{"sheet_code": "S1", "paper_type": "A"}])
    client.post("/admin/slot-rules", json=[
        {"paper_type": "A", "slot": "Q1", "rule_id": "R1"}
    ])
    r = client.post("/admin/images", json=[
        {"image_id": "X1", "sheet_code": "S1", "slot": "Q1", "rule_id": "WRONG", "score": 1}
    ])
    assert r.status_code == 409
    assert "整批退回" in r.json()["message"]


# ---------------------------------------------------------------- 更正

def test_correction_swap_same_rule_carries_score(client):
    _bootstrap(client)
    r = client.post("/corrections", json={"moves": [
        {"image_id": "IMG-001", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q1"},
        {"image_id": "IMG-002", "new_paper_type": "B", "new_sheet_code": "S-B01", "new_slot": "Q1"},
    ]})
    assert r.status_code == 200, r.text
    moves = {m["image_id"]: m for m in r.json()["moves"]}
    assert moves["IMG-001"]["score"] == 5 and moves["IMG-001"]["score_carried"] is True
    assert moves["IMG-002"]["score"] == 3 and moves["IMG-002"]["score_carried"] is True
    # 每图只占一处、每卷每题位最多一图
    imgs = {i["image_id"]: i for i in client.get("/images").json()}
    assert imgs["IMG-001"]["sheet_code"] == "S-A01" and imgs["IMG-001"]["slot"] == "Q1"
    assert imgs["IMG-002"]["sheet_code"] == "S-B01" and imgs["IMG-002"]["slot"] == "Q1"
    assert r.json()["version"] == client.get("/health").json()["version"]


def test_correction_conflict_whole_batch_rollback(client):
    _bootstrap(client)
    before = client.get("/images").json()
    # IMG-001、IMG-003 都想进 S-B01/Q2；IMG-003 本来就在那，且不在本批移动集合
    r = client.post("/corrections", json={"moves": [
        {"image_id": "IMG-001", "new_paper_type": "B", "new_sheet_code": "S-B01", "new_slot": "Q2"},
        {"image_id": "IMG-002", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q1"},
    ]})
    assert r.status_code == 409
    assert r.json()["error"] == "conflict"
    # 整批退回：库内数据与版本号都不变
    assert client.get("/images").json() == before
    assert client.get("/health").json()["version"] == 4


def test_correction_unknown_image_and_slot_rejected(client):
    _bootstrap(client)
    r = client.post("/corrections", json={"moves": [
        {"image_id": "NOPE", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q1"},
    ]})
    assert r.status_code == 404
    r2 = client.post("/corrections", json={"moves": [
        {"image_id": "IMG-001", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q9"},
    ]})
    assert r2.status_code == 404
    assert "题位不存在" in r2.json()["details"][0]


def test_correction_different_rule_clears_score_then_restore(client):
    _bootstrap(client)
    # IMG-005：A/Q3(R3, 10分) → B/Q3(R4)，细则不同，清分待评
    r = client.post("/corrections", json={"moves": [
        {"image_id": "IMG-005", "new_paper_type": "B", "new_sheet_code": "S-B01", "new_slot": "Q3"},
        {"image_id": "IMG-006", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q3"},
    ]})
    assert r.status_code == 200, r.text
    moved = {m["image_id"]: m for m in r.json()["moves"]}
    assert moved["IMG-005"]["score_carried"] is False
    assert moved["IMG-005"]["score"] is None
    assert moved["IMG-006"]["score_carried"] is False and moved["IMG-006"]["score"] is None
    # 再换回原卷原位：分数不会恢复（清分就是清分，需要重新补分）
    r2 = client.post("/corrections", json={"moves": [
        {"image_id": "IMG-005", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q3"},
        {"image_id": "IMG-006", "new_paper_type": "B", "new_sheet_code": "S-B01", "new_slot": "Q3"},
    ]})
    moved2 = {m["image_id"]: m for m in r2.json()["moves"]}
    assert moved2["IMG-005"]["score"] is None


def test_correction_batch_internal_slot_conflict(client):
    _bootstrap(client)
    r = client.post("/corrections", json={"moves": [
        {"image_id": "IMG-001", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q1"},
        {"image_id": "IMG-003", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q1"},
    ]})
    assert r.status_code == 409
    assert "批内目标题位冲突" in r.json()["details"][0]


def test_correction_duplicate_image_in_batch(client):
    _bootstrap(client)
    r = client.post("/corrections", json={"moves": [
        {"image_id": "IMG-001", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q1"},
        {"image_id": "IMG-001", "new_paper_type": "B", "new_sheet_code": "S-B01", "new_slot": "Q2"},
    ]})
    assert r.status_code == 409


# ---------------------------------------------------------------- 补分

def test_score_submit_rule_mismatch_rejected(client):
    _bootstrap(client)
    before = client.get("/images").json()
    # IMG-001 当前在 B/Q1，细则 R1；拿 R2 来补 → 整批退回
    r = client.post("/scores", json={"items": [
        {"image_id": "IMG-001", "rule_id": "R2", "score": 9},
    ]})
    assert r.status_code == 422
    assert r.json()["error"] == "rule_mismatch"
    assert client.get("/images").json() == before


def test_score_submit_unknown_image_and_negative_score(client):
    _bootstrap(client)
    r = client.post("/scores", json={"items": [
        {"image_id": "IMG-001", "rule_id": "R1", "score": 7},
        {"image_id": "GHOST", "rule_id": "R1", "score": 1},
    ]})
    assert r.status_code == 422
    r2 = client.post("/scores", json={"items": [
        {"image_id": "IMG-001", "rule_id": "R1", "score": -1},
    ]})
    assert r2.status_code == 422  # pydantic 字段校验
    # 前一个整批退回，IMG-001 仍为原始 5 分
    imgs = {i["image_id"]: i for i in client.get("/images").json()}
    assert imgs["IMG-001"]["score"] == 5


def test_score_submit_success_then_mismatch_after_move(client):
    _bootstrap(client)
    # 先按当前细则 R1 补 IMG-006？不行——IMG-006 是 R4。合规补 IMG-006
    r = client.post("/scores", json={"items": [
        {"image_id": "IMG-006", "rule_id": "R4", "score": 7},
    ]})
    assert r.status_code == 200
    imgs = {i["image_id"]: i for i in client.get("/images").json()}
    assert imgs["IMG-006"]["score"] == 7 and imgs["IMG-006"]["needs_grading"] is False
    # 移到细则不同的位置后清分，再用旧细则补分应被退回
    client.post("/corrections", json={"moves": [
        {"image_id": "IMG-006", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q3"},
        {"image_id": "IMG-005", "new_paper_type": "B", "new_sheet_code": "S-B01", "new_slot": "Q3"},
    ]})
    r2 = client.post("/scores", json={"items": [
        {"image_id": "IMG-006", "rule_id": "R4", "score": 7},
    ]})
    assert r2.status_code == 422  # 当前题位细则已是 R3
    r3 = client.post("/scores", json={"items": [
        {"image_id": "IMG-006", "rule_id": "R3", "score": 7},
    ]})
    assert r3.status_code == 200


# ---------------------------------------------------------------- 整场分表

def test_score_table_incomplete_then_complete(client):
    _bootstrap(client)
    table = client.get("/score-table").json()
    sheets = {s["sheet_code"]: s for s in table["sheets"]}
    # S-A01 三个题位均有图有分（图虽串卷，但本卷位置是满的），先给总分；
    # S-B01 的 Q3（IMG-006）无分，整卷不给总分
    assert sheets["S-A01"]["complete"] is True
    assert sheets["S-A01"]["total_score"] == 3 + 6 + 10
    assert sheets["S-B01"]["complete"] is False
    assert sheets["S-B01"]["total_score"] is None
    # 待补题位被标出
    pending_b = [row["slot"] for row in sheets["S-B01"]["rows"] if row["needs_grading"]]
    assert pending_b == ["Q3"]

    # 更正串卷（同细则，分数随图）
    client.post("/corrections", json={"moves": [
        {"image_id": "IMG-001", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q1"},
        {"image_id": "IMG-002", "new_paper_type": "B", "new_sheet_code": "S-B01", "new_slot": "Q1"},
        {"image_id": "IMG-003", "new_paper_type": "A", "new_sheet_code": "S-A01", "new_slot": "Q2"},
        {"image_id": "IMG-004", "new_paper_type": "B", "new_sheet_code": "S-B01", "new_slot": "Q2"},
    ]})
    # 补最后一个待评分
    r = client.post("/scores", json={"items": [
        {"image_id": "IMG-006", "rule_id": "R4", "score": 7},
    ]})
    assert r.status_code == 200

    table = client.get("/score-table").json()
    sheets = {s["sheet_code"]: s for s in table["sheets"]}
    assert sheets["S-A01"]["complete"] is True
    assert sheets["S-A01"]["total_score"] == 5 + 8 + 10  # 23
    assert sheets["S-B01"]["complete"] is True
    assert sheets["S-B01"]["total_score"] == 3 + 6 + 7   # 16
    # 自然排序 Q1,Q2,Q3
    assert [row["slot"] for row in sheets["S-A01"]["rows"]] == ["Q1", "Q2", "Q3"]


def test_score_table_repeatable_same_version_same_data(client):
    _bootstrap(client)
    t1 = client.get("/score-table").json()
    t2 = client.get("/score-table").json()
    assert t1 == t2
    # 一次写入后版本号递增，分表随之变化，旧版本号不会再出现
    client.post("/scores", json={"items": [
        {"image_id": "IMG-006", "rule_id": "R4", "score": 2},
    ]})
    t3 = client.get("/score-table").json()
    assert t3["version"] == t1["version"] + 1
    assert t3 != t1


def test_empty_slot_blocks_total(client):
    """独立小库：题位无图（空位）同样算待补，不出总分。"""
    client.post("/admin/paper-types", json=[{"paper_type": "A", "name": "A卷"}])
    client.post("/admin/answer-sheets", json=[{"sheet_code": "S1", "paper_type": "A"}])
    client.post("/admin/slot-rules", json=[
        {"paper_type": "A", "slot": "Q1", "rule_id": "R1"},
        {"paper_type": "A", "slot": "Q2", "rule_id": "R2"},
    ])
    client.post("/admin/images", json=[
        {"image_id": "ONLY", "sheet_code": "S1", "slot": "Q1", "rule_id": "R1", "score": 9},
    ])
    table = client.get("/score-table").json()
    sheet = table["sheets"][0]
    assert sheet["complete"] is False
    assert sheet["total_score"] is None
    q2 = next(row for row in sheet["rows"] if row["slot"] == "Q2")
    assert q2["image_id"] is None and q2["score"] is None and q2["needs_grading"] is True
