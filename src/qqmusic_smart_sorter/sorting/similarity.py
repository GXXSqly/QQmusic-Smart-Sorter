"""Multi-source fusion similarity matrix S(i, j) in [0, 1].

Combines four complementary musical proximity signals:
- 40% Semantic embedding cosine similarity (Gemini Embedding 2 / OpenAI embedding;
      automatically falls back to char-ngram TF-IDF cosine when embeddings are absent)
- 30% Continuous musical attributes (energy, valence, tempo_feel, acousticness + octave-aware BPM)
- 20% QQ Music official graph affinity (similar_song edges/overlap + related playlist co-occurrence)
- 10% Language & release-era smoothness
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from ..providers.base import SongMusicProfile, SongNativeFeatures
from ..qqmusic.client import detect_song_version


def _semantic_similarity_matrix(
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
) -> np.ndarray:
    n = len(profiles)
    if n <= 1:
        return np.ones((n, n), dtype=np.float64)

    dims = {len(p.embedding) for p in profiles if p.embedding}
    if len(dims) == 1 and all(len(p.embedding) > 0 for p in profiles):
        mat = np.asarray([p.embedding for p in profiles], dtype=np.float64)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms = np.where(norms > 1e-12, norms, 1.0)
        normed = mat / norms
        raw_cos = np.clip(normed @ normed.T, -1.0, 1.0)
        # Gemini Embedding 2 text pairs generally lie in [0.40, 0.98]; rescale [0.35, 1.0] -> [0, 1]
        sim = np.clip((raw_cos - 0.35) / 0.65, 0.0, 1.0)
        np.fill_diagonal(sim, 1.0)
        return sim

    # Lightweight text TF-IDF fallback (works seamlessly on Chinese + English without API keys)
    docs = []
    for native, prof in zip(natives, profiles, strict=True):
        tokens = " ".join(
            [
                prof.primary_genre,
                prof.sub_genre,
                prof.instrumentation,
                prof.vibe_summary,
                native.genre,
                native.language,
                " ".join(native.official_labels),
                " ".join(native.related_playlist_titles[:4]),
            ]
        ).strip()
        docs.append(tokens or native.title)

    try:
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.metrics.pairwise import cosine_similarity

        vec = TfidfVectorizer(analyzer="char_wb", ngram_range=(2, 3), min_df=1)
        tfidf = vec.fit_transform(docs)
        sim = np.clip(cosine_similarity(tfidf), 0.0, 1.0).astype(np.float64)
        np.fill_diagonal(sim, 1.0)
        return sim
    except ValueError:
        return np.eye(n, dtype=np.float64)


def _bpm_similarity(bpm_a: int, bpm_b: int) -> float | None:
    if bpm_a < 40 or bpm_b < 40 or bpm_a > 240 or bpm_b > 240:
        return None
    # Octave/half-time aware BPM distance (e.g. 70 BPM mixes smoothly with 140 BPM)
    diff = min(
        abs(bpm_a - bpm_b),
        abs(bpm_a - 2 * bpm_b),
        abs(2 * bpm_a - bpm_b),
    )
    rel_diff = diff / max(bpm_a, bpm_b)
    return math.exp(-4.0 * rel_diff)


def _attribute_similarity_matrix(
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
) -> np.ndarray:
    n = len(profiles)
    if n <= 1:
        return np.ones((n, n), dtype=np.float64)

    feats = np.asarray(
        [
            [p.energy / 10.0, p.valence / 10.0, p.tempo_feel / 10.0, p.acousticness / 10.0]
            for p in profiles
        ],
        dtype=np.float64,
    )
    diff = feats[:, None, :] - feats[None, :, :]
    dist = np.linalg.norm(diff, axis=-1)
    # Max Euclidean distance in [0,1]^4 is 2.0
    sim = np.exp(-1.6 * dist)

    # Blend real native BPM proximity when both tracks provide BPM
    for i in range(n):
        for j in range(i + 1, n):
            bpm_sim = _bpm_similarity(natives[i].bpm, natives[j].bpm)
            if bpm_sim is not None:
                blended = 0.80 * sim[i, j] + 0.20 * bpm_sim
                sim[i, j] = blended
                sim[j, i] = blended

    np.fill_diagonal(sim, 1.0)
    return np.clip(sim, 0.0, 1.0)


def _graph_similarity_matrix(natives: Sequence[SongNativeFeatures]) -> np.ndarray:
    n = len(natives)
    sim = np.zeros((n, n), dtype=np.float64)
    np.fill_diagonal(sim, 1.0)
    if n <= 1:
        return sim

    sim_sets = [set(x.similar_song_ids) for x in natives]
    rel_sets = [set(x.related_playlist_titles) for x in natives]

    for i in range(n):
        for j in range(i + 1, n):
            score = 0.0
            # Direct official similarity link
            if natives[j].song_id in sim_sets[i] or natives[i].song_id in sim_sets[j]:
                score += 0.75
            # Shared similar-song neighborhood overlap
            if sim_sets[i] and sim_sets[j]:
                inter = len(sim_sets[i] & sim_sets[j])
                if inter > 0:
                    union = len(sim_sets[i] | sim_sets[j])
                    score += min(0.55, 2.2 * (inter / union))
            # Co-occurrence in identical public playlists
            if rel_sets[i] and rel_sets[j]:
                inter_pl = len(rel_sets[i] & rel_sets[j])
                if inter_pl > 0:
                    score += min(0.35, 0.20 * inter_pl)

            val = min(1.0, score)
            sim[i, j] = val
            sim[j, i] = val

    return sim


def _language_and_era_matrix(natives: Sequence[SongNativeFeatures]) -> np.ndarray:
    n = len(natives)
    sim = np.ones((n, n), dtype=np.float64)
    if n <= 1:
        return sim

    langs = [x.language.strip().lower() for x in natives]
    years = [x.release_year for x in natives]
    versions = [
        x.version_type
        or detect_song_version(
            x.title,
            subtitle=x.subtitle,
            album=x.album,
            is_original=x.is_original,
        )[0]
        for x in natives
    ]

    for i in range(n):
        for j in range(i + 1, n):
            li, lj = langs[i], langs[j]
            if not li or not lj:
                lang_sim = 0.55
            elif li == lj:
                lang_sim = 1.0
            elif "纯音乐" in li or "纯音乐" in lj or "instrumental" in li or "instrumental" in lj:
                lang_sim = 0.65
            else:
                lang_sim = 0.25

            yi, yj = years[i], years[j]
            if yi is not None and yj is not None:
                era_sim = math.exp(-abs(yi - yj) / 18.0)
            else:
                era_sim = 0.55

            vi, vj = versions[i], versions[j]
            if vi == vj:
                ver_sim = 1.0
            elif vi.startswith("live") and vj.startswith("live"):
                ver_sim = 0.88
            elif {vi, vj} <= {"original", "cover", "acoustic"}:
                ver_sim = 0.72
            else:
                # Studio vs Live concert / Remix / Instrumental has noticeable acoustic-texture contrast
                ver_sim = 0.35

            val = 0.50 * lang_sim + 0.32 * era_sim + 0.18 * ver_sim
            sim[i, j] = val
            sim[j, i] = val

    return sim


def compute_fusion_similarity_matrix(
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
) -> np.ndarray:
    """Compute symmetric N x N fusion similarity matrix S(i, j) in [0, 1]."""
    if len(natives) != len(profiles):
        raise ValueError("`natives` and `profiles` must have identical length.")
    n = len(natives)
    if n == 0:
        return np.zeros((0, 0), dtype=np.float64)
    if n == 1:
        return np.ones((1, 1), dtype=np.float64)

    s_sem = _semantic_similarity_matrix(natives, profiles)
    s_attr = _attribute_similarity_matrix(natives, profiles)
    s_graph = _graph_similarity_matrix(natives)
    s_lang_era = _language_and_era_matrix(natives)

    # Adaptive re-weighting if official graph has zero connections inside this small playlist
    has_graph_signal = bool(np.any(s_graph - np.eye(n) > 1e-6))
    if has_graph_signal:
        fused = 0.40 * s_sem + 0.30 * s_attr + 0.20 * s_graph + 0.10 * s_lang_era
    else:
        fused = 0.48 * s_sem + 0.38 * s_attr + 0.14 * s_lang_era

    fused = np.clip(0.5 * (fused + fused.T), 0.0, 1.0)
    np.fill_diagonal(fused, 1.0)
    return fused


def compute_same_singer_matrix(natives: Sequence[SongNativeFeatures]) -> np.ndarray:
    """Return boolean N x N matrix marking tracks that share any singer."""
    n = len(natives)
    mat = np.zeros((n, n), dtype=bool)
    singer_sets = [{s.strip().lower() for s in item.singers if s.strip()} for item in natives]
    for i in range(n):
        for j in range(i + 1, n):
            if singer_sets[i] and singer_sets[j] and (singer_sets[i] & singer_sets[j]):
                mat[i, j] = True
                mat[j, i] = True
    return mat
