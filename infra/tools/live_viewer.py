#!/usr/bin/env python3
"""Local Live View for an AgentCore Browser session (operator tool).

The AWS console's Live View does not render for this account (see
infra/spikes/results/live_view_blocked.md), but the same stream works in the Amazon DCV web
client served locally. This module serves that client on 127.0.0.1 under a random path,
with Take control / Release control buttons.

Run it under your own AWS identity (it signs the Live View URL), never on the Pi:

    python infra/tools/live_viewer.py --region us-east-1 --session-id <browser session id>

Use it to watch a Buyer session while debugging (the session ID is on the Status_Page
and in the Buyer logs). GhostShopper itself never needs it during normal use.

The DCV Web Client SDK (Amazon EULA) is downloaded from AWS on first use into
~/.cache/ghostshopper/dcv and checked against a pinned SHA-256. It is not committed.

Requires: bedrock-agentcore>=1.0, boto3.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import mimetypes
import secrets
import shutil
import sys
import tempfile
import threading
import urllib.request
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

BROWSER_ID = "aws.browser.v1"
SDK_VERSION = "1.9.100-952"
SDK_URL = (
    f"https://d1uj6qtbmh3dt5.cloudfront.net/webclientsdk/nice-dcv-web-client-sdk-{SDK_VERSION}.zip"
)
SDK_SHA256 = "b2df16bad8fc17838284bbc9b11d99fe671f35fce1826a84fcac2b7ef3894967"
CACHE = Path.home() / ".cache" / "ghostshopper" / "dcv" / SDK_VERSION


def ensure_dcv_sdk() -> Path:
    """Return the directory holding the ESM build (dcv.js, dcv/, lib/)."""
    target = CACHE / "dcvjs-esm"
    if (target / "dcv.js").is_file() and (target / "lib").is_dir():
        return target
    print(f"Downloading the Amazon DCV Web Client SDK {SDK_VERSION} from AWS ...", flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        zip_path = Path(tmp) / "sdk.zip"
        with urllib.request.urlopen(SDK_URL, timeout=60) as resp, open(zip_path, "wb") as out:  # noqa: S310
            shutil.copyfileobj(resp, out)
        digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
        if digest != SDK_SHA256:
            raise RuntimeError(f"DCV SDK checksum mismatch: got {digest}")
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(tmp)
        src = Path(tmp) / "nice-dcv-web-client-sdk" / "dcvjs-esm"
        CACHE.mkdir(parents=True, exist_ok=True)
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(src, target)
    return target


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>GhostShopper Live View</title>
<style>
 body{margin:0;font:14px system-ui,sans-serif;background:#111;color:#ddd}
 header{display:flex;gap:.75rem;align-items:center;padding:.5rem .75rem;background:#232f3e}
 button{padding:.35rem .9rem;border:0;border-radius:4px;cursor:pointer}
 #take{background:#2e7d32;color:#fff} #release{background:#c62828;color:#fff}
 #status{margin-left:auto;color:#aaa} #wrap{display:flex;justify-content:center;padding:.5rem}
 #display{background:#000}
</style></head><body>
<header><b>GhostShopper Live View</b><span id="sid"></span>
<button id="take">Take control</button><button id="release" hidden>Release control</button>
<span id="status">connecting</span></header>
<div id="wrap"><div id="display"></div></div>
<script id="cfg" type="application/json">__CFG__</script>
<script type="module">
import dcv from "./dcv/dcv.js";
const cfg = JSON.parse(document.getElementById("cfg").textContent);
const $ = (id) => document.getElementById(id);
const status = (t) => { $("status").textContent = t; };
$("sid").textContent = "session " + cfg.session;
const extra = () => new URL(cfg.url).searchParams;
dcv.setLogLevel(dcv.LogLevel.WARN);
let authed = false;
dcv.authenticate(cfg.url, {
  promptCredentials() {},
  // The auth channel also reports an error when it closes after a successful login.
  error(_a, e) {
    if (!authed) status("auth error " + (e && (e.code ?? "")) + " " + (e && (e.message ?? e)));
  },
  success(_a, res) {
    authed = true;
    status("authenticated, waiting for the first frame");
    const { sessionId, authToken } = res[0];
    dcv.connect({
      // DCV resolves baseUrl against the page's folder, so it must stay relative.
      url: cfg.url, sessionId, authToken, divId: "display", baseUrl: "dcv",
      callbacks: {
        firstFrame() { status("live"); },
        error(e) { status("connection error " + (e && (e.message ?? e))); },
        httpExtraSearchParams: extra,
        displayLayout(w, h) {
          const d = $("display"); d.style.width = w + "px"; d.style.height = h + "px";
        },
      },
    }).catch((e) => status("connect failed " + (e && (e.message ?? e))));
  },
  httpExtraSearchParams: extra,
});
async function control(action) {
  const r = await fetch("./api/control", { method: "POST", body: action });
  const ok = r.ok;
  const done = action === "take" ? "you have control" : "control released";
  status(ok ? done : "control change failed");
  if (ok) { $("take").hidden = action === "take"; $("release").hidden = action !== "take"; }
}
$("take").onclick = () => control("take");
$("release").onclick = () => control("release");
</script></body></html>"""


class LiveViewer:
    """Serve the DCV client for one browser session on 127.0.0.1."""

    def __init__(self, client: Any, port: int = 0) -> None:
        self.client = client
        self.sdk = ensure_dcv_sdk()
        self.token = secrets.token_urlsafe(16)
        viewer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:  # keep URLs out of the terminal
                pass

            def _send(self, code: int, body: bytes, ctype: str = "text/plain") -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(body)

            def _path(self) -> str | None:
                prefix = f"/{viewer.token}/"
                return self.path[len(prefix) :] if self.path.startswith(prefix) else None

            def do_GET(self) -> None:  # noqa: N802
                rel = self._path()
                if rel is None:
                    return self._send(404, b"not found")
                if rel in ("", "index.html"):
                    cfg = {
                        "url": viewer.client.generate_live_view_url(expires=300),
                        "session": viewer.client.session_id,
                    }
                    html = PAGE.replace("__CFG__", json.dumps(cfg).replace("</", "<\\/"))
                    return self._send(200, html.encode(), "text/html; charset=utf-8")
                if rel.startswith("dcv/"):
                    f = (viewer.sdk / rel[4:].split("?")[0]).resolve()
                    if viewer.sdk.resolve() in f.parents and f.is_file():
                        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                        if f.suffix == ".js":
                            ctype = "text/javascript"
                        return self._send(200, f.read_bytes(), ctype)
                return self._send(404, b"not found")

            def do_POST(self) -> None:  # noqa: N802
                if self._path() != "api/control":
                    return self._send(404, b"not found")
                action = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                try:
                    if action == "take":
                        viewer.client.take_control()
                    elif action == "release":
                        viewer.client.release_control()
                    else:
                        return self._send(400, b"bad action")
                except Exception as exc:  # noqa: BLE001
                    print(f"control change failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                    return self._send(500, b"failed")
                return self._send(200, b"ok")

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_port}/{self.token}/"

    def start(self, open_browser: bool = True) -> str:
        self.thread.start()
        if open_browser:
            webbrowser.open(self.url)
        return self.url

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--region", required=True)
    ap.add_argument("--session-id", required=True)
    ap.add_argument("--port", type=int, default=0, help="local port (default: any free port)")
    ap.add_argument("--no-browser", action="store_true", help="print the URL instead of opening it")
    args = ap.parse_args()

    from bedrock_agentcore.tools.browser_client import BrowserClient

    client = BrowserClient(args.region)
    client.identifier = BROWSER_ID
    client.session_id = args.session_id
    viewer = LiveViewer(client, args.port)
    url = viewer.start(open_browser=not args.no_browser)
    print(f"Live View for session {args.session_id}: {url}")
    print("Take control, finish the step on the Amazon page, release control, then press Enter.")
    try:
        input()
    except (KeyboardInterrupt, EOFError):
        pass
    try:
        client.release_control()  # never leave the Buyer locked out
    except Exception:  # noqa: BLE001
        pass
    viewer.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
