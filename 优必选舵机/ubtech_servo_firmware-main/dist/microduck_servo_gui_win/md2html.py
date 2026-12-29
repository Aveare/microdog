#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""极简 Markdown → 单文件 HTML（只覆盖这份说明书用到的语法：
标题 / 表格 / 代码块 / 有序无序列表 / 引用 / 粗体 / 行内代码 / 链接 / 分隔线）。

用法: python3 md2html.py 输入.md [输出.html]
"""
import html
import re
import sys


def inline(s):
    s = html.escape(s, quote=False)
    s = s.replace("&lt;br&gt;", "<br>")                   # 表格里允许用 <br> 换行
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
    return s


def cells(row):
    return [c.strip() for c in row.strip().strip("|").split("|")]


def render_table(rows):
    head = cells(rows[0])
    body = [cells(r) for r in rows[2:]]
    out = ["<table>", "<thead><tr>"]
    out += ["<th>%s</th>" % inline(c) for c in head]
    out.append("</tr></thead><tbody>")
    for r in body:
        r = (r + [""] * len(head))[:len(head)]
        out.append("<tr>" + "".join("<td>%s</td>" % inline(c) for c in r) + "</tr>")
    out.append("</tbody></table>")
    return "\n".join(out)


def convert(md):
    lines = md.split("\n")
    out, toc, i = [], [], 0
    in_code = in_ul = in_ol = False
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("```"):
            if in_code:
                out.append("</pre>")
                in_code = False
            else:
                out.append("<pre>")
                in_code = True
            i += 1
            continue
        if in_code:
            out.append(html.escape(ln))
            i += 1
            continue
        if not ln.strip():
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if in_ol:
                out.append("</ol>")
                in_ol = False
            i += 1
            continue
        m = re.match(r"^(#{1,4})\s+(.*)$", ln)
        if m:
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if in_ol:
                out.append("</ol>")
                in_ol = False
            lvl, txt = len(m.group(1)), m.group(2)
            anchor = "s%d" % len(toc)
            out.append('<h%d id="%s">%s</h%d>' % (lvl, anchor, inline(txt), lvl))
            if lvl == 2:
                toc.append((anchor, re.sub(r"[*`]", "", txt)))
            i += 1
            continue
        if ln.strip() in ("---", "***"):
            out.append("<hr>")
            i += 1
            continue
        if ln.lstrip().startswith(">"):
            out.append("<blockquote>%s</blockquote>" % inline(ln.lstrip().lstrip(">").strip()))
            i += 1
            continue
        if ln.lstrip().startswith("|"):
            rows = []
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(lines[i])
                i += 1
            out.append(render_table(rows))
            continue
        if re.match(r"^\s*[-*]\s+", ln):
            if in_ol:
                out.append("</ol>")
                in_ol = False
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append("<li>%s</li>" % inline(re.sub(r"^\s*[-*]\s+", "", ln)))
            i += 1
            continue
        if re.match(r"^\s*\d+\.\s+", ln):
            if in_ul:
                out.append("</ul>")
                in_ul = False
            if not in_ol:
                out.append("<ol>")
                in_ol = True
            out.append("<li>%s</li>" % inline(re.sub(r"^\s*\d+\.\s+", "", ln)))
            i += 1
            continue
        out.append("<p>%s</p>" % inline(ln))
        i += 1
    if in_code:
        out.append("</pre>")
    if in_ul:
        out.append("</ul>")
    if in_ol:
        out.append("</ol>")
    return "\n".join(out), toc


CSS = """
body{max-width:980px;margin:0 auto;padding:28px 20px 80px;
 font:15px/1.75 -apple-system,"PingFang SC","Helvetica Neue",Arial,sans-serif;color:#222}
h1{font-size:28px;border-bottom:3px solid #1f6feb;padding-bottom:10px}
h2{font-size:22px;margin-top:34px;border-left:5px solid #1f6feb;padding-left:10px}
h3{font-size:17px;margin-top:24px;color:#1a4d8f}
table{border-collapse:collapse;width:100%;margin:12px 0;font-size:14px}
th,td{border:1px solid #d7dde3;padding:6px 9px;vertical-align:top}
th{background:#f2f6fb;text-align:left;white-space:nowrap}
tr:nth-child(even) td{background:#fafbfc}
code{background:#f3f4f6;padding:1px 5px;border-radius:4px;font-size:13px;
 font-family:Menlo,Consolas,monospace}
pre{background:#0f1115;color:#d7e2ea;padding:12px;border-radius:8px;overflow:auto;
 font:13px/1.6 Menlo,Consolas,monospace}
pre code{background:none;color:inherit;padding:0}
blockquote{margin:10px 0;padding:8px 14px;background:#fff8e6;border-left:4px solid #e8a33d;
 color:#5a4108}
hr{border:0;border-top:1px solid #e3e6ea;margin:26px 0}
#toc{background:#f7f9fb;border:1px solid #e3e6ea;border-radius:8px;padding:10px 18px;margin:18px 0}
#toc a{display:inline-block;margin-right:14px;color:#1a4d8f;text-decoration:none}
"""


if __name__ == "__main__":
    src = sys.argv[1]
    dst = sys.argv[2] if len(sys.argv) > 2 else src.rsplit(".", 1)[0] + ".html"
    md = open(src, encoding="utf-8").read()
    body, toc = convert(md)
    title = md.split("\n", 1)[0].lstrip("# ").strip()
    nav = "".join('<a href="#%s">%s</a>' % (a, t) for a, t in toc)
    doc = ("<!doctype html>\n<html lang=\"zh-CN\">\n<head><meta charset=\"utf-8\">\n"
           "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">\n"
           "<title>%s</title>\n<style>%s</style></head>\n<body>\n<div id=\"toc\">目录：%s</div>\n%s\n"
           "</body></html>\n" % (html.escape(title), CSS, nav, body))
    open(dst, "w", encoding="utf-8").write(doc)
    print("写好 %s（%d 字节，%d 个章节）" % (dst, len(doc.encode("utf-8")), len(toc)))
