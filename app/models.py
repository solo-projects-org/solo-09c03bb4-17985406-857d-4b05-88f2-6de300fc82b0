"""Pydantic 请求/响应模型。"""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field


# ---------- 管理端：基础数据 ----------

class PaperTypeIn(BaseModel):
    paper_type: str = Field(min_length=1, max_length=32)
    name: str = Field(default="", max_length=128)


class AnswerSheetIn(BaseModel):
    sheet_code: str = Field(min_length=1, max_length=64)
    paper_type: str = Field(min_length=1, max_length=32)


class SlotRuleIn(BaseModel):
    paper_type: str = Field(min_length=1, max_length=32)
    slot: str = Field(min_length=1, max_length=32)
    rule_id: str = Field(min_length=1, max_length=64)


# ---------- 题图更正 ----------

class ImageMove(BaseModel):
    image_id: str = Field(min_length=1, max_length=64)
    new_paper_type: str = Field(min_length=1, max_length=32)
    new_sheet_code: str = Field(min_length=1, max_length=64)
    new_slot: str = Field(min_length=1, max_length=32)


class CorrectionIn(BaseModel):
    moves: list[ImageMove] = Field(min_length=1)


# ---------- 补分 ----------

class ScoreItem(BaseModel):
    image_id: str = Field(min_length=1, max_length=64)
    rule_id: str = Field(min_length=1, max_length=64)
    score: int = Field(ge=0)


class ScoreIn(BaseModel):
    items: list[ScoreItem] = Field(min_length=1)


# ---------- 响应 ----------

class ImageOut(BaseModel):
    image_id: str
    sheet_code: str
    paper_type: str
    slot: str
    rule_id: str
    score: Optional[int]
    needs_grading: bool
    version: int


class MoveResult(BaseModel):
    image_id: str
    old_paper_type: str
    old_sheet_code: str
    old_slot: str
    old_rule_id: str
    new_paper_type: str
    new_sheet_code: str
    new_slot: str
    new_rule_id: str
    score: Optional[int]
    score_carried: bool


class SheetScoreRow(BaseModel):
    slot: str
    rule_id: str
    image_id: Optional[str]
    score: Optional[int]
    needs_grading: bool


class SheetScore(BaseModel):
    sheet_code: str
    paper_type: str
    total_score: Optional[int]
    complete: bool
    rows: list[SheetScoreRow]


class ScoreTable(BaseModel):
    version: int
    sheets: list[SheetScore]
