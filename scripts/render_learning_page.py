#!/usr/bin/env python3
"""Render authored learning JSON as one illustrated offline HTML page (stdlib)."""
from __future__ import annotations

import argparse
import base64
import html
import json
import math
import os
from pathlib import Path
import re
from string import Template
import sys
import tempfile
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)
SVG_TAGS = {
    "svg", "g", "defs", "clipPath", "mask", "marker", "pattern", "symbol", "use",
    "linearGradient", "radialGradient", "stop", "path", "rect", "circle", "ellipse",
    "line", "polyline", "polygon", "text", "tspan", "title", "desc",
}
IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]*$")
LOCAL_URL = re.compile(r"^url\(\s*#([A-Za-z][A-Za-z0-9_.:-]*)\s*\)$")
MAX_MEDIA_BYTES = 25 * 1024 * 1024


class PageError(ValueError):
    """Invalid page content, with a location in the input."""


def text(value, location):
    if not isinstance(value, str) or not value.strip():
        raise PageError(f"{location}: expected non-empty text")
    return value.strip()


def escape(value, location):
    return html.escape(text(value, location), quote=True)


def prose(value, location):
    return escape(value, location).replace("\n", "<br>")


def source_url(value, location):
    value = text(value, location)
    try:
        parts = urlsplit(value)
        if (parts.scheme.lower() not in ("http", "https") or not parts.hostname
                or re.search(r"[\x00-\x20\x7f]", value)):
            raise ValueError()
        _ = parts.port
    except ValueError:
        raise PageError(f"{location}: use a complete http(s) URL") from None
    return html.escape(value, quote=True)


def svg_html(data, prefix, alt):
    try:
        raw = data.decode("utf-8-sig")
        if "<!DOCTYPE" in raw.upper() or "<!ENTITY" in raw.upper():
            raise PageError("SVG must not contain DTD/entity declarations")
        root = ET.fromstring(raw)
    except (UnicodeError, ET.ParseError) as exc:
        raise PageError(f"Invalid UTF-8 SVG: {exc}") from None
    if root.tag not in ("svg", f"{{{SVG_NS}}}svg"):
        raise PageError("Figure is not an SVG document")
    if not any(node.tag.rsplit("}", 1)[-1] in {
        "path", "rect", "circle", "ellipse", "line", "polyline", "polygon", "text"
    } for node in root.iter()):
        raise PageError("SVG must contain visible shapes or text")
    for node in root.iter():
        if node.tag.startswith("{"):
            namespace, tag = node.tag[1:].split("}", 1)
            if namespace != SVG_NS:
                raise PageError("SVG contains a non-SVG namespace")
        else:
            tag = node.tag
        if tag not in SVG_TAGS:
            raise PageError(f"SVG element <{tag}> is not allowed")
        for key, value in list(node.attrib.items()):
            name = key.rsplit("}", 1)[-1]
            if (name.lower().startswith("on") or name.lower() in ("style", "src", "base")
                    or (key.startswith("{") and key != "{http://www.w3.org/1999/xlink}href")):
                raise PageError(f"SVG attribute {name} is not allowed")
            if name == "id":
                if not IDENTIFIER.fullmatch(value):
                    raise PageError("SVG ids must start with a letter")
                node.set(key, prefix + value)
            elif name == "href":
                if not value.startswith("#") or not IDENTIFIER.fullmatch(value[1:]):
                    raise PageError("SVG href must use a local #id")
                node.set(key, "#" + prefix + value[1:])
            elif "url(" in value.lower():
                match = LOCAL_URL.fullmatch(value)
                if not match:
                    raise PageError("SVG references must use local url(#id)")
                node.set(key, f"url(#{prefix}{match.group(1)})")
            elif name in ("aria-labelledby", "aria-describedby"):
                node.set(key, " ".join(prefix + item for item in value.split()))
    if "viewBox" not in root.attrib:
        try:
            width, height = float(root.attrib["width"]), float(root.attrib["height"])
            if width <= 0 or height <= 0:
                raise ValueError()
        except (KeyError, ValueError):
            raise PageError("SVG needs a viewBox or positive numeric width/height") from None
        root.set("viewBox", f"0 0 {width:g} {height:g}")
    try:
        dimensions = [float(value) for value in root.attrib["viewBox"].replace(",", " ").split()]
        if (len(dimensions) != 4 or not all(math.isfinite(value) for value in dimensions)
                or dimensions[2] <= 0 or dimensions[3] <= 0):
            raise ValueError()
    except ValueError:
        raise PageError("SVG viewBox needs four finite numbers and positive size") from None
    root.set("role", "img")
    root.set("aria-label", alt)
    root.attrib.pop("aria-labelledby", None)
    root.set("width", "100%")
    root.attrib.pop("height", None)
    return ET.tostring(root, encoding="unicode")


def figure(block, base, number, loc):
    filename = text(block.get("file"), loc + ".file")
    alt = text(block.get("alt"), loc + ".alt")
    caption = escape(block.get("caption"), loc + ".caption")
    credit = escape(block.get("credit"), loc + ".credit")
    path = (base / filename).resolve()
    if not path.is_file():
        raise PageError(f"{loc}.file: file does not exist: {filename}")
    if path.stat().st_size > MAX_MEDIA_BYTES:
        raise PageError(f"{loc}.file: resize media larger than 25 MiB")
    data = path.read_bytes()
    if not data:
        raise PageError(f"{loc}.file: media is empty")
    suffix = path.suffix.lower()
    if suffix == ".svg":
        content = svg_html(data, f"fig{number}-", alt)
    else:
        formats = {
            ".png": ("image/png", data.startswith(b"\x89PNG\r\n\x1a\n")),
            ".jpg": ("image/jpeg", data.startswith(b"\xff\xd8\xff")),
            ".jpeg": ("image/jpeg", data.startswith(b"\xff\xd8\xff")),
            ".gif": ("image/gif", data[:6] in (b"GIF87a", b"GIF89a")),
            ".webp": ("image/webp", data[:4] == b"RIFF" and data[8:12] == b"WEBP"),
        }
        if suffix not in formats or not formats[suffix][1]:
            raise PageError(f"{loc}.file: use a PNG, JPEG, GIF, WebP or native SVG")
        uri = "data:" + formats[suffix][0] + ";base64," + base64.b64encode(data).decode("ascii")
        content = f'<img src="{uri}" alt="{html.escape(alt, quote=True)}" loading="lazy">'
    return (f'<figure id="figure-{number}"><div class="figure-stage">{content}</div>'
            f'<figcaption><span class="figure-credit">{credit}</span> {caption}</figcaption></figure>')


def render_page(page, base, template_path=None):
    if not isinstance(page, dict):
        raise PageError("Input must be a JSON object")
    title = escape(page.get("title"), "title")
    summary = prose(page.get("summary"), "summary")
    coverage = prose(page.get("coverage"), "coverage")
    sources = page.get("sources")
    if not isinstance(sources, list) or not sources:
        raise PageError("sources: provide the actual material(s) used")
    known_sources, source_items = {}, []
    for i, source in enumerate(sources):
        loc = f"sources[{i}]"
        if not isinstance(source, dict):
            raise PageError(f"{loc}: expected an object")
        sid = text(source.get("id"), loc + ".id")
        if not IDENTIFIER.fullmatch(sid) or sid in known_sources:
            raise PageError(f"{loc}.id: use a unique identifier beginning with a letter")
        label = escape(source.get("title"), loc + ".title")
        known_sources[sid] = label
        if source.get("url") is not None:
            url = source_url(source["url"], loc + ".url")
            label = f'<a href="{url}" target="_blank" rel="noopener noreferrer">{label} ↗</a>'
        note = '<p>' + prose(source["note"], loc + ".note") + '</p>' if source.get("note") is not None else ''
        source_items.append(f'<li id="source-{sid}"><span class="source-number">{i+1:02d}</span><div>{label}{note}</div></li>')

    def citations(block, loc):
        ids = block.get("source_ids", [])
        if not isinstance(ids, list):
            raise PageError(f"{loc}.source_ids: expected a list")
        links = []
        for sid in ids:
            if not isinstance(sid, str) or sid not in known_sources:
                raise PageError(f"{loc}.source_ids: unknown source {sid!r}")
            links.append(f'<a href="#source-{sid}">{known_sources[sid]}</a>')
        return '<div class="citations">依据：' + ' · '.join(links) + '</div>' if links else ''

    sections = page.get("sections")
    if not isinstance(sections, list) or not sections:
        raise PageError("sections: provide explained learning sections")
    toc, section_parts, used_ids = [], [], set()
    figures = explanations = 0
    for i, section in enumerate(sections):
        loc = f"sections[{i}]"
        if not isinstance(section, dict):
            raise PageError(f"{loc}: expected an object")
        sid = section.get("id", f"part-{i+1}")
        if (not isinstance(sid, str) or not IDENTIFIER.fullmatch(sid) or sid in used_ids
                or sid == "sources" or sid.startswith(("source-", "figure-"))):
            raise PageError(f"{loc}.id: use a unique non-reserved identifier")
        used_ids.add(sid)
        heading = escape(section.get("title"), loc + ".title")
        intro = '<p class="section-intro">' + prose(section["intro"], loc + ".intro") + '</p>' if section.get("intro") is not None else ''
        toc.append(f'<li><a href="#{sid}"><span>{i+1:02d}</span>{heading}</a></li>')
        blocks = section.get("blocks")
        if not isinstance(blocks, list) or not blocks:
            raise PageError(f"{loc}.blocks: provide explanation blocks")
        rendered = []
        for j, block in enumerate(blocks):
            bl = f"{loc}.blocks[{j}]"
            if not isinstance(block, dict):
                raise PageError(f"{bl}: expected an object")
            kind = block.get("type")
            if kind == "text":
                content = '<p>' + prose(block.get("text"), bl + ".text") + '</p>'
                explanations += 1
            elif kind == "list":
                items = block.get("items")
                if not isinstance(items, list) or not items:
                    raise PageError(f"{bl}.items: expected non-empty text list")
                content = '<ul class="prose-list">' + ''.join('<li>' + prose(item, bl + ".items") + '</li>' for item in items) + '</ul>'
            elif kind == "steps":
                items = block.get("items")
                if not isinstance(items, list) or not items:
                    raise PageError(f"{bl}.items: expected explained steps")
                step_parts = []
                for k, item in enumerate(items):
                    if not isinstance(item, dict):
                        raise PageError(f"{bl}.items[{k}]: expected an object")
                    heading3 = escape(item.get("title"), bl + ".items.title")
                    body = prose(item.get("text"), bl + ".items.text")
                    step_parts.append(f'<li><span class="step-number">{k+1}</span><div><h3>{heading3}</h3><p>{body}</p></div></li>')
                content = '<ol class="steps">' + ''.join(step_parts) + '</ol>'
                explanations += 1
            elif kind == "compare":
                headers, rows = block.get("headers"), block.get("rows")
                if not isinstance(headers, list) or len(headers) < 2 or not isinstance(rows, list) or not rows:
                    raise PageError(f"{bl}: comparison needs at least 2 headers and 1 row")
                heads = ''.join('<th scope="col">' + escape(h, bl + ".headers") + '</th>' for h in headers)
                row_parts = []
                for row in rows:
                    if not isinstance(row, list) or len(row) != len(headers):
                        raise PageError(f"{bl}.rows: rows must match headers length")
                    cells = ''.join(('<th scope="row">' if k == 0 else '<td>') + prose(cell, bl + ".rows") + ('</th>' if k == 0 else '</td>') for k, cell in enumerate(row))
                    row_parts.append('<tr>' + cells + '</tr>')
                content = '<div class="table-scroll"><table><thead><tr>' + heads + '</tr></thead><tbody>' + ''.join(row_parts) + '</tbody></table></div>'
                explanations += 1
            elif kind == "callout":
                tone = block.get("tone", "note")
                if tone not in ("note", "neutral", "warning"):
                    raise PageError(f"{bl}.tone: use note, neutral or warning")
                content = f'<aside class="callout {tone}"><h3>{escape(block.get("title"), bl + ".title")}</h3><p>{prose(block.get("text"), bl + ".text")}</p></aside>'
                explanations += 1
            elif kind == "code":
                label = escape(block.get("language", "示例"), bl + ".language")
                content = '<div class="code-label">' + label + '</div><pre><code>' + escape(block.get("text"), bl + ".text") + '</code></pre>'
            elif kind == "figure":
                figures += 1
                content = figure(block, base, figures, bl)
            elif kind == "quiz":
                question = prose(block.get("question"), bl + ".question")
                answer = prose(block.get("answer"), bl + ".answer")
                hint = '<p class="quiz-hint">提示：' + prose(block["hint"], bl + ".hint") + '</p>' if block.get("hint") is not None else ''
                content = '<div class="quiz"><h3>' + question + '</h3>' + hint + '<details><summary>想一想，再看参考答案</summary><div class="quiz-answer">' + answer + '</div></details></div>'
            else:
                raise PageError(f"{bl}.type: unsupported block {kind!r}")
            rendered.append(content + citations(block, bl))
        section_parts.append(f'<section id="{sid}" class="lesson-section"><div class="section-heading"><span class="section-number">{i+1:02d}</span><h2>{heading}</h2></div>{intro}' + ''.join(rendered) + '</section>')
    if figures == 0:
        raise PageError("Add a meaningful figure: relevant source image or original explanatory SVG.")
    if explanations == 0:
        raise PageError("Add explanation text, steps, comparison or a worked example; a gallery/outline is not a lesson.")
    template_path = template_path or Path(__file__).resolve().parents[1] / "assets" / "learning-page.html"
    try:
        return Template(template_path.read_text(encoding="utf-8")).substitute(
            title=title, summary=summary, coverage=coverage, toc=''.join(toc),
            sections=''.join(section_parts), sources=''.join(source_items))
    except (OSError, KeyError, ValueError) as exc:
        raise PageError(f"Could not load learning page template: {exc}") from None


def write_atomic(output, content):
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent,
                                         prefix="." + output.name + ".", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
        os.replace(temporary, output)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Learning JSON; figure paths resolve relative to this file")
    parser.add_argument("--output", type=Path, required=True, help="Standalone HTML output")
    args = parser.parse_args(argv)
    try:
        source, output = args.input.resolve(), args.output.resolve()
        if source == output:
            raise PageError("Output must differ from input")
        if output.suffix.lower() not in (".html", ".htm"):
            raise PageError("Output must have an .html or .htm extension")
        page = json.loads(source.read_text(encoding="utf-8-sig"))
        rendered = render_page(page, source.parent)
        write_atomic(output, rendered)
        print(json.dumps({"output": str(output), "bytes": len(rendered.encode("utf-8")), "standalone": True}, ensure_ascii=False))
        return 0
    except (PageError, OSError, UnicodeError, json.JSONDecodeError) as exc:
        print(f"Learning page error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
