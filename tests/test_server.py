import base64
import json
import os
import socket
import struct
import sys
import threading
import unittest
import urllib.request
from http.server import ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server  # noqa: E402


def ws_connect(port):
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    key = base64.b64encode(os.urandom(16)).decode()
    sock.sendall((
        "GET /ws HTTP/1.1\r\nHost: 127.0.0.1\r\nUpgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    ).encode())
    resp = b""
    while b"\r\n\r\n" not in resp:
        resp += sock.recv(4096)
    assert b"101" in resp.split(b"\r\n")[0], resp
    return sock


def ws_send(sock, text):
    payload = text.encode()
    mask = os.urandom(4)
    head = bytes([0x81])
    if len(payload) < 126:
        head += bytes([0x80 | len(payload)])
    else:
        head += bytes([0x80 | 126]) + struct.pack(">H", len(payload))
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    sock.sendall(head + mask + masked)


def ws_recv(sock):
    head = sock.recv(2)
    length = head[1] & 0x7F
    if length == 126:
        length = struct.unpack(">H", sock.recv(2))[0]
    data = b""
    while len(data) < length:
        data += sock.recv(length - len(data))
    return head[0] & 0x0F, data.decode()


class ServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.Server(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def test_health_twiml_state(self):
        base = f"http://127.0.0.1:{self.port}"
        self.assertIn(b'"ok"', urllib.request.urlopen(base + "/health").read())
        xml = urllib.request.urlopen(base + "/twiml").read().decode()
        self.assertIn("ConversationRelay", xml)
        self.assertIn("wss://127.0.0.1", xml)
        state = json.loads(urllib.request.urlopen(base + "/api/state").read())
        self.assertEqual(len(state["items"]), 8)

    def test_websocket_call_flow(self):
        sock = ws_connect(self.port)
        ws_send(sock, json.dumps({"type": "setup", "callSid": "CA-test"}))
        ws_send(sock, json.dumps({
            "type": "prompt",
            "voicePrompt": "Reserve two black pants size 32 for order A17"}))
        opcode, data = ws_recv(sock)
        self.assertEqual(opcode, 1)
        self.assertIn("Say yes to confirm", json.loads(data)["token"])
        ws_send(sock, json.dumps({"type": "prompt", "voicePrompt": "yes"}))
        _, data = ws_recv(sock)
        self.assertIn("Picking task created", json.loads(data)["token"])
        ws_send(sock, json.dumps({"type": "prompt", "voicePrompt": "summary"}))
        _, data = ws_recv(sock)
        self.assertIn("1 action", json.loads(data)["token"])
        _, data = ws_recv(sock)
        self.assertEqual(json.loads(data)["type"], "end")
        sock.close()
        state = json.loads(urllib.request.urlopen(
            f"http://127.0.0.1:{self.port}/api/state").read())
        self.assertEqual(len(state["tasks"]), 1)


if __name__ == "__main__":
    unittest.main()
