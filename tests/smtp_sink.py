"""A small SMTP server on 127.0.0.1 that keeps what it receives: the far end of a REAL SMTP conversation.

Used by the account tests and the browser test, so verification and reset emails really go through smtplib, the
SMTP protocol and a socket, and the test reads the link out of the delivered message like a person would. It accepts
mail only from this computer and delivers nothing onward.

    python -m tests.smtp_sink --port 2525 --dir /path/to/outbox     # writes one .eml file per message
"""
from __future__ import annotations

import argparse
import email
import email.policy
import re
import socketserver
import threading
import time
from pathlib import Path


class _Handler(socketserver.StreamRequestHandler):
    def reply(self, line: str) -> None:
        self.wfile.write((line + "\r\n").encode("ascii"))

    def handle(self) -> None:
        sink: SmtpSink = self.server.sink  # type: ignore[attr-defined]
        self.reply("220 rafiq-test-sink ESMTP")
        sender, rcpts = None, []
        while True:
            raw = self.rfile.readline(4096)
            if not raw:
                return
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            verb = line[:4].upper()
            if verb in ("EHLO", "HELO"):
                self.wfile.write(b"250-rafiq-test-sink\r\n250-8BITMIME\r\n250-SMTPUTF8\r\n250 SIZE 10485760\r\n")
            elif verb == "MAIL":
                sender, rcpts = line.split(":", 1)[1].strip(), []
                self.reply("250 OK")
            elif verb == "RCPT":
                rcpts.append(line.split(":", 1)[1].strip().strip("<>"))
                self.reply("250 OK")
            elif verb == "DATA":
                self.reply("354 End data with <CR><LF>.<CR><LF>")
                body = bytearray()
                while True:
                    chunk = self.rfile.readline(1_000_000)
                    if chunk in (b".\r\n", b".\n", b""):
                        break
                    body += chunk[1:] if chunk.startswith(b"..") else chunk
                sink.store(sender or "", rcpts, bytes(body))
                self.reply("250 OK queued")
            elif verb == "RSET":
                sender, rcpts = None, []
                self.reply("250 OK")
            elif verb == "NOOP":
                self.reply("250 OK")
            elif verb == "QUIT":
                self.reply("221 Bye")
                return
            else:
                self.reply("502 Command not implemented")


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


class SmtpSink:
    def __init__(self, port: int = 0, outbox: Path | None = None) -> None:
        self.messages: list[dict] = []
        self.outbox = outbox
        self._lock = threading.Lock()
        self._server = _Server(("127.0.0.1", port), _Handler)
        self._server.sink = self  # type: ignore[attr-defined]
        self.port = self._server.server_address[1]

    def store(self, sender: str, rcpts: list[str], data: bytes) -> None:
        msg = email.message_from_bytes(data, policy=email.policy.default)
        item = {"from": sender, "to": rcpts, "subject": str(msg["subject"]), "body": msg.get_content(), "raw": data}
        with self._lock:
            self.messages.append(item)
            if self.outbox:
                self.outbox.mkdir(parents=True, exist_ok=True)
                path = self.outbox / f"{time.time():.6f}.eml"
                path.write_bytes(data)
                path.chmod(0o600)

    def start(self) -> "SmtpSink":
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def wait_for(self, to: str, count: int = 1, timeout: float = 10) -> list[dict]:
        end = time.time() + timeout
        while time.time() < end:
            with self._lock:
                got = [m for m in self.messages if to in m["to"]]
            if len(got) >= count:
                return got
            time.sleep(0.05)
        raise AssertionError(f"expected {count} email(s), got {len(got)}")

    @staticmethod
    def link(message: dict, kind: str) -> str:
        """The token of the #/verify/... or #/reset/... link in a message body."""
        m = re.search(rf"#/{kind}/([A-Za-z0-9_-]+)", message["body"])
        if not m:
            raise AssertionError(f"no {kind} link in the email")
        return m.group(1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=2525)
    ap.add_argument("--dir", type=Path, required=True)
    a = ap.parse_args()
    sink = SmtpSink(a.port, a.dir).start()
    print(f"SMTP sink on 127.0.0.1:{sink.port}, writing to {a.dir}", flush=True)
    threading.Event().wait()
