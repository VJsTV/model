import unittest
from fractions import Fraction
from vjstv.contracts import ContractError
from vjstv.media import Work, Performance, Recording, Segment, validate_links

class MediaTests(unittest.TestCase):
    def work(self,**kw):
        x=dict(work_id="work1",title="Synthetic Visual Piece",creator_ids=("artist1",))
        x.update(kw);return Work(**x)
    def performance(self,**kw):
        x=dict(performance_id="perf1",work_id="work1")
        x.update(kw);return Performance(**x)
    def recording(self,**kw):
        x=dict(recording_id="video1",performance_id="perf1",edition_id="edition1",provider="EXTERNAL",external_reference="synthetic-provider-id",duration_ms=6000)
        x.update(kw);return Recording(**x)
    def test_related_versions(self):
        recordings=(self.recording(),self.recording(recording_id="video2",edition_id="edit2"))
        validate_links((self.work(),),(self.performance(),),recordings,(Segment("seg1","video2",0,2000),))
    def test_multiple_performances(self):
        validate_links((self.work(),),(self.performance(),self.performance(performance_id="perf2")),(self.recording(performance_id="perf2"),),())
    def test_external_not_custody(self):
        with self.assertRaises(ContractError):self.recording(custody=True)
    def test_undefined_fps(self):
        self.assertIsNone(self.recording().fps)
    def test_fractional_fps(self):
        self.assertEqual(self.recording(fps_num=30000,fps_den=1001).fps,Fraction(30000,1001))
    def test_zero_fps_den(self):
        with self.assertRaises(ContractError):self.recording(fps_num=30,fps_den=0)
    def test_partial_fps(self):
        with self.assertRaises(ContractError):self.recording(fps_num=30)
    def test_invalid_segment(self):
        with self.assertRaises(ContractError):Segment("seg1","video1",100,100)
    def test_out_of_bounds_segment(self):
        with self.assertRaises(ContractError):validate_links((self.work(),),(self.performance(),),(self.recording(),),(Segment("seg1","video1",5000,7000),))
    def test_dangling_work(self):
        with self.assertRaises(ContractError):validate_links((),(self.performance(),),(),())
    def test_dangling_performance(self):
        with self.assertRaises(ContractError):validate_links((self.work(),),(),(self.recording(),),())
    def test_duplicate_recording(self):
        with self.assertRaises(ContractError):validate_links((self.work(),),(self.performance(),),(self.recording(),self.recording()),())
    def test_invalid_duration(self):
        with self.assertRaises(ContractError):self.recording(duration_ms=0)
    def test_duplicate_creators(self):
        with self.assertRaises(ContractError):self.work(creator_ids=("artist1","artist1"))
