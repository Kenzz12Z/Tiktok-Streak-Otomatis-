from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ALLOWED_TIKTOK_HOSTS = {
    "tiktok.com",
    "www.tiktok.com",
    "m.tiktok.com",
    "vm.tiktok.com",
    "vt.tiktok.com",
}

TIMEZONE_CRON_MAP = {
    "Asia/Jakarta": ("WIB (UTC+7)", "0 17 * * *"),
    "Asia/Makassar": ("WITA (UTC+8)", "0 16 * * *"),
    "Asia/Jayapura": ("WIT (UTC+9)", "0 15 * * *"),
}


class ConfigError(ValueError):
    """Kesalahan pada berkas konfigurasi atau daftar video."""


@dataclass
class BrowserConfig:
    channel: str = "chrome"
    headless: bool = False
    profile_dir: str = "browser_profile"
    slow_mo_ms: int = 120
    page_timeout_ms: int = 30000


@dataclass
class ScheduleConfig:
    send_time: str = "00:00"
    timezone: str = "Asia/Makassar"


@dataclass
class RotationConfig:
    mode: str = "sequential"  # "sequential" | "random"
    scope: str = "daily"  # "daily" | "per_send"


@dataclass
class MessagingConfig:
    default_message_prefix: str = ""
    delay_between_recipients_seconds: float = 5.0
    save_screenshots_on_error: bool = True
    save_screenshots_on_success: bool = False


@dataclass
class NotificationConfig:
    windows_toast_on_error: bool = True
    windows_toast_on_success: bool = False
    discord_webhook_url: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""


@dataclass
class Recipient:
    username: str
    display_name: str = ""
    message_prefix: str = ""
    enabled: bool = True

    @property
    def normalized_username(self) -> str:
        return self.username.strip().lstrip("@")

    @property
    def key(self) -> str:
        base = self.normalized_username or self.display_name.strip()
        return base.lower()

    @property
    def search_terms(self) -> list[str]:
        terms: list[str] = []
        if self.display_name.strip():
            terms.append(self.display_name.strip())
        if self.normalized_username:
            terms.append(self.normalized_username)
            terms.append(f"@{self.normalized_username}")
        seen: set[str] = set()
        unique: list[str] = []
        for term in terms:
            lowered = term.lower()
            if lowered not in seen:
                seen.add(lowered)
                unique.append(term)
        return unique


@dataclass
class AppConfig:
    base_dir: Path
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    rotation: RotationConfig = field(default_factory=RotationConfig)
    messaging: MessagingConfig = field(default_factory=MessagingConfig)
    notifications: NotificationConfig = field(default_factory=NotificationConfig)
    recipients: list[Recipient] = field(default_factory=list)

    @property
    def profile_path(self) -> Path:
        p = Path(self.browser.profile_dir)
        return p if p.is_absolute() else (self.base_dir / p)

    @property
    def storage_state_path(self) -> Path:
        return self.base_dir / "storage_state.json"

    @property
    def logs_dir(self) -> Path:
        return self.base_dir / "logs"

    @property
    def state_path(self) -> Path:
        return self.base_dir / "state.json"

    @property
    def videos_path(self) -> Path:
        return self.base_dir / "videos.txt"

    @property
    def workflow_path(self) -> Path:
        return self.base_dir / ".github" / "workflows" / "streak.yml"

    @property
    def enabled_recipients(self) -> list[Recipient]:
        return [r for r in self.recipients if r.enabled]

    def build_message(self, recipient: Recipient, video_url: str) -> str:
        prefix = recipient.message_prefix.strip() or self.messaging.default_message_prefix.strip()
        if prefix:
            return f"{prefix}\n{video_url}"
        return video_url

    def to_dict(self) -> dict[str, Any]:
        return {
            "browser": {
                "channel": self.browser.channel,
                "headless": self.browser.headless,
                "profile_dir": self.browser.profile_dir,
                "slow_mo_ms": self.browser.slow_mo_ms,
                "page_timeout_ms": self.browser.page_timeout_ms,
            },
            "schedule": {
                "send_time": self.schedule.send_time,
                "timezone": self.schedule.timezone,
            },
            "rotation": {
                "mode": self.rotation.mode,
                "scope": self.rotation.scope,
            },
            "messaging": {
                "default_message_prefix": self.messaging.default_message_prefix,
                "delay_between_recipients_seconds": self.messaging.delay_between_recipients_seconds,
                "save_screenshots_on_error": self.messaging.save_screenshots_on_error,
                "save_screenshots_on_success": self.messaging.save_screenshots_on_success,
            },
            "notifications": {
                "windows_toast_on_error": self.notifications.windows_toast_on_error,
                "windows_toast_on_success": self.notifications.windows_toast_on_success,
                "discord_webhook_url": self.notifications.discord_webhook_url,
                "telegram_bot_token": self.notifications.telegram_bot_token,
                "telegram_chat_id": self.notifications.telegram_chat_id,
            },
            "recipients": [
                {
                    "username": r.normalized_username,
                    "display_name": r.display_name.strip(),
                    "message_prefix": r.message_prefix,
                    "enabled": r.enabled,
                }
                for r in self.recipients
            ],
        }


def is_valid_tiktok_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_TIKTOK_HOSTS:
        return False
    return bool(parsed.path and parsed.path != "/")


def load_config(config_path: Path) -> AppConfig:
    if not config_path.exists():
        raise ConfigError(f"File konfigurasi tidak ditemukan: {config_path}")

    try:
        raw: dict[str, Any] = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Format JSON di {config_path} tidak valid: {exc}") from exc

    browser_raw = raw.get("browser", {})
    schedule_raw = raw.get("schedule", {})
    rotation_raw = raw.get("rotation", {})
    messaging_raw = raw.get("messaging", {})
    notif_raw = raw.get("notifications", {})
    recipients_raw = raw.get("recipients", [])

    rotation_mode = str(rotation_raw.get("mode", "sequential")).lower()
    if rotation_mode not in {"sequential", "random"}:
        raise ConfigError(
            f"rotation.mode tidak valid: '{rotation_mode}'. Gunakan 'sequential' atau 'random'."
        )

    rotation_scope = str(rotation_raw.get("scope", "daily")).lower()
    if rotation_scope not in {"daily", "per_send"}:
        raise ConfigError(
            f"rotation.scope tidak valid: '{rotation_scope}'. Gunakan 'daily' atau 'per_send'."
        )

    timezone = str(schedule_raw.get("timezone", "Asia/Makassar")).strip()
    if timezone not in TIMEZONE_CRON_MAP:
        timezone = "Asia/Makassar"

    recipients: list[Recipient] = []
    for idx, item in enumerate(recipients_raw):
        if not isinstance(item, dict):
            raise ConfigError(f"recipients[{idx}] harus berupa objek JSON.")
        username = str(item.get("username", "")).strip()
        display_name = str(item.get("display_name", "")).strip()
        if not username and not display_name:
            raise ConfigError(
                f"recipients[{idx}] wajib memiliki minimal 'username' atau 'display_name'."
            )
        recipients.append(
            Recipient(
                username=username,
                display_name=display_name,
                message_prefix=str(item.get("message_prefix", "")),
                enabled=bool(item.get("enabled", True)),
            )
        )

    discord_webhook = (
        os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        or str(notif_raw.get("discord_webhook_url", "")).strip()
    )
    tg_token = (
        os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        or str(notif_raw.get("telegram_bot_token", "")).strip()
    )
    tg_chat = (
        os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        or str(notif_raw.get("telegram_chat_id", "")).strip()
    )

    return AppConfig(
        base_dir=config_path.resolve().parent,
        browser=BrowserConfig(
            channel=str(browser_raw.get("channel", "chrome")),
            headless=bool(browser_raw.get("headless", False)),
            profile_dir=str(browser_raw.get("profile_dir", "browser_profile")),
            slow_mo_ms=int(browser_raw.get("slow_mo_ms", 120)),
            page_timeout_ms=int(browser_raw.get("page_timeout_ms", 30000)),
        ),
        schedule=ScheduleConfig(
            send_time=str(schedule_raw.get("send_time", "00:00")),
            timezone=timezone,
        ),
        rotation=RotationConfig(mode=rotation_mode, scope=rotation_scope),
        messaging=MessagingConfig(
            default_message_prefix=str(messaging_raw.get("default_message_prefix", "")),
            delay_between_recipients_seconds=max(
                0.0, float(messaging_raw.get("delay_between_recipients_seconds", 5.0))
            ),
            save_screenshots_on_error=bool(messaging_raw.get("save_screenshots_on_error", True)),
            save_screenshots_on_success=bool(
                messaging_raw.get("save_screenshots_on_success", False)
            ),
        ),
        notifications=NotificationConfig(
            windows_toast_on_error=bool(notif_raw.get("windows_toast_on_error", True)),
            windows_toast_on_success=bool(notif_raw.get("windows_toast_on_success", False)),
            discord_webhook_url=discord_webhook,
            telegram_bot_token=tg_token,
            telegram_chat_id=tg_chat,
        ),
        recipients=recipients,
    )


def save_config(cfg: AppConfig, config_path: Path) -> None:
    tmp_path = config_path.with_suffix(".json.tmp")
    tmp_path.write_text(
        json.dumps(cfg.to_dict(), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp_path.replace(config_path)


def load_videos(videos_path: Path) -> list[str]:
    if not videos_path.exists():
        raise ConfigError(f"File daftar video tidak ditemukan: {videos_path}")

    videos: list[str] = []
    invalid_lines: list[tuple[int, str]] = []
    for line_no, raw_line in enumerate(
        videos_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if not is_valid_tiktok_url(line):
            invalid_lines.append((line_no, line))
            continue
        videos.append(line)

    if invalid_lines:
        detail = "; ".join(f"baris {no}: {txt}" for no, txt in invalid_lines[:5])
        raise ConfigError(f"Ditemukan URL TikTok tidak valid di {videos_path}: {detail}")

    if not videos:
        raise ConfigError(
            f"Daftar video di {videos_path} kosong. Tambahkan minimal 1 link video TikTok."
        )

    return videos


def save_videos(videos: list[str], videos_path: Path) -> None:
    header = [
        "# Daftar link video TikTok untuk dikirim ke chat streak (1 link per baris).",
        "# Baris kosong dan baris yang diawali '#' akan diabaikan.",
        "",
    ]
    cleaned = [v.strip() for v in videos if v.strip()]
    for url in cleaned:
        if not is_valid_tiktok_url(url):
            raise ConfigError(f"URL TikTok tidak valid: {url}")
    content = "\n".join(header + cleaned) + "\n"
    tmp_path = videos_path.with_suffix(".txt.tmp")
    tmp_path.write_text(content, encoding="utf-8")
    tmp_path.replace(videos_path)
