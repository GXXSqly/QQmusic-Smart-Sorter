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
from collections import Counter, defaultdict
from collections.abc import Sequence

import numpy as np

from ..domain import detect_song_version
from ..providers.base import SongMusicProfile, SongNativeFeatures


def _char_wb_tfidf_cosine(docs: Sequence[str]) -> np.ndarray:
    """Zero-dependency char_wb (2, 3)-gram TF-IDF cosine similarity (replaces sklearn)."""
    n = len(docs)
    if n <= 1:
        return np.ones((n, n), dtype=np.float64)

    doc_tfs: list[Counter[str]] = []
    df: Counter[str] = Counter()
    for text in docs:
        tf: Counter[str] = Counter()
        for word in text.lower().split():
            padded = f" {word} "
            m = len(padded)
            for k in (2, 3):
                for i in range(m - k + 1):
                    tf[padded[i : i + k]] += 1
        doc_tfs.append(tf)
        df.update(tf.keys())

    if not df:
        return np.eye(n, dtype=np.float64)

    vocab = {term: idx for idx, term in enumerate(df.keys())}
    idf = np.asarray(
        [math.log((1.0 + n) / (1.0 + df[term])) + 1.0 for term in vocab],
        dtype=np.float32,
    )
    mat = np.zeros((n, len(vocab)), dtype=np.float32)
    for row_idx, tf in enumerate(doc_tfs):
        for term, cnt in tf.items():
            col = vocab[term]
            mat[row_idx, col] = cnt * idf[col]

    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms = np.where(norms > 1e-12, norms, 1.0)
    normed = mat / norms
    sim = np.clip((normed @ normed.T).astype(np.float64), 0.0, 1.0)
    np.fill_diagonal(sim, 1.0)
    return sim


def _semantic_similarity_matrix(
    natives: Sequence[SongNativeFeatures],
    profiles: Sequence[SongMusicProfile],
) -> np.ndarray:
    n = len(profiles)
    if n <= 1:
        return np.ones((n, n), dtype=np.float64)

    dims = {len(p.embedding) for p in profiles if p.embedding}
    if len(dims) == 1 and all(len(p.embedding) > 0 for p in profiles):
        mat = np.asarray([p.embedding for p in profiles], dtype=np.float32)
        if not np.all(np.isfinite(mat)):
            mat = np.nan_to_num(mat, nan=0.0, posinf=0.0, neginf=0.0)
        norms = np.linalg.norm(mat, axis=1, keepdims=True)
        norms = np.where(norms > 1e-12, norms, 1.0)
        normed = mat / norms
        raw_cos = np.clip((normed @ normed.T).astype(np.float64), -1.0, 1.0)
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

    return _char_wb_tfidf_cosine(docs)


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

    feats = (
        np.asarray(
            [[p.energy, p.valence, p.tempo_feel, p.acousticness] for p in profiles],
            dtype=np.float64,
        )
        * 0.1
    )
    if not np.all(np.isfinite(feats)):
        feats = np.nan_to_num(feats, nan=0.5, posinf=1.0, neginf=0.0)

    # ||a - b||^2 = ||a||^2 + ||b||^2 - 2 a.b avoids an N x N x 4 temporary tensor
    sq = np.sum(feats * feats, axis=1)
    dist_sq = np.maximum(sq[:, None] + sq[None, :] - 2.0 * (feats @ feats.T), 0.0)
    # Max Euclidean distance in [0,1]^4 is 2.0
    sim = np.exp(-1.6 * np.sqrt(dist_sq))

    # Blend real native BPM proximity when both tracks provide valid BPM in [40, 240]
    bpms = np.asarray([x.bpm for x in natives], dtype=np.float64)
    valid = (bpms >= 40.0) & (bpms <= 240.0)
    if int(np.count_nonzero(valid)) >= 2:
        idx = np.flatnonzero(valid)
        v = bpms[idx]
        va = v[:, None]
        vb = v[None, :]
        diff = np.minimum(
            np.abs(va - vb),
            np.minimum(np.abs(va - 2.0 * vb), np.abs(2.0 * va - vb)),
        )
        bpm_sim = np.exp(-4.0 * (diff / np.maximum(va, vb)))
        sub = sim[np.ix_(idx, idx)]
        sim[np.ix_(idx, idx)] = 0.80 * sub + 0.20 * bpm_sim

    np.fill_diagonal(sim, 1.0)
    return np.clip(sim, 0.0, 1.0)


def _accumulate_cooccurrence(inv: dict[object, list[int]], n: int) -> np.ndarray:
    counts = np.zeros((n, n), dtype=np.int32)
    for group in inv.values():
        m = len(group)
        if m < 2:
            continue
        if m <= 16:
            for p in range(m - 1):
                a = group[p]
                for q in range(p + 1, m):
                    counts[a, group[q]] += 1
        else:
            arr = np.asarray(group, dtype=np.intp)
            counts[np.ix_(arr, arr)] += 1
    return np.triu(counts, 1)


def _graph_similarity_matrix(natives: Sequence[SongNativeFeatures]) -> np.ndarray:
    n = len(natives)
    sim = np.zeros((n, n), dtype=np.float64)
    np.fill_diagonal(sim, 1.0)
    if n <= 1:
        return sim

    id_to_indices: dict[int, list[int]] = defaultdict(list)
    sim_inv: dict[object, list[int]] = defaultdict(list)
    rel_inv: dict[object, list[int]] = defaultdict(list)
    sim_sizes = np.zeros(n, dtype=np.float64)

    for idx, item in enumerate(natives):
        id_to_indices[item.song_id].append(idx)
        sim_set = set(item.similar_song_ids)
        sim_sizes[idx] = float(len(sim_set))
        for sid in sim_set:
            sim_inv[sid].append(idx)
        for title in set(item.related_playlist_titles):
            rel_inv[title].append(idx)

    score = np.zeros((n, n), dtype=np.float64)

    # 1) Direct official similarity link (+0.75)
    direct = np.zeros((n, n), dtype=bool)
    for i, item in enumerate(natives):
        for sid in set(item.similar_song_ids):
            targets = id_to_indices.get(sid)
            if not targets:
                continue
            for j in targets:
                if i != j:
                    if i < j:
                        direct[i, j] = True
                    else:
                        direct[j, i] = True
    score[direct] += 0.75

    # 2) Shared similar-song neighborhood overlap (Jaccard)
    sim_inter = _accumulate_cooccurrence(sim_inv, n)
    ii, jj = np.nonzero(sim_inter)
    if ii.size:
        inter_f = sim_inter[ii, jj].astype(np.float64)
        union_f = sim_sizes[ii] + sim_sizes[jj] - inter_f
        score[ii, jj] += np.minimum(0.55, 2.2 * (inter_f / np.maximum(union_f, 1.0)))

    # 3) Co-occurrence in identical public playlists
    rel_inter = _accumulate_cooccurrence(rel_inv, n)
    ri, rj = np.nonzero(rel_inter)
    if ri.size:
        score[ri, rj] += np.minimum(0.35, 0.20 * rel_inter[ri, rj].astype(np.float64))

    score = np.minimum(1.0, score)
    sim = score + score.T
    np.fill_diagonal(sim, 1.0)
    return sim


def _language_and_era_matrix(natives: Sequence[SongNativeFeatures]) -> np.ndarray:
    n = len(natives)
    if n <= 1:
        return np.ones((n, n), dtype=np.float64)

    langs = [x.language.strip().lower() for x in natives]
    lang_map: dict[str, int] = {}
    lang_codes = np.empty(n, dtype=np.int32)
    empty_lang = np.empty(n, dtype=bool)
    inst_lang = np.empty(n, dtype=bool)
    for i, lang in enumerate(langs):
        is_empty = not lang
        empty_lang[i] = is_empty
        inst_lang[i] = ("纯音乐" in lang) or ("instrumental" in lang)
        code = lang_map.get(lang)
        if code is None:
            code = len(lang_map)
            lang_map[lang] = code
        lang_codes[i] = code

    lang_sim = np.full((n, n), 0.25, dtype=np.float64)
    lang_sim[inst_lang[:, None] | inst_lang[None, :]] = 0.65
    lang_sim[lang_codes[:, None] == lang_codes[None, :]] = 1.0
    lang_sim[empty_lang[:, None] | empty_lang[None, :]] = 0.55

    years = [x.release_year for x in natives]
    has_y = np.asarray([y is not None for y in years], dtype=bool)
    y_arr = np.asarray([float(y) if y is not None else 0.0 for y in years], dtype=np.float64)
    era_sim = np.exp(-np.abs(y_arr[:, None] - y_arr[None, :]) / 18.0)
    era_sim[~(has_y[:, None] & has_y[None, :])] = 0.55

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
    ver_map: dict[str, int] = {}
    ver_codes = np.empty(n, dtype=np.int32)
    studio_mask = np.empty(n, dtype=bool)
    live_mask = np.empty(n, dtype=bool)
    for i, ver in enumerate(versions):
        studio_mask[i] = ver in {"original", "cover", "acoustic"}
        live_mask[i] = ver.startswith("live")
        code = ver_map.get(ver)
        if code is None:
            code = len(ver_map)
            ver_map[ver] = code
        ver_codes[i] = code

    ver_sim = np.full((n, n), 0.35, dtype=np.float64)
    ver_sim[studio_mask[:, None] & studio_mask[None, :]] = 0.72
    ver_sim[live_mask[:, None] & live_mask[None, :]] = 0.88
    ver_sim[ver_codes[:, None] == ver_codes[None, :]] = 1.0

    sim = 0.50 * lang_sim + 0.32 * era_sim + 0.18 * ver_sim
    np.fill_diagonal(sim, 1.0)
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

    if not np.all(np.isfinite(fused)):
        fused = np.nan_to_num(fused, nan=0.5, posinf=1.0, neginf=0.0)
    fused = np.clip(0.5 * (fused + fused.T), 0.0, 1.0)
    np.fill_diagonal(fused, 1.0)
    return fused


def compute_same_singer_matrix(natives: Sequence[SongNativeFeatures]) -> np.ndarray:
    """Return boolean N x N matrix marking tracks that share any singer."""
    n = len(natives)
    mat = np.zeros((n, n), dtype=bool)
    if n <= 1:
        return mat
    singer_inv: dict[str, list[int]] = defaultdict(list)
    for idx, item in enumerate(natives):
        for singer in {s.strip().lower() for s in item.singers if s.strip()}:
            singer_inv[singer].append(idx)
    for group in singer_inv.values():
        m = len(group)
        if m < 2:
            continue
        if m <= 16:
            for p in range(m - 1):
                a = group[p]
                for q in range(p + 1, m):
                    b = group[q]
                    mat[a, b] = True
                    mat[b, a] = True
        else:
            arr = np.asarray(group, dtype=np.intp)
            mat[np.ix_(arr, arr)] = True
    np.fill_diagonal(mat, False)
    return mat
