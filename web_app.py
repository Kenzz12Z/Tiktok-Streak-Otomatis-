from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from flask import Flask, jsonify, render_template, request

from .config import (
    ConfigError,
    Recipient,
    TIMEZONE_CRON_MAP,
    is_valid_tiktok_url,
    load_config,
    load_videos,
    save_config,
    save_videos,
)
from .state import AppState
from .tiktok_sender import encode_storage_state_b64, run_send_streak


def _update_workflow_timezone(workflow_path: Path, timezone: str) -> None:
    if not workflow_path.exists() or timezone not in TIMEZONE_CRON_MAP:
        return
    _, cron_expr = TIMEZONE_CRON_MAP[timezone]
    content = workflow_path.read_text(encoding="utf-8")
    content = re.sub(r'(- cron:\s*")[^"]+(")', rf"\g<1>{cron_expr}\g<2>", content, count=1)
    content = re.sub(r"(TZ:\s*)[^\r\n]+", rf"\g<1>{timezone}", content, count=1)
    workflow_path.write_text(content, encoding="utf-8")


def _read_recent_logs(logs_dir: Path, max_lines: int = 80) -> list[str]:
    if not logs_dir.exists():
        return []
    log_files = sorted(logs_dir.glob("streak_*.log"), reverse=True)
    if not log_files:
        return []
    lines = log_files[0].read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[-max_lines:]


class _MemoryLogHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


def create_app(config_path: Path) -> Flask:
    resolved_config_path = config_path.resolve()
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )

    def _build_dashboard_payload() -> dict[str, Any]:
        cfg = load_config(resolved_config_path)
        try:
            videos = load_videos(cfg.videos_path)
            videos_error = ""
        except ConfigError as exc:
            videos = []
            videos_error = str(exc)

        state = AppState.load(cfg.state_path)
        today = datetime.now().strftime("%Y-%m-%d")
        tz_label, cron_expr = TIMEZONE_CRON_MAP.get(
            cfg.schedule.timezone, ("WITA (UTC+8)", "0 16 * * *")
        )

        next_idx = (state.next_video_index % len(videos)) if videos else 0
        today_history = state.history.get(today, {})

        recipients_data = []
        for idx, rec in enumerate(cfg.recipients):
            hist = today_history.get(rec.key)
            recipients_data.append(
                {
                    "index": idx,
                    "username": rec.normalized_username,
                    "display_name": rec.display_name,
                    "message_prefix": rec.message_prefix,
                    "enabled": rec.enabled,
                    "today_status": hist["status"] if hist else "pending",
                    "today_timestamp": hist.get("timestamp", "") if hist else "",
                    "today_error": hist.get("error", "") if hist else "",
                }
            )

        session_exists = cfg.storage_state_path.exists()
        session_updated = ""
        if session_exists:
            mtime = datetime.fromtimestamp(cfg.storage_state_path.stat().st_mtime)
            session_updated = mtime.strftime("%Y-%m-%d %H:%M")

        return {
            "today": today,
            "schedule": {
                "send_time": cfg.schedule.send_time,
                "timezone": cfg.schedule.timezone,
                "timezone_label": tz_label,
                "cron": cron_expr,
                "timezones": [
                    {"id": tz_id, "label": label, "cron": cron}
                    for tz_id, (label, cron) in TIMEZONE_CRON_MAP.items()
                ],
            },
            "rotation": {
                "mode": cfg.rotation.mode,
                "scope": cfg.rotation.scope,
                "next_index": next_idx,
                "daily_selected": state.daily_selected_video.get(today, ""),
            },
            "messaging": {
                "default_message_prefix": cfg.messaging.default_message_prefix,
                "delay_between_recipients_seconds": cfg.messaging.delay_between_recipients_seconds,
            },
            "recipients": recipients_data,
            "enabled_count": len(cfg.enabled_recipients),
            "videos": videos,
            "videos_error": videos_error,
            "session": {
                "exists": session_exists,
                "updated_at": session_updated,
            },
            "logs": _read_recent_logs(cfg.logs_dir),
        }

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/api/state")
    def api_state() -> Any:
        try:
            return jsonify(_build_dashboard_payload())
        except ConfigError as exc:
            return jsonify({"error": str(exc)}), 400

    @app.post("/api/recipients")
    def api_add_recipient() -> Any:
        data = request.get_json(silent=True) or {}
        username = str(data.get("username", "")).strip().lstrip("@")
        display_name = str(data.get("display_name", "")).strip()
        message_prefix = str(data.get("message_prefix", "")).strip()
        if not username and not display_name:
            return jsonify({"error": "Isi minimal username atau nama tampilan di DM."}), 400

        cfg = load_config(resolved_config_path)
        new_rec = Recipient(
            username=username,
            display_name=display_name,
            message_prefix=message_prefix,
            enabled=True,
        )
        if any(r.key == new_rec.key for r in cfg.recipients):
            return jsonify({"error": f"Penerima '{new_rec.key}' sudah ada di daftar."}), 409

        cfg.recipients.append(new_rec)
        save_config(cfg, resolved_config_path)
        return jsonify(_build_dashboard_payload()), 201

    @app.patch("/api/recipients/<int:index>")
    def api_toggle_recipient(index: int) -> Any:
        cfg = load_config(resolved_config_path)
        if index < 0 or index >= len(cfg.recipients):
            return jsonify({"error": "Penerima tidak ditemukan."}), 404
        data = request.get_json(silent=True) or {}
        rec = cfg.recipients[index]
        if "enabled" in data:
            rec.enabled = bool(data["enabled"])
        if "display_name" in data:
            rec.display_name = str(data["display_name"]).strip()
        if "message_prefix" in data:
            rec.message_prefix = str(data["message_prefix"]).strip()
        save_config(cfg, resolved_config_path)
        return jsonify(_build_dashboard_payload())

    @app.delete("/api/recipients/<int:index>")
    def api_delete_recipient(index: int) -> Any:
        cfg = load_config(resolved_config_path)
        if index < 0 or index >= len(cfg.recipients):
            return jsonify({"error": "Penerima tidak ditemukan."}), 404
        cfg.recipients.pop(index)
        save_config(cfg, resolved_config_path)
        return jsonify(_build_dashboard_payload())

    @app.post("/api/videos")
    def api_add_video() -> Any:
        data = request.get_json(silent=True) or {}
        url = str(data.get("url", "")).strip()
        if not is_valid_tiktok_url(url):
            return jsonify(
                {
                    "error": "URL harus berupa link video TikTok yang valid (tiktok.com / vt.tiktok.com / vm.tiktok.com)."
                }
            ), 400

        cfg = load_config(resolved_config_path)
        try:
            videos = load_videos(cfg.videos_path)
        except ConfigError:
            videos = []

        if url in videos:
            return jsonify({"error": "Link video ini sudah ada di antrean."}), 409

        videos.append(url)
        save_videos(videos, cfg.videos_path)
        return jsonify(_build_dashboard_payload()), 201

    @app.delete("/api/videos/<int:index>")
    def api_delete_video(index: int) -> Any:
        cfg = load_config(resolved_config_path)
        try:
            videos = load_videos(cfg.videos_path)
        except ConfigError as exc:
            return jsonify({"error": str(exc)}), 400
        if index < 0 or index >= len(videos):
            return jsonify({"error": "Video tidak ditemukan."}), 404
        if len(videos) == 1:
            return jsonify({"error": "Minimal harus menyisakan 1 link video di antrean."}), 400

        videos.pop(index)
        save_videos(videos, cfg.videos_path)
        return jsonify(_build_dashboard_payload())

    @app.patch("/api/settings")
    def api_update_settings() -> Any:
        data = request.get_json(silent=True) or {}
        cfg = load_config(resolved_config_path)

        mode = data.get("rotation_mode")
        if mode in {"sequential", "random"}:
            cfg.rotation.mode = mode

        scope = data.get("rotation_scope")
        if scope in {"daily", "per_send"}:
            cfg.rotation.scope = scope

        if "default_message_prefix" in data:
            cfg.messaging.default_message_prefix = str(data["default_message_prefix"]).strip()

        tz = data.get("timezone")
        if tz in TIMEZONE_CRON_MAP:
            cfg.schedule.timezone = tz
            _update_workflow_timezone(cfg.workflow_path, tz)

        save_config(cfg, resolved_config_path)
        return jsonify(_build_dashboard_payload())

    @app.get("/api/session-b64")
    def api_session_b64() -> Any:
        cfg = load_config(resolved_config_path)
        try:
            b64 = encode_storage_state_b64(cfg.storage_state_path)
        except FileNotFoundError as exc:
            return jsonify({"error": str(exc)}), 404
        except Exception as exc:
            return jsonify({"error": f"Gagal membaca sesi: {exc}"}), 500
        return jsonify({"secret_name": "TIKTOK_STORAGE_STATE_B64", "value": b64})

    @app.post("/api/dry-run")
    def api_dry_run() -> Any:
        cfg = load_config(resolved_config_path)
        try:
            videos = load_videos(cfg.videos_path)
        except ConfigError as exc:
            return jsonify({"error": str(exc)}), 400

        state = AppState.load(cfg.state_path)
        mem_handler = _MemoryLogHandler()
        mem_handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", "%H:%M:%S"))
        mem_logger = logging.getLogger("web_dry_run")
        mem_logger.setLevel(logging.INFO)
        mem_logger.handlers.clear()
        mem_logger.addHandler(mem_handler)

        summary = run_send_streak(cfg, videos, state, mem_logger, dry_run=True, force=False)
        return jsonify(
            {
                "sent": summary.sent,
                "skipped": summary.skipped,
                "lines": mem_handler.lines,
            }
        )

    return app
