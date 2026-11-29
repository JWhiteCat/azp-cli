"""Zero-dependency RFC-6455 WebSocket + thread-safe CDP JSON-RPC client."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import socket
import struct
import threading
import time
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlparse


class CDPError(RuntimeError):
    """Raised when Chrome DevTools Protocol returns an error or transport fails."""


class _RawWebSocket:
    """Minimal RFC-6455 client WebSocket over plain TCP (localhost CDP)."""

    def __init__(self, ws_url: str, timeout: float = 10.0) -> None:
        parsed = urlparse(ws_url)
        if parsed.scheme != "ws":
            raise CDPError(f"Only ws:// URLs are supported, got: {ws_url}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        sock = socket.create_connection((host, port), timeout=timeout)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"\r\n"
        )
        sock.sendall(req.encode("ascii"))

        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                raise CDPError("Connection closed during WebSocket handshake (did Chrome deny debugging?)")
            buf += chunk

        header_bytes, leftover = buf.split(b"\r\n\r\n", 1)
        header_text = header_bytes.decode("latin1")
        status_line = header_text.splitlines()[0]
        if " 101 " not in status_line:
            sock.close()
            raise CDPError(f"WebSocket handshake rejected: {status_line}")

        expected_accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if expected_accept not in header_text:
            sock.close()
            raise CDPError("Invalid Sec-WebSocket-Accept header")

        sock.settimeout(None)
        self._sock = sock
        self._buf = bytearray(leftover)
        self._send_lock = threading.Lock()
        self._closed = False

    def _read_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(max(65536, n - len(self._buf)))
            if not chunk:
                raise EOFError("WebSocket closed by remote peer")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def send_frame(self, opcode: int, payload: bytes) -> None:
        if self._closed:
            raise CDPError("WebSocket is closed")
        mask_key = os.urandom(4)
        length = len(payload)
        header = bytearray()
        header.append(0x80 | (opcode & 0x0F))
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)

        masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
        with self._send_lock:
            self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self.send_frame(0x1, text.encode("utf-8"))

    def recv_text(self) -> str:
        fragments: list[bytes] = []
        msg_opcode: Optional[int] = None

        while True:
            b1, b2 = self._read_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", self._read_exact(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._read_exact(8))
            mask_key = self._read_exact(4) if masked else None
            payload = self._read_exact(length) if length else b""
            if mask_key is not None:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

            if opcode == 0x8:  # Close
                self.close()
                raise EOFError("WebSocket close frame received")
            if opcode == 0x9:  # Ping
                try:
                    self.send_frame(0xA, payload)
                except Exception:
                    pass
                continue
            if opcode == 0xA:  # Pong
                continue

            if opcode != 0x0:
                msg_opcode = opcode
                fragments = [payload]
            else:
                fragments.append(payload)

            if fin:
                data = b"".join(fragments)
                if msg_opcode == 0x1:
                    return data.decode("utf-8")
                return data.decode("utf-8", errors="replace")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._sock.shutdown(socket.SHUT_RDWR)
        except Exception:
            pass
        try:
            self._sock.close()
        except Exception:
            pass


class CDPConnection:
    """Thread-safe persistent CDP connection supporting browser & flat target sessions."""

    def __init__(self, ws_url: str, timeout: float = 30.0) -> None:
        self.ws_url = ws_url
        self._ws = _RawWebSocket(ws_url, timeout=timeout)
        self._next_id = 1
        self._lock = threading.Lock()
        self._pending: Dict[int, "queue.Queue[Dict[str, Any]]"] = {}
        self._event_listeners: list[Callable[[Dict[str, Any]], None]] = []
        self._alive = True
        self._last_error: Optional[str] = None

        self._reader = threading.Thread(target=self._read_loop, name="cdp-reader", daemon=True)
        self._reader.start()

    @property
    def alive(self) -> bool:
        return self._alive

    @property
    def last_error(self) -> Optional[str]:
        return self._last_error

    def add_event_listener(self, cb: Callable[[Dict[str, Any]], None]) -> None:
        with self._lock:
            self._event_listeners.append(cb)

    def _read_loop(self) -> None:
        try:
            while self._alive:
                raw = self._ws.recv_text()
                msg = json.loads(raw)
                msg_id = msg.get("id")
                if msg_id is not None:
                    with self._lock:
                        q = self._pending.pop(msg_id, None)
                    if q is not None:
                        q.put(msg)
                else:
                    with self._lock:
                        listeners = list(self._event_listeners)
                    for cb in listeners:
                        try:
                            cb(msg)
                        except Exception:
                            pass
        except Exception as exc:
            self._last_error = f"{type(exc).__name__}: {exc}"
        finally:
            self._alive = False
            with self._lock:
                pending = list(self._pending.values())
                self._pending.clear()
            err_msg = {"error": {"code": -1, "message": self._last_error or "CDP disconnected"}}
            for q in pending:
                q.put(err_msg)

    def call(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        session_id: Optional[str] = None,
        timeout: float = 15.0,
    ) -> Dict[str, Any]:
        if not self._alive:
            raise CDPError(f"CDP connection is closed ({self._last_error})")
        q: "queue.Queue[Dict[str, Any]]" = queue.Queue(maxsize=1)
        with self._lock:
            req_id = self._next_id
            self._next_id += 1
            self._pending[req_id] = q

        payload: Dict[str, Any] = {"id": req_id, "method": method}
        if params:
            payload["params"] = params
        if session_id:
            payload["sessionId"] = session_id

        try:
            self._ws.send_text(json.dumps(payload, separators=(",", ":")))
        except Exception as exc:
            with self._lock:
                self._pending.pop(req_id, None)
            raise CDPError(f"Failed sending {method}: {exc}") from exc

        try:
            resp = q.get(timeout=timeout)
        except queue.Empty as exc:
            with self._lock:
                self._pending.pop(req_id, None)
            raise CDPError(f"CDP timeout after {timeout}s waiting for {method}") from exc

        if "error" in resp:
            err = resp["error"]
            raise CDPError(f"CDP error in {method}: {err.get('message')} (code={err.get('code')})")
        return resp.get("result", {})

    def close(self) -> None:
        self._alive = False
        self._ws.close()
