from __future__ import annotations

import json
import logging
import subprocess
import sys
from urllib.error import URLError
from urllib.request import Request, urlopen

from .config import NotificationConfig


def send_windows_notification(title: str, message: str, logger: logging.Logger) -> None:
    """Menampilkan notifikasi balloon Windows menggunakan PowerShell (tanpa library tambahan)."""
    if sys.platform != "win32":
        return

    safe_title = title.replace("'", "''")[:63]
    safe_msg = message.replace("'", "''").replace("\n", " ")[:240]
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$n = New-Object System.Windows.Forms.NotifyIcon; "
        "$n.Icon = [System.Drawing.SystemIcons]::Information; "
        "$n.BalloonTipTitle = '" + safe_title + "'; "
        "$n.BalloonTipText = '" + safe_msg + "'; "
        "$n.Visible = $true; "
        "$n.ShowBalloonTip(7000); "
        "Start-Sleep -Milliseconds 1500; "
        "$n.Dispose()"
    )
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            check=False,
            timeout=10,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except Exception as exc:
        logger.debug("Gagal menampilkan notifikasi Windows: %s", exc)


def _post_json(url: str, payload: dict[str, str], logger: logging.Logger) -> None:
    data = json.dumps(payload).encode("utf-8")
    req = Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urlopen(req, timeout=10) as resp:
            if resp.status >= 400:
                logger.warning("Webhook mengembalikan status HTTP %s", resp.status)
    except (URLError, OSError) as exc:
        logger.warning("Gagal mengirim notifikasi webhook: %s", exc)


def notify(
    notif_cfg: NotificationConfig,
    title: str,
    message: str,
    is_error: bool,
    logger: logging.Logger,
) -> None:
    should_toast = (
        notif_cfg.windows_toast_on_error if is_error else notif_cfg.windows_toast_on_success
    )
    if should_toast:
        send_windows_notification(title, message, logger)

    full_text = f"[{title}]\n{message}"

    if notif_cfg.discord_webhook_url:
        _post_json(notif_cfg.discord_webhook_url, {"content": full_text}, logger)

    if notif_cfg.telegram_bot_token and notif_cfg.telegram_chat_id:
        tg_url = f"https://api.telegram.org/bot{notif_cfg.telegram_bot_token}/sendMessage"
        _post_json(
            tg_url,
            {"chat_id": notif_cfg.telegram_chat_id, "text": full_text},
            logger,
        )
