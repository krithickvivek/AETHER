"""Mission 2.9.2: cancelling a model call that is IN FLIGHT. Real sockets on localhost, no model.

What is proved: when the run's cancel flag is set, the Ollama transport closes the connection at once (even while the server is silent, as a model is while it reads
the prompt), raises ProviderCancelled, and the server sees the client leave. What is not proved here: that a real Ollama stops computing on seeing that
(tests/test_cancellation_real.py checks it against a running Ollama and is skipped when none is there)."""

import socket
import threading
import time
import unittest

from aether import runcontrol
from aether.llm import OllamaProvider, ProviderCancelled, ProviderError

HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\n\r\n"


class Server:
    """Records whether the client hung up: `closed_at` is set when recv() sees the end of the connection."""

    def __init__(self, behaviour):
        self.behaviour, self.closed_at, self.received = behaviour, None, threading.Event()
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.done = threading.Event()
        threading.Thread(target=self.accept, daemon=True).start()

    def accept(self):
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        try:
            conn.recv(65536)
            self.received.set()
            if self.behaviour == "streaming":
                conn.sendall(HEAD)
                conn.sendall(b'{"message":{"content":"partial"},"done":false}\n')
            conn.settimeout(15)
            try:
                while conn.recv(1024):
                    pass
                self.closed_at = time.monotonic()
            except OSError:
                self.closed_at = time.monotonic()
        finally:
            conn.close()
            self.done.set()

    def close(self):
        self.sock.close()


class CancellationTransportTests(unittest.TestCase):
    def provider(self, server):
        provider = OllamaProvider(base_url=f"http://127.0.0.1:{server.port}")
        provider._checked_at = time.monotonic() + 1e9   # no preflight: there is no real Ollama here
        return provider

    def cancel_after(self, delay, flag):
        timer = threading.Timer(delay, flag.set)
        timer.daemon = True
        timer.start()
        self.addCleanup(timer.cancel)

    def check(self, behaviour):
        server = Server(behaviour)
        self.addCleanup(server.close)
        flag = threading.Event()
        self.cancel_after(0.6, flag)
        started = time.monotonic()
        token = runcontrol.CURRENT.set(flag)
        try:
            with self.assertRaises(ProviderCancelled):
                self.provider(server).complete("s", "p", timeout=30)
        finally:
            runcontrol.CURRENT.reset(token)
        self.assertLess(time.monotonic() - started, 3.0, "the call returned about when the flag was set, not at its 30 s timeout")
        self.assertTrue(server.done.wait(3), "the server saw the connection end")
        self.assertIsNotNone(server.closed_at, "the client hung up: the server's read ended")
        self.assertLess(server.closed_at - started, 3.0)

    def test_cancelling_while_the_server_is_silent_closes_the_connection(self):
        self.check("silent")

    def test_cancelling_while_an_answer_is_streaming_discards_it(self):
        self.check("streaming")

    def test_a_flag_that_is_already_set_never_connects(self):
        server = Server("silent")
        self.addCleanup(server.close)
        flag = threading.Event()
        flag.set()
        token = runcontrol.CURRENT.set(flag)
        try:
            with self.assertRaises(ProviderCancelled):
                self.provider(server).complete("s", "p", timeout=30)
        finally:
            runcontrol.CURRENT.reset(token)
        self.assertFalse(server.received.wait(0.5), "no request was sent")

    def test_without_a_flag_a_silent_server_still_ends_in_the_ordinary_timeout_error(self):
        server = Server("silent")
        self.addCleanup(server.close)
        started = time.monotonic()
        with self.assertRaises(ProviderError) as caught:
            self.provider(server).complete("s", "p", timeout=1.0)
        self.assertNotIsInstance(caught.exception, ProviderCancelled)
        self.assertLess(time.monotonic() - started, 4)

    def test_a_cancelled_call_is_not_mistaken_for_a_timeout_or_a_server_error(self):
        self.assertTrue(issubclass(ProviderCancelled, ProviderError), "callers that catch ProviderError still stop, and callers that care can tell")


if __name__ == "__main__":
    unittest.main()
