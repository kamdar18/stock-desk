"""The page's JavaScript must parse once Python has built the PAGE string (a stray \\' becomes ' and breaks every tab)."""
import ast
import re
import shutil
import subprocess
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "web.py"


def page_scripts():
    tree = ast.parse(WEB.read_text(encoding="utf-8"))
    page = next(n.value.value for n in tree.body
                if isinstance(n, ast.Assign) and getattr(n.targets[0], "id", "") == "PAGE")
    for m in re.finditer(r"<script>(.*?)</script>", page, re.S):
        js = re.sub(r"\{\{.*?\}\}", "0", m.group(1), flags=re.S)      # Jinja values
        yield re.sub(r"\{%.*?%\}", "", js, flags=re.S)                # Jinja tags


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_page_script_parses(tmp_path):
    scripts = list(page_scripts())
    assert scripts
    for i, js in enumerate(scripts):
        f = tmp_path / f"page{i}.js"
        f.write_text(js, encoding="utf-8")
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-800:]
