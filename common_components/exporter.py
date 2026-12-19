# -*- coding: utf-8 -*-
"""Word 导出：六段评审意见，表格不跨页断行、无乱码

显式标识写在正文最后一段；隐式标识写入 docProps/custom.xml 的 AIGC 属性。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import zipfile
from typing import List, Dict, Optional

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

AI_NOTICE = "内容由AI大模型生成，请仔细甄别"
AIGC_JSON = ('{"Label":"1","ContentProducer":"011191110108700000458B10009",'
             '"ProduceID":"4p82p4q_93ca285amtp6rjwr_1",'
             '"ReservedCode1":"56d02f4efb787c4418298afb7fc9b044fe34551dcabcb014c09c27a6eb665d7a",'
             '"ContentPropagator":"011191110108700000458B10009",'
             '"PropagateID":"4p82p4q_93ca285amtp6rjwr_1",'
             '"ReservedCode2":"56d02f4efb787c4418298afb7fc9b044fe34551dcabcb014c09c27a6eb665d7a"}')


def _set_cjk_font(run, name="宋体", size=None, bold=False):
    run.font.name = name
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)
    if size:
        run.font.size = Pt(size)
    run.bold = bold


def _add_page_number_footer(section, text: str):
    footer = section.footer
    p = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
    p.text = ""
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run(text)
    run.font.size = Pt(8)
    run.font.color.rgb = RGBColor(0x66, 0x66, 0x66)


def _no_table_split(table):
    """表格行不跨页断开"""
    for row in table.rows:
        trPr = row._tr.get_or_add_trPr()
        cant = OxmlElement("w:cantSplit")
        trPr.append(cant)
    # 表头随页重复
    if table.rows:
        trPr = table.rows[0]._tr.get_or_add_trPr()
        hdr = OxmlElement("w:tblHeader")
        trPr.append(hdr)


def _md_table_to_docx(doc, lines: List[str]):
    rows = []
    for ln in lines:
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            continue
        rows.append(cells)
    if not rows:
        return
    ncol = max(len(r) for r in rows)
    table = doc.add_table(rows=0, cols=ncol)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for i, r in enumerate(rows):
        cells = table.add_row().cells
        for j in range(ncol):
            txt = r[j] if j < len(r) else ""
            cells[j].text = ""
            p = cells[j].paragraphs[0]
            run = p.add_run(txt)
            _set_cjk_font(run, size=9, bold=(i == 0))
    _no_table_split(table)


def _render_section(doc, heading: str, body_lines: List[str]):
    h = doc.add_paragraph()
    run = h.add_run(heading)
    _set_cjk_font(run, name="黑体", size=12, bold=True)
    run.font.color.rgb = RGBColor(0x1F, 0x3B, 0x63)
    h.paragraph_format.space_before = Pt(10)
    h.paragraph_format.space_after = Pt(4)

    i = 0
    while i < len(body_lines):
        ln = body_lines[i]
        if ln.strip().startswith("|"):
            tbl = []
            while i < len(body_lines) and body_lines[i].strip().startswith("|"):
                tbl.append(body_lines[i])
                i += 1
            _md_table_to_docx(doc, tbl)
            continue
        p = doc.add_paragraph()
        p.paragraph_format.space_after = Pt(2)
        p.paragraph_format.line_spacing = 1.25
        text = ln.rstrip()
        indent = 0
        if text.startswith("- "):
            text = "· " + text[2:]
            indent = 0.4
        elif re.match(r"^\d+\.\s", text):
            indent = 0.2
        elif text.startswith("   "):
            indent = 0.8
            text = text.strip()
        p.paragraph_format.left_indent = Cm(indent)
        run = p.add_run(text)
        _set_cjk_font(run, size=10.5)
        i += 1


def export_review_docx(text: str, out_path: str, title: str,
                       meta: Optional[Dict[str, str]] = None) -> str:
    """把六段文本导出为 Word"""
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.2)
    sec.top_margin = sec.bottom_margin = Cm(2.0)

    style = doc.styles["Normal"]
    style.font.name = "宋体"
    style.font.size = Pt(10.5)
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")

    # 标题
    t = doc.add_paragraph()
    t.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = t.add_run(title)
    _set_cjk_font(r, name="黑体", size=18, bold=True)
    t.paragraph_format.space_after = Pt(6)

    if meta:
        for k, v in meta.items():
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            run = p.add_run("%s：%s" % (k, v))
            _set_cjk_font(run, size=9)
            run.font.color.rgb = RGBColor(0x55, 0x55, 0x55)

    # 定位条款
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    run = p.add_run("本文件为内部辅助工具输出，不替代持证专家现场评审，不构成法定评审、储量核实或投资建议结论。")
    _set_cjk_font(run, size=9)
    run.italic = True
    run.font.color.rgb = RGBColor(0x88, 0x33, 0x00)

    # 正文按二级标题切段
    sections: List[tuple] = []
    cur_head, cur_body = "评审意见", []
    for ln in text.splitlines():
        m = re.match(r"^##\s*(\d+)\s+(.*)$", ln.strip())
        if m:
            if cur_body:
                sections.append((cur_head, cur_body))
            cur_head, cur_body = "%s %s" % (m.group(1), m.group(2)), []
            continue
        cur_body.append(ln)
    if cur_body:
        sections.append((cur_head, cur_body))

    for head, body in sections:
        _render_section(doc, head, body)
        if head.startswith("6 "):
            doc.add_page_break()

    # 显式标识：正文最后另起一段
    doc.add_paragraph()
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = p.add_run(AI_NOTICE)
    _set_cjk_font(run, size=9)
    run.font.color.rgb = RGBColor(0x80, 0x80, 0x80)

    _add_page_number_footer(sec, "内部辅助工具输出 · 不具法定效力")

    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    doc.save(out_path)
    _write_aigc_metadata(out_path)
    return out_path


# ============================================================
# docProps/custom.xml 隐式标识
# ============================================================
CUSTOM_XML = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties" \
xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">\
<property name="AIGC" fmtid="{D5CDD505-2E9C-101B-9397-08002B2CF9AE}" pid="2">\
<vt:lpwstr>%s</vt:lpwstr></property></Properties>"""

CT_ENTRY = ('<Override PartName="/docProps/custom.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.custom-properties+xml"/>')
REL_ENTRY = ('<Relationship Id="rIdCustomProps" '
             'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/custom-properties" '
             'Target="docProps/custom.xml"/>')


def _write_aigc_metadata(path: str):
    """重写 zip，写入 custom.xml 与两处注册，保持其余部件原样"""
    tmpdir = tempfile.mkdtemp()
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            z.extractall(tmpdir)

        custom_path = os.path.join(tmpdir, "docProps", "custom.xml")
        os.makedirs(os.path.dirname(custom_path), exist_ok=True)

        # 已有 custom.xml 就追加 property，避免覆盖甲方自定义属性
        if os.path.exists(custom_path):
            with open(custom_path, encoding="utf-8") as f:
                xml = f.read()
            xml = re.sub(r'<property name="AIGC".*?</property>', "", xml, flags=re.S)
            prop = CUSTOM_XML.split("<Properties")[1]
            prop = "<Properties" + prop
            prop = prop.replace("?>", "").replace("</Properties>", "")
            prop = re.search(r"(<property.*</property>)", prop, re.S).group(1)
            if "<vt:lpwstr>" in prop:
                prop = re.sub(r"<vt:lpwstr>.*?</vt:lpwstr>",
                              "<vt:lpwstr>%s</vt:lpwstr>" % AIGC_JSON, prop, flags=re.S)
            xml = xml.replace("</Properties>", prop + "</Properties>")
            with open(custom_path, "w", encoding="utf-8") as f:
                f.write(xml)
        else:
            with open(custom_path, "w", encoding="utf-8") as f:
                f.write(CUSTOM_XML % AIGC_JSON)

        ct_path = os.path.join(tmpdir, "[Content_Types].xml")
        with open(ct_path, encoding="utf-8") as f:
            ct = f.read()
        if "docProps/custom.xml" not in ct:
            ct = ct.replace("</Types>", CT_ENTRY + "</Types>")
            with open(ct_path, "w", encoding="utf-8") as f:
                f.write(ct)

        rels_path = os.path.join(tmpdir, "_rels", ".rels")
        with open(rels_path, encoding="utf-8") as f:
            rels = f.read()
        if "custom-properties" not in rels:
            rels = rels.replace("</Relationships>", REL_ENTRY + "</Relationships>")
            with open(rels_path, "w", encoding="utf-8") as f:
                f.write(rels)

        tmp_zip = path + ".tmp.zip"
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED) as z:
            # [Content_Types].xml 放第一个，符合 OOXML 习惯
            ordered = ["[Content_Types].xml"] + [n for n in names if n != "[Content_Types].xml"]
            written = set()
            for n in ordered:
                if n in written:
                    continue
                fp = os.path.join(tmpdir, n)
                if os.path.isfile(fp):
                    z.write(fp, n)
                    written.add(n)
            for extra in ("docProps/custom.xml",):
                if extra not in written:
                    z.write(os.path.join(tmpdir, extra), extra)
        shutil.move(tmp_zip, path)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def verify_docx(path: str) -> dict:
    """交付前自检：custom.xml 注册、AIGC 七字段、显式标识位置"""
    out = {"path": path, "ok": False, "problems": []}
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if "docProps/custom.xml" not in names:
            out["problems"].append("缺 docProps/custom.xml")
        else:
            xml = z.read("docProps/custom.xml").decode("utf-8")
            m = re.search(r'name="AIGC"', xml)
            if not m:
                out["problems"].append("custom.xml 中缺 name=AIGC 的 property")
            lp = re.search(r"<vt:lpwstr>(.*?)</vt:lpwstr>", xml, re.S)
            if not lp:
                out["problems"].append("缺 vt:lpwstr 值")
            else:
                try:
                    obj = json.loads(lp.group(1))
                    need = ["Label", "ContentProducer", "ProduceID", "ReservedCode1",
                            "ContentPropagator", "PropagateID", "ReservedCode2"]
                    if set(obj.keys()) != set(need):
                        out["problems"].append("AIGC 字段集合不符: %s" % sorted(obj.keys()))
                    if "AIGC" in obj:
                        out["problems"].append("AIGC 内存在嵌套 AIGC 字段")
                except json.JSONDecodeError as e:
                    out["problems"].append("vt:lpwstr 非合法 JSON: %s" % e)
        ct = z.read("[Content_Types].xml").decode("utf-8")
        if "docProps/custom.xml" not in ct:
            out["problems"].append("[Content_Types].xml 未注册 custom.xml")
        rels = z.read("_rels/.rels").decode("utf-8")
        if "custom-properties" not in rels:
            out["problems"].append("_rels/.rels 缺 custom-properties 关系")
        doc_xml = z.read("word/document.xml").decode("utf-8")
        if AI_NOTICE not in doc_xml:
            out["problems"].append("正文缺显式标识文案")

    if not out["problems"]:
        try:
            Document(path)
            out["ok"] = True
        except Exception as e:
            out["problems"].append("文件无法打开: %s" % e)
    return out
