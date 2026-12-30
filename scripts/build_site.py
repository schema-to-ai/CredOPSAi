#!/usr/bin/env python3
"""Build docs/index.html, the GitHub Pages site, from README.md.

python3 scripts/build_site.py           # after every README change
python3 scripts/build_site.py --check   # fail if the page is out of date
"""

import html
import re
import sys
from pathlib import Path

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "docs/index.html"
FILES = "https://github.com/schema-to-ai/CredOPSAi/blob/main/"


def fence(tokens, index, _options, _env) -> str:
    """Code blocks: diagrams for Mermaid to draw, and light highlighting for the rest."""
    language = tokens[index].info.strip()
    code = html.escape(tokens[index].content)
    if language == "mermaid":
        return f'<pre class="mermaid">\n{code}</pre>\n'
    if language == "json":
        code = re.sub(
            r"(&quot;.*?&quot;)(\s*:)?",
            lambda m: f'<span class="{"k" if m[2] else "v"}">{m[1]}</span>{m[2] or ""}',
            code,
        )
    if language == "bash":
        code = re.sub(r"(^|\s)(#.*)$", r'\1<span class="c">\2</span>', code, flags=re.MULTILINE)
    return f"<pre><code>{code}</code></pre>\n"


def build() -> str:
    markdown = MarkdownIt("commonmark").enable("table")
    markdown.renderer.rules["fence"] = fence
    readme = (ROOT / "README.md").read_text()
    body = markdown.render(re.sub(r"<!-- repo only -->.*?<!-- /repo only -->\n", "", readme, flags=re.DOTALL))
    nav = []

    def heading(match: re.Match) -> str:
        level, text = match[1], match[2]
        anchor = re.sub(r"[^a-z0-9]+", "-", re.sub("<.*?>", "", text).lower()).strip("-")
        if level == "2":
            nav.append(f'<li><a href="#{anchor}">{text}</a></li>')
        return f'<h{level} id="{anchor}">{text}</h{level}>'

    body = re.sub(r"<h([23])>(.*?)</h\1>", heading, body)
    body = body.replace("<table>", '<div class="scroll"><table>').replace("</table>", "</table></div>")
    diagram = (ROOT / "docs/architecture.svg").read_text()
    body = re.sub(
        r'<p><img src="docs/architecture\.svg"[^>]*></p>',
        lambda _: f'<div class="diagram">{diagram}</div>',
        body,
    )
    # The site serves only docs/, so point links to other files at the repository.
    body = re.sub(r'href="(?!https?:|#)([^"]+)"', rf'href="{FILES}\1"', body)
    template = Path(__file__).with_name("site_template.html").read_text()
    return template.replace("{{nav}}", "\n".join(nav)).replace("{{body}}", body)


if __name__ == "__main__":
    page = build()
    if "--check" not in sys.argv:
        PAGE.write_text(page)
    elif not PAGE.exists() or PAGE.read_text() != page:
        sys.exit("docs/index.html is out of date. Run: python3 scripts/build_site.py")
