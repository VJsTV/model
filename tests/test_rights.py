import unittest
from datetime import datetime, timedelta, timezone
from vjstv.contracts import ContractError, Decision
from vjstv.rights import Grant, evaluate


class RightsTests(unittest.TestCase):
    now = datetime(2026, 12, 29, tzinfo=timezone.utc)

    def grant(self, **kw):
        vals = dict(asset_id="fixture-1", action="embed", territory="FI", expires_at=self.now + timedelta(days=1), revision="v1", verified=True)
        vals.update(kw)
        return Grant(**vals)

    def test_no_grant_denies(self):
        self.assertIs(evaluate((), "fixture-1", "embed", "FI", self.now).result, Decision.DENY)

    def test_specific_permission_allows(self):
        self.assertIs(evaluate((self.grant(),), "fixture-1", "embed", "FI", self.now).result, Decision.ALLOW)

    def test_embed_not_train(self):
        self.assertIs(evaluate((self.grant(),), "fixture-1", "train", "FI", self.now).result, Decision.DENY)

    def test_territory(self):
        self.assertIs(evaluate((self.grant(),), "fixture-1", "embed", "US", self.now).result, Decision.DENY)

    def test_expired(self):
        self.assertIs(evaluate((self.grant(expires_at=self.now),), "fixture-1", "embed", "FI", self.now).result, Decision.DENY)

    def test_unverified(self):
        self.assertIs(evaluate((self.grant(verified=False),), "fixture-1", "embed", "FI", self.now).result, Decision.REVIEW)

    def test_withdrawal_overrides(self):
        g = (self.grant(), self.grant(action="view", withdrawn=True))
        self.assertIs(evaluate(g, "fixture-1", "embed", "FI", self.now).result, Decision.DENY)

    def test_naive_expiry_rejected(self):
        with self.assertRaises(ContractError):
            self.grant(expires_at=datetime(2026, 12, 29))
