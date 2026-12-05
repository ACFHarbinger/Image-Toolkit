"""HTML contact sheet. One file, no remote assets."""

from __future__ import annotations

import base64
import html
from pathlib import Path


def render_html(report: dict[str, object], destination: Path) -> None:
    cases = report.get("cases", [])
    rows = "\n".join(_case_row(case) for case in cases if isinstance(case, dict))
    gif_rows = "\n".join(_gif_row(item) for item in report.get("gifs", []) if isinstance(item, dict))
    document = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>GIF SR evaluation</title>
<style>
body {{ font-family: sans-serif; margin: 1.5rem; color: #1b1b1b; }}
table {{ border-collapse: collapse; margin-bottom: 1.5rem; }}
th, td {{ border: 1px solid #ccc; padding: 0.35rem 0.5rem; vertical-align: top; }}
img {{ width: 96px; height: auto; image-rendering: pixelated; }}
.missing {{ color: #8a3b12; }}
</style>
</head>
<body>
<h1>GIF SR evaluation</h1>
<p>Corpus <code>{html.escape(str(report.get("corpus", "")))}</code></p>
<h2>Still pairs</h2>
<table>
<thead><tr><th>Case</th><th>Reference</th><th>Restored</th><th>Metrics</th></tr></thead>
<tbody>
{rows}
</tbody>
</table>
<h2>GIF property checks</h2>
<table>
<thead><tr><th>GIF</th><th>Result</th></tr></thead>
<tbody>
{gif_rows}
</tbody>
</table>
</body>
</html>
"""
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(document, encoding="utf-8")


def _case_row(case: dict[str, object]) -> str:
    metrics = case.get("metrics", [])
    cells = []
    if isinstance(metrics, list):
        for item in metrics:
            if not isinstance(item, dict):
                continue
            name = html.escape(str(item.get("name", "")))
            if item.get("available") and item.get("value") is not None:
                cells.append(f"<li>{name}: {float(item['value']):.4f}</li>")
            elif item.get("available"):
                cells.append(f"<li>{name}: {html.escape(str(item.get('reason', '')))}</li>")
            else:
                reason = html.escape(str(item.get("reason", "unavailable")))
                cells.append(f'<li class="missing">{name}: {reason}</li>')
    return (
        "<tr>"
        f"<td>{html.escape(str(case.get('id', '')))}</td>"
        f"<td>{_image(case.get('reference_png'))}</td>"
        f"<td>{_image(case.get('restored_png'))}</td>"
        f"<td><ul>{''.join(cells)}</ul></td>"
        "</tr>"
    )


def _gif_row(item: dict[str, object]) -> str:
    ok = bool(item.get("ok"))
    detail = html.escape(str(item.get("detail", "")))
    label = "pass" if ok else "fail"
    return f"<tr><td>{html.escape(str(item.get('id', '')))}</td><td>{label}: {detail}</td></tr>"


def _image(value: object) -> str:
    if not isinstance(value, str) or not value:
        return ""
    path = Path(value)
    if not path.is_file():
        return ""
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f'<img alt="" src="data:image/png;base64,{encoded}">'
