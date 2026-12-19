#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 SQLite `daily_bars` 迁到 DuckDB（新存储层）。

用法：
  python3 tools/migrate_bars.py            # 默认迁移 ./stock_cache.db
  python3 tools/migrate_bars.py --from ./stock_cache.db
  python3 tools/migrate_bars.py --export-parquet
"""

from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import stock_store as ss


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="src",
                    default=os.path.join(ROOT, "stock_cache.db"))
    ap.add_argument("--export-parquet", action="store_true")
    args = ap.parse_args()
    if not ss.duckdb_available():
        print("duckdb 未安装：请在 .venv 里 `pip install duckdb`")
        return 2
    st = ss.duck_status()
    print("DuckDB 状态:", st)
    if st.get("mode") == "sqlite-fallback":
        print("DuckDB 行情库正被另一进程占用（如已打开的 GUI），请先关闭后重试。")
        return 3
    if not os.path.exists(args.src):
        print("源 SQLite 不存在:", args.src)
        return 2
    res = ss.migrate_from_sqlite(args.src, progress=lambda s: print(s, flush=True))
    print("迁移结果:", res)
    if args.export_parquet:
        try:
            pq = ss.export_parquet()
            print("Parquet 导出:", pq)
        except Exception as e:
            print("Parquet 导出失败:", e)
    print("DuckDB 状态:", ss.duck_status())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
