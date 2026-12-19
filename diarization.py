"""Local CPU speaker diarization for the web subtitle bridge.

Anonymous speaker IDs only: no name recognition and no enrollment.
"""
import os
from pathlib import Path

import numpy as np

BASE = Path(__file__).resolve().parent
RATE = 16000
MODEL_DIR = BASE / "models" / "diarization"
SEGMENTATION = MODEL_DIR / "sherpa-onnx-pyannote-segmentation-3-0" / "model.onnx"
EMBEDDING = MODEL_DIR / "3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx"
MATCH_THRESHOLD = float(os.environ.get("CINEFR_DIAR_MATCH") or .55)


def _normalize(vector):
    vector = np.asarray(vector, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(vector))
    return vector / norm if norm else vector


def map_voices(audio, turns, voices, embed, threshold=MATCH_THRESHOLD):
    """Map local diarization clusters to stable session speaker IDs.

    ``voices`` is a mutable list of normalized speaker embeddings. A local
    cluster is matched to an existing voice by cosine similarity; otherwise
    a new anonymous speaker is created. Returns ``{local_id: global_id}``.
    """
    mapping = {}
    for local in sorted({int(turn[2]) for turn in turns}):
        pieces = []
        for start, end, speaker in turns:
            if int(speaker) != local:
                continue
            left = max(0, int(round(start * RATE)))
            right = min(len(audio), int(round(end * RATE)))
            if right - left >= int(.25 * RATE):
                pieces.append(audio[left:right])
        if not pieces:
            continue
        vector = _normalize(embed(np.concatenate(pieces) if len(pieces) > 1 else pieces[0]))
        if not len(vector):
            continue
        best, score = -1, -1.
        for index, voice in enumerate(voices):
            value = float(np.dot(vector, voice))
            if value > score:
                best, score = index, value
        if best >= 0 and score >= threshold:
            mapping[local] = best
            voices[best] = _normalize(voices[best] * .8 + vector * .2)
        else:
            mapping[local] = len(voices)
            voices.append(vector)
    return mapping


def best_speaker(start, end, turns, mapping):
    """Return the global speaker covering the largest part of [start,end]."""
    totals = {}
    for turn_start, turn_end, local in turns:
        overlap = min(end, turn_end) - max(start, turn_start)
        if overlap > 0:
            speaker = mapping.get(int(local), int(local))
            totals[speaker] = totals.get(speaker, 0.) + overlap
    if not totals:
        return -1
    speaker, seconds = max(totals.items(), key=lambda item: item[1])
    return int(speaker) if seconds >= .18 else -1


class SpeakerDiarizer:
    def __init__(self, segmentation=None, embedding=None, threads=None):
        import sherpa_onnx

        segmentation = Path(segmentation or SEGMENTATION)
        embedding = Path(embedding or EMBEDDING)
        for path in (segmentation, embedding):
            if not path.is_file():
                raise RuntimeError(f"Missing diarization model: {path}")
        threads = int(threads or os.environ.get("CINEFR_DIAR_THREADS") or 4)
        self.impl = sherpa_onnx.OfflineSpeakerDiarization(
            sherpa_onnx.OfflineSpeakerDiarizationConfig(
                segmentation=sherpa_onnx.OfflineSpeakerSegmentationModelConfig(
                    pyannote=sherpa_onnx.OfflineSpeakerSegmentationPyannoteModelConfig(
                        model=str(segmentation))),
                embedding=sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                    model=str(embedding), num_threads=threads),
                clustering=sherpa_onnx.FastClusteringConfig(
                    num_clusters=-1, threshold=.55),
                min_duration_on=.30,
                min_duration_off=.50,
            ))
        self.extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(embedding), num_threads=threads))

    def turns(self, audio):
        audio = np.ascontiguousarray(audio, dtype=np.float32)
        result = self.impl.process(audio).sort_by_start_time()
        return [(float(turn.start), float(turn.end), int(turn.speaker)) for turn in result]

    def embedding(self, samples):
        samples = np.ascontiguousarray(samples, dtype=np.float32)
        if len(samples) < int(.25 * RATE):
            return None
        stream = self.extractor.create_stream()
        stream.accept_waveform(sample_rate=RATE, waveform=samples)
        stream.input_finished()
        if not self.extractor.is_ready(stream):
            return None
        return _normalize(self.extractor.compute(stream))
