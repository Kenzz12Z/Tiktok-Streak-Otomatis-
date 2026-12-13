from __future__ import annotations

import argparse
import sys
from datetime import datetime
from pathlib import Path

from .config import ConfigError, TIMEZONE_CRON_MAP, load_config, load_videos
from .logger_setup import setup_logger
from .notifier import notify
from .state import AppState
from .tiktok_sender import (
    encode_storage_state_b64,
    run_interactive_login,
    run_send_streak,
)


def _default_config_path() -> Path:
    return Path(__file__).resolve().parent.parent / "config.json"


def _cmd_validate(config_path: Path) -> int:
    try:
        cfg = load_config(config_path)
        videos = load_videos(cfg.videos_path)
    except ConfigError as exc:
        print(f"[ERROR] Validasi gagal: {exc}")
        return 1

    tz_label, cron_expr = TIMEZONE_CRON_MAP.get(cfg.schedule.timezone, ("WITA (UTC+8)", "0 16 * * *"))
    print("[OK] Konfigurasi valid!")
    print(f"  - Config          : {config_path}")
    print(f"  - Daftar video    : {len(videos)} link valid ({cfg.videos_path})")
    print(f"  - Zona waktu      : {cfg.schedule.timezone} ({tz_label}) | cron GitHub: {cron_expr}")
    print(f"  - Mode rotasi     : {cfg.rotation.mode} (scope: {cfg.rotation.scope})")
    print(f"  - Sesi GitHub     : {'TERSEDIA' if cfg.storage_state_path.exists() else 'BELUM LOGIN'} ({cfg.storage_state_path.name})")
    print(f"  - Penerima aktif  : {len(cfg.enabled_recipients)} dari {len(cfg.recipients)} total")
    for rec in cfg.recipients:
        status = "AKTIF" if rec.enabled else "nonaktif"
        print(f"      * {rec.key} (display='{rec.display_name}') [{status}]")
    if not cfg.enabled_recipients:
        print(
            "\n[PERINGATAN] Belum ada penerima yang diaktifkan. "
            "Buka 'python run.py web' atau edit config.json."
        )
    return 0


def _cmd_status(config_path: Path) -> int:
    cfg = load_config(config_path)
    videos = load_videos(cfg.videos_path)
    state = AppState.load(cfg.state_path)
    today = datetime.now().strftime("%Y-%m-%d")

    print(f"Status TikTok Streak Sender ({today})")
    print("-" * 50)
    print(f"Total video tersedia : {len(videos)}")
    print(f"Indeks rotasi berikut: {state.next_video_index % len(videos)} ({videos[state.next_video_index % len(videos)]})")
    print(f"Video terpilih hari ini: {state.daily_selected_video.get(today, '(belum dipilih)')}")
    print("\nStatus penerima aktif hari ini:")
    if not cfg.enabled_recipients:
        print("  (tidak ada penerima aktif di config.json)")
    for rec in cfg.enabled_recipients:
        rec_info = state.history.get(today, {}).get(rec.key)
        if rec_info:
            err = f" | error: {rec_info['error']}" if rec_info.get("error") else ""
            print(f"  - {rec.key}: {rec_info['status'].upper()} pada {rec_info['timestamp']}{err}")
        else:
            print(f"  - {rec.key}: BELUM DIKIRIM")
    return 0


def _cmd_login(config_path: Path) -> int:
    cfg = load_config(config_path)
    logger = setup_logger(cfg.logs_dir)
    run_interactive_login(cfg, logger)
    return 0


def _cmd_export_session(config_path: Path) -> int:
    cfg = load_config(config_path)
    try:
        encoded = encode_storage_state_b64(cfg.storage_state_path)
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    print("=" * 68)
    print("Salin teks di bawah ini ke GitHub Repository -> Settings ->")
    print("Secrets and variables -> Actions -> New repository secret")
    print("Nama Secret : TIKTOK_STORAGE_STATE_B64")
    print("=" * 68)
    print(encoded)
    print("=" * 68)
    return 0


def _cmd_send(config_path: Path, dry_run: bool, force: bool) -> int:
    try:
        cfg = load_config(config_path)
        videos = load_videos(cfg.videos_path)
    except ConfigError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    logger = setup_logger(cfg.logs_dir)
    state = AppState.load(cfg.state_path)

    summary = run_send_streak(
        cfg,
        videos,
        state,
        logger,
        dry_run=dry_run,
        force=force,
    )

    if dry_run:
        logger.info("Dry-run selesai. Akan mengirim ke %d penerima, dilewati %d.", len(summary.sent), len(summary.skipped))
        return 0

    if summary.manual_action_required:
        notify(
            cfg.notifications,
            title="TikTok Streak - Perlu Aksi Manual",
            message=summary.manual_action_required,
            is_error=True,
            logger=logger,
        )
        return 2

    if summary.failed:
        failed_names = ", ".join(name for name, _ in summary.failed)
        notify(
            cfg.notifications,
            title="TikTok Streak - Sebagian/Semua Gagal",
            message=f"Terkirim: {len(summary.sent)}, Gagal: {len(summary.failed)} ({failed_names}). Cek folder logs.",
            is_error=True,
            logger=logger,
        )
        return 1

    if summary.sent:
        notify(
            cfg.notifications,
            title="TikTok Streak - Berhasil Terkirim",
            message=f"Berhasil mengirim streak ({summary.date_str}) ke {len(summary.sent)} teman.",
            is_error=False,
            logger=logger,
        )

    logger.info(
        "Ringkasan (%s) -> Terkirim: %d | Dilewati: %d | Gagal: %d",
        summary.date_str,
        len(summary.sent),
        len(summary.skipped),
        len(summary.failed),
    )
    return 0


def _cmd_web(config_path: Path, host: str, port: int) -> int:
    from .web_app import create_app

    app = create_app(config_path)
    print(f"Panel TikTok Streak berjalan di http://{host}:{port}")
    print("Tekan Ctrl+C untuk berhenti.")
    app.run(host=host, port=port, debug=False)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tiktok-streak-sender",
        description="Pengirim link video otomatis untuk menjaga streak TikTok setiap jam 00:00.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=_default_config_path(),
        help="Path menuju file config.json (default: ./config.json)",
    )

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("validate", help="Validasi config.json dan videos.txt")
    sub.add_parser("status", help="Lihat status pengiriman streak hari ini & rotasi video")
    sub.add_parser("login", help="Buka browser untuk login manual ke TikTok Web & simpan sesi")
    sub.add_parser("export-session", help="Cetak Base64 sesi login untuk GitHub Secret")

    send_parser = sub.add_parser("send", help="Kirim video streak ke semua penerima aktif")
    send_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Simulasi tanpa membuka browser dan tanpa mengubah state.json",
    )
    send_parser.add_argument(
        "--force",
        action="store_true",
        help="Kirim ulang meskipun hari ini sudah tercatat terkirim",
    )

    web_parser = sub.add_parser("web", help="Buka panel web lokal untuk mengelola teman, video & GitHub")
    web_parser.add_argument("--host", default="127.0.0.1", help="Host server web (default: 127.0.0.1)")
    web_parser.add_argument("--port", type=int, default=5050, help="Port server web (default: 5050)")

    args = parser.parse_args(argv)

    if args.command == "validate":
        return _cmd_validate(args.config)
    if args.command == "status":
        return _cmd_status(args.config)
    if args.command == "login":
        return _cmd_login(args.config)
    if args.command == "export-session":
        return _cmd_export_session(args.config)
    if args.command == "send":
        return _cmd_send(args.config, dry_run=args.dry_run, force=args.force)
    if args.command == "web":
        return _cmd_web(args.config, host=args.host, port=args.port)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
