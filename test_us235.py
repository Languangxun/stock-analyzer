"""test_us235.py - 纳斯达克 23/5 交易时段纯函数边界测试（v7.5.34）。

官方口径：2026-12-06 21:00 ET 启动；周日 21:00 → 周五 20:00；
周一~周四 20:00-21:00 维护暂停；03:55-04:00 切换暂停；夜盘计下一交易日。
"""
from __future__ import annotations

import datetime
import unittest
from zoneinfo import ZoneInfo

import stock_gui as sg

ET = ZoneInfo("America/New_York")


def et(y, mo, d, h, mi=0):
    return datetime.datetime(y, mo, d, h, mi, tzinfo=ET)


class Us235Test(unittest.TestCase):
    def test_week_window(self):
        self.assertFalse(sg._us_235_open(et(2026, 12, 6, 20, 59)))  # 周日开盘前
        self.assertTrue(sg._us_235_open(et(2026, 12, 6, 21, 0)))    # 周日夜盘开
        self.assertTrue(sg._us_235_open(et(2026, 12, 7, 3, 0)))     # 周一凌晨夜盘
        self.assertFalse(sg._us_235_open(et(2026, 12, 11, 20, 0)))  # 周五收周
        self.assertTrue(sg._us_235_open(et(2026, 12, 11, 19, 59)))
        self.assertFalse(sg._us_235_open(et(2026, 12, 12, 12, 0)))  # 周六

    def test_daily_pauses(self):
        self.assertTrue(sg._us_235_open(et(2026, 12, 7, 19, 59)))   # 周一盘后尾
        self.assertFalse(sg._us_235_open(et(2026, 12, 7, 20, 0)))   # 维护暂停
        self.assertFalse(sg._us_235_open(et(2026, 12, 7, 20, 59)))
        self.assertTrue(sg._us_235_open(et(2026, 12, 7, 21, 0)))    # 夜盘开
        self.assertTrue(sg._us_235_open(et(2026, 12, 8, 3, 54)))    # 夜盘尾
        self.assertFalse(sg._us_235_open(et(2026, 12, 8, 3, 55)))   # 切换暂停
        self.assertTrue(sg._us_235_open(et(2026, 12, 8, 4, 0)))     # 盘前开

    def test_dst_summer(self):
        # 夏令时同一 ET 钟点窗口不变（zoneinfo 自动处理偏移）
        self.assertTrue(sg._us_235_open(et(2027, 7, 5, 22, 0)))     # 周一夜盘
        self.assertFalse(sg._us_235_open(et(2027, 7, 5, 20, 30)))   # 维护暂停
        self.assertTrue(sg._us_235_open(et(2027, 7, 6, 9, 30)))     # 常规开

    def test_trade_date(self):
        self.assertEqual(sg._us_trade_date(et(2026, 12, 6, 21, 30)),
                         "2026-12-07")   # 周日夜 → 周一
        self.assertEqual(sg._us_trade_date(et(2026, 12, 7, 0, 30)),
                         "2026-12-07")   # 周一凌晨夜盘 → 周一
        self.assertEqual(sg._us_trade_date(et(2026, 12, 7, 10, 0)),
                         "2026-12-07")   # 周一常规 → 周一
        self.assertEqual(sg._us_trade_date(et(2026, 12, 10, 21, 30)),
                         "2026-12-11")   # 周四夜 → 周五

    def test_overnight_flag(self):
        self.assertTrue(sg._us_overnight(et(2026, 12, 7, 21, 0)))
        self.assertTrue(sg._us_overnight(et(2026, 12, 7, 3, 54)))
        self.assertFalse(sg._us_overnight(et(2026, 12, 7, 4, 0)))
        self.assertFalse(sg._us_overnight(et(2026, 12, 7, 16, 0)))

    def test_phase_labels(self):
        self.assertIn("夜盘", sg._us_235_phase(et(2026, 12, 7, 22, 0)))
        self.assertIn("维护暂停", sg._us_235_phase(et(2026, 12, 7, 20, 30)))
        self.assertIn("切换暂停", sg._us_235_phase(et(2026, 12, 8, 3, 56)))
        self.assertIn("盘前", sg._us_235_phase(et(2026, 12, 8, 5, 0)))
        self.assertIn("常规", sg._us_235_phase(et(2026, 12, 8, 10, 0)))
        self.assertIn("盘后", sg._us_235_phase(et(2026, 12, 8, 17, 0)))
        self.assertIn("休市", sg._us_235_phase(et(2026, 12, 12, 12, 0)))

    def test_auto_launch_gate(self):
        old = sg.CFG.US_235
        try:
            sg.CFG.US_235 = "auto"
            self.assertFalse(sg._us_235_active(et(2026, 12, 6, 20, 59)))
            self.assertTrue(sg._us_235_active(et(2026, 12, 6, 21, 0)))
            sg.CFG.US_235 = "0"
            self.assertFalse(sg._us_235_active(et(2027, 1, 1, 12, 0)))
            sg.CFG.US_235 = "1"
            self.assertTrue(sg._us_235_active(et(2026, 1, 1, 12, 0)))
        finally:
            sg.CFG.US_235 = old


if __name__ == "__main__":
    unittest.main()
