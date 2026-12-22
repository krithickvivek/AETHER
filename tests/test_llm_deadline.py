"""The model call's wall-clock deadline (Mission 2.6 round 3 review). A local model server that goes silent, trickles whole lines, or
dribbles bytes with no newline must each end in ProviderError at about the requested time: the socket timeout alone restarts on every byte
and let the last case run for minutes. Real sockets on localhost, no model."""

import socket
import threading
import time
import unittest

from aether.intent_model import ask_software
from aether.llm import OllamaProvider, ProviderError

HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n\r\n"


class FakeServer:
    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.stop = threading.Event()
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(conn,), daemon=True).start()

    def handle(self, conn):
        try:
            conn.recv(65536)
            if self.behaviour == "silent":
                self.stop.wait(30)
                return
            conn.sendall(HEAD)
            for _ in range(30):
                if self.stop.is_set():
                    return
                conn.sendall(b" " if self.behaviour == "dribble" else b'{"message":{"content":"x"},"done":false}\n')
                time.sleep(0.5)
        except OSError:
            pass
        finally:
            conn.close()

    def close(self):
        self.stop.set()
        self.sock.close()


class DeadlineTests(unittest.TestCase):
    def provider(self, server):
        provider = OllamaProvider(base_url=f"http://127.0.0.1:{server.port}")
        provider._checked_at = time.monotonic() + 1e9   # skip the preflight: there is no real Ollama here
        return provider

    def check(self, behaviour):
        server = FakeServer(behaviour)
        self.addCleanup(server.close)
        started = time.monotonic()
        with self.assertRaises(ProviderError):
            self.provider(server).complete("s", "p", timeout=1.5)
        self.assertLess(time.monotonic() - started, 4, behaviour)

    def test_a_silent_server_is_cut_off_at_the_deadline(self):
        self.check("silent")

    def test_a_server_that_streams_forever_is_cut_off_at_the_deadline(self):
        self.check("lines")

    def test_a_server_that_dribbles_bytes_without_a_newline_is_cut_off_at_the_deadline(self):
        self.check("dribble")

    def test_the_understanding_question_returns_none_instead_of_hanging(self):
        server = FakeServer("dribble")
        self.addCleanup(server.close)
        started = time.monotonic()
        self.assertIsNone(ask_software(self.provider(server), "something odd", timeout=1.5))
        self.assertLess(time.monotonic() - started, 4)


if __name__ == "__main__":
    unittest.main()
