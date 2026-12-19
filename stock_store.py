# -*- coding: utf-8 -*-
"""DuckDB/Parquet 行情存储层（新方案）。

目标：把 2600 万行 `daily_bars` 从 SQLite 行式表迁到 DuckDB 列存表，
解决「.db 太慢」的问题；后续可选导出 Parquet 做研究/备份。

特点：
- 单文件 `data/stock_cache.duckdb`；表结构与 SQLite `daily_bars` 一致；
- 主键 (code, date)，写入用 `INSERT OR REPLACE`，可覆盖同一交易日；
- 批量写入走 pandas DataFrame + `INSERT OR REPLACE ... SELECT * FROM df`，
  10k 行实测约 30ms，比 SQLite 快约两个数量级；
- `migrate_from_sqlite()` 用 DuckDB ATTACH SQLite 直接搬 2600 万行；
- `export_parquet()` 导出 Parquet，便于外部脚本/研究使用；
- 未安装 duckdb 时本模块功能不可用，但不会影响现有 SQLite 链路。
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

log = logging.getLogger("stock")

try:
    import duckdb as _duckdb
except Exception:
    _duckdb = None

try:
    import pandas as _pd
except Exception:
    _pd = None

# ---------------------------------------------------------------------------
# 路径与常量
# ---------------------------------------------------------------------------

_ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(_ROOT, "data")
DUCK_PATH = os.environ.get("STOCK_BARS_DUCKDB") or os.path.join(
    DATA_DIR, "stock_cache.duckdb")
PARQUET_DIR = os.environ.get("STOCK_BARS_PARQUET_DIR") or os.path.join(
    DATA_DIR, "parquet")

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_bars(
    code VARCHAR NOT NULL,
    date VARCHAR NOT NULL,
    open DOUBLE,
    high DOUBLE,
    low DOUBLE,
    close DOUBLE,
    vol DOUBLE,
    PRIMARY KEY(code, date)
);
"""

# SQLite 源表 → DuckDB 目标表 的统一搬运入口（暂只搬 daily_bars）
_BAR_COLS = ("code", "date", "open", "high", "low", "close", "vol")
_BAR_PH = ", ".join(["?"] * len(_BAR_COLS))
_BAR_UPSERT_SQL = (
    "INSERT OR REPLACE INTO daily_bars "
    f"({_BAR_COLS}) VALUES ({_BAR_PH})")

# ---------------------------------------------------------------------------
# DuckDB 连接
# ---------------------------------------------------------------------------


def _ensure_data_dir() -> None:
    d = os.path.dirname(DUCK_PATH)
    if d and not os.path.isdir(d):
        os.makedirs(d, exist_ok=True)


def duckdb_available() -> bool:
    """是否装了 duckdb。"""
    return _duckdb is not None


def pandas_available() -> bool:
    """是否装了 pandas（批量 upsert 依赖它）。"""
    return _pd is not None


# ---------------------------------------------------------------------------
# 跨进程单写锁（v7.5.88）
# DuckDB 同一时间只允许一个进程打开数据库文件。这里用 .duckdb.lock 做
# 进程级所有权仲裁：首个使用行情库的进程取得并持有锁文件（进程退出自动
# 释放），其余进程的 DBRouter 自动回退到 SQLite daily_bars 兼容表，避免
# 第二个窗口/脚本弹出 "Could not set lock on file ..." 的 IO Error。
# ---------------------------------------------------------------------------
_OWNER_LOCK_FD: Optional[int] = None
_OWNER_STATE: Optional[bool] = None      # None=未判定 / True=本进程拥有 / False=回退
_OWNER_MUTEX = threading.Lock()
_FALLBACK_LOGGED = False


def _lock_path() -> str:
    return DUCK_PATH + ".lock"


def _try_lock_fd(fd: int) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            try:
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b" ")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                return False
        import fcntl
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    except Exception:
        return False


def _unlock_fd(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            except Exception:
                pass
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except Exception:
                pass
    except Exception:
        pass


def _lock_holder() -> str:
    try:
        with open(_lock_path(), encoding="ascii", errors="ignore") as f:
            return f.read().strip()
    except Exception:
        return ""


def _claim_owner() -> bool:
    """尝试取得本进程的 DuckDB 单写权（进程生命周期内缓存结果）。"""
    global _OWNER_LOCK_FD, _OWNER_STATE
    with _OWNER_MUTEX:
        if _OWNER_STATE is not None:
            return _OWNER_STATE
        if not duckdb_available():
            _OWNER_STATE = False
            return False
        _ensure_data_dir()
        try:
            fd = os.open(_lock_path(), os.O_CREAT | os.O_RDWR, 0o644)
        except Exception:
            _OWNER_STATE = False
            return False
        if not _try_lock_fd(fd):
            try:
                os.close(fd)
            except Exception:
                pass
            _OWNER_STATE = False
            return False
        try:
            os.ftruncate(fd, 0)
            os.write(fd, str(os.getpid()).encode("ascii"))
            os.lseek(fd, 0, os.SEEK_SET)
        except Exception:
            pass
        _OWNER_LOCK_FD = fd
        _OWNER_STATE = True
        return True


def _release_owner() -> None:
    global _OWNER_LOCK_FD, _OWNER_STATE
    with _OWNER_MUTEX:
        fd = _OWNER_LOCK_FD
        _OWNER_LOCK_FD = None
        _OWNER_STATE = False
        if fd is not None:
            _unlock_fd(fd)
            try:
                os.close(fd)
            except Exception:
                pass


def duck_owner() -> bool:
    """当前进程是否拥有 DuckDB 单写权；False 时 DBRouter 走 SQLite。"""
    st = _OWNER_STATE
    if st is not None:
        return st                     # 进程生命周期内只判定一次（热路径免锁）
    return _claim_owner()


def storage_mode() -> str:
    return "duckdb" if duck_owner() else "sqlite-fallback"


def _log_fallback_once() -> None:
    global _FALLBACK_LOGGED
    if _FALLBACK_LOGGED:
        return
    _FALLBACK_LOGGED = True
    who = _lock_holder()
    log.warning(
        "DuckDB 行情库正被另一进程%s占用，本实例自动使用 SQLite 兼容模式"
        "（daily_bars 读写回退 stock_cache.db；DuckDB 为单写锁，建议只保留"
        "一个主窗口）", f"（PID {who}）" if who else "")


def _is_lock_exc(e: Exception) -> bool:
    s = str(e).lower()
    return ("could not set lock" in s or "conflicting lock" in s
            or "正被另一进程" in str(e) or "被另一进程占用" in str(e))


def _open_duck() -> Any:
    """打开 DuckDB 文件连接；不存在时自动创建（需持有进程单写锁）。"""
    if not duckdb_available():
        raise RuntimeError("duckdb 未安装")
    if not _claim_owner():
        raise RuntimeError(
            "DuckDB行情库正被另一进程占用（单写锁）；本进程应使用 SQLite "
            "兼容模式")
    _ensure_data_dir()
    try:
        return _duckdb.connect(DUCK_PATH)
    except Exception as e:
        if _is_lock_exc(e):
            _release_owner()
            raise RuntimeError(
                "DuckDB行情库被另一进程占用（请关闭已运行的窗口/任务后重试）"
            ) from e
        raise


def open_duck() -> Any:
    """打开 DuckDB 连接（调用方负责 close）。"""
    return _open_duck()


_DUCK_TLS = threading.local()


def _thread_duck() -> Any:
    """线程本地 DuckDB 连接复用（v7.5.91 性能优化）。

    DBRouter 每次 db_conn 都重新 connect/close 耗时约 25ms；改为每线程
    首次打开并复用一个连接（确保 schema），后续查询零建连开销。连接
    随线程/进程存活，进程退出由 OS 回收。"""
    con = getattr(_DUCK_TLS, "con", None)
    if con is not None:
        return con
    con = _open_duck()
    try:
        ensure_schema(con)
    except Exception:
        try:
            con.close()
        except Exception:
            pass
        raise
    _DUCK_TLS.con = con
    return con


def ensure_schema(con: Optional[Any] = None) -> None:
    """确保 `daily_bars` 表存在（主键 code,date）。"""
    close_after = False
    con2 = con
    if con2 is None:
        con2 = _open_duck()
        close_after = True
    try:
        con2.execute(SCHEMA)
    finally:
        if close_after:
            con2.close()


def duck_status() -> Dict[str, Any]:
    """返回 DuckDB 库当前状态（表是否存在/行数/文件大小/单写权归属）。"""
    out: Dict[str, Any] = {"duckdb": duckdb_available(),
                           "path": DUCK_PATH,
                           "exists": os.path.exists(DUCK_PATH)}
    if not duckdb_available():
        return out
    if out["exists"]:
        out["size_mb"] = round(os.path.getsize(DUCK_PATH) / 1e6, 1)
    if not _claim_owner():
        out["mode"] = "sqlite-fallback"
        who = _lock_holder()
        out["error"] = ("DuckDB 行情库正被另一进程"
                        + (f"（PID {who}）" if who else "")
                        + "占用；本进程使用 SQLite 兼容模式")
        return out
    out["mode"] = "duckdb"
    try:
        con = _open_duck()
    except Exception as e:
        out["error"] = str(e)
        return out
    try:
        out["table"] = bool(con.execute(
            "SELECT 1 FROM information_schema.tables "
            "WHERE table_name='daily_bars'").fetchone())
        if out["table"]:
            out["rows"] = int(con.execute(
                "SELECT COUNT(*) FROM daily_bars").fetchone()[0])
    except Exception as e:
        out["error"] = str(e)
    finally:
        try:
            con.close()
        except Exception:
            pass
    return out


# ---------------------------------------------------------------------------
# 迁移 / 导出
# ---------------------------------------------------------------------------


def migrate_from_sqlite(sqlite_path: str, progress=None) -> Dict[str, Any]:
    """把 SQLite `daily_bars` 全量搬到 DuckDB。

    用 DuckDB ATTACH SQLite 源库，避免逐行 Python 循环；实测 2600 万行
    约 1 分钟左右。若目标表已有数据，采用 `INSERT OR REPLACE` 幂等覆盖。"""
    if not duckdb_available():
        raise RuntimeError("duckdb 未安装")
    if not os.path.exists(sqlite_path):
        raise FileNotFoundError(sqlite_path)
    ensure_schema()
    t0 = time.time()
    con = _open_duck()
    try:
        con.execute(SCHEMA)
        src = os.path.abspath(sqlite_path)
        con.execute("ATTACH ? AS src (TYPE SQLITE)", [src])
        n = int(con.execute("SELECT COUNT(*) FROM src.daily_bars").fetchone()[0])
        if progress:
            progress(f"开始迁移 {n} 行")
        # 主键在目标表上，INSERT OR REPLACE 可幂等覆盖（重复行会更新）。
        con.execute(
            "INSERT OR REPLACE INTO daily_bars "
            "SELECT code,date,open,high,low,close,vol FROM src.daily_bars")
        out = {"rows": n, "took_s": round(time.time() - t0, 1)}
        if progress:
            progress(f"迁移完成 {n} 行，耗时 {out['took_s']}s")
        return out
    finally:
        try:
            con.close()
        except Exception:
            pass


def export_parquet(path: Optional[str] = None) -> Dict[str, Any]:
    """把 `daily_bars` 导出成单个 Parquet 文件（研究/备份用）。"""
    if not duckdb_available():
        raise RuntimeError("duckdb 未安装")
    path = path or os.path.join(PARQUET_DIR, "daily_bars.parquet")
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    con = _open_duck()
    try:
        con.execute(SCHEMA)
        con.execute(
            "COPY (SELECT code,date,open,high,low,close,vol FROM daily_bars) "
            f"TO '{path}' (FORMAT PARQUET)")
        return {"path": path,
                "size_mb": round(os.path.getsize(path) / 1e6, 1)}
    finally:
        try:
            con.close()
        except Exception:
            pass


def export_parquet_by_code(out_dir: Optional[str] = None) -> Dict[str, Any]:
    """按 code 导出 Parquet 分片（每只股票一个文件，便于外部脚本按需读取）。"""
    if not duckdb_available():
        raise RuntimeError("duckdb 未安装")
    out_dir = out_dir or os.path.join(PARQUET_DIR, "by_code")
    os.makedirs(out_dir, exist_ok=True)
    con = _open_duck()
    n = 0
    try:
        con.execute(SCHEMA)
        codes = [r[0] for r in con.execute(
            "SELECT DISTINCT code FROM daily_bars ORDER BY code").fetchall()]
        for code in codes:
            path = os.path.join(out_dir, f"{code}.parquet")
            con.execute(
                f"COPY (SELECT code,date,open,high,low,close,vol "
                f"FROM daily_bars WHERE code='{code}') "
                f"TO '{path}' (FORMAT PARQUET)")
            n += 1
        return {"dir": out_dir, "files": n}
    finally:
        try:
            con.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 读写接口（后续逐步替换 get_daily / backfill 等路径）
# ---------------------------------------------------------------------------


def bars_read(code: str, limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """读一只股票的全部/最近 limit 根日K（date 升序）。"""
    con = _open_duck()
    try:
        con.execute(SCHEMA)
        q = ("SELECT code,date,open,high,low,close,vol FROM daily_bars "
             "WHERE code=? ORDER BY date")
        if limit:
            q += f" LIMIT {int(limit)}"
        rows = con.execute(q, [code]).fetchall()
        return [{"code": r[0], "date": r[1], "open": r[2], "high": r[3],
                 "low": r[4], "close": r[5], "vol": r[6] or 0.0}
                for r in rows]
    finally:
        try:
            con.close()
        except Exception:
            pass


def bars_read_many(codes: Sequence[str]) -> Dict[str, List[Dict[str, Any]]]:
    """按 code 批量读日K，返回 {code: [row,...]}。"""
    if not codes:
        return {}
    con = _open_duck()
    try:
        con.execute(SCHEMA)
        ph = ", ".join(["?"] * len(codes))
        rows = con.execute(
            f"SELECT code,date,open,high,low,close,vol FROM daily_bars "
            f"WHERE code IN ({ph}) ORDER BY code,date",
            list(codes)).fetchall()
        out: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            out.setdefault(r[0], []).append(
                {"date": r[1], "open": r[2], "high": r[3], "low": r[4],
                 "close": r[5], "vol": r[6] or 0.0})
        return out
    finally:
        try:
            con.close()
        except Exception:
            pass


def bars_last_date(code: str) -> Optional[str]:
    """读一只股票的最新交易日；无数据返回 None。"""
    con = _open_duck()
    try:
        con.execute(SCHEMA)
        r = con.execute("SELECT MAX(date) FROM daily_bars WHERE code=?",
                        [code]).fetchone()
        return r[0] if r and r[0] else None
    finally:
        try:
            con.close()
        except Exception:
            pass


def bars_scan_summary() -> Dict[str, Any]:
    """全库统计：行数 / 股票数 / 最大交易日 / >=2000 根的股票数。"""
    con = _open_duck()
    try:
        con.execute(SCHEMA)
        total = int(con.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0])
        codes = int(con.execute(
            "SELECT COUNT(DISTINCT code) FROM daily_bars").fetchone()[0])
        mx = con.execute("SELECT MAX(date) FROM daily_bars").fetchone()[0]
        ge2000 = int(con.execute(
            "SELECT COUNT(*) FROM (SELECT code FROM daily_bars "
            "GROUP BY code HAVING COUNT(*)>=2000)").fetchone()[0])
        return {"total": total, "codes": codes, "max": mx,
                "ge2000": ge2000}
    finally:
        try:
            con.close()
        except Exception:
            pass


def bars_upsert(rows: Iterable[Dict[str, Any]], progress=None) -> Dict[str, Any]:
    """批量写入 daily_bars（幂等 upsert；依赖 pandas 做批量加速）。"""
    if not duckdb_available():
        raise RuntimeError("duckdb 未安装")
    if not pandas_available():
        raise RuntimeError("pandas 未安装")
    rows = list(rows or [])
    if not rows:
        return {"rows": 0}
    # 兼容 SQLite 行格式：date/open/high/low/close/vol
    df = _pd.DataFrame(rows)
    need = list(_BAR_COLS)
    for c in need:
        if c not in df.columns:
            raise ValueError(f"缺少列 {c}")
    df = df[need]
    t0 = time.time()
    con = _open_duck()
    try:
        con.execute(SCHEMA)
        con.execute("INSERT OR REPLACE INTO daily_bars SELECT * FROM df")
        return {"rows": len(rows),
                "took_ms": round((time.time() - t0) * 1000, 1)}
    finally:
        try:
            con.close()
        except Exception:
            pass


def bars_upsert_raw(con: Any, rows: Iterable[Sequence[Any]]) -> Dict[str, Any]:
    """在已有连接上批量写入 daily_bars（不建 schema、不关连接）。"""
    rows = list(rows or [])
    if not rows:
        return {"rows": 0}
    t0 = time.time()
    ph = ", ".join(["(?,?,?,?,?,?,?)"] * len(rows))
    flat: List[Any] = []
    for r in rows:
        flat.extend(r)
    con.execute(f"INSERT OR REPLACE INTO daily_bars VALUES {ph}", flat)
    return {"rows": len(rows),
            "took_ms": round((time.time() - t0) * 1000, 1)}


def bars_delete(code: str) -> None:
    """删除一只股票的全部日K。"""
    con = _open_duck()
    try:
        con.execute(SCHEMA)
        con.execute("DELETE FROM daily_bars WHERE code=?", [code])
    finally:
        try:
            con.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# db_conn 兼容路由层
# ---------------------------------------------------------------------------


class _DuckResult:
    """DuckDB 查询结果的 sqlite-cursor 风格包装。"""

    def __init__(self, cur: Any) -> None:
        self.cur = cur
        self.description = getattr(cur, "description", None)

    def fetchone(self) -> Any:
        return self.cur.fetchone()

    def fetchall(self) -> Any:
        return self.cur.fetchall()

    def fetchmany(self, size: int = 1) -> Any:
        return self.cur.fetchmany(size)

    def __iter__(self) -> Any:
        rows = self.cur.fetchall()
        return iter(rows)

    def __len__(self) -> int:
        return len(self.cur.fetchall())


def _is_daily_bars_sql(sql: str) -> bool:
    """粗判一条 SQL 是否只涉及 daily_bars（没有其他表）。"""
    s = sql.lower()
    if "daily_bars" not in s:
        return False
    # 遇到 join 其他表就退回 SQLite，避免跨库 join 语义差异。
    for kw in ("join", "from stocks", "from adjust", "from failed",
               "from delisted", "from meta", "from quote_cache",
               "from f10_cache", "from minute_cache"):
        if kw in s:
            return False
    return True


class DBRouter:
    """在 SQLite 与 DuckDB 之间按 SQL 语义自动路由的连接包装。

    - SQL 涉及 `daily_bars` 且没有其他表 → DuckDB
    - 其余 SQL（stocks/adjust/failed/meta 等）→ 原 SQLite
    """

    def __init__(self, sqlite_conn: Any) -> None:
        self.sqlite = sqlite_conn
        self.duck: Optional[Any] = None
        self.duck_failed = False

    def _duck_conn(self) -> Any:
        if self.duck is None:
            self.duck = _thread_duck()       # 线程本地复用连接（不随 close 关闭）
        return self.duck

    def _drop_duck(self) -> None:
        self.duck_failed = True
        if self.duck is not None:
            try:
                self.duck.close()
            except Exception:
                pass
            self.duck = None
            try:
                _DUCK_TLS.con = None
            except Exception:
                pass
        _log_fallback_once()

    def _route_duck(self, fn) -> Any:
        if not self.duck_failed and duck_owner():
            try:
                return _DuckResult(fn(self._duck_conn()))
            except Exception as e:
                if not _is_lock_exc(e):
                    raise
                self._drop_duck()
        return None

    def execute(self, sql: str, params: Any = ()) -> Any:
        if _is_daily_bars_sql(sql):
            res = self._route_duck(lambda c: c.execute(sql, params))
            if res is not None:
                return res
        return self.sqlite.execute(sql, params)

    def executemany(self, sql: str, seq: Iterable[Any]) -> Any:
        if _is_daily_bars_sql(sql):
            rows = list(seq or [])
            if not self.duck_failed and duck_owner():
                try:
                    return _DuckResult(
                        self._duck_conn().executemany(sql, rows))
                except Exception as e:
                    if not _is_lock_exc(e):
                        raise
                    self._drop_duck()
            return self.sqlite.executemany(sql, rows)
        return self.sqlite.executemany(sql, seq)

    def executescript(self, sql: str) -> None:
        # init_db 等多语句脚本：原样走 SQLite（daily_bars 兼容表保留）
        self.sqlite.executescript(sql)

    def commit(self) -> None:
        try:
            self.sqlite.commit()
        except Exception:
            pass
        # DuckDB 连接为线程本地复用且 autocommit，无需每次显式 commit
        # （避免多连接共享时误提交其它上下文的事务）。

    def rollback(self) -> None:
        try:
            self.sqlite.rollback()
        except Exception:
            pass

    def close(self) -> None:
        # DuckDB 连接为线程本地复用（DuckDB autocommit），不在此关闭；
        # 仅关闭本次的 SQLite 连接。
        try:
            self.sqlite.close()
        except Exception:
            pass


def router(sqlite_conn: Any) -> Any:
    """返回可替代 `sqlite3.Connection` 的路由连接。

    v7.5.88：未取得 DuckDB 单写权（另一进程已打开行情库）时直接返回原
    SQLite 连接，daily_bars 透明走 stock_cache.db 兼容表，避免锁冲突报错。
    """
    if not duckdb_available():
        return sqlite_conn
    if not duck_owner():
        _log_fallback_once()
        return sqlite_conn
    return DBRouter(sqlite_conn)
