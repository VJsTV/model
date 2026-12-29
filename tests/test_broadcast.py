import unittest
from datetime import datetime, timedelta, timezone
from vjstv.broadcast import Slot, Schedule, Scheduler, Observation
from vjstv.contracts import ContractError

class BroadcastTests(unittest.TestCase):
    now = datetime(2026,12,29,tzinfo=timezone.utc)
    def slot(self, channel="ch1", **kw):
        x = dict(channel=channel,asset_id="fictional-slate",starts_at=self.now,ends_at=self.now+timedelta(hours=1),rights_cleared=True)
        x.update(kw)
        return Slot(**x)
    def simulator(self):
        sim=Scheduler(("ch1","ch2","ch3"))
        sim.stage(Schedule("r1",(self.slot(),self.slot("ch2"),self.slot("ch3"))))
        return sim
    def test_overlap_rejected(self):
        with self.assertRaises(ContractError): Schedule("r1",(self.slot(),self.slot()))
    def test_uncleared_rejected(self):
        with self.assertRaises(ContractError): Schedule("r1",(self.slot(rights_cleared=False),))
    def test_unknown_channel_rejected(self):
        with self.assertRaises(ContractError): self.simulator().stage(Schedule("r2",(self.slot("ch4"),)))
    def test_time_boundary(self):
        s=Schedule("r1",(self.slot(),))
        self.assertIsNone(s.at("ch1",self.now-timedelta(microseconds=1)))
        self.assertIsNotNone(s.at("ch1",self.now))
        self.assertIsNone(s.at("ch1",self.now+timedelta(hours=1)))
    def test_no_live_without_frame_progress(self):
        sim=self.simulator()
        self.assertEqual(sim.observe("ch1",True,False),Observation.DEGRADED)
        self.assertEqual(sim.observe("ch1",True,True),Observation.STARTING)
    def test_healthy_heartbeat_not_proof(self):
        sim=self.simulator()
        self.assertNotEqual(sim.observe("ch1",True,False),Observation.LIVE)
    def test_missing_heartbeat_unknown(self):
        self.assertEqual(self.simulator().observe("ch1",False,True),Observation.UNKNOWN)
    def test_singleflight(self):
        sim=self.simulator()
        self.assertEqual(sim.tick("ch1",self.now),"PROPOSE_APPLY")
        self.assertEqual(sim.tick("ch1",self.now),"IN_FLIGHT")
    def test_independent_channels(self):
        sim=self.simulator();sim.tick("ch1",self.now);sim.acknowledge("ch1",self.now,False,False)
        self.assertEqual(sim.channels["ch2"].attempts,0)
        self.assertEqual(sim.tick("ch2",self.now),"PROPOSE_APPLY")
    def test_backoff(self):
        sim=self.simulator();sim.tick("ch1",self.now);sim.acknowledge("ch1",self.now,False,False)
        self.assertEqual(sim.tick("ch1",self.now),"BACKOFF")
        self.assertEqual(sim.tick("ch1",self.now+timedelta(seconds=2)),"PROPOSE_APPLY")
    def test_retry_exhaustion(self):
        sim=Scheduler(("ch1",),max_attempts=1);sim.stage(Schedule("r1",(self.slot(),)))
        sim.tick("ch1",self.now);sim.acknowledge("ch1",self.now,False,False)
        self.assertEqual(sim.tick("ch1",self.now+timedelta(seconds=10)),"OPERATOR_REVIEW")
    def test_apply_requires_frame_progress(self):
        sim=self.simulator();sim.tick("ch1",self.now);sim.acknowledge("ch1",self.now,True,False)
        self.assertIsNone(sim.channels["ch1"].applied_revision)
    def test_successful_apply(self):
        sim=self.simulator();sim.tick("ch1",self.now);sim.acknowledge("ch1",self.now,True,True)
        self.assertEqual(sim.tick("ch1",self.now),"ALREADY_APPLIED")
        self.assertEqual(sim.channels["ch1"].observed,Observation.LIVE)
    def test_stale_applied_revision_not_live(self):
        sim=self.simulator();sim.tick("ch1",self.now);sim.acknowledge("ch1",self.now,True,True)
        sim.stage(Schedule("r2",(self.slot(),self.slot("ch2"),self.slot("ch3"))))
        self.assertEqual(sim.observe("ch1",True,True),Observation.DEGRADED)
    def test_ack_without_apply_rejected(self):
        with self.assertRaises(ContractError): self.simulator().acknowledge("ch1",self.now,True,True)
    def test_naive_schedule_rejected(self):
        with self.assertRaises(ContractError): self.slot(starts_at=datetime(2026,12,29))
