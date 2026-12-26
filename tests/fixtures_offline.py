"""Reusable offline test fixtures & deterministic fake helpers.

All helpers here are strictly offline and never touch real OS keyrings,
real QQ Music accounts/playlists, or live AI API endpoints.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fastapi.testclient import TestClient

from qqmusic_smart_sorter.providers.base import SongMusicProfile, SongNativeFeatures
from qqmusic_smart_sorter.services.models import TrackMeta


@dataclass
class InMemoryKeyringBackend:
    """In-memory keyring backend with optional write-failure injection."""

    data: dict[tuple[str, str], str] = field(default_factory=dict)
    fail_on_key: str | None = None

    def get_password(self, service_name: str, username: str) -> str | None:
        return self.data.get((service_name, username))

    def set_password(self, service_name: str, username: str, password: str) -> None:
        if self.fail_on_key is not None and username == self.fail_on_key:
            raise OSError(f"Simulated keyring write failure on {username}")
        self.data[(service_name, username)] = password

    def delete_password(self, service_name: str, username: str) -> None:
        self.data.pop((service_name, username), None)


def make_synthetic_playlist(
    count: int,
    *,
    identical: bool = False,
    zero_embeddings: bool = False,
) -> tuple[list[TrackMeta], list[SongNativeFeatures], list[SongMusicProfile]]:
    """Build deterministic offline track/native/profile tuples for boundary testing."""
    tracks: list[TrackMeta] = []
    natives: list[SongNativeFeatures] = []
    profiles: list[SongMusicProfile] = []

    for idx in range(count):
        sid = 1000 + idx
        singer = "固定歌手" if identical else f"歌手{(idx % 5) + 1}"
        genre = "华语流行" if identical else ("华语抒情" if idx % 2 == 0 else "欧美摇滚")
        lang = "国语" if identical else ("国语" if idx % 2 == 0 else "英语")
        energy = 5.0 if identical else (2.5 + (idx % 4) * 2.0)
        valence = 5.0 if identical else (3.0 + (idx % 3) * 2.0)
        bpm = 100 if identical else (72 if idx % 2 == 0 else 136)

        if zero_embeddings:
            emb: list[float] = []
        elif identical:
            emb = [1.0, 0.0, 0.0, 0.0]
        else:
            emb = [
                1.0 if idx % 2 == 0 else 0.1,
                0.1 if idx % 2 == 0 else 1.0,
                float((idx % 4) + 1) / 4.0,
                0.25,
            ]

        tracks.append(
            TrackMeta(
                song_id=sid,
                song_type=0,
                song_mid=f"mid_{sid}",
                title=f"测试曲目{idx + 1}",
                singers=(singer,),
                album=f"专辑{(idx % 3) + 1}",
                cover_url=f"https://example.invalid/cover/{sid}.jpg",
            )
        )
        natives.append(
            SongNativeFeatures(
                song_id=sid,
                song_mid=f"mid_{sid}",
                title=f"测试曲目{idx + 1}",
                singers=[singer],
                album=f"专辑{(idx % 3) + 1}",
                bpm=bpm,
                language=lang,
                pub_time=f"20{15 + (idx % 10):02d}-06-01",
                official_genres=[genre],
                official_labels=["抒情" if idx % 2 == 0 else "节奏"],
            )
        )
        profiles.append(
            SongMusicProfile(
                song_id=sid,
                primary_genre=genre,
                sub_genre="合成子类",
                energy=energy,
                valence=valence,
                tempo_feel=energy,
                acousticness=max(0.0, 10.0 - energy),
                embedding=emb,
            )
        )

    return tracks, natives, profiles


def load_script_module(script_name: str, module_name: str) -> Any:
    """Dynamically load a script under `scripts/` without executing its CLI main."""
    import importlib.util
    from pathlib import Path

    script_path = Path(__file__).resolve().parent.parent / "scripts" / script_name
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod




class StudioClient(TestClient):
    """Exercise the same directory and source version protocol as the browser."""

    def post(self, url, **kwargs):
        import re
        match = re.fullmatch(r"/api/playlists/(\d+)/(load|preview|evaluate_custom|proof|compare)", url)
        if not match:
            return super().post(url, **kwargs)
        dirid, action = match.groups()
        data = dict(kwargs.get("json") or {})
        if action == "load" and "catalog_version" not in data:
            result = self.get("/api/playlists")
            if result.is_success:
                for item in result.json()["playlists"]:
                    if item["dirid"] == int(dirid):
                        data["catalog_version"] = item["catalog_version"]
                        data.setdefault("engine_version", result.json()["engine"]["version"])
        elif action != "load":
            data.setdefault("operation_id", getattr(self, "_ops", {}).get(dirid))
            data.setdefault("source_version", getattr(self, "_sources", {}).get(dirid))
        kwargs["json"] = data
        result = super().post(url, **kwargs)
        if result.is_success and "source_version" in result.json():
            self._ops = {**getattr(self, '_ops', {}), dirid: result.json().get('operation_id')}
            self._sources = {**getattr(self, "_sources", {}), dirid: result.json()["source_version"]}
        return result
