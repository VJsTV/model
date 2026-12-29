import unittest
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from vjstv.release_policy import ReleaseManifest, authorize_release
from vjstv.contracts import ContractError

class FakeVerifier:
    def verify(self,message,signature,signer_id):
        return signature==sha256(message).digest() and signer_id=="test-signer"

class ReleaseTests(unittest.TestCase):
    now=datetime(2026,12,29,tzinfo=timezone.utc)
    def manifest(self,**kw):
        x=dict(revision=2,channel="ch1",image_digest="a"*64,playlist_digest="b"*64,
               grant_revision="grant1",signer_id="test-signer",expires_at=self.now+timedelta(days=1))
        x.update(kw);return ReleaseManifest(**x)
    def authorize(self,m=None,**kw):
        m=m or self.manifest()
        x=dict(signature=sha256(m.bytes_to_sign()).digest(),verifier=FakeVerifier(),approved_signer="test-signer",last_revision=1,
               expected_channel="ch1",approved_grant_revision="grant1",now=self.now)
        x.update(kw)
        return authorize_release(m,**x)
    def test_allowed_fixture(self):self.assertTrue(self.authorize().allowed)
    def test_expired(self):self.assertFalse(self.authorize(self.manifest(expires_at=self.now)).allowed)
    def test_replay(self):self.assertFalse(self.authorize(last_revision=2).allowed)
    def test_old_revision(self):self.assertFalse(self.authorize(last_revision=5).allowed)
    def test_wrong_channel(self):self.assertFalse(self.authorize(expected_channel="ch2").allowed)
    def test_grant_withdrawal(self):self.assertFalse(self.authorize(approved_grant_revision="revoked").allowed)
    def test_wrong_signer(self):self.assertFalse(self.authorize(approved_signer="other").allowed)
    def test_no_verifier(self):self.assertFalse(self.authorize(verifier=None).allowed)
    def test_no_signature(self):self.assertFalse(self.authorize(signature=b"").allowed)
    def test_tampered_signature(self):self.assertFalse(self.authorize(signature=b"tampered").allowed)
    def test_tampered_manifest(self):
        m=self.manifest(playlist_digest="c"*64)
        self.assertFalse(self.authorize(m,signature=sha256(self.manifest().bytes_to_sign()).digest()).allowed)
    def test_wrong_hash(self):
        with self.assertRaises(ContractError):self.manifest(image_digest="not-hash")
    def test_naive_expiry(self):
        with self.assertRaises(ContractError):self.manifest(expires_at=datetime(2026,12,29))
