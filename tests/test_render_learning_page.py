import base64
import copy
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "render_learning_page.py"
SPEC = importlib.util.spec_from_file_location("render_learning_page", SCRIPT)
renderer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(renderer)
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=")
SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="700" height="300" viewBox="0 0 700 300">
<defs><marker id="arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="4" markerHeight="4" orient="auto"><path d="M0 0L10 5L0 10Z" fill="#183247"/></marker></defs>
<title id="title">条件与结果</title><rect x="10" y="20" width="300" height="200" fill="#dcebdc"/>
<text x="40" y="100" font-size="28">先检查条件</text><path d="M330 120H650" stroke="#183247" marker-end="url(#arrow)"/>
</svg>"""


class LearningPageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary.name)
        (self.base / "graph.svg").write_text(SVG, encoding="utf-8")
        (self.base / "author.png").write_bytes(PNG)
        self.page = {
            "title": "条件变化时，为什么不能机械复用？",
            "summary": "先对照条件，再判断之前的办法是否仍适用。",
            "coverage": "已读用户原图；机制图与答法是补充。",
            "sources": [{"id": "note", "title": "用户提供的笔记", "note": "第 1 页"}],
            "sections": [{
                "title": "把结果放回它发生的过程",
                "blocks": [
                    {"type": "text", "text": "相同动作在不同条件下可能产生不同结果。", "source_ids": ["note"]},
                    {"type": "figure", "file": "graph.svg", "alt": "先检查条件的因果图",
                     "caption": "箭头表示判断先于行动。", "credit": "原创图解"},
                    {"type": "figure", "file": "author.png", "alt": "作者原图",
                     "caption": "已读取的原始材料。", "credit": "作者原图 · 第 1 页"},
                    {"type": "quiz", "question": "先检查什么？", "answer": "检查条件是否改变。"}
                ]
            }]
        }

    def tearDown(self):
        self.temporary.cleanup()

    def render(self, page=None):
        return renderer.render_page(self.page if page is None else page, self.base)

    def test_output_contains_all_media_and_survives_relocation(self):
        result = self.render()
        output = self.base / "first.html"
        renderer.write_atomic(output, result)
        moved = self.base / "another-machine" / "lesson.html"
        moved.parent.mkdir()
        shutil.move(output, moved)
        (self.base / "graph.svg").unlink()
        (self.base / "author.png").unlink()
        recovered = moved.read_text(encoding="utf-8")
        self.assertIn("data:image/png;base64," + base64.b64encode(PNG).decode(), recovered)
        self.assertIn("<svg ", recovered)
        self.assertNotIn('src="author.png"', recovered)
        self.assertNotIn('<script', recovered)
        self.assertNotIn('<link ', recovered)
        self.assertNotIn("<iframe", recovered)
        self.assertEqual(result, recovered)

    def test_user_text_is_not_executed_as_markup(self):
        page = copy.deepcopy(self.page)
        page["title"] = '<script>alert("x")</script> $sections'
        page["sections"][0]["blocks"][0]["text"] = '<img src=x onerror=alert(1)> & more'
        result = self.render(page)
        self.assertIn("&lt;script&gt;", result)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt; &amp; more", result)
        self.assertIn("$sections", result)
        self.assertNotIn('<script>', result)

    def test_multiple_svg_ids_are_isolated(self):
        page = copy.deepcopy(self.page)
        page["sections"][0]["blocks"].append(copy.deepcopy(page["sections"][0]["blocks"][1]))
        result = self.render(page)
        self.assertIn('id="fig1-arrow"', result)
        self.assertIn('id="fig3-arrow"', result)
        self.assertIn('marker-end="url(#fig3-arrow)"', result)
        self.assertNotIn('id="arrow"', result)

    def test_source_links_keep_queries_and_are_near_explanation(self):
        page = copy.deepcopy(self.page)
        page["sources"][0]["url"] = "https://example.com/note?a=1&b=2"
        result = self.render(page)
        self.assertIn('href="https://example.com/note?a=1&amp;b=2"', result)
        self.assertIn('href="#source-note"', result)
        self.assertIn('id="source-note"', result)

    def test_active_or_invalid_source_urls_are_rejected(self):
        for url in ("javascript:alert(1)", "data:text/html,abc", "//example.com",
                    "https://example.com\n/x", "https://example.com:wrong"):
            with self.subTest(url=url):
                page = copy.deepcopy(self.page)
                page["sources"][0]["url"] = url
                with self.assertRaises(renderer.PageError):
                    self.render(page)

    def test_unknown_citation_does_not_silently_disappear(self):
        page = copy.deepcopy(self.page)
        page["sections"][0]["blocks"][0]["source_ids"] = ["unread-note"]
        with self.assertRaisesRegex(renderer.PageError, "unknown source"):
            self.render(page)

    def test_empty_page_and_unexplained_gallery_are_rejected(self):
        for page in ({}, {"title": "A"}, []):
            with self.subTest(page=page), self.assertRaises(renderer.PageError):
                self.render(page)
        page = copy.deepcopy(self.page)
        page["sections"][0]["blocks"] = [page["sections"][0]["blocks"][1]]
        with self.assertRaisesRegex(renderer.PageError, "gallery/outline"):
            self.render(page)

    def test_text_only_summary_does_not_become_learning_page(self):
        page = copy.deepcopy(self.page)
        page["sections"][0]["blocks"] = [page["sections"][0]["blocks"][0]]
        with self.assertRaisesRegex(renderer.PageError, "meaningful figure"):
            self.render(page)

    def test_sources_required_even_for_local_materials(self):
        page = copy.deepcopy(self.page)
        page["sources"] = []
        with self.assertRaisesRegex(renderer.PageError, "actual material"):
            self.render(page)

    def test_all_content_blocks_render_without_executing_code(self):
        page = copy.deepcopy(self.page)
        page["sections"][0]["blocks"].extend([
            {"type": "list", "items": ["条件", "观察结果"]},
            {"type": "steps", "items": [{"title": "检查条件", "text": "同一结果不能脱离条件。"}]},
            {"type": "compare", "headers": ["条件", "行为"], "rows": [["改变了", "重新判断"]]},
            {"type": "callout", "title": "边界", "text": "这不是作者原话。", "tone": "warning"},
            {"type": "code", "language": "Python", "text": 'print("<script>")'}
        ])
        result = self.render(page)
        self.assertIn("<table>", result)
        self.assertIn('<ol class="steps">', result)
        self.assertIn('print(&quot;&lt;script&gt;&quot;)', result)
        self.assertIn("<details><summary>", result)

    def test_malformed_comparison_is_rejected(self):
        page = copy.deepcopy(self.page)
        page["sections"][0]["blocks"].append(
            {"type": "compare", "headers": ["A", "B"], "rows": [["only one"]]}
        )
        with self.assertRaisesRegex(renderer.PageError, "rows must match"):
            self.render(page)

    def test_active_svg_content_is_rejected(self):
        bad_nodes = [
            '<script>alert(1)</script>',
            '<foreignObject width="10" height="10"><div>active</div></foreignObject>',
            '<rect width="10" height="10" onload="alert(1)"/>',
            '<image href="https://example.com/image.png"/>',
            '<use href="https://example.com/icon.svg#x"/>',
            '<path fill="url(https://example.com/fill.svg#x)" d="M0 0"/>',
            '<text style="fill: red">Unsafe CSS</text>',
            '<animate attributeName="href" values="https://example.com/"/>',
        ]
        for node in bad_nodes:
            with self.subTest(node=node), self.assertRaises(renderer.PageError):
                renderer.svg_html(('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">' + node + '</svg>').encode(), "fig1-", "alt")
        with self.assertRaisesRegex(renderer.PageError, "DTD/entity"):
            renderer.svg_html(b'<!DOCTYPE svg [<!ENTITY x "bad">]><svg viewBox="0 0 1 1">&x;</svg>', "f-", "alt")

    def test_mismatched_or_missing_media_is_rejected(self):
        (self.base / "fake.png").write_text("<svg/>")
        for filename in ("missing.png", "fake.png"):
            page = copy.deepcopy(self.page)
            page["sections"][0]["blocks"][1]["file"] = filename
            with self.subTest(file=filename), self.assertRaises(renderer.PageError):
                self.render(page)

    def test_blank_or_zero_sized_svg_does_not_pass_as_a_learning_figure(self):
        for body in (
            '<svg viewBox="0 0 10 10"/>',
            '<svg viewBox="0 0 0 0"><rect width="10" height="10"/></svg>',
            '<svg viewBox="0 0 nan 10"><rect width="10" height="10"/></svg>',
        ):
            with self.subTest(body=body), self.assertRaises(renderer.PageError):
                renderer.svg_html(body.encode(), "fig1-", "alt")

    def test_cli_finds_template_and_media_from_unrelated_directory(self):
        source = self.base / "input.json"
        source.write_text(json.dumps(self.page, ensure_ascii=False), encoding="utf-8")
        destination = self.base / "output" / "lesson.html"
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--input", str(source), "--output", str(destination)],
            cwd=self.base.parent, capture_output=True, text=True
        )
        self.assertEqual(0, result.returncode, result.stderr)
        metadata = json.loads(result.stdout)
        self.assertTrue(metadata["standalone"])
        self.assertTrue(destination.exists())

    def test_failed_cli_preserves_existing_output(self):
        page = copy.deepcopy(self.page)
        page["sections"][0]["blocks"][1]["file"] = "missing.svg"
        source = self.base / "input.json"
        source.write_text(json.dumps(page), encoding="utf-8")
        destination = self.base / "lesson.html"
        destination.write_text("previous complete lesson", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--input", str(source), "--output", str(destination)],
            capture_output=True, text=True
        )
        self.assertEqual(2, result.returncode)
        self.assertEqual("previous complete lesson", destination.read_text(encoding="utf-8"))
        self.assertEqual([], list(self.base.glob("*.tmp")))

    def test_duplicate_section_id_is_rejected(self):
        page = copy.deepcopy(self.page)
        page["sections"][0]["id"] = "same"
        page["sections"].append(copy.deepcopy(page["sections"][0]))
        with self.assertRaisesRegex(renderer.PageError, "unique non-reserved"):
            self.render(page)


if __name__ == "__main__":
    unittest.main()
