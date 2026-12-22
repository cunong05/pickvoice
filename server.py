"""PickVoice server: TwiML webhook + ConversationRelay WebSocket + dashboard.

Pure standard library (no pip installs) so it runs anywhere Python 3.10+
runs, including a free tunnel host. Twilio needs a public wss:// URL, so
expose this port through a TLS tunnel (for example Cloudflare Tunnel) and
point the number's Voice webhook at https://<host>/twiml.

Environment:
  PORT              listen port (default 8080)
  PUBLIC_WS_URL     wss:// URL Twilio should connect to
                    (default: wss://<request Host>/ws)
  TWILIO_AUTH_TOKEN when set, X-Twilio-Signature is validated on /twiml
                    and on the WebSocket handshake. Never commit it.
  MAX_CALL_SECONDS  hard cap per call (default 180, protects promo credit)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from pickvoice import Inventory, Session, twiml

INVENTORY = Inventory()
LOCK = threading.Lock()
MAX_CALL_SECONDS = int(os.environ.get("MAX_CALL_SECONDS", "180"))
AUTH_TOKEN = os.environ.get("TWILIO_AUTH_TOKEN", "")

DASHBOARD = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>PickVoice dashboard</title><meta name="viewport" content="width=device-width">
<style>body{font-family:system-ui;margin:2rem;background:#fff8f0;color:#2b2b2b}
table{border-collapse:collapse}td,th{border:1px solid #dd9ba2;padding:.4rem .7rem}
h1{color:#9b8ec4}</style></head><body>
<h1>PickVoice live dashboard</h1>
<p>Call the PickVoice number and watch stock, tasks and reports change here.</p>
<div id="app">Loading...</div>
<script>
async function refresh(){
  const s = await (await fetch('/api/state')).json();
  let h = '<h2>Inventory</h2><table><tr><th>SKU</th><th>Item</th><th>Bin</th>'
        + '<th>Stock</th><th>Reserved</th><th>Available</th></tr>';
  for (const i of s.items) h += `<tr><td>${i.sku}</td><td>${i.color} ${i.name} ${i.size}</td>`
    + `<td>${i.bin}</td><td>${i.stock}</td><td>${i.reserved}</td><td>${i.available}</td></tr>`;
  h += '</table><h2>Picking tasks</h2><ul>';
  for (const t of s.tasks) h += `<li>Order ${t.order}: ${t.qty} x ${t.sku} from bin ${t.bin} (${t.status})</li>`;
  h += '</ul><h2>Damage reports</h2><ul>';
  for (const r of s.reports) h += `<li>${r.qty} x ${r.sku} in bin ${r.bin}</li>`;
  h += '</ul><h2>Call log</h2><ul>';
  for (const line of s.log) h += `<li>${line}</li>`;
  document.getElementById('app').innerHTML = h + '</ul>';
}
refresh(); setInterval(refresh, 2000);
</script></body></html>"""


def valid_signature(url: str, params: dict, signature: str) -> bool:
    """Twilio request validation: HMAC-SHA1 of URL + sorted POST params."""
    if not AUTH_TOKEN:
        return True
    data = url + "".join(k + params[k] for k in sorted(params))
    digest = hmac.new(AUTH_TOKEN.encode(), data.encode(), hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode()
    return hmac.compare_digest(expected, signature or "")


def state_json() -> bytes:
    with LOCK:
        payload = {
            "items": [{**vars(i), "available": i.available}
                      for i in INVENTORY.items],
            "tasks": INVENTORY.tasks,
            "reports": INVENTORY.reports,
            "log": INVENTORY.log,
        }
    return json.dumps(payload).encode()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # keep logs free of caller data
        pass

    # -- HTTP -------------------------------------------------------------
    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/ws":
            self._websocket()
        elif path == "/twiml":
            self._twiml({})
        elif path == "/health":
            self._send(200, b'{"ok": true}', "application/json")
        elif path == "/api/state":
            self._send(200, state_json(), "application/json")
        elif path == "/":
            self._send(200, DASHBOARD.encode(), "text/html; charset=utf-8")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        path = urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode() if length else ""
        params = {k: v[0] for k, v in parse_qs(raw).items()}
        if path == "/twiml":
            self._twiml(params)
        else:
            self._send(404, b"not found", "text/plain")

    def _twiml(self, params: dict) -> None:
        host = self.headers.get("Host", "localhost")
        url = f"https://{host}{self.path}"
        if not valid_signature(url, params,
                               self.headers.get("X-Twilio-Signature", "")):
            self._send(403, b"bad signature", "text/plain")
            return
        ws_url = os.environ.get("PUBLIC_WS_URL") or f"wss://{host}/ws"
        self._send(200, twiml(ws_url).encode(), "text/xml")

    # -- WebSocket (RFC 6455, server side) --------------------------------
    def _websocket(self) -> None:
        key = self.headers.get("Sec-WebSocket-Key", "")
        host = self.headers.get("Host", "localhost")
        if not valid_signature(f"wss://{host}{self.path}", {},
                               self.headers.get("X-Twilio-Signature", "")):
            self._send(403, b"bad signature", "text/plain")
            return
        accept = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
        ).digest()).decode()
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()

        session = Session(inv=INVENTORY)
        started = time.monotonic()
        buffer = b""
        while True:
            frame = self._read_frame()
            if frame is None:
                return
            opcode, payload = frame
            if opcode == 0x8:  # close
                self._send_frame(0x8, b"")
                return
            if opcode == 0x9:  # ping
                self._send_frame(0xA, payload)
                continue
            if opcode not in (0x1, 0x2, 0x0):
                continue
            buffer += payload
            # Twilio sends one JSON object per text frame; only parse when
            # the frame is final, which _read_frame reports via opcode 0x1
            # for unfragmented messages (the normal ConversationRelay case).
            try:
                msg = json.loads(buffer.decode())
            except (ValueError, UnicodeDecodeError):
                continue
            buffer = b""
            for reply in self._replies(session, msg, started):
                self._send_frame(0x1, json.dumps(reply).encode())
                if reply.get("type") == "end":
                    self._send_frame(0x8, b"")
                    return

    def _replies(self, session: Session, msg: dict, started: float) -> list:
        if time.monotonic() - started > MAX_CALL_SECONDS:
            return [{"type": "text", "last": True,
                     "token": "Time limit reached. Goodbye."},
                    {"type": "end", "handoffData": "time-limit"}]
        if msg.get("type") in ("setup", "connected"):
            return []  # welcomeGreeting in TwiML already greeted the caller
        with LOCK:
            replies = session.handle(msg)
        prompt = str(msg.get("voicePrompt", "")).lower()
        if msg.get("type") == "prompt" and re.search(
                r"\b(summary|done|finish|goodbye|bye)\b", prompt):
            replies.append({"type": "end", "handoffData": "caller-done"})
        return replies

    def _read_frame(self):
        head = self.rfile.read(2)
        if len(head) < 2:
            return None
        opcode = head[0] & 0x0F
        masked = head[1] & 0x80
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack(">H", self.rfile.read(2))[0]
        elif length == 127:
            length = struct.unpack(">Q", self.rfile.read(8))[0]
        mask = self.rfile.read(4) if masked else b""
        payload = self.rfile.read(length) if length else b""
        if len(payload) < length:
            return None
        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return opcode, payload

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        head = bytes([0x80 | opcode])
        if len(payload) < 126:
            head += bytes([len(payload)])
        elif len(payload) < 65536:
            head += bytes([126]) + struct.pack(">H", len(payload))
        else:
            head += bytes([127]) + struct.pack(">Q", len(payload))
        self.wfile.write(head + payload)
        self.wfile.flush()


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass  # a caller hanging up mid-frame is normal, not an error


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    Server(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
