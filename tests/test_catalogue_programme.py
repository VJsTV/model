from dataclasses import replace
from datetime import datetime

from test_catalogue_graph import CatalogueTestCase
from vjstv.catalog.contracts import Key, Kind
from vjstv.catalog.programme import Window, WindowKind, WindowState, upcoming
from vjstv.contracts import ContractError, EvidenceRef, Visibility


class ProgrammeTests(CatalogueTestCase):
    def setUp(self):
        super().setUp()
        self.import_graph()
        self.edition = Key(Kind.EVENT_EDITION, "festival-2025")
        self.proof = EvidenceRef("fixture:official-programme", "3", "fixture:public", Visibility.PUBLIC, True)

    def query(self, text, *rows, kind=WindowKind.PERFORMANCE, current=lambda _: True):
        now = datetime.fromisoformat(text)
        return upcoming(self.catalog, self.access(), rows, now=now, kind=kind, current=current,
                        creative=self.creative(now.date()))

    def window(self, starts, ends, kind=WindowKind.PERFORMANCE):
        return Window(self.edition, kind, 1, datetime.fromisoformat(starts), datetime.fromisoformat(ends),
                      "Europe/Berlin", WindowState.SCHEDULED, self.proof)

    def test_midnight_and_multi_day_application_deadline_are_separate(self):
        performance = self.window("2026-01-02T00:00:00+01:00", "2026-01-04T00:00:00+01:00")
        application = self.window("2026-01-01T22:00:00+01:00", "2026-01-02T00:00:00+01:00",
                                  WindowKind.APPLICATION)
        self.assertEqual(Window.parse(performance.to_wire()), performance)
        now = "2026-01-01T23:59:59+01:00"
        [scheduled] = self.query(now, application, performance)
        self.assertIn(self.proof, scheduled.evidence)
        self.assertEqual(self.query(now, application, performance, kind=WindowKind.APPLICATION)[0].window,
                         application)
        self.assertFalse(self.query("2026-01-02T00:00:00+01:00", application, performance,
                                    kind=WindowKind.APPLICATION))
        self.assertFalse(self.query("2026-01-04T00:00:00+01:00", performance))

    def test_dst_instants_cancellation_and_old_snapshots(self):
        row = self.window("2026-10-25T02:45:00+02:00", "2026-10-25T02:15:00+01:00")
        now = "2026-10-25T00:30:00+00:00"
        self.assertTrue(self.query(now, row))
        self.assertFalse(self.query(now, row, replace(row, sequence=2, state=WindowState.CANCELLED)))
        self.assertFalse(self.query(now, row, current=lambda window: window.sequence >= 2))
        with self.assertRaises(ContractError):
            self.window("2026-03-29T02:00:00+01:00", "2026-03-29T04:00:00+02:00")
