#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 stock-analyzer 宣传 PPT（v7.5.63）。

用法：
    /tmp/opencode/pptenv/bin/python promo/make_promo_ppt.py
依赖：python-pptx
素材：assets/logo.png、assets/smlogo.png、promo/assets/quant_dashboard.png
数据来源：README.md / ARCHITECTURE.md / reports/selection_validation_*.md /
          reports/sm701_quality_picks.md / external/sm701_cloud.py（均在本仓库）
"""
import os
import random

from lxml import etree
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION
from pptx.enum.shapes import MSO_CONNECTOR, MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(HERE, "stock-analyzer_宣传_v7.5.63.pptx")
LOGO = os.path.join(ROOT, "assets", "logo.png")
SMLOGO = os.path.join(ROOT, "assets", "smlogo.png")
SHOT = os.path.join(HERE, "assets", "quant_dashboard.png")
PLATFORM_SHOT = os.path.join(HERE, "assets", "platform_home.png")

# ---------------------------------------------------------------- 主题
BG = "0B0E11"
SURFACE = "151A21"
SURFACE2 = "1E2530"
PANEL = "10151C"
CODE_BG = "0F141B"
TEXT = "E6EDF3"
MUTED = "8B98A9"
ACCENT = "4D6BFE"
ACCENT2 = "A371F7"
UP = "3FB950"
DOWN = "F85149"
WARN = "D29922"
BORDER = "1E2938"
HL_BG = "1B2A4A"
FONT = "Noto Sans CJK SC"
MONO = "Noto Sans Mono CJK SC"

SW, SH = 13.333, 7.5
TOTAL = 18


# ---------------------------------------------------------------- 基础工具
def rgb(h):
    return RGBColor.from_string(h)


def set_run(run, size=12, bold=False, color=TEXT, font=FONT, italic=False):
    f = run.font
    f.size = Pt(size)
    f.bold = bold
    f.italic = italic
    f.color.rgb = rgb(color)
    f.name = font
    rPr = run._r.get_or_add_rPr()
    anchor = rPr.find(qn("a:latin"))
    for tag in ("a:ea", "a:cs"):
        el = rPr.find(qn(tag))
        if el is None:
            el = etree.Element(qn(tag))
            if anchor is not None:
                anchor.addnext(el)
            else:
                rPr.append(el)
        el.set("typeface", font)
        anchor = el
    return run


def textbox(slide, x, y, w, h, anchor=MSO_ANCHOR.TOP):
    tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = anchor
    return tb, tf


def para(tf, text, size=12, bold=False, color=TEXT, first=False, space_after=4,
         align=PP_ALIGN.LEFT, line=None, font=FONT, space_before=0):
    p = tf.paragraphs[0] if first else tf.add_paragraph()
    p.alignment = align
    p.space_after = Pt(space_after)
    p.space_before = Pt(space_before)
    if line:
        p.line_spacing = line
    r = p.add_run()
    r.text = text
    set_run(r, size, bold, color, font)
    return p


def rich(tf, segs, size=12, first=False, space_after=4, line=None, align=PP_ALIGN.LEFT,
         space_before=0):
    """segs: [(text, {bold/color/size/font}), ...]"""
    p = tf.paragraphs[0] if first else tf.add_paragraph()
    p.alignment = align
    p.space_after = Pt(space_after)
    p.space_before = Pt(space_before)
    if line:
        p.line_spacing = line
    for text, st in segs:
        r = p.add_run()
        r.text = text
        set_run(r, st.get("size", size), st.get("bold", False),
                st.get("color", TEXT), st.get("font", FONT))
    return p


def bullet(tf, lead, rest="", size=11, first=False, color=TEXT, dot=ACCENT,
           space_after=6, line=1.18):
    segs = [("▪ ", {"color": dot, "bold": True, "size": size})]
    if lead:
        segs.append((lead, {"bold": True, "color": TEXT, "size": size}))
    if rest:
        segs.append((rest, {"color": color, "size": size}))
    return rich(tf, segs, size=size, first=first, space_after=space_after, line=line)


def rect(slide, x, y, w, h, fill=SURFACE, line=None, radius=None, lw=1.0):
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if radius else MSO_SHAPE.RECTANGLE
    sh = slide.shapes.add_shape(shape_type, Inches(x), Inches(y), Inches(w), Inches(h))
    if radius:
        sh.adjustments[0] = radius
    if fill is None:
        sh.fill.background()
    else:
        sh.fill.solid()
        sh.fill.fore_color.rgb = rgb(fill)
    if line:
        sh.line.color.rgb = rgb(line)
        sh.line.width = Pt(lw)
    else:
        sh.line.fill.background()
    sh.shadow.inherit = False
    sh.text_frame.word_wrap = True
    return sh


def card(slide, x, y, w, h, fill=SURFACE, line=BORDER, radius=0.05):
    return rect(slide, x, y, w, h, fill=fill, line=line, radius=radius)


def line_h(slide, x, y, w, color=BORDER, lw=1.0):
    c = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x), Inches(y),
                                   Inches(x + w), Inches(y))
    c.line.color.rgb = rgb(color)
    c.line.width = Pt(lw)
    return c


def arrow(slide, x, y, w, color=ACCENT):
    sh = slide.shapes.add_shape(MSO_SHAPE.RIGHT_ARROW, Inches(x), Inches(y),
                                Inches(w), Inches(0.22))
    sh.fill.solid()
    sh.fill.fore_color.rgb = rgb(color)
    sh.line.fill.background()
    sh.shadow.inherit = False
    return sh


# ---------------------------------------------------------------- 版式
def new_slide(prs):
    s = prs.slides.add_slide(prs.slide_layouts[6])
    rect(s, 0, 0, SW, SH, fill=BG)
    return s


def header(slide, title, sub=None, tag=None):
    rect(slide, 0.6, 0.46, 0.075, 0.44, fill=ACCENT)
    _, tf = textbox(slide, 0.8, 0.36, 10.2, 0.62)
    para(tf, title, size=25, bold=True, first=True, space_after=0)
    if sub:
        _, tf2 = textbox(slide, 0.8, 0.98, 11.3, 0.32)
        para(tf2, sub, size=11.5, color=MUTED, first=True, space_after=0)
    if tag:
        pill = rect(slide, 11.55, 0.42, 1.18, 0.36, fill=ACCENT, radius=0.5)
        tf3 = pill.text_frame
        tf3.margin_left = tf3.margin_right = tf3.margin_top = tf3.margin_bottom = 0
        tf3.vertical_anchor = MSO_ANCHOR.MIDDLE
        para(tf3, tag, size=11, bold=True, color="FFFFFF", first=True,
             align=PP_ALIGN.CENTER, space_after=0)


def footer(slide, idx):
    line_h(slide, 0.6, 7.0, SW - 1.2, color=BORDER, lw=0.75)
    _, tf = textbox(slide, 0.6, 7.07, 9.0, 0.24)
    para(tf, "stock-analyzer v7.5.63 · 宣传材料 · 所有输出仅为历史数据的统计推断与研究用途，不构成投资建议",
         size=8.5, color=MUTED, first=True, space_after=0)
    _, tf2 = textbox(slide, 11.2, 7.07, 1.53, 0.24)
    para(tf2, "%d / %d" % (idx, TOTAL), size=8.5, color=MUTED, first=True,
         align=PP_ALIGN.RIGHT, space_after=0)


def note(slide, text, y=6.62, x=0.6, w=12.13, size=9.5, color=MUTED):
    _, tf = textbox(slide, x, y, w, 0.34)
    para(tf, text, size=size, color=color, first=True, space_after=0, line=1.15)


def kpi(slide, x, y, w, h, value, label, color=ACCENT):
    card(slide, x, y, w, h)
    _, tf = textbox(slide, x + 0.1, y + 0.16, w - 0.2, h - 0.3, anchor=MSO_ANCHOR.MIDDLE)
    para(tf, value, size=20, bold=True, color=color, first=True,
         align=PP_ALIGN.CENTER, space_after=2)
    para(tf, label, size=9.5, color=MUTED, align=PP_ALIGN.CENTER, space_after=0)


def feature_row(slide, x, y, w, title, desc, color=ACCENT, tsize=12.5, dsize=10.5):
    rect(slide, x, y + 0.06, 0.05, 0.22, fill=color)
    _, tf = textbox(slide, x + 0.16, y, w - 0.16, 0.68)
    para(tf, title, size=tsize, bold=True, first=True, space_after=2)
    para(tf, desc, size=dsize, color=MUTED, space_after=0, line=1.15)


def add_table(slide, x, y, w, data, col_w=None, row_h=0.32, size=10,
              hl_rows=(), hl_cells=(), first_col_left=True, header_color=MUTED):
    rows, cols = len(data), len(data[0])
    gf = slide.shapes.add_table(rows, cols, Inches(x), Inches(y), Inches(w),
                                Inches(row_h * rows))
    tbl = gf.table
    tbl.first_row = True
    tbl.horz_banding = False
    tblPr = tbl._tbl.find(qn("a:tblPr"))
    sid = tblPr.find(qn("a:tableStyleId"))
    if sid is None:
        sid = etree.SubElement(tblPr, qn("a:tableStyleId"))
    sid.text = "{2D5ABB26-0587-4C30-8999-92F81FD0307C}"      # No Style, No Grid
    if col_w:
        total = float(sum(col_w))
        for j, cw in enumerate(col_w):
            tbl.columns[j].width = Emu(int(Inches(w) * cw / total))
    for i in range(rows):
        tbl.rows[i].height = Inches(row_h)
        for j in range(cols):
            cell = tbl.cell(i, j)
            cell.margin_left = Inches(0.07)
            cell.margin_right = Inches(0.05)
            cell.margin_top = Inches(0.01)
            cell.margin_bottom = Inches(0.01)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.fill.solid()
            if i == 0:
                cell.fill.fore_color.rgb = rgb(SURFACE2)
            elif i in hl_rows or (i, j) in hl_cells:
                cell.fill.fore_color.rgb = rgb(HL_BG)
            else:
                cell.fill.fore_color.rgb = rgb(SURFACE if i % 2 else PANEL)
            tf = cell.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT if (j == 0 and first_col_left) else PP_ALIGN.CENTER
            r = p.add_run()
            r.text = str(data[i][j])
            strong = i == 0 or i in hl_rows or (i, j) in hl_cells
            set_run(r, size=size, bold=strong,
                    color=header_color if i == 0 else TEXT)
    return gf


def code_block(slide, x, y, w, h, lines, size=10, title=None):
    card(slide, x, y, w, h, fill=CODE_BG, line=BORDER, radius=0.04)
    ty = y + 0.13
    if title:
        _, tf = textbox(slide, x + 0.2, ty, w - 0.4, 0.24)
        para(tf, title, size=10, bold=True, color=ACCENT2, first=True, space_after=0)
        ty += 0.3
    _, tf = textbox(slide, x + 0.2, ty, w - 0.4, h - (ty - y) - 0.12)
    for i, ln in enumerate(lines):
        txt, col = (ln, TEXT) if isinstance(ln, str) else ln
        p = para(tf, txt if txt else " ", size=size, color=col, first=(i == 0),
                 space_after=1, font=MONO, line=1.12)
    return tf


def _chart_area_nofill(ch):
    cs = ch._chartSpace
    spPr = cs.find(qn("c:spPr"))
    if spPr is None:
        spPr = etree.Element(qn("c:spPr"))
        cs.find(qn("c:chart")).addnext(spPr)
    for child in list(spPr):
        spPr.remove(child)
    etree.SubElement(spPr, qn("a:noFill"))
    ln = etree.SubElement(spPr, qn("a:ln"))
    etree.SubElement(ln, qn("a:noFill"))


def bar_chart(slide, x, y, w, h, cats, series, colors, fmt='0.0"%"',
              legend=True, label_size=9, gap=70, overlap=-12, ymin=None, ymax=None,
              point_colors=None):
    cd = CategoryChartData()
    cd.categories = cats
    for name, vals in series:
        cd.add_series(name, vals)
    gf = slide.shapes.add_chart(XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(x), Inches(y),
                                Inches(w), Inches(h), cd)
    ch = gf.chart
    ch.has_title = False
    ch.font.size = Pt(10)
    ch.font.name = FONT
    ch.font.color.rgb = rgb(MUTED)
    ch.has_legend = legend
    if legend:
        ch.legend.position = XL_LEGEND_POSITION.TOP
        ch.legend.include_in_layout = False
        ch.legend.font.size = Pt(10)
        ch.legend.font.color.rgb = rgb(TEXT)
    plot = ch.plots[0]
    plot.gap_width = gap
    plot.overlap = overlap
    for s, c in zip(plot.series, colors):
        s.format.fill.solid()
        s.format.fill.fore_color.rgb = rgb(c)
        s.format.line.fill.background()
    if point_colors:
        for i, c in enumerate(point_colors):
            pt = plot.series[0].points[i]
            pt.format.fill.solid()
            pt.format.fill.fore_color.rgb = rgb(c)
            pt.format.line.fill.background()
    plot.has_data_labels = True
    dl = plot.data_labels
    dl.number_format = fmt
    dl.number_format_is_linked = False
    dl.position = XL_LABEL_POSITION.OUTSIDE_END
    dl.font.size = Pt(label_size)
    dl.font.bold = True
    dl.font.color.rgb = rgb(TEXT)
    va = ch.value_axis
    va.has_major_gridlines = True
    va.major_gridlines.format.line.color.rgb = rgb(BORDER)
    va.major_gridlines.format.line.width = Pt(0.75)
    va.tick_labels.font.size = Pt(9)
    va.tick_labels.font.color.rgb = rgb(MUTED)
    va.format.line.fill.background()
    if ymin is not None:
        va.minimum_scale = ymin
    if ymax is not None:
        va.maximum_scale = ymax
    ca = ch.category_axis
    ca.tick_labels.font.size = Pt(10)
    ca.tick_labels.font.color.rgb = rgb(TEXT)
    ca.format.line.color.rgb = rgb(BORDER)
    _chart_area_nofill(ch)
    return ch


def _mini_candles(slide, x, y, w, h, rng, n=12, bull=True):
    """在 (x,y,w,h) 内画一串蜡烛 + MA 线；返回收盘价点（英寸坐标）。"""
    step = w / n
    price = rng.uniform(0.35, 0.55) * h
    pts = []
    for i in range(n):
        up = rng.random() < (0.58 if bull else 0.42)
        delta = rng.uniform(0.04, 0.16) * h * (1 if up else -1)
        o = price
        c = min(max(o + delta, 0.08 * h), 0.92 * h)
        hi = min(max(o, c) + rng.uniform(0.02, 0.08) * h, 0.98 * h)
        lo = max(min(o, c) - rng.uniform(0.02, 0.08) * h, 0.02 * h)
        col = UP if c >= o else DOWN
        cx = x + i * step + step * 0.5
        bw = step * 0.52
        rect(slide, cx - 0.006, y + h - hi, 0.012, hi - lo, fill=col)
        rect(slide, cx - bw / 2, y + h - max(o, c), bw, max(abs(c - o), 0.02), fill=col)
        pts.append((cx, y + h - c))
        price = c
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        cn = slide.shapes.add_connector(MSO_CONNECTOR.STRAIGHT, Inches(x1), Inches(y1),
                                        Inches(x2), Inches(y2))
        cn.line.color.rgb = rgb(ACCENT2)
        cn.line.width = Pt(1.0)
    return pts


def ui_mock(slide, x, y, w, h):
    card(slide, x, y, w, h, fill="0E131A", line=BORDER, radius=0.025)
    tabs = ["sh600519 贵州茅台", "hk00700 腾讯控股", "usAAPL Apple", "cryptoBTC/USDT"]
    tw = (w - 0.24) / 4
    for i, t in enumerate(tabs):
        tx = x + 0.12 + i * tw
        card(slide, tx, y + 0.1, tw - 0.05, 0.26,
             fill=SURFACE2 if i == 0 else "121821",
             line=ACCENT if i == 0 else BORDER, radius=0.25)
        _, tf = textbox(slide, tx + 0.08, y + 0.145, tw - 0.2, 0.2)
        para(tf, t, size=7.5, color=TEXT if i == 0 else MUTED, first=True, space_after=0)
    # 自选池
    wl_w = 0.95
    card(slide, x + 0.12, y + 0.46, wl_w, h - 0.58, fill="111720", line=BORDER, radius=0.04)
    _, tf = textbox(slide, x + 0.2, y + 0.54, wl_w - 0.16, 0.2)
    para(tf, "自选池", size=8, bold=True, color=MUTED, first=True, space_after=0)
    rows = [("sh600519", "+1.08%", UP), ("sz300750", "+2.09%", UP),
            ("hk00700", "-0.63%", DOWN), ("usAAPL", "-0.81%", DOWN),
            ("BTCUSDT", "-1.20%", DOWN), ("fuRB0", "+0.35%", UP)]
    for i, (nm, chg, c) in enumerate(rows):
        yy = y + 0.82 + i * 0.36
        _, tf = textbox(slide, x + 0.2, yy, wl_w - 0.16, 0.32)
        para(tf, nm, size=7.5, color=TEXT, first=True, space_after=0)
        para(tf, chg, size=7, color=c, space_after=0)
    # 右侧 AI 栏
    sb_w = 1.12
    sx = x + w - 0.12 - sb_w
    card(slide, sx, y + 0.46, sb_w, h - 0.58, fill="111720", line=BORDER, radius=0.04)
    _, tf = textbox(slide, sx + 0.08, y + 0.54, sb_w - 0.16, 0.2)
    para(tf, "AI Agent", size=8, bold=True, color=ACCENT2, first=True, space_after=0)
    bubbles = [("形态：上升三角\n量能温和放大", False),
               ("相似样本次日\n上行 56%", False),
               ("结论：观察\n不改判原策略", True)]
    by = y + 0.82
    for txt, mine in bubbles:
        bh = 0.52
        card(slide, sx + 0.08, by, sb_w - 0.16, bh,
             fill=HL_BG if mine else SURFACE2, line=ACCENT if mine else BORDER,
             radius=0.12)
        _, tf = textbox(slide, sx + 0.14, by + 0.07, sb_w - 0.28, bh - 0.12)
        for k, ln in enumerate(txt.split("\n")):
            para(tf, ln, size=6.8, color=TEXT if mine else MUTED, first=(k == 0),
                 space_after=0, line=1.05)
        by += bh + 0.1
    # 2×2 图表
    px0 = x + 0.12 + wl_w + 0.1
    pw = (sx - 0.1 - px0 - 0.1) / 2
    ph = (h - 0.46 - 0.12 - 0.1) / 2
    names = [("贵州茅台 · 日K", True), ("腾讯控股 · 日K", False),
             ("Apple · 分时", True), ("BTC/USDT · 1分", False)]
    rng = random.Random(11)
    for idx in range(4):
        r_, c_ = divmod(idx, 2)
        pxp = px0 + c_ * (pw + 0.1)
        pyp = y + 0.46 + r_ * (ph + 0.1)
        card(slide, pxp, pyp, pw, ph, fill="0A0E14", line=BORDER, radius=0.03)
        _, tf = textbox(slide, pxp + 0.08, pyp + 0.06, pw - 0.16, 0.18)
        para(tf, names[idx][0], size=7.5, bold=True, color=MUTED, first=True, space_after=0)
        ch_h = ph - 0.62
        pts = _mini_candles(slide, pxp + 0.1, pyp + 0.28, pw - 0.2, ch_h, rng,
                            n=11, bull=names[idx][1])
        # 量柱
        vy = pyp + ph - 0.26
        for k, (cx, cy) in enumerate(pts):
            vh = 0.05 + 0.16 * ((k * 37 + idx * 11) % 7) / 7.0
            col = UP if k % 3 else DOWN
            rect(slide, cx - 0.035, vy + 0.2 - vh, 0.07, vh, fill=col)
        # B / S 标记
        for mark, col, k in (("B", UP, 3), ("S", DOWN, 8)):
            cx, cy = pts[k]
            sh = slide.shapes.add_shape(MSO_SHAPE.OVAL, Inches(cx - 0.075),
                                        Inches(cy - 0.26), Inches(0.15), Inches(0.15))
            sh.fill.solid()
            sh.fill.fore_color.rgb = rgb(col)
            sh.line.fill.background()
            sh.shadow.inherit = False
            t = sh.text_frame
            t.margin_left = t.margin_right = t.margin_top = t.margin_bottom = 0
            t.vertical_anchor = MSO_ANCHOR.MIDDLE
            para(t, mark, size=6.5, bold=True, color="FFFFFF", first=True,
                 align=PP_ALIGN.CENTER, space_after=0)
    _, tf = textbox(slide, x + 0.12, y + h + 0.03, w - 0.24, 0.2)
    para(tf, "界面示意：分屏标签页 + 自选池 + AI Agent 侧栏（每屏独立标的/指标/缩放/画线）",
         size=7.5, color=MUTED, first=True, align=PP_ALIGN.CENTER, space_after=0)


# ---------------------------------------------------------------- 各页
def slide_cover(prs):
    s = new_slide(prs)
    rect(s, 0, 0, SW, 0.09, fill=ACCENT)
    s.shapes.add_picture(LOGO, Inches(0.95), Inches(1.35), height=Inches(3.0))
    _, tf = textbox(s, 4.35, 1.42, 8.3, 1.0)
    para(tf, "stock-analyzer", size=50, bold=True, first=True, space_after=0)
    pill = rect(s, 4.38, 2.42, 1.35, 0.38, fill=ACCENT, radius=0.5)
    t = pill.text_frame
    t.margin_left = t.margin_right = t.margin_top = t.margin_bottom = 0
    t.vertical_anchor = MSO_ANCHOR.MIDDLE
    para(t, "v7.5.63", size=13, bold=True, color="FFFFFF", first=True,
         align=PP_ALIGN.CENTER, space_after=0)
    _, tf = textbox(s, 5.9, 2.42, 6.8, 0.4)
    para(tf, "多市场统计研究工具", size=20, bold=True, color=ACCENT2, first=True,
         space_after=0)
    _, tf = textbox(s, 4.38, 2.98, 8.3, 0.4)
    para(tf, "A股 · 港股 · 美股 · 期货 · 加密　|　本地桌面 GUI + 命令行", size=15,
         color=TEXT, first=True, space_after=0)
    _, tf = textbox(s, 4.38, 3.45, 8.3, 0.4)
    para(tf, "历史形态相似度匹配 + sm701 多市场模型直出 + 三档组合策略 + 全量回测",
         size=12.5, color=MUTED, first=True, space_after=0)
    chips = ["五市场实时看盘", "三档组合策略", "13 算法消融选型", "选股回测验证",
             "AI Agent + 知识库", "sm701 概率 API"]
    cw, gap = 1.805, 0.12
    for i, c in enumerate(chips):
        x = 0.95 + i * (cw + gap)
        card(s, x, 4.72, cw, 0.52, fill=SURFACE, line=BORDER, radius=0.22)
        _, tf = textbox(s, x + 0.06, 4.84, cw - 0.12, 0.3)
        para(tf, c, size=10.5, bold=True, color=TEXT, first=True,
             align=PP_ALIGN.CENTER, space_after=0)
    _, tf = textbox(s, 0.95, 5.55, 11.4, 0.32)
    para(tf, "计算全部在本地完成 · AI 分析为可选增强 · 模型与行情库外接不入库 · 开源 AGPL-3.0",
         size=12, color=MUTED, first=True, space_after=0)
    _, tf = textbox(s, 0.95, 5.98, 11.4, 0.32)
    rich(tf, [("GitHub  ", {"color": MUTED, "size": 11}),
              ("github.com/Languangxun/stock-analyzer", {"color": ACCENT, "size": 11, "bold": True}),
              ("　　StockModel API  ", {"color": MUTED, "size": 11}),
              ("quant.tail6a6cc8.ts.net/platform", {"color": ACCENT, "size": 11, "bold": True})],
         first=True, space_after=0)
    line_h(s, 0.95, 6.62, 11.43, color=BORDER, lw=0.75)
    _, tf = textbox(s, 0.95, 6.74, 11.43, 0.5)
    para(tf, "免责声明：所有输出仅为历史数据的统计推断与研究用途，不构成任何投资建议。"
             "股市有风险，入市需谨慎。　·　2026-12", size=9, color=MUTED, first=True,
         space_after=0, line=1.15)


def slide_overview(prs):
    s = new_slide(prs)
    header(s, "一页看懂：本地优先的多市场研究台", "数据 → 算法 → AI 三层；模型与行情库外接、不入库", "概览")
    pillars = [
        ("数据层", ACCENT, [
            ("五市场同库同链路", "A股/港股/美股/期货/加密，K线、分时、快照、预测同一套链路"),
            ("多源容灾 + 熔断自愈", "腾讯/通达信/新浪/同花顺/东财/币安/Yahoo 逐级回退"),
            ("统一复权口径", "真乘法后复权入库，读取层按系数还原前复权"),
            ("SQLite 单库", "2,796 万根日K / 11,015 个代码（2026-12-12 实测）"),
        ]),
        ("算法层", ACCENT2, [
            ("三档组合策略", "稳健 / 均衡 / 激进，信号只用 T-1 数据、T 日收盘成交"),
            ("13 算法 × 3 档消融", "42 个候选里选一个，且必须过验证集与近端一致性"),
            ("个股分析", "形态相似度匹配、筹码分布、异动·全市场相似、自动画线"),
            ("sm701 多市场直出", "h1/h5/h10 上涨概率 → 滞回买卖点 + 置信度杠杆"),
        ]),
        ("AI 层（可选）", UP, [
            ("AI Agent", "自行打开标的、读盘口五档、取市场概览，工具取数 + 联网"),
            ("交易知识库 RAG", "17 篇要点综述 + 七类真实事件复盘，检索带来源"),
            ("AI 识图", "最近 120 根 K线渲染成 PNG 随消息发送，识图模型直接看图"),
            ("多接口聚合", "任意 OpenAI 兼容接口、模型下拉聚合、成本计量"),
        ]),
    ]
    for i, (name, col, items) in enumerate(pillars):
        x = 0.6 + i * 4.1
        card(s, x, 1.5, 3.93, 3.42)
        rect(s, x, 1.5, 3.93, 0.06, fill=col)
        _, tf = textbox(s, x + 0.22, 1.7, 3.5, 0.34)
        para(tf, name, size=16, bold=True, color=col, first=True, space_after=0)
        _, tf = textbox(s, x + 0.22, 2.14, 3.5, 2.6)
        for k, (t, d) in enumerate(items):
            para(tf, t, size=11.5, bold=True, first=(k == 0), space_after=1)
            para(tf, d, size=9.5, color=MUTED, space_after=8, line=1.12)
    kpis = [("5", "个市场", ACCENT), ("11,015", "个代码", ACCENT), ("2,796 万", "根日K", ACCENT),
            ("42", "个消融候选", ACCENT2), ("17", "篇知识库", UP), ("0", "云端依赖*", UP)]
    kw = (12.13 - 5 * 0.14) / 6
    for i, (v, l, c) in enumerate(kpis):
        kpi(s, 0.6 + i * (kw + 0.14), 5.12, kw, 1.2, v, l, c)
    note(s, "* 行情与回测计算全部在本地完成；AI 分析与 sm701 云 API 为可选增强（云 API 按条计费，见后文）。",
         y=6.48)
    footer(s, 2)


def slide_features_chart(prs):
    s = new_slide(prs)
    header(s, "突出功能 ①：五市场 + TradingView 式看盘", "从「能看」到「好看」：实时K线、分屏、手势、画线、盘口", "功能")
    rows = [
        ("五市场一键切换", "代码前缀 hk00700 / usaapl / fugc / cryptobtcusdt；自选池、账本、指标参数按市场独立"),
        ("实时K线（3 秒原地更新）", "交易时段内最后一根蜡烛与量柱实时变动；加密 7×24、港美期夜盘分时段标注"),
        ("分屏标签页", "1 / 2 / 4 屏（Ctrl+1/2/4），每屏独立标的、副图指标、缩放、画线，重启恢复"),
        ("手势与键盘", "光标锚定滚轮缩放、←→平移、↑↓缩放、Home 回最新；面板可拖拽调尺寸、双击折叠"),
        ("画线", "自动画线（水平位 / 趋势线 / 幽灵线）+ AI 画线 + 手动（右键拖拽直线、Ctrl+左键方框）"),
        ("盘口与副图", "五档盘口覆盖五市场、涨跌停池点击即分析；13 种日K副图指标 + 6 种分时指标"),
    ]
    for i, (t, d) in enumerate(rows):
        feature_row(s, 0.6, 1.52 + i * 0.84, 6.45, t, d)
    ui_mock(s, 7.3, 1.5, 5.43, 4.68)
    note(s, "多市场日K优先读本地库（落后时立即显示、后台补最新），港股/美股秒开；两机协同并行竞速，日K 实测 0.8~1.9s。",
         y=6.58)
    footer(s, 3)


def slide_features_strategy(prs):
    s = new_slide(prs)
    header(s, "突出功能 ②：策略、回测与验证闭环", "每个结论都要能被回测、被验证、被推翻", "功能")
    cards = [
        ("三档组合策略", ACCENT, "稳健 / 均衡 / 激进；信号只用 T-1 及以前数据、T 日收盘成交；含滑点、佣金、印花税、涨跌停、整手、停牌、退市约束。"),
        ("13 算法消融选型", ACCENT, "13 类信号 + 多维评分 × 3 档风险参数 = 42 候选；训练 75% / 验证 25%；近端 250 根一致性取交集。"),
        ("标准回测", ACCENT, "四口径（全A / 沪深主板 / ETF / 全A含ETF）× 四类产品（组合 / 荐股 / 参数敏感性 / 分段）；版本化产物、SVG 图表、网页仪表盘。"),
        ("选股回测验证", ACCENT2, "多因子 mf / 每日荐股分 dps / sm701 概率三臂同口径；--wf 训练段搜权重、验证段只跑一次确认。"),
        ("每日荐股", ACCENT2, "三档目标持仓 / 18 策略共振综合 / sm701 精选（1205）；给出建议手数、金额与参考止损，权限按行业板块过滤。"),
        ("信号胜率面板", ACCENT2, "逐笔明细（信号卖出 / ATR 止损 / 移动止盈 / 持仓中），可按段筛选排序；杠杆后收益、爆仓重置如实标注。"),
        ("外部策略导入", UP, "导入股票策略工坊 JSON（42 个技术指标、AND/OR、上穿/下穿、区间）；启用后改用止损% / 止盈% / 最长持有天数。"),
        ("auto 风险偏好", UP, "大盘 BOLL 三等分自动切档；分市场融资 / 做空 / 杠杆，置信度自适应杠杆与加密 MA60 趋势闸门。"),
    ]
    cw, chh = 2.92, 2.42
    for i, (t, col, d) in enumerate(cards):
        r_, c_ = divmod(i, 4)
        x = 0.6 + c_ * (cw + 0.153)
        y = 1.5 + r_ * (chh + 0.2)
        card(s, x, y, cw, chh)
        rect(s, x, y, 0.055, chh, fill=col)
        _, tf = textbox(s, x + 0.2, y + 0.18, cw - 0.38, 0.34)
        para(tf, t, size=13, bold=True, first=True, space_after=0)
        _, tf = textbox(s, x + 0.2, y + 0.62, cw - 0.38, chh - 0.8)
        para(tf, d, size=10, color=MUTED, first=True, space_after=0, line=1.22)
    footer(s, 4)


def slide_features_ai(prs):
    s = new_slide(prs)
    header(s, "突出功能 ③：AI 增强（可选）与工程底座", "AI 只做分析与解释，不参与选股与消融", "功能")
    card(s, 0.6, 1.5, 5.95, 4.85)
    _, tf = textbox(s, 0.85, 1.72, 5.45, 0.34)
    para(tf, "AI 增强（可完全关闭）", size=15, bold=True, color=ACCENT2, first=True, space_after=0)
    ai = [
        ("AI Agent 嵌入右侧栏", "可自行 open_stock 打开任意标的、get_order_book 读五档、get_market_overview 取涨跌家数与板块；按需工具取数、联网检索、深度思考。"),
        ("交易知识库 RAG", "17 篇：道氏、价格行为、K线、趋势、威科夫、风险仓位、市场宽度、交易心理、A股规则、回测陷阱 + 国家队救市、CEO 离任、黑天鹅、政策、全球冲击、行业监管、日历效应。"),
        ("AI 识图", "「带图」开启后把最近 120 根 K线（MA5/20/60 + 成交量）渲染成 PNG 随消息发送，识图模型直接看图判形态。"),
        ("多接口与成本", "可添加任意多个 OpenAI 兼容接口，模型下拉聚合全部接口；显示 token、缓存命中率与预计成本；「实盘」授权默认关闭。"),
    ]
    _, tf = textbox(s, 0.85, 2.18, 5.45, 4.0)
    for k, (t, d) in enumerate(ai):
        para(tf, t, size=12, bold=True, first=(k == 0), space_after=2, space_before=0 if k == 0 else 6)
        para(tf, d, size=10, color=MUTED, space_after=0, line=1.2)
    card(s, 6.78, 1.5, 5.95, 4.85)
    _, tf = textbox(s, 7.03, 1.72, 5.45, 0.34)
    para(tf, "工程底座", size=15, bold=True, color=UP, first=True, space_after=0)
    eng = [
        ("数据源急救箱", "stock_firstaid.py --check 体检全部候选域并把实测可用源写回配置；--ai 让模型提议 URL，程序实测验证后才采用。"),
        ("插件", "模拟交易（分市场账户 / 现价买卖 / 净值）、价格提醒、仓位计算（风险定仓 + R:R）、市场时钟、交易记录账本。"),
        ("客户端发布包", "默认不含 3.6GB 行情库，包体几十 MB；打包后自动自检私有模型与 Key。"),
        ("开源隔离自检", "check_open_source.py 扫描 git 跟踪与未忽略文件：sm70x 模型、行情库、特征、预测、API Key 命中即失败。"),
        ("长任务进度看板", "深历史拉取、四口径回测、全量消融的阶段与产物一屏查看。"),
    ]
    _, tf = textbox(s, 7.03, 2.18, 5.45, 4.0)
    for k, (t, d) in enumerate(eng):
        para(tf, t, size=12, bold=True, first=(k == 0), space_after=2, space_before=0 if k == 0 else 6)
        para(tf, d, size=10, color=MUTED, space_after=0, line=1.2)
    footer(s, 5)


def slide_principle_data(prs):
    s = new_slide(prs)
    header(s, "原理 ①：数据层——多源容灾、熔断自愈、统一复权", "行情质量是一切统计的前提", "原理")
    cols = [
        ("① 源链（逐级回退）", ACCENT, [
            ("A股", "quant 机 → 腾讯 6 域 → 通达信（7709 裸 TCP）→ 新浪 → 同花顺 → 东财"),
            ("加密", "币安 → quant 机 → Yahoo（分时优先 Kraken 公共 OHLC）"),
            ("港 / 美 / 期", "quant 机 → TD（美股）→ Yahoo"),
            ("快照 / 盘口", "腾讯 → 新浪 → 东财；加密币安 depth、期货新浪多档"),
        ]),
        ("② 治理", ACCENT2, [
            ("失败自动落下一级", "任一级失败即切换，不中断分析"),
            ("熔断与自愈", "失效域冷却后自动恢复；无 tailnet 环境自动跳过 quant 源"),
            ("两机协同竞速", "quant 机与本机直连源并行拉取，谁快用谁；日K 实测 0.8~1.9s"),
            ("增量小窗", "默认只拉 120 根（载荷约 1/17），检出基期漂移才全量重定基"),
        ]),
        ("③ 入库与读取", UP, [
            ("真乘法后复权", "腾讯不复权 × 新浪复权因子；通达信用除权事件自算乘法因子"),
            ("显示系数", "adjust 表存缩放系数，读取层按 库内价 × k 还原前复权（≈现价）"),
            ("单库缓存", "SQLite：2,796 万根日K / 11,015 个代码 / 最新交易日 2026-12-11"),
            ("清洗只出报告", "data_clean.py 默认不改库，--fix 才修复；含复权失真体检"),
        ]),
    ]
    for i, (name, col, items) in enumerate(cols):
        x = 0.6 + i * 4.1
        card(s, x, 1.5, 3.93, 4.35)
        rect(s, x, 1.5, 3.93, 0.06, fill=col)
        _, tf = textbox(s, x + 0.22, 1.72, 3.5, 0.34)
        para(tf, name, size=14, bold=True, color=col, first=True, space_after=0)
        _, tf = textbox(s, x + 0.22, 2.18, 3.5, 3.5)
        for k, (t, d) in enumerate(items):
            para(tf, t, size=11.5, bold=True, first=(k == 0), space_after=1,
                 space_before=0 if k == 0 else 7)
            para(tf, d, size=9.8, color=MUTED, space_after=0, line=1.18)
        if i < 2:
            arrow(s, x + 3.95, 3.5, 0.14, color=BORDER)
    note(s, "2026-09-27 起全链切换真乘法后复权：腾讯 hfq 实测为分段仿射、日收益被逐股缩放，已弃用；"
            "切换前的历史回测数字全部作废。代理策略：国内域名直连优先、代理兜底，Tailscale 内网地址始终直连。",
         y=6.05)
    footer(s, 6)


def slide_principle_tiers(prs):
    s = new_slide(prs)
    header(s, "原理 ②：三档组合引擎——横截面排序 + 趋势闸门", "不做参数寻优式拟合，只做稳健风格排序", "原理")
    tiers = [
        ("稳健", ACCENT, "blend Top10", [
            "评分 = 0.5·rank(20日收益) + 0.5·(1 − rank(20日波动))",
            "IC 确认层 + 换仓缓冲带 20 + 8% 回撤熔断",
            "每 20 日调仓 · 闸门：上证 MA20",
        ]),
        ("均衡", ACCENT2, "blend Top10", [
            "同一套评分与确认层（承接老稳健口径）",
            "IC 确认层 + 换仓缓冲带 10 + 8% 回撤熔断",
            "每 10 日调仓 · 闸门：上证 MA20",
        ]),
        ("激进", UP, "rotate Top5（板块轮动）", [
            "0.5·rank(行业20日动量) + 0.5·[0.7·rank(个股动量) + 0.3·(1 − rank(波动))]",
            "闸门：0.6×行业广度 + 0.4×上证MA20 ≥ 0.35（全期开闸 62%）",
            "每 10 日调仓 · 允许打板 · 组合层不设止损",
        ]),
    ]
    for i, (name, col, sub, items) in enumerate(tiers):
        x = 0.6 + i * 4.1
        card(s, x, 1.5, 3.93, 2.3)
        rect(s, x, 1.5, 0.055, 2.3, fill=col)
        _, tf = textbox(s, x + 0.2, 1.66, 3.55, 0.5)
        rich(tf, [(name + "　", {"size": 16, "bold": True, "color": col}),
                  (sub, {"size": 11, "color": MUTED})], first=True, space_after=0)
        _, tf = textbox(s, x + 0.2, 2.2, 3.55, 1.5)
        for k, it in enumerate(items):
            bullet(tf, "", it, size=9.8, first=(k == 0), dot=col, space_after=5, line=1.16)
    add_table(s, 0.6, 4.02, 6.55, [
        ["特征（全部因果：第 t 列只用 ≤t 的数据）", "定义", "用途"],
        ["ret20", "C[t] / C[t−20] − 1", "动量项"],
        ["vol20", "近 20 日日收益标准差", "低波项"],
        ["amt20", "近 20 日 成交量×收盘价 均值", "流动性过滤 ≥3000 万"],
        ["barcount", "累计有效 K 线数", "上市 ≥250 日过滤"],
        ["sector_ret20 / sec_breadth", "行业成分股 ret20 等权均值 / 正动量行业占比", "激进档评分与闸门"],
    ], col_w=[2.5, 2.5, 1.9], row_h=0.335, size=9.5)
    card(s, 7.35, 4.02, 5.38, 2.35)
    _, tf = textbox(s, 7.58, 4.2, 4.95, 2.0)
    para(tf, "成交与费用口径", size=12.5, bold=True, color=ACCENT2, first=True, space_after=5)
    for k, (lead, rest) in enumerate([
        ("无前视：", "T-1 收盘决策 → T 日收盘成交；闸门只用 T-1 及以前。"),
        ("费用：", "滑点 0.1%/边、佣金万 2.5（最低 5 元）、印花税 1‰（卖出）、过户费。"),
        ("约束：", "100 股整手、涨停不买（激进档除外）、跌停次日再卖、停牌顺延、退市按最后收盘价了结。"),
        ("相位平均：", "资金分 reb 份、相位错开独立运行，报告的是期望而非某一次巧合。"),
        ("为什么不是模型打分：", "审计显示逐股选型/ML 横截面打分样本外归零（训练 IC 0.6 vs 测试 0.016）。"),
    ]):
        bullet(tf, lead, rest, size=9.6, space_after=4, line=1.14)
    footer(s, 7)


def slide_principle_ablation(prs):
    s = new_slide(prs)
    header(s, "原理 ③：消融选型——42 个候选里挑一个，且必须过验证", "13 类信号 × 3 档风险参数，全部本地计算、AI 不参与", "原理")
    card(s, 0.6, 1.5, 4.5, 4.85)
    _, tf = textbox(s, 0.83, 1.72, 4.05, 0.32)
    para(tf, "候选池：13 类信号 + 多维评分", size=13.5, bold=True, color=ACCENT, first=True, space_after=0)
    algos = [("MACD", "金叉 / 死叉"), ("KDJ", "低位金叉 · 高位死叉"), ("RSI", "超卖回升 / 超买回落"),
             ("布林带", "均值回归"), ("MA20/60", "趋势状态切换"), ("L1 形态", "相似窗口 Top50 上行占比"),
             ("L2 同行业", "行业 ETF / 同行业等权趋势"), ("筹码峰", "支撑 + 获利盘阈值"),
             ("板块轮动", "横截面行业强弱"), ("量比放量", "量价配合"), ("LGBM", "因果滚动训练预测"),
             ("sm701", "h1/h5/h10 概率等权 ≥0.55"), ("异动相似", "全市场相似事件 Top50"),
             ("多维评分", "8 维度加权（MACD/RSI/量价/MA/筹码/BOLL/ADX…）")]
    for i, (nm, d) in enumerate(algos):
        yy = 2.16 + i * 0.29
        rect(s, 0.83, yy + 0.05, 0.05, 0.16, fill=ACCENT if i < 13 else ACCENT2)
        _, tf = textbox(s, 0.98, yy, 3.95, 0.26)
        rich(tf, [(nm + "　", {"size": 10, "bold": True, "color": TEXT}),
                  (d, {"size": 9, "color": MUTED})], first=True, space_after=0)
    card(s, 5.3, 1.5, 7.43, 4.85)
    _, tf = textbox(s, 5.55, 1.72, 6.9, 0.32)
    para(tf, "选型流程（每个对象独立跑一遍）", size=13.5, bold=True, color=ACCENT2, first=True, space_after=0)
    steps = [
        ("取数与切分", "近 1000 根 K 线；训练集 = 前 75%，验证集 = 后 25%（不参与打分）。"),
        ("事件回测", "T 日收盘信号 → T+1 收盘成交；ATR(14) 止损 + 移动止盈；盘中触及即成交。"),
        ("三档风险参数", "保守 1.5/1.01/0.96 · 稳健 1.5/1.015/0.95 · 激进 2.5/1.05/0.90（ATR 倍数 / 止盈启动 / 回落比例）。"),
        ("多指标结合选优", "Calmar、PF、胜率、年化各自 rank01 后加权：稳健 .30/.30/.30/.10，激进 .30/.20/.15/.35；稳健/保守要求 ≥8 笔。"),
        ("近端一致性", "全窗前 25% ∩ 最近 250 根前 25%，在交集中选全窗得分最高者；交集为空 → 回退多维评分。"),
        ("输出推荐档", "弹窗按训练集给出推荐，验证集只展示；高波动股（年化波动 >45%）强制在稳健/激进中取较优。"),
    ]
    _, tf = textbox(s, 5.55, 2.16, 6.9, 3.2)
    for k, (t, d) in enumerate(steps):
        rich(tf, [("%d　" % (k + 1), {"size": 11.5, "bold": True, "color": ACCENT}),
                  (t, {"size": 11.5, "bold": True, "color": TEXT})],
             first=(k == 0), space_after=1, space_before=0 if k == 0 else 6)
        para(tf, d, size=9.6, color=MUTED, space_after=0, line=1.16)
    card(s, 5.55, 5.5, 6.9, 0.66, fill=SURFACE2, line=BORDER)
    _, tf = textbox(s, 5.75, 5.62, 6.5, 0.46)
    rich(tf, [("性能　", {"size": 10.5, "bold": True, "color": UP}),
              ("约 7,000 个对象 × 13 算法 × 3 档 ×（训练+验证）≈ 40 万次事件回测；"
               "numpy 向量化 + 8 进程，6,924 个对象 181 秒，结果与纯 Python 实现逐笔等值。",
               {"size": 9.6, "color": TEXT})], first=True, space_after=0, line=1.16)
    footer(s, 8)


def slide_principle_stock(prs):
    s = new_slide(prs)
    header(s, "原理 ④：个股分析——相似历史、筹码与异动", "预测是「历史上最像的 50 段，后来怎么走」的统计", "原理")
    cards = [
        ("形态相似度匹配（L1 / L2 / L3）", ACCENT, [
            "滑窗 z-norm 欧氏距离，在自身历史里找最相似的 Top50 窗口；样本不足时依次扩展到同行业、同市值层。",
            "统计这些窗口的次日 / 5 日 / 10 日上涨占比 → T+1 / T+5 / T+10 上行概率与 OHLC 分位区间。",
            "多日幽灵K按历史样本路径累计取 P75 / P25（不把每日分位连乘），并按板块涨跌停钳制。",
        ]),
        ("筹码分布（同花顺口径）", ACCENT2, [
            "逐日按换手率衰减历史筹码，当日筹码在 [low, high] 均匀摊到价格桶。",
            "支撑 / 压力取现价上、下方 3bin 平滑后最厚的筹码带；获利盘 = P(成本 ≤ 现价)。",
            "与同花顺 002241 剖面校准衰减系数，均本与获利比例口径一致。",
        ]),
        ("异动 · 全市场相似", UP, [
            "近 20 个交易日「单日或 5 日累计涨跌超出自身历史 99.5 分位（底线 5% / 10%）」即触发。",
            "在全市场历史异动中按 K线形态、事件后路径、量比、换手率、RSI、波动率匹配最相似的 50 例。",
            "方向明确（次日上行 ≥55% 且均收正）才覆盖原策略买卖点；样本分歧则明确输出「观察」。",
        ]),
    ]
    for i, (name, col, items) in enumerate(cards):
        x = 0.6 + i * 4.1
        card(s, x, 1.5, 3.93, 3.9)
        rect(s, x, 1.5, 3.93, 0.06, fill=col)
        _, tf = textbox(s, x + 0.22, 1.74, 3.5, 0.6)
        para(tf, name, size=13, bold=True, color=col, first=True, space_after=0, line=1.1)
        _, tf = textbox(s, x + 0.22, 2.4, 3.5, 2.85)
        for k, it in enumerate(items):
            bullet(tf, "", it, size=9.8, first=(k == 0), dot=col, space_after=7, line=1.2)
    card(s, 0.6, 5.6, 12.13, 0.86, fill=SURFACE2, line=BORDER)
    _, tf = textbox(s, 0.85, 5.74, 11.65, 0.6)
    rich(tf, [("自动画线也有样本外验证　", {"size": 11, "bold": True, "color": UP}),
              ("200 只 A 股、截断 t = n−20（引擎只看截断前数据）：水平位守住率 0.381 → 0.391，"
               "趋势线外推尊重率 0.705 → 0.708，破位幽灵线反转尊重率 0.529。"
               "守住率 = 触及后收盘守住 /（守住 + 有效跌破）；尊重率 = 外推 20 根收盘保持在线正确一侧的比例。",
               {"size": 9.6, "color": TEXT})], first=True, space_after=0, line=1.18)
    footer(s, 9)


def slide_principle_sm701(prs):
    s = new_slide(prs)
    header(s, "原理 ⑤：sm701 多市场概率直出", "外接算法：模型与数据在仓库外，适配层入库", "原理")
    card(s, 0.6, 1.5, 4.1, 4.1)
    _, tf = textbox(s, 0.83, 1.72, 3.65, 0.32)
    para(tf, "模型", size=13.5, bold=True, color=ACCENT, first=True, space_after=0)
    _, tf = textbox(s, 0.83, 2.14, 3.65, 3.3)
    for k, (lead, rest) in enumerate([
        ("框架：", "LightGBM 横截面二分类，每市场 × 每周期独立训练。"),
        ("特征 85 列：", "tech40 价量技术 + micro31 微观结构（隔夜/日内分解、IVOL、MAX、Amihud、52 周高点）+ micro2_14；加密 h5/h10 另加 intraday11。"),
        ("标签：", "R_h = close[t+h] / open[t+1] − 1，取截面中位数（cross_binary）。"),
        ("切分：", "训练 2018–2023 / 验证 2024+（按年硬切），全部特征 point-in-time 对齐。"),
        ("周期：", "h1 / h5 / h10 三个生产模型等权平均。"),
        ("校准：", "Platt 概率校准，P≥0.55 的实际胜率 53.4% → 56.9%。"),
    ]):
        bullet(tf, lead, rest, size=9.7, first=(k == 0), space_after=6, line=1.18)
    card(s, 4.9, 1.5, 4.1, 4.1)
    _, tf = textbox(s, 5.13, 1.72, 3.65, 0.32)
    para(tf, "信号与风控", size=13.5, bold=True, color=ACCENT2, first=True, space_after=0)
    _, tf = textbox(s, 5.13, 2.14, 3.65, 3.3)
    for k, (lead, rest) in enumerate([
        ("滞回阈值：", "概率 ≥0.55 出 BUY、<0.50 出 SELL，同向不重复。"),
        ("置信度杠杆：", "1 + (上限−1) × clip((p − conf_lo) / (conf_hi − conf_lo))，设置里的倍数是上限。"),
        ("加密闸门：", "BUY 需站上 MA60、开空需跌破 MA60；MA60 回撤平仓（默认 50%）。"),
        ("sm702 否决（可选）：", "连续 N 日处于止损概率 top-q 时否决 BUY，仓位按胜率缩放。"),
        ("云 API 兜底：", "本地没有模型的市场，用云端「最新数据时点」概率补最新一日。"),
        ("A 股消融：", "sm701 概率可作为候选参加单股策略消融。"),
    ]):
        bullet(tf, lead, rest, size=9.7, first=(k == 0), dot=ACCENT2, space_after=6, line=1.18)
    add_table(s, 9.2, 1.5, 3.53, [
        ["验证 IC", "h1", "h5", "h10"],
        ["港股", "0.1213", "0.1263", "0.1406"],
        ["加密", "0.0882", "0.1083", "0.1270"],
        ["A股", "0.0523", "0.0934", "0.1170"],
        ["期货", "0.0237", "0.0289", "0.0437"],
        ["美股", "0.0076", "0.0207", "0.0234"],
    ], col_w=[1.3, 1, 1, 1], row_h=0.36, size=10, hl_rows=(1, 2))
    _, tf = textbox(s, 9.2, 3.78, 3.53, 1.8)
    para(tf, "读法", size=11.5, bold=True, color=UP, first=True, space_after=4)
    para(tf, "港股与加密的三周期 IC 最高（h10 0.14 / 0.13）；A股 h10 0.117（2026 年 OOS 0.140）；"
             "期货、美股为弱信号，仅供参考。", size=9.6, color=MUTED, space_after=6, line=1.18)
    para(tf, "IC = 预测概率与未来收益的秩相关，越高代表排序能力越强。", size=9, color=MUTED,
         space_after=0, line=1.15)
    note(s, "口径提示：sm701 是「次日开盘买 → 收盘卖」的日内口径，与 A 股 T+1 不可当日卖出错位，"
            "在本项目中仅作研究观察；结论主体处于 2024–2026 牛市样本内。", y=5.82)
    footer(s, 10)


def slide_case_tiers(prs):
    s = new_slide(prs)
    header(s, "实例 ①：三档组合回测（全期 · 四口径）", "v7.0.1 批次，数据截至 2026-10-23；相位平均、含全部费用", "实例")
    card(s, 0.6, 1.5, 7.1, 4.85)
    _, tf = textbox(s, 0.85, 1.68, 6.6, 0.3)
    para(tf, "组合总收益（%）· 全期 2022-09 起", size=12, bold=True, color=TEXT, first=True, space_after=0)
    bar_chart(s, 0.75, 2.02, 6.8, 4.15,
              ["全A", "沪深主板", "ETF", "全A含ETF"],
              [("稳健", (19.0, 12.9, 0.0, 17.8)),
               ("均衡", (67.7, 52.6, 6.6, 72.4)),
               ("激进", (118.8, 40.8, 20.9, 142.7))],
              [ACCENT, ACCENT2, UP], ymin=0, ymax=160)
    add_table(s, 7.9, 1.5, 4.83, [
        ["全A 口径", "总收益", "年化", "最大回撤", "Sharpe"],
        ["稳健", "+19.0%", "+4.4%", "-16.8%", "0.48"],
        ["均衡", "+67.7%", "+13.4%", "-16.0%", "1.11"],
        ["激进", "+118.8%", "+21.0%", "-16.8%", "1.22"],
    ], col_w=[1.2, 1.1, 1.0, 1.2, 1.0], row_h=0.34, size=10, hl_rows=(3,))
    _, tf = textbox(s, 7.9, 3.28, 4.83, 0.3)
    para(tf, "auto 自动切档 vs 恒定档（2022-09-01 ~ 2026-11-06）", size=11, bold=True,
         color=ACCENT2, first=True, space_after=0)
    add_table(s, 7.9, 3.62, 4.83, [
        ["口径", "总收益", "年化", "最大回撤"],
        ["auto（BOLL 三等分）", "+84.3%", "+15.7%", "-29.1%"],
        ["恒 激进", "+159.9%", "+25.7%", "-23.9%"],
        ["恒 稳健", "+53.0%", "+10.7%", "-17.2%"],
        ["恒 保守", "+12.6%", "+2.9%", "-20.7%"],
    ], col_w=[1.9, 1.1, 1.0, 1.2], row_h=0.34, size=10, hl_rows=(1,))
    _, tf = textbox(s, 7.9, 5.42, 4.83, 0.95)
    para(tf, "该段偏结构性上行，激进档持续占优；auto 频繁切档（227 次）带来约 57.7 万/100 万本金的"
             "费用与滑点，回撤也比三档更深。", size=9.3, color=MUTED, first=True, space_after=0, line=1.16)
    note(s, "读法与边界：区间自 2022-09 起，未覆盖完整牛熊；稳健档（20 日调仓）起点晚 10 个交易日，跨档不完全可比；"
            "激进档主基准为科创50（强基准），对它的超额在多数区间为负，报告同时给出创业板指与上证对照。", y=6.48)
    footer(s, 11)


def slide_case_selection(prs):
    s = new_slide(prs)
    header(s, "实例 ②：选股回测验证——规则因子 vs sm701 概率",
           "同口径：T 日打分 → T+1 开盘买入 → 持有 10 日 → 开盘卖出；含佣金、滑点、印花税；涨停不可买、跌停顺延", "实例")
    _, tf = textbox(s, 0.6, 1.48, 6.4, 0.3)
    para(tf, "三臂对照（窗口 2025-01-09 ~ 2026-10-22，Top20）", size=12, bold=True, first=True, space_after=0)
    add_table(s, 0.6, 1.84, 6.4, [
        ["臂", "股票池", "IC", "ICIR", "Top20 净", "全市场", "超额", "胜率", "止损"],
        ["mf 多因子", "400", "-0.013", "-0.06", "-0.12%", "+0.40%", "-0.52%", "42.4%", "61.6%"],
        ["dps 荐股分", "80", "-0.031", "-0.15", "+0.13%", "+0.03%", "+0.10%", "44.8%", "39.8%"],
        ["sm701 概率", "400", "+0.040", "+0.22", "+0.40%", "+0.16%", "+0.24%", "48.7%", "25.1%"],
    ], col_w=[1.3, 0.8, 0.9, 0.8, 1.1, 1.0, 0.9, 0.8, 0.8], row_h=0.4, size=9.3, hl_rows=(3,))
    _, tf = textbox(s, 0.6, 3.62, 6.4, 0.3)
    para(tf, "权重 walk-forward（300 只；训练段搜 200 组 → 验证段只跑一次）", size=12, bold=True,
         first=True, space_after=0)
    add_table(s, 0.6, 3.98, 6.4, [
        ["权重", "验证 IC", "验证 Top 净", "全市场", "超额", "胜率", "止损"],
        ["手工权重（基线）", "+0.037", "-0.72%", "-1.19%", "+0.47%", "42.0%", "61.9%"],
        ["训练段最优", "+0.114", "+0.47%", "-1.19%", "+1.66%", "50.6%", "11.9%"],
    ], col_w=[1.6, 1.0, 1.2, 1.0, 0.9, 0.8, 0.8], row_h=0.4, size=9.3, hl_rows=(2,))
    card(s, 7.2, 1.48, 5.53, 4.9)
    _, tf = textbox(s, 7.45, 1.7, 5.05, 0.32)
    para(tf, "三个结论", size=14, bold=True, color=ACCENT2, first=True, space_after=0)
    _, tf = textbox(s, 7.45, 2.14, 5.05, 4.05)
    for k, (lead, rest) in enumerate([
        ("规则因子在样本外转负。", "手工多因子 mf（IC −0.013）与每日荐股分 dps（IC −0.031）的 Top20 都跑不赢全市场均值；这不是「参数没调好」，而是横截面规则因子的信息在短窗口里很薄。"),
        ("sm701 概率臂保持正 IC。", "同为 400 只、同口径，sm701 的 IC +0.040、ICIR 0.22、Top20 净超额 +0.24%，止损命中只有 25.1%（mf 为 61.6%）——模型的增量主要来自「少踩坑」。"),
        ("只看 IC 会选错权重。", "训练段选出的权重在验证段 IC 更高（+0.114）、Top 净收益 +0.47%（全市场 −1.19%），但训练段 TopN 反而跑输全市场；所以流程强制「训练选、验证一次性确认」，并同时看 TopN 净超额与分年稳定性。"),
    ]):
        para(tf, "%d. %s" % (k + 1, lead), size=11.5, bold=True, first=(k == 0), space_after=2,
             space_before=0 if k == 0 else 8)
        para(tf, rest, size=9.8, color=MUTED, space_after=0, line=1.2)
    note(s, "边界：样本窗口短（2025-01 ~ 2026-10）、股票池 80~400 只、未计 ST 历史状态（库中不可得，存在少量幸存者偏差）；"
            "结果仅作选股迭代对照，不构成策略期望，更不代表未来收益。", y=6.5)
    footer(s, 12)


def slide_case_quality(prs):
    s = new_slide(prs)
    header(s, "实例 ③：sm701 精选（1205）的一期真实输出",
           "信号日 2026-12-04 · 2 万元模拟盘 · Top5 / 持有 10 日 / 每 5 日调仓 · 模型栈 tech40 + micro31 + micro2_14", "实例")
    _, tf = textbox(s, 0.6, 1.48, 7.0, 0.3)
    para(tf, "本期精选（h10 概率排序 + 可执行 / 流动性 / 整手约束）", size=12, bold=True, first=True, space_after=0)
    add_table(s, 0.6, 1.84, 7.0, [
        ["代码", "名称", "行业", "现价", "P(h5)", "P(h10)", "20日", "手数", "金额"],
        ["sz300057", "万顺新材", "工业金属", "4.63", "0.564", "0.612", "-13.0%", "4", "1,852"],
        ["sz002782", "可立克", "其他电子Ⅱ", "11.52", "0.582", "0.605", "-6.8%", "1", "1,152"],
        ["sh603681", "永冠新材", "化学制品", "12.70", "0.575", "0.601", "-12.9%", "1", "1,270"],
        ["sh600769", "祥龙电业", "环境治理", "10.11", "0.548", "0.598", "-17.2%", "1", "1,011"],
        ["sz002921", "联诚精密", "汽车零部件", "13.96", "0.553", "0.597", "-13.8%", "1", "1,396"],
    ], col_w=[1.2, 1.1, 1.2, 0.8, 0.85, 0.85, 0.9, 0.7, 0.85], row_h=0.36, size=9.3)
    _, tf = textbox(s, 0.6, 4.2, 7.0, 0.3)
    para(tf, "前向验证（2024-01 起，T+1 收盘买入、持有 10 日、成本单边 0.1%）", size=12, bold=True,
         first=True, space_after=0)
    add_table(s, 0.6, 4.56, 7.0, [
        ["规则", "年化", "最大回撤", "周胜率", "10日均收益", "10日胜率", "10日超额"],
        ["1205 精选（默认）", "26.7%", "-22.1%", "61.4%", "1.25%", "58.6%", "0.9%"],
        ["1205 · 三周期加权", "18.9%", "-23.3%", "55.0%", "0.87%", "59.3%", "0.5%"],
        ["1205 · MA20 闸门", "6.7%", "-20.5%", "38.6%", "0.50%", "64.2%", "0.5%"],
        ["原始 Top5（等权）", "19.6%", "-28.6%", "57.1%", "1.04%", "60.7%", "0.7%"],
    ], col_w=[1.9, 0.9, 1.1, 0.9, 1.2, 1.0, 1.0], row_h=0.36, size=9.3, hl_rows=(1,))
    card(s, 7.8, 1.48, 4.93, 4.9)
    _, tf = textbox(s, 8.05, 1.68, 4.45, 0.3)
    para(tf, "分年收益（%）", size=12, bold=True, first=True, space_after=0)
    bar_chart(s, 7.9, 2.0, 4.7, 2.55, ["2024", "2025", "2026"],
              [("分年收益", (65.1, 32.8, -12.1))], [ACCENT], legend=False,
              point_colors=[UP, UP, DOWN], gap=90, ymin=-20, ymax=80)
    _, tf = textbox(s, 8.05, 4.68, 4.45, 1.6)
    para(tf, "如实说明", size=11.5, bold=True, color=WARN, first=True, space_after=4)
    para(tf, "2026 年为负收益（−12.1%，43 周）；加 MA20 闸门的版本年化降到 6.7%，"
             "但 10 日胜率升到 64.2%、空仓占比 42.1%——闸门牺牲收益换稳健。"
             "上表为历史研究样本，不构成投资建议。", size=9.6, color=MUTED, space_after=0, line=1.2)
    footer(s, 13)


def slide_case_honest(prs):
    s = new_slide(prs)
    header(s, "实例 ④：系统也会说「不」——诚实边界", "把「不知道」写进输出，比给一个方向更有价值", "实例")
    cards = [
        ("异动相似：分歧即「观察」", ACCENT, [
            "龙版传媒 2026-09-08：5 日累计 +59.8%，超出自身历史分位，触发异动。",
            "全市场匹配到的相似样本：次日上行 56%，但 3 日均值 −0.9%。",
            "方向不明确 → 结论「观察」，不覆盖原策略买卖点。",
        ]),
        ("港股：全库 vs 头部", ACCENT2, [
            "全库 2,596 只港股中 2,248 只有效：年化中位 +0.3%，同期买入持有中位 −27.4%。",
            "方向为正但很薄；约 13.4% 的标的无信号交易。",
            "流动性 Top30：胜率 60.0%、年化 +3.5% —— 技能集中在流动性好的票。",
        ]),
        ("被证伪并重做的策略", UP, [
            "主板激进档 β-Top5 全期 −24.2%，没有靠调参「救回来」。",
            "四项过拟合诊断：参数孤峰、随机安慰剂不劣于真实打分、换口径即转正、2025–2026 结构性崩坏。",
            "判定为口径设计缺陷 → 改 blend_mom → 最终定为板块轮动策略。",
        ]),
    ]
    for i, (name, col, items) in enumerate(cards):
        x = 0.6 + i * 4.1
        card(s, x, 1.5, 3.93, 3.75)
        rect(s, x, 1.5, 3.93, 0.06, fill=col)
        _, tf = textbox(s, x + 0.22, 1.74, 3.5, 0.34)
        para(tf, name, size=13, bold=True, color=col, first=True, space_after=0)
        _, tf = textbox(s, x + 0.22, 2.2, 3.5, 2.9)
        for k, it in enumerate(items):
            bullet(tf, "", it, size=9.8, first=(k == 0), dot=col, space_after=8, line=1.2)
    card(s, 0.6, 5.45, 12.13, 1.0, fill=SURFACE2, line=BORDER)
    _, tf = textbox(s, 0.85, 5.6, 11.65, 0.72)
    rich(tf, [("多市场逐股回测（v7.0.1，流动性 Top30）　", {"size": 11, "bold": True, "color": UP}),
              ("港股 胜率 60.0% / 年化 +3.5% / 回撤 −11.7%；美股 55.6% / +2.7% / 回撤 −23.6%；"
               "期货 53.1% / +2.4% / 回撤 −13.6%。美股与期货的 sm701 为弱信号，"
               "年化中位只有 2~3 个点，且样本处于 2024–2026 上行区间。",
               {"size": 9.6, "color": TEXT})], first=True, space_after=0, line=1.2)
    footer(s, 14)


def slide_platform(prs):
    s = new_slide(prs)
    header(s, "StockModel API 平台：sm701 概率预测，按条计费",
           "https://quant.tail6a6cc8.ts.net/platform/", "平台")
    _, tf = textbox(s, 0.6, 1.46, 7.0, 0.32)
    para(tf, "把市场判断变成一次 API 调用：六大市场上涨概率，按条计费", size=12.5, bold=True,
         first=True, space_after=0)
    steps = [("① 注册", "邮箱 + 6 位验证码"), ("② 建 Key", "控制台创建 sk-sm-****"),
             ("③ 充值", "支付宝扫码 + 上传截图"), ("④ 调用", "按条计费，成功才扣费")]
    sw_ = 1.66
    for i, (t, d) in enumerate(steps):
        x = 0.6 + i * (sw_ + 0.12)
        card(s, x, 1.86, sw_, 0.86, fill=SURFACE2, line=BORDER)
        _, tf = textbox(s, x + 0.1, 1.98, sw_ - 0.2, 0.62)
        para(tf, t, size=11, bold=True, color=ACCENT, first=True, align=PP_ALIGN.CENTER, space_after=2)
        para(tf, d, size=8.8, color=MUTED, align=PP_ALIGN.CENTER, space_after=0, line=1.1)
    card(s, 0.6, 2.9, 3.45, 2.35)
    _, tf = textbox(s, 0.82, 3.08, 3.0, 0.3)
    para(tf, "定价与规则", size=12.5, bold=True, color=ACCENT2, first=True, space_after=0)
    _, tf = textbox(s, 0.82, 3.46, 3.0, 1.65)
    for k, (lead, rest) in enumerate([
        ("¥0–0.30 / 条", "：按返回条数 × 市场单价累计（美股免费；加密挂价未开通）。"),
        ("2 秒 / 次", "普通用户限流；失败、余额不足、限流均不计费。"),
        ("≤ 50 个标的", "单次请求上限（防蒸馏），支持定制限流 / 私有部署。"),
        ("充值", "：控制台扫码 + 截图，承诺 7 日内人工审核到账。"),
    ]):
        bullet(tf, lead, rest, size=9.6, first=(k == 0), dot=ACCENT2, space_after=6, line=1.18)
    card(s, 4.2, 2.9, 3.4, 2.35)
    _, tf = textbox(s, 4.42, 3.08, 2.95, 0.3)
    para(tf, "覆盖与接口", size=12.5, bold=True, color=UP, first=True, space_after=0)
    _, tf = textbox(s, 4.42, 3.46, 2.95, 1.65)
    for k, (lead, rest) in enumerate([
        ("A股 ", "sh600519　基金 007301　港股 hk:00700"),
        ("美股 ", "us:AAPL　期货 fut:RB0　加密 挂价未开通"),
        ("计费 ", "POST /v1/predict（按条计费）"),
        ("免费 ", "GET /v1/models · /v1/balance · /health"),
    ]):
        bullet(tf, lead, rest, size=9.6, first=(k == 0), dot=UP, space_after=6, line=1.18)
    _, tf = textbox(s, 0.6, 5.38, 7.0, 0.9)
    para(tf, "同一站点还提供：行情看板（五市场实时）、下载中心（全球日频库 1.32GB、A股日频库 2.32GB、"
             "加密小时线、每日消融数据）、官方分析软件下载；平台首页附样本外 IC 看板（2024 起，8 个模型）。",
         size=9.8, color=MUTED, first=True, space_after=0, line=1.2)
    card(s, 7.8, 1.46, 4.93, 3.92, fill=PANEL, line=BORDER)
    s.shapes.add_picture(PLATFORM_SHOT, Inches(7.9), Inches(1.55), width=Inches(4.73))
    _, tf = textbox(s, 7.9, 5.2, 4.73, 0.3)
    para(tf, "StockModel 平台首页实拍（2026-12-12 恢复上线 · v1.2.0）", size=9, color=MUTED, first=True,
         align=PP_ALIGN.CENTER, space_after=0)
    card(s, 7.8, 5.5, 4.93, 1.04, fill=SURFACE2, line=BORDER)
    _, tf = textbox(s, 8.02, 5.62, 4.5, 0.85)
    rich(tf, [("适合　", {"size": 10.5, "bold": True, "color": ACCENT}),
              ("没有本地模型却想要多市场概率信号的个人与小团队；按条付费、无订阅、无最低消费。",
               {"size": 9.6, "color": TEXT})], first=True, space_after=4, line=1.18)
    rich(tf, [("注意　", {"size": 10.5, "bold": True, "color": WARN}),
              ("云端只发布当前数据时点的概率，不提供历史序列；历史回测仍需本地模型。",
               {"size": 9.6, "color": TEXT})], space_after=0, line=1.18)
    note(s, "接口、价格与限流以平台 /platform/docs 实时文档为准（API v1.2.0，2026-11-29 更新）。", y=6.62, x=0.6, w=7.0)
    footer(s, 15)


def slide_api(prs):
    s = new_slide(prs)
    header(s, "三行接入：curl / Python / stock-analyzer 内置", "Key 建议用环境变量 SM701_API_KEY，避免明文落盘", "平台")
    code_block(s, 0.6, 1.5, 6.6, 2.05, [
        ("# 批量预测（≤50 个标的，成功才计费）", MUTED),
        ("curl -X POST https://quant.tail6a6cc8.ts.net/platform/v1/predict \\", TEXT),
        ("  -H \"Authorization: Bearer $SM701_API_KEY\" \\", TEXT),
        ("  -H \"Content-Type: application/json\" \\", TEXT),
        ("  -d '{\"codes\": [\"sh600519\", \"hk:00700\"]}'", TEXT),
    ], size=10, title="curl")
    code_block(s, 0.6, 3.7, 6.6, 2.45, [
        ("import os, requests", TEXT),
        ("BASE = \"https://quant.tail6a6cc8.ts.net/platform\"", TEXT),
        ("r = requests.post(BASE + \"/v1/predict\",", TEXT),
        ("    headers={\"Authorization\": \"Bearer \" + os.environ[\"SM701_API_KEY\"]},", TEXT),
        ("    json={\"codes\": [\"us:AAPL\", \"fut:RB0\"]}, timeout=25)", TEXT),
        ("for x in r.json()[\"results\"]:", TEXT),
        ("    print(x[\"code\"], x[\"prob_up\"], x[\"ts\"])", TEXT),
    ], size=10, title="Python")
    code_block(s, 7.4, 1.5, 5.33, 2.05, [
        ("{", TEXT),
        ("  \"object\": \"prediction\", \"model\": \"sm701-multi\",", TEXT),
        ("  \"data_ts\": \"2026-12-11\", \"latency_ms\": 1240,", TEXT),
        ("  \"cost_yuan\": 0.55, \"prices_yuan\": {\"hk\": 0.3, \"cn\": 0.25},", TEXT),
        ("  \"results\": [", TEXT),
        ("    {\"code\": \"sh600519\", \"prob_up\": 0.58, \"market\": \"cn\",", TEXT),
        ("     \"model\": \"sm701-daily-cn\", \"threshold\": 0.55}]", TEXT),
        ("}", TEXT),
    ], size=9.6, title="返回示意（字段以平台文档为准）")
    card(s, 7.4, 3.7, 5.33, 2.45)
    _, tf = textbox(s, 7.63, 3.88, 4.9, 0.3)
    para(tf, "在 stock-analyzer 里直接用", size=12.5, bold=True, color=ACCENT2, first=True, space_after=0)
    _, tf = textbox(s, 7.63, 4.26, 4.9, 1.7)
    for k, (lead, rest) in enumerate([
        ("设置 → 外部策略", "：填 StockModel 云 Key（或设环境变量 SM701_API_KEY）。"),
        ("「测试连接」", "：调 /v1/balance，显示余额与限流；未填 Key 时只探活 /health。"),
        ("「试算当前股票」", "：真调一次 /v1/predict（按条计费，约 ¥0–0.30），显示概率、模型与时点。"),
        ("自动兜底", "：本地没有 sm70x 模型的市场，用云端概率补最新一日；内置节流与 5 分钟缓存，避免界面刷新重复扣费。"),
    ]):
        bullet(tf, lead, rest, size=9.4, first=(k == 0), dot=ACCENT2, space_after=4, line=1.14)
    note(s, "计费 = 返回条数 × 市场单价（响应带 prices_yuan / cost_yuan）；失败、余额不足、限流均不计费。"
            "错误码：401 Key 无效 / 402 余额不足 / 400 标的编码错误 / 429 限流 / 503 模型暂不可用（不计费）。", y=6.35)
    footer(s, 16)


def slide_fit(prs):
    s = new_slide(prs)
    header(s, "适合谁 · 开源与合规", "研究工具，不是荐股软件", "说明")
    card(s, 0.6, 1.5, 5.95, 3.55)
    _, tf = textbox(s, 0.85, 1.72, 5.45, 0.32)
    para(tf, "适合", size=14, bold=True, color=UP, first=True, space_after=0)
    _, tf = textbox(s, 0.85, 2.14, 5.45, 2.75)
    for k, (t, d) in enumerate([
        ("个人研究者 / 量化爱好者", "本地优先、零云端依赖；GUI 与命令行两种用法，AI 完全可选。"),
        ("想要多市场信号但不想自建模型", "sm701 云 API 按条计费（¥0–0.30/条），覆盖六大市场。"),
        ("策略验证与教学", "42 候选消融、三臂同口径验证、walk-forward 与诚实的负面结论都留在报告里。"),
    ]):
        para(tf, t, size=11.5, bold=True, first=(k == 0), space_after=2, space_before=0 if k == 0 else 8)
        para(tf, d, size=9.8, color=MUTED, space_after=0, line=1.2)
    card(s, 6.78, 1.5, 5.95, 3.55)
    _, tf = textbox(s, 7.03, 1.72, 5.45, 0.32)
    para(tf, "开源与合规", size=14, bold=True, color=ACCENT, first=True, space_after=0)
    _, tf = textbox(s, 7.03, 2.14, 5.45, 2.75)
    for k, (lead, rest) in enumerate([
        ("AGPL-3.0：", "可自由使用、修改、分发；衍生作品须同许可开源，网络服务须向使用者提供完整源码。"),
        ("模型隔离：", "sm70x 模型、行情库、特征、预测不入开源仓库，提交前自检命中即失败。"),
        ("凭据：", "云 Key 只在请求头出现，日志与异常不回显；环境变量优先，避免明文落盘。"),
        ("实盘授权：", "AI 读取持仓与交易记录默认关闭，需用户显式开启。"),
        ("免责声明：", "所有输出仅为历史数据的统计推断与研究用途，不构成任何投资建议。"),
    ]):
        bullet(tf, lead, rest, size=9.8, first=(k == 0), dot=ACCENT, space_after=6, line=1.18)
    card(s, 0.6, 5.25, 12.13, 1.2, fill=SURFACE2, line=BORDER)
    _, tf = textbox(s, 0.85, 5.4, 11.65, 0.92)
    para(tf, "已知局限（摘要）", size=11, bold=True, color=WARN, first=True, space_after=3)
    para(tf, "组合回测区间自 2022-09 起，未覆盖完整牛熊；参数选型虽在训练段完成，但样本短、探索次数多，仍存在选择偏差，"
             "请以样本外、逐年表与相位区间为准；美股与期货的 sm701 为弱信号；ETF 口径样本偏薄且稳健档会明显偏向低波资产。",
         size=9.6, color=TEXT, space_after=0, line=1.2)
    footer(s, 17)


def slide_end(prs):
    s = new_slide(prs)
    rect(s, 0, 0, SW, 0.09, fill=ACCENT)
    s.shapes.add_picture(LOGO, Inches(1.1), Inches(1.7), height=Inches(2.5))
    _, tf = textbox(s, 4.1, 1.75, 8.2, 0.9)
    para(tf, "谢谢观看", size=40, bold=True, first=True, space_after=0)
    _, tf = textbox(s, 4.1, 2.7, 8.2, 0.45)
    para(tf, "欢迎试用、提 Issue、或者只来看看回测是怎么被推翻的", size=15, color=MUTED,
         first=True, space_after=0)
    rows = [
        ("项目仓库", "github.com/Languangxun/stock-analyzer", "源码、README、ARCHITECTURE、CHANGELOG、客户端包（Releases）"),
        ("StockModel API", "quant.tail6a6cc8.ts.net/platform", "sm701 概率预测 API · 按条计费 ¥0–0.30/条 · 注册即用"),
        ("行情源文档", "quant.tail6a6cc8.ts.net/docs", "五市场日频行情 REST API（HTTPS 只读、免鉴权）"),
    ]
    for i, (t, url, d) in enumerate(rows):
        y = 3.45 + i * 0.78
        card(s, 4.1, y, 8.1, 0.66, fill=SURFACE, line=BORDER)
        _, tf = textbox(s, 4.32, y + 0.1, 7.7, 0.48)
        rich(tf, [(t + "　", {"size": 11, "bold": True, "color": ACCENT2}),
                  (url, {"size": 11, "bold": True, "color": ACCENT})], first=True, space_after=1)
        para(tf, d, size=9, color=MUTED, space_after=0)
    _, tf = textbox(s, 4.1, 5.9, 8.1, 0.3)
    para(tf, "联系方式：平台页脚反馈邮箱 · GitHub Issues", size=10, color=MUTED, first=True, space_after=0)
    line_h(s, 1.1, 6.5, 11.13, color=BORDER, lw=0.75)
    _, tf = textbox(s, 1.1, 6.62, 11.13, 0.5)
    para(tf, "免责声明：本材料所有数字均来自项目公开回测与验证报告，仅为历史数据的统计推断与研究用途，"
             "不构成任何投资建议或收益承诺。股市有风险，入市需谨慎。", size=9, color=MUTED,
         first=True, space_after=0, line=1.15)


def main():
    prs = Presentation()
    prs.slide_width = Inches(SW)
    prs.slide_height = Inches(SH)
    for fn in (slide_cover, slide_overview, slide_features_chart, slide_features_strategy,
               slide_features_ai, slide_principle_data, slide_principle_tiers,
               slide_principle_ablation, slide_principle_stock, slide_principle_sm701,
               slide_case_tiers, slide_case_selection, slide_case_quality, slide_case_honest,
               slide_platform, slide_api, slide_fit, slide_end):
        fn(prs)
    prs.save(OUT)
    print("已生成 %s（%d 页）" % (OUT, len(prs.slides._sldIdLst)))


if __name__ == "__main__":
    main()
