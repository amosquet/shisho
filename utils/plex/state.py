"""Persistence helpers for last-played track and last-watched video state files."""

import json
import os
from typing import Any


class PlexStateMixin:
    """Mixin managing JSON persistence for playback and watch state snapshots."""

    def _load_state_file(
        self,
        path: str,
        target_attr: str,
        key_attr: str,
        thumb_attr: str,
    ) -> None:
        try:
            if path and os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict) and data.get("title"):
                    setattr(self, target_attr, data)
                    setattr(self, key_attr, str(data.get("rating_key", "")))
                    thumb = str(data.get("thumb_path") or "")
                    ver = str(data.get("cover_version") or "")
                    if thumb:
                        setattr(self, thumb_attr, thumb)
                        if ver:
                            self._register_thumb(ver, thumb)
        except Exception:
            pass

    def _save_state_file(self, path: str, payload: dict[str, Any]) -> None:
        try:
            if not path:
                return
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _load_last_played(self) -> None:
        self._load_state_file(
            self.state_file,
            "_last_played",
            "_last_persisted_key",
            "_current_thumb_path",
        )

    def _save_last_played(self, track_data: dict[str, Any]) -> None:
        self._save_state_file(self.state_file, track_data)

    def _load_last_watched(self) -> None:
        self._load_state_file(
            self.watch_state_file,
            "_last_watched",
            "_last_watched_persisted_key",
            "_current_video_thumb_path",
        )

    def _save_last_watched(self, item_data: dict[str, Any]) -> None:
        self._save_state_file(self.watch_state_file, item_data)
