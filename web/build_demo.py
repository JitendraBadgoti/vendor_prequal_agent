"""Build dist/demo.html: the same UI in one read-only file that needs no server.

    python web/build_demo.py
"""
import json
import re
import sys
import tempfile
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "web"))
from server import create_app  # noqa: E402


def main():
    with tempfile.TemporaryDirectory() as tmp:
        data = Path(tmp)
        shutil.copytree(ROOT / "data" / "vendors", data / "vendors")
        shutil.copy(ROOT / "data" / "project_requirements.json", data)
        client = create_app(data).test_client()
        boot = client.get("/api/bootstrap", base_url="http://localhost").get_json()
        boot["llm_available"] = False
        pages = {v["id"]: client.get(f"/api/vendors/{v['id']}/pages", base_url="http://localhost").get_json()
                 for v in boot["vendors"]}
    static = ROOT / "web" / "static"
    html = (static / "index.html").read_text()
    payload = json.dumps({"bootstrap": boot, "pages": pages}).replace("<", "\\u003c")
    html = html.replace('<link rel="stylesheet" href="/static/styles.css">',
                        f"<style>\n{(static / 'styles.css').read_text()}</style>")
    script = (f"<script>window.PREQUAL_DEMO = {payload};</script>\n"
              f"<script>\n{(static / 'app.js').read_text()}</script>")
    html = re.sub(r'<script src="/static/app.js"></script>', lambda _: script, html)
    out = ROOT / "dist" / "demo.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(html)
    print(out, f"{out.stat().st_size / 1024:.0f} KB")


if __name__ == "__main__":
    main()
