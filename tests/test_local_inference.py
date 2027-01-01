import json
import socket
import struct
import tempfile
import threading
import unittest

from vjstv.contracts import EvidenceRef, ModelRequest, Visibility
from vjstv.index import EvidenceIndex
from vjstv.local_inference import InferencePolicy, LocalInferenceGateway, UnixTransport

DIGEST = "sha256:" + "a" * 64


class Fake:
    def __init__(self, response):
        self.response = response
        self.calls = 0

    def exchange(self, payload, deadline):
        self.calls += 1
        self.payload = json.loads(payload)
        if callable(self.response):
            return self.response()
        return self.response


class InferenceTests(unittest.TestCase):
    def setUp(self):
        self.index = EvidenceIndex()
        self.ref = EvidenceRef("e1", "rev1", "fixture#L1", Visibility.PUBLIC, True)
        self.index.upsert(self.ref, "Heartbeat is not playback.")
        self.req = ModelRequest("What does a heartbeat prove?", "t1", ("e1",))
        self.fake = Fake(self.response())

    def tearDown(self):
        self.index.close()

    def response(self, **kw):
        return json.dumps({"model_digest": DIGEST, "claims": [
            {"id": "e1", "revision": "rev1", "quote": "Heartbeat is not playback.", **kw}
        ]}).encode()

    def gateway(self, **kw):
        options = dict(index=self.index, transport=self.fake, policy=InferencePolicy(DIGEST),
                       allowed=lambda ref, purpose: True, enabled=lambda: True)
        options.update(kw)
        return LocalInferenceGateway(**options)

    def test_extract(self):
        receipt = self.gateway().answer(self.req)
        self.assertEqual(receipt.stop_reason, "completed")
        self.assertEqual(receipt.result.answer, "Heartbeat is not playback.")
        self.assertEqual(receipt.result.citations, ("e1",))
        self.assertEqual(self.fake.payload["model_digest"], DIGEST)

    def test_denial_never_dispatches(self):
        out = self.gateway(allowed=lambda *_: False).answer(self.req)
        self.assertEqual(out.stop_reason, "evidence_denied")
        self.assertEqual(self.fake.calls, 0)

    def test_disabled_never_dispatches(self):
        self.assertEqual(self.gateway(enabled=lambda: False).answer(self.req).stop_reason, "disabled")
        self.assertEqual(self.fake.calls, 0)

    def test_input_budget(self):
        self.index.upsert(self.ref, "x" * 1000)
        out = self.gateway(policy=InferencePolicy(DIGEST, max_input_bytes=256)).answer(self.req)
        self.assertEqual(out.stop_reason, "input_budget")
        self.assertEqual(self.fake.calls, 0)

    def test_fabrications(self):
        for response in (self.response(id="missing"), self.response(revision="rev2"),
                         self.response(quote="Playback guaranteed"), b'{"claims": [], "claims": []}',
                         b'not JSON', b'x' * 17000, b'{"model_digest":"unknown","claims":[]}'):
            with self.subTest(response=response[:30]):
                self.fake.response = response
                self.assertTrue(self.gateway().answer(self.req).result.abstained)

    def test_changed_evidence(self):
        def revoke():
            self.index.remove("e1")
            return self.response()
        self.fake.response = revoke
        self.assertEqual(self.gateway().answer(self.req).stop_reason, "evidence_changed")

    def test_timeout(self):
        def timeout():
            raise TimeoutError()
        self.fake.response = timeout
        self.assertEqual(self.gateway().answer(self.req).stop_reason, "timeout")

    def test_queue_saturation(self):
        gateway = self.gateway()
        gateway.slot.acquire()
        try:
            self.assertEqual(gateway.answer(self.req).stop_reason, "queue_saturated")
            self.assertEqual(self.fake.calls, 0)
        finally:
            gateway.slot.release()

    def test_socket_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            path = d + "/broker.sock"
            try:
                server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            except PermissionError:
                self.skipTest("local socket creation prohibited by environment")
            with server:
                server.bind(path)
                server.listen(1)
                def respond():
                    with server.accept()[0] as conn:
                        stream = conn.makefile("rb")
                        size = struct.unpack("!I", stream.read(4))[0]
                        stream.read(size)
                        response = self.response()
                        conn.sendall(struct.pack("!I", len(response)) + response)
                        stream.close()
                thread = threading.Thread(target=respond, daemon=True)
                thread.start()
                self.assertEqual(self.gateway(transport=UnixTransport(path)).answer(self.req).stop_reason,
                                 "completed")
                thread.join(2)
                self.assertFalse(thread.is_alive())

    def test_unavailable_socket(self):
        with tempfile.TemporaryDirectory() as d:
            outcome = self.gateway(transport=UnixTransport(d + "/missing")).answer(self.req)
            self.assertTrue(outcome.result.abstained)

    def test_invalid_policy(self):
        for kwargs in ({"model_digest": "unqualified"}, {"model_digest": DIGEST, "timeout_seconds": float("nan")}):
            with self.assertRaises(ValueError):
                InferencePolicy(**kwargs)

    def test_revoked_first_input_during_assembly_never_reaches_transport(self):
        ref = EvidenceRef("e2", "rev1", "fixture#L2", Visibility.PUBLIC, True)
        self.index.upsert(ref, "Synthetic second source.")

        def allow(candidate, _purpose):
            if candidate.evidence_id == "e2":
                self.index.remove("e1")
            return True

        request = ModelRequest("Check both sources", "t1", ("e1", "e2"))
        result = self.gateway(allowed=allow).answer(request)
        self.assertEqual(result.stop_reason, "evidence_changed")
        self.assertFalse(result.result.citations)
        self.assertEqual(self.fake.calls, 0)

    def test_unix_wait_stops_on_withdrawal_without_releasing_a_reply(self):
        revoked = threading.Event()
        peer_closed = threading.Event()
        with tempfile.TemporaryDirectory() as directory:
            path = directory + "/authority.sock"
            try:
                listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            except PermissionError:
                self.skipTest("local socket creation prohibited by environment")
            with listener:
                listener.bind(path)
                listener.listen(1)
                listener.settimeout(4.0)

                def withhold():
                    with listener.accept()[0] as conn:
                        conn.settimeout(4.0)
                        with conn.makefile("rb") as stream:
                            size = struct.unpack("!I", stream.read(4))[0]
                            stream.read(size)
                            revoked.set()
                            if stream.read(1) == b"":
                                peer_closed.set()

                thread = threading.Thread(target=withhold, daemon=True)
                thread.start()
                gateway = self.gateway(allowed=lambda *_: not revoked.is_set(), transport=UnixTransport(path),
                                       policy=InferencePolicy(DIGEST, timeout_seconds=2))
                result = gateway.answer(self.req)
                thread.join(4)
                self.assertTrue(peer_closed.is_set())
                self.assertEqual(result.stop_reason, "evidence_changed")
                self.assertTrue(result.result.abstained)
                self.assertFalse(result.result.citations)
