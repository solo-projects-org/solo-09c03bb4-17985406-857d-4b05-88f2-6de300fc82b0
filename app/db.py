"""SQLite 连接管理。

- 数据库文件路径由环境变量 ``GRADING_DB`` 决定（默认 /data/grading.db）。
- 每个请求取一个独立连接，请求结束关闭；写操作统一用 IMMEDIATE 事务，
  WAL 模式下写入串行化，读请求永远基于某一份已提交快照。
"""
from __future__ import annotations

import os
import sqlite3
from typing import Iterator

def _db_path() -> str:
    # 动态读取，便于测试通过环境变量切换独立库
    return os.environ.get("GRADING_DB", "/data/grading.db")


def connect(db_path: str | None = None) -> sqlite3.Connection:
    path = db_path or _db_path()
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def get_conn() -> Iterator[sqlite3.Connection]:
    """FastAPI 依赖：请求级连接（普通生成器，由 FastAPI 负责关闭）。"""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()
