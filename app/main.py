"""FastAPI 入口：供分接口路由与统一错误格式。"""
from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from . import store
from .db import connect, get_conn
from .errors import ApiError
from .models import (
    AnswerSheetIn,
    CorrectionIn,
    ImageOut,
    PaperTypeIn,
    ScoreIn,
    ScoreTable,
    SlotRuleIn,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    with connect() as c:
        store.init_db(c)
    yield


app = FastAPI(
    title="分题扫描供分接口",
    description="答卷/题位细则/题图归属管理，批量更正（可互换）、补分与整场分表",
    version="1.0.0",
    lifespan=lifespan,
)


# ------------------------------------------------------------ 统一错误格式

@app.exception_handler(ApiError)
async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": exc.code,
            "message": exc.message,
            "details": exc.details,
        },
    )


@app.exception_handler(RequestValidationError)
async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={
            "error": "validation_error",
            "message": "请求体校验失败，整批未受理",
            "details": exc.errors(),
        },
    )


@app.exception_handler(sqlite3.IntegrityError)
async def _integrity_error(_: Request, exc: sqlite3.IntegrityError) -> JSONResponse:
    return JSONResponse(
        status_code=409,
        content={"error": "conflict", "message": f"数据库约束冲突: {exc}", "details": []},
    )


# ------------------------------------------------------------ 基础数据建账

@app.post("/admin/paper-types", status_code=201, tags=["建账"])
def create_paper_types(items: list[PaperTypeIn], conn=Depends(get_conn)):
    version = store.load_paper_types(conn, [it.model_dump() for it in items])
    return {"version": version, "loaded": len(items)}


@app.post("/admin/answer-sheets", status_code=201, tags=["建账"])
def create_answer_sheets(items: list[AnswerSheetIn], conn=Depends(get_conn)):
    version = store.load_answer_sheets(conn, [it.model_dump() for it in items])
    return {"version": version, "loaded": len(items)}


@app.post("/admin/slot-rules", status_code=201, tags=["建账"])
def create_slot_rules(items: list[SlotRuleIn], conn=Depends(get_conn)):
    version = store.load_slot_rules(conn, [it.model_dump() for it in items])
    return {"version": version, "loaded": len(items)}


@app.post("/admin/images", status_code=201, tags=["建账"])
def create_images(items: list[dict], conn=Depends(get_conn)):
    """初始题图归属（image_id/sheet_code/slot/rule_id，可选 score）。"""
    version = store.load_images(conn, items)
    return {"version": version, "loaded": len(items)}


# ------------------------------------------------------------ 业务接口

@app.post("/corrections", tags=["更正"], status_code=200)
def correct_images(payload: CorrectionIn, conn=Depends(get_conn)):
    """批量更正题图卷号与题位，允许互换；有冲突整批退回。"""
    result = store.correct_images(
        conn, [m.model_dump() for m in payload.moves]
    )
    return result


@app.post("/scores", tags=["补分"], status_code=200)
def submit_scores(payload: ScoreIn, conn=Depends(get_conn)):
    """补报带图号和细则编号的分数；细则与图当前题位不符则整批退回。"""
    return store.submit_scores(conn, [it.model_dump() for it in payload.items])


@app.get("/score-table", response_model=ScoreTable, tags=["查询"])
def score_table(conn=Depends(get_conn)):
    """整场分表：逐卷列题分与待补题位，集齐才给总分；可反复取。"""
    return store.get_score_table(conn)


@app.get("/images", response_model=list[ImageOut], tags=["查询"])
def images(conn=Depends(get_conn)):
    return store.list_images(conn)


@app.get("/answer-sheets", tags=["查询"])
def answer_sheets(conn=Depends(get_conn)):
    return {"sheets": store.list_sheets(conn)}


@app.get("/health", tags=["运维"])
def health(conn=Depends(get_conn)):
    return {"status": "ok", "version": store.get_version(conn)}
