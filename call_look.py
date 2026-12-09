"""Inline the call page's local artwork without changing its hashed script."""
from base64 import b64encode
from pathlib import Path
import re


def fill(html, root):
    assets = Path(root) / "room/bija/call"

    def data_url(name, mime):
        try:
            data = (assets / name).read_bytes()
        except FileNotFoundError:
            return None
        return f"data:{mime};base64,{b64encode(data).decode('ascii')}"

    def image_src(match):
        name, extension = match.groups()
        url = data_url(name, f"image/{extension}")
        return f'src="{url}"' if url else ""

    html = re.sub(r'data-call-image="((?:bija|word)-[a-z]+\.(webp|png))"', image_src, html)
    font = data_url("google-sans.woff2", "font/woff2")
    return html.replace("/* CALL_FONT_SOURCE */", f'src: url("{font}") format("woff2");' if font else "")
