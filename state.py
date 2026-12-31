from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass
class SendRecord:
    status: str  # "sent" | "failed"
    video_url: str
    timestamp: str
    error: str = ""


@dataclass
class AppState:
    next_video_index: int = 0
    daily_selected_video: dict[str, str] = field(default_factory=dict)
    used_random_urls: list[str] = field(default_factory=list)
    history: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)

    @classmethod
    def load(cls, state_path: Path) -> "AppState":
        if not state_path.exists():
            return cls()
        try:
            raw = json.loads(state_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return cls()

        return cls(
            next_video_index=int(raw.get("next_video_index", 0)),
            daily_selected_video=dict(raw.get("daily_selected_video", {})),
            used_random_urls=list(raw.get("used_random_urls", [])),
            history=dict(raw.get("history", {})),
        )

    def save(self, state_path: Path) -> None:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        # Simpan riwayat maksimal 60 hari terakhir agar file tetap ramping
        trimmed_history = dict(sorted(self.history.items())[-60:])
        trimmed_daily = dict(sorted(self.daily_selected_video.items())[-60:])
        payload = {
            "next_video_index": self.next_video_index,
            "daily_selected_video": trimmed_daily,
            "used_random_urls": self.used_random_urls,
            "history": trimmed_history,
        }
        tmp_path = state_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp_path.replace(state_path)

    def is_sent_today(self, date_str: str, recipient_key: str) -> bool:
        day_records = self.history.get(date_str, {})
        record = day_records.get(recipient_key)
        return bool(record and record.get("status") == "sent")

    def mark_result(
        self,
        date_str: str,
        recipient_key: str,
        status: str,
        video_url: str,
        error: str = "",
        now: datetime | None = None,
    ) -> None:
        ts = (now or datetime.now()).isoformat(timespec="seconds")
        day_records = self.history.setdefault(date_str, {})
        day_records[recipient_key] = {
            "status": status,
            "video_url": video_url,
            "timestamp": ts,
            "error": error,
        }

    def pick_video(
        self,
        videos: list[str],
        date_str: str,
        mode: str = "sequential",
        scope: str = "daily",
        rng: random.Random | None = None,
    ) -> str:
        """Memilih link video berdasarkan mode rotasi ('sequential' / 'random') dan scope ('daily' / 'per_send')."""
        if not videos:
            raise ValueError("Daftar video tidak boleh kosong.")

        if scope == "daily":
            existing = self.daily_selected_video.get(date_str)
            if existing and existing in videos:
                return existing

        if mode == "random":
            generator = rng or random.Random()
            remaining = [v for v in videos if v not in self.used_random_urls]
            if not remaining:
                self.used_random_urls = []
                remaining = list(videos)
            selected = generator.choice(remaining)
            self.used_random_urls.append(selected)
        else:
            idx = self.next_video_index % len(videos)
            selected = videos[idx]
            self.next_video_index = (idx + 1) % len(videos)

        if scope == "daily":
            self.daily_selected_video[date_str] = selected

        return selected
