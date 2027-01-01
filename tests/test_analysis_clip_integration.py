from base64 import b64decode
from contextlib import closing
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
import wave

from evals.av_analysis.features import make_frames
from evals.av_analysis.replay import PIN, REF, source_and_access
from vjstv.audio import PCM
from vjstv.contracts import Decision, Visibility
from vjstv.embeddings import Input, Modality, Space, encode
from vjstv.embeddings.index import Revocations, VectorIndex
from vjstv.embeddings.local import AUDIO_PREPROCESSING, VISUAL_PREPROCESSING, BrokerAudioEncoder, VisualDescriptor
from vjstv.inference.client import Router
from vjstv.media import PlaybackReference
from vjstv.media_assets import canonical_digest
from vjstv.retrieval import Authority, Clip, Query, Seek, search
from vjstv.retrieval.bridges import ObservationReview, reviewed_observations
from vjstv.rights import RightsAction
from vjstv.rights_policy import RightsDecision, RightsReason
from vjstv.scenes import analyse, batch_digest
from vjstv.scenes.features import measure


class ClipIntegrationTests(unittest.TestCase):
    def test_analysis_observation_retrieves_exact_reviewed_motion_and_seek_span(self):
        frames = make_frames({"stimulus": "texture", "dx": 1, "dy": 0})
        frames = (frames[0], replace(frames[0], at_ms=200), replace(frames[1], at_ms=400))
        sample = Input(Modality.VIDEO, frames)
        source, access = source_and_access(600, batch_digest(frames), offset=1200)
        scene = analyse(source, frames, access)
        visual = measure(source, frames, scene, access)
        review_ref = replace(REF, evidence_id="verified-visual-review")
        access = replace(access, evidence_allowed=lambda ref: ref in (REF, review_ref))
        review = ObservationReview(canonical_digest(visual.to_wire()), review_ref)
        clip = Clip("synthetic-motion", source, sample.digest, ())
        with self.assertRaises(ValueError):
            reviewed_observations(clip, visual, replace(review, report_sha256="b" * 64))
        claims = reviewed_observations(clip, visual, review)
        seek_rights = replace(source.rights, scope=replace(source.rights.scope, action=RightsAction.VIEW))
        reference = PlaybackReference("test-route", seek_rights.scope.edition_id, "fixture", "asset", REF)
        clip = replace(clip, claims=claims, seek=Seek(reference, seek_rights, 1000, 1800, 200))
        space = Space("rgb-signal-v1", PIN, VISUAL_PREPROCESSING, 65, (Modality.IMAGE, Modality.VIDEO))
        encoder = VisualDescriptor(space)
        artifact = encode(source, sample, encoder, access)
        image = encoder.embed(Input(Modality.IMAGE, frames[0]), cancelled=lambda: False)
        self.assertGreater(image.cosine(artifact.vector), 0.9)
        authority = Authority(access, lambda _: True, lambda *_: True, lambda *_: True)
        query = Query(facets=("visual/horizontal_motion",), vectors=(image,))
        decide = access.rights.decide

        def permit_view(use, when):
            if use == seek_rights:
                return RightsDecision(Decision.ALLOW, RightsReason.ALLOWED)
            return decide(use, when)

        with TemporaryDirectory() as folder, closing(Revocations(Path(folder) / "revocations")) as revocations:
            with closing(VectorIndex(Path(folder) / "vectors", revocations)) as index:
                index.replace((artifact,), access, expected_generation=0)
                with patch.object(access.rights, "decide", side_effect=permit_view):
                    [hit] = search(index, (clip,), query, authority).hits
                self.assertEqual((hit.matched_span.start_ms, hit.matched_span.end_ms), (1400, 1600))
                self.assertEqual(hit.seek.at_ms, 600)
                denied = replace(authority, media=replace(access, evidence_allowed=lambda ref: ref != review_ref))
                self.assertFalse(search(index, (clip,), query, denied).hits)
                self.assertTrue(index.eligible(access).records)

                def deny_derivative(use, when):
                    if use.scope.action is RightsAction.EDIT:
                        return RightsDecision(Decision.DENY, RightsReason.UNLICENSED_SCOPE)
                    return decide(use, when)

                with patch.object(access.rights, "decide", side_effect=deny_derivative):
                    self.assertFalse(index.eligible(access).records)
                    self.assertFalse(search(index, (clip,), query, authority).hits)

    def test_audio_broker_serializes_bounded_pcm_and_keeps_private_samples_out(self):
        router = Mock(spec=Router)
        router.infer.return_value = {"status": "completed", "model_digest": PIN.broker_digest, "output": [0.6, 0.8]}
        space = Space("clap-audio", PIN, AUDIO_PREPROCESSING, 2, (Modality.AUDIO,))
        encoder = BrokerAudioEncoder(router, space)
        pcm = PCM(b"\x00\x20" * 16000)
        sample = Input(Modality.AUDIO, pcm)
        source, access = source_and_access(1000, sample.digest)
        artifact = encode(source, sample, encoder, access)
        self.assertEqual(artifact.input_sha256, pcm.digest)
        request = router.infer.call_args.args[0]
        self.assertEqual(request["capability"], "audio_embedding")
        with wave.open(BytesIO(b64decode(request["media"]["data"])), "rb") as audio:
            self.assertEqual((audio.getframerate(), audio.getnchannels(), audio.getnframes()), (48000, 1, 48000))
        private = replace(source, extraction=replace(REF, classification=Visibility.PRIVATE))
        restricted = replace(access, evidence_allowed=lambda _: True, binding_allowed=lambda *_: True)
        with self.assertRaises(PermissionError):
            encode(private, sample, encoder, restricted)
        router.infer.assert_called_once()
