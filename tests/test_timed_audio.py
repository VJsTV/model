from datetime import datetime, timedelta, timezone
from dataclasses import replace
import struct
import unittest

from vjstv.audio import PCM, SpeechRegion, Utterance, analyse, correct, webvtt
from vjstv.contracts import ContractError, Decision, EvidenceRef, Visibility
from vjstv.media import Segment
from vjstv.media_assets import canonical_digest
from vjstv.rights import (
    Rightsholder,
    RightsAction,
    RightsLayer,
    RightsScope,
    RightsUse,
    RenditionRights,
    RightsTerm,
)
from vjstv.rights_policy import RightsEngine, RightsPolicy
from vjstv.timed_media import Access, ModelPin, PURPOSE, ROUTE, Source

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
REF = EvidenceRef("fixture-review", "v1", "fixture:signals", Visibility.PUBLIC, True)
PIN = ModelPin("fixture-speech", "2" * 64, REF)


def access_fixture(duration_ms, digest):
    scope = RightsScope(
        "fixture-studio", "edition-1", "proxy", "r1", ROUTE, RightsAction.ANALYZE, PURPOSE
    )
    holder = Rightsholder(RightsLayer.CREATOR, "fixture-person")
    rendition = RenditionRights(
        *scope.rendition, (holder,), frozenset(set(RightsLayer) - {holder.layer}), (REF,)
    )
    terms = tuple(
        RightsTerm(
            holder,
            replace(scope, action=action),
            "rights",
            "r1",
            Decision.ALLOW,
            frozenset({"US"}),
            NOW - timedelta(days=1),
            NOW + timedelta(days=1),
            (REF,),
        )
        for action in (RightsAction.ANALYZE, RightsAction.TRANSCRIBE, RightsAction.EDIT)
    )
    authority = [RightsPolicy(1, "r1", (rendition,), terms)]
    engine = RightsEngine(
        lambda: authority[0],
        lambda: authority[0].head,
        admit_evidence=lambda *_: True,
        verify_consent_review=lambda _: False,
    )
    source = Source(
        Segment("fixture-segment", "fixture-recording", 1000, 1000 + duration_ms),
        "1" * 64,
        REF,
        RightsUse(scope, "US", "r1"),
    )
    access = Access(
        engine,
        lambda _: True,
        lambda candidate, checksum: candidate == source and checksum == digest,
        lambda *_: True,
        lambda: NOW,
    )
    return source, access, authority


class FixtureSpeech:
    pin = PIN
    calls = 0

    def transcribe(self, audio, region, source, cancelled):
        self.calls += 1
        lang = region.language or "es"
        return (
            Utterance(0, audio.duration_ms, lang, 0.96, {"es": "Hola <luz>", "ja": "光です"}[lang]),
        )


class TimedAudioTests(unittest.TestCase):
    def test_silence_and_transients_without_speech_dispatch(self):
        impulse = struct.pack("<h", 28000) + bytes(3198)
        pcm = PCM(bytes(6400) + impulse + struct.pack("<h", 12000) * 1600 + bytes(6400))
        source, access, _ = access_fixture(pcm.duration_ms, pcm.digest)
        adapter = FixtureSpeech()
        report = analyse(
            source, pcm, access, speech=adapter, regions=(SpeechRegion(0, 100, REF, "es"),)
        )
        self.assertEqual(adapter.calls, 0)
        self.assertFalse(report.cues)
        self.assertEqual(report.abstentions[0].start_ms, 1000)
        self.assertEqual(
            {event.label for event in report.events},
            {"silence", "transient", "level_rise", "level_drop"},
        )

    def test_multilingual_clock_correction_and_revocation(self):
        pcm = PCM(struct.pack("<h", 9000) * 32000)
        source, access, authority = access_fixture(pcm.duration_ms, pcm.digest)
        report = analyse(
            source,
            pcm,
            access,
            speech=FixtureSpeech(),
            regions=(SpeechRegion(0, 1000, REF, "es"), SpeechRegion(1000, 2000, REF, "ja")),
        )
        self.assertEqual(
            [(cue.span.start_ms, cue.span.end_ms, cue.language) for cue in report.cues],
            [(1000, 2000, "es"), (2000, 3000, "ja")],
        )
        timed = webvtt(report, access, source_in_ms=1000, edition_in_ms=250, duration_ms=2000)
        self.assertIn("00:00:00.250 --> 00:00:01.250", timed)
        self.assertIn("<lang es>Hola &lt;luz&gt;</lang>", timed)
        corrected = correct(
            report,
            canonical_digest(report.to_wire()),
            {report.cues[1].span.segment_id: "光の展示"},
            REF,
            access,
        )
        self.assertEqual(corrected.revision, 2)
        with self.assertRaises(ContractError):
            webvtt(corrected, access, source_in_ms=1500)
        authority[0] = replace(authority[0], generation=2, terms=authority[0].terms[:1])
        with self.assertRaises(PermissionError):
            webvtt(corrected, access)

    def test_language_abstention_and_bad_clock(self):
        class Uncertain(FixtureSpeech):
            def transcribe(self, audio, region, source, cancelled):
                return (Utterance(0, 100, "es", 0.4, "Hola"),)

        pcm = PCM(struct.pack("<h", 6000) * 1600)
        source, access, _ = access_fixture(100, pcm.digest)
        report = analyse(
            source, pcm, access, speech=Uncertain(), regions=(SpeechRegion(0, 100, REF),)
        )
        self.assertFalse(report.cues)
        self.assertEqual(len(report.abstentions), 1)
        with self.assertRaises(ContractError):
            analyse(source, pcm, access, regions=(SpeechRegion(0, 101, REF),))
        with self.assertRaises(PermissionError):
            analyse(source, PCM(bytes(3200)), access)
