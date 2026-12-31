from __future__ import annotations

import base64
import gzip
import json
import logging
import os
import re
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .config import AppConfig, Recipient
from .state import AppState

TIKTOK_MESSAGES_URL = "https://www.tiktok.com/messages"

CHAT_LIST_ITEM_SELECTORS = [
    '[data-e2e="dm-new-conversation-item"]',
    '[data-e2e="chat-list-item"]',
    'div[class*="DivItemWrapper"]',
    'div[class*="ChatListItem"]',
    'div[role="listitem"]',
]

MESSAGE_INPUT_SELECTORS = [
    '[data-e2e="message-input-area"] [contenteditable="true"]',
    'div[contenteditable="true"][role="textbox"]',
    '.public-DraftEditor-content[contenteditable="true"]',
    'div[contenteditable="true"]',
    'textarea[placeholder*="Send a message"]',
    'textarea[placeholder*="Kirim pesan"]',
    "textarea",
]

SEND_BUTTON_SELECTORS = [
    '[data-e2e="message-send"]',
    'button[aria-label*="Send"]',
    'button[aria-label*="Kirim"]',
    'svg[class*="Send"]',
]

CAPTCHA_SELECTORS = [
    "#captcha_container",
    ".captcha_verify_container",
    '[id*="captcha"]',
    '[class*="captcha-verify"]',
    'iframe[src*="captcha"]',
    'iframe[src*="verify"]',
]


class ManualActionRequiredError(RuntimeError):
    """Muncul saat TikTok meminta login ulang atau verifikasi/CAPTCHA manual."""


@dataclass
class SendSummary:
    date_str: str
    sent: list[str]
    skipped: list[str]
    failed: list[tuple[str, str]]
    manual_action_required: str = ""

    @property
    def has_errors(self) -> bool:
        return bool(self.failed or self.manual_action_required)


def encode_storage_state_b64(storage_state_path: Path) -> str:
    """Mengompresi (gzip) & mengubah storage_state.json menjadi Base64 satu baris (<48 KB untuk GitHub Secret)."""
    if not storage_state_path.exists():
        raise FileNotFoundError(
            f"File sesi belum ada ({storage_state_path}). Jalankan 'python run.py login' dulu."
        )
    raw = storage_state_path.read_bytes()
    parsed = json.loads(raw.decode("utf-8"))
    compact = json.dumps(parsed, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    compressed = gzip.compress(compact, compresslevel=9)
    return "gz:" + base64.b64encode(compressed).decode("ascii")


def decode_storage_state_b64(b64_text: str) -> bytes:
    cleaned = "".join(b64_text.split())
    if cleaned.startswith("gz:"):
        cleaned = cleaned[3:]
    decoded = base64.b64decode(cleaned)
    if decoded.startswith(b"\x1f\x8b"):
        decoded = gzip.decompress(decoded)
    json.loads(decoded.decode("utf-8"))
    return decoded


def _slugify(value: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]+", "_", value).strip("_") or "item"


def _save_screenshot(page: Any, logs_dir: Path, label: str, logger: logging.Logger) -> Path | None:
    try:
        logs_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = logs_dir / f"screenshot_{ts}_{_slugify(label)}.png"
        page.screenshot(path=str(path), full_page=False)
        logger.info("Screenshot disimpan: %s", path)
        return path
    except Exception as exc:
        logger.warning("Gagal menyimpan screenshot (%s): %s", label, exc)
        return None


def _detect_blocker_reason(page: Any) -> str | None:
    """Mendeteksi login gate atau CAPTCHA tanpa pernah mencoba melewatinya."""
    current_url = (page.url or "").lower()
    if "/login" in current_url:
        return "Sesi TikTok belum login (halaman dialihkan ke /login)."

    for selector in CAPTCHA_SELECTORS:
        try:
            locator = page.locator(selector).first
            if locator.count() > 0 and locator.is_visible():
                return (
                    "TikTok menampilkan verifikasi keamanan / CAPTCHA. "
                    "Jalankan 'python run.py login' di PC lalu perbarui GitHub Secret TIKTOK_STORAGE_STATE_B64."
                )
        except Exception:
            continue

    try:
        body_text = page.locator("body").inner_text(timeout=3000).lower()
    except Exception:
        body_text = ""

    login_phrases = [
        "log in to tiktok",
        "masuk ke tiktok",
        "use qr code",
        "gunakan kode qr",
    ]
    if any(phrase in body_text for phrase in login_phrases):
        has_composer = False
        for sel in MESSAGE_INPUT_SELECTORS[:3]:
            try:
                if page.locator(sel).count() > 0:
                    has_composer = True
                    break
            except Exception:
                continue
        if not has_composer:
            return (
                "Sesi TikTok membutuhkan login ulang. "
                "Jalankan 'python run.py login' lalu perbarui sesi GitHub Actions."
            )

    verify_phrases = [
        "verify to continue",
        "drag the slider to fit the puzzle",
        "select 2 objects that are the same shape",
        "verifikasi untuk melanjutkan",
    ]
    if any(phrase in body_text for phrase in verify_phrases):
        return (
            "TikTok menampilkan tantangan verifikasi/CAPTCHA. "
            "Selesaikan secara manual lewat 'python run.py login' lalu ekspor ulang sesi."
        )

    return None


def _launch_persistent_context(playwright: Any, cfg: AppConfig, force_visible: bool = False) -> Any:
    cfg.profile_path.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = {
        "user_data_dir": str(cfg.profile_path),
        "headless": False if force_visible else cfg.browser.headless,
        "slow_mo": cfg.browser.slow_mo_ms,
        "viewport": {"width": 1280, "height": 860},
    }
    channel = cfg.browser.channel.strip().lower()
    if channel and channel != "chromium":
        kwargs["channel"] = channel

    context = playwright.chromium.launch_persistent_context(**kwargs)
    context.set_default_timeout(cfg.browser.page_timeout_ms)
    return context


@contextmanager
def _open_browser_context(
    playwright: Any, cfg: AppConfig, logger: logging.Logger
) -> Iterator[Any]:
    """
    Membuka konteks browser sesuai lingkungan:
    - Jika env TIKTOK_STORAGE_STATE_B64 ada (GitHub Actions / cloud): pakai Chromium headless + storage_state.
    - Jika berjalan lokal: pakai browser_profile persisten (atau storage_state.json jika CI=true).
    """
    state_b64 = os.environ.get("TIKTOK_STORAGE_STATE_B64", "").strip()
    is_ci = os.environ.get("CI", "").lower() == "true"

    if state_b64:
        logger.info("Menggunakan sesi dari environment TIKTOK_STORAGE_STATE_B64 (mode cloud/CI).")
        try:
            decoded = decode_storage_state_b64(state_b64)
        except Exception as exc:
            raise ManualActionRequiredError(
                f"Format secret TIKTOK_STORAGE_STATE_B64 tidak valid: {exc}"
            ) from exc

        tmp_file = tempfile.NamedTemporaryFile(
            mode="wb", suffix=".json", prefix="tiktok_state_", delete=False
        )
        tmp_path = Path(tmp_file.name)
        try:
            tmp_file.write(decoded)
            tmp_file.close()
            use_headless = not bool(os.environ.get("DISPLAY"))
            logger.info("Meluncurkan Chromium mode cloud (headless=%s).", use_headless)
            browser = playwright.chromium.launch(
                headless=use_headless,
                slow_mo=cfg.browser.slow_mo_ms,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                ],
            )
            context = browser.new_context(
                storage_state=str(tmp_path),
                viewport={"width": 1280, "height": 860},
                locale="en-US",
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
            )
            context.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
            )
            context.set_default_timeout(cfg.browser.page_timeout_ms)
            try:
                yield context
            finally:
                context.close()
                browser.close()
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        return

    if is_ci:
        raise ManualActionRequiredError(
            "Berjalan di CI/GitHub Actions tetapi secret TIKTOK_STORAGE_STATE_B64 belum diisi. "
            "Login dulu di PC dengan 'python run.py login', lalu salin hasil 'python run.py export-session' ke GitHub Secrets."
        )

    context = _launch_persistent_context(playwright, cfg, force_visible=False)
    try:
        yield context
    finally:
        context.close()


def run_interactive_login(cfg: AppConfig, logger: logging.Logger) -> None:
    """Membuka browser persisten agar user bisa login ke TikTok Web & otomatis ekspor storage_state.json."""
    from playwright.sync_api import sync_playwright

    logger.info("Membuka browser untuk login manual ke TikTok Web...")
    logger.info("Profil browser disimpan di: %s", cfg.profile_path)

    with sync_playwright() as p:
        context = _launch_persistent_context(p, cfg, force_visible=True)
        try:
            page = context.pages[0] if context.pages else context.new_page()
            page.goto(TIKTOK_MESSAGES_URL, wait_until="domcontentloaded")
            print("\n" + "=" * 68)
            print("LANGKAH LOGIN TIKTOK:")
            print("1. Silakan login ke akun TikTok kamu di jendela browser yang terbuka.")
            print("2. Jika muncul kode QR / OTP / verifikasi, selesaikan secara manual.")
            print("3. Pastikan halaman Pesan (Messages) TikTok sudah tampil normal.")
            print("4. Setelah selesai, kembali ke terminal ini lalu tekan ENTER.")
            print("=" * 68 + "\n")
            input("Tekan ENTER setelah login berhasil untuk menyimpan sesi & ekspor untuk GitHub...")
            context.storage_state(path=str(cfg.storage_state_path))
            logger.info("Sesi lokal & file GitHub storage_state.json tersimpan di: %s", cfg.storage_state_path)
            print(f"\n[OK] Sesi disimpan ke: {cfg.storage_state_path}")
            print("Jalankan 'python run.py export-session' atau buka Web Dashboard untuk menyalin secret GitHub.")
        finally:
            context.close()


def _verify_active_chat(page: Any, recipient: Recipient, logger: logging.Logger) -> bool:
    """Memastikan chat yang sedang terbuka benar-benar milik penerima (cegah salah kirim)."""
    expected_user = recipient.normalized_username.lower()
    expected_name = recipient.display_name.strip().lower()

    active_user = ""
    active_name = ""
    try:
        uid_loc = page.locator('[data-e2e="dm-new-chatbox"] [data-e2e="chat-uniqueid"], [data-e2e="chat-uniqueid"]').first
        if uid_loc.count() > 0:
            active_user = uid_loc.inner_text(timeout=1500).strip().lstrip("@").lower()
    except Exception:
        pass

    try:
        nick_loc = page.locator('[data-e2e="dm-new-chatbox"] [data-e2e="dm-new-chat-nickname"], [data-e2e="dm-new-chat-nickname"]').first
        if nick_loc.count() > 0:
            active_name = nick_loc.inner_text(timeout=1500).strip().lower()
    except Exception:
        pass

    if expected_user and active_user:
        if active_user == expected_user:
            return True
        logger.warning(
            "Chat aktif bukan '%s' (terbuka: '@%s' / '%s'). Batal kirim demi keamanan.",
            expected_user,
            active_user,
            active_name,
        )
        return False

    if expected_name and active_name:
        if expected_name == active_name or expected_name in active_name:
            return True
        logger.warning(
            "Nama chat aktif '%s' tidak cocok dengan '%s'. Batal kirim.",
            active_name,
            expected_name,
        )
        return False

    return False


def _find_and_open_chat(page: Any, recipient: Recipient, logger: logging.Logger) -> bool:
    """Mencari dan membuka percakapan teman di daftar DM TikTok Web dengan verifikasi ketat."""
    try:
        page.wait_for_selector('[data-e2e="dm-new-conversation-item"]', timeout=12000)
    except Exception:
        pass

    expected_user = recipient.normalized_username.lower()
    expected_name = recipient.display_name.strip().lower()
    lowered_terms = [t.lower() for t in recipient.search_terms if t.strip()]

    def try_click_dm_item() -> bool:
        for selector in CHAT_LIST_ITEM_SELECTORS:
            items = page.locator(selector)
            count = items.count()
            if count == 0:
                continue
            for idx in range(count):
                item = items.nth(idx)
                try:
                    nick_loc = item.locator('[data-e2e="dm-new-conversation-nickname"]').first
                    if nick_loc.count() > 0:
                        nick_text = nick_loc.inner_text(timeout=1000).strip().lower()
                    else:
                        nick_text = item.inner_text(timeout=1000).strip().lower()
                except Exception:
                    continue

                if not nick_text:
                    continue

                matched = False
                if expected_name and (nick_text == expected_name or expected_name in nick_text):
                    matched = True
                elif expected_user and (nick_text == expected_user or expected_user in nick_text):
                    matched = True
                elif any(term == nick_text for term in lowered_terms):
                    matched = True

                if matched:
                    item.scroll_into_view_if_needed()
                    item.click()
                    page.wait_for_timeout(1200)
                    if _verify_active_chat(page, recipient, logger):
                        logger.info("Chat untuk '%s' terverifikasi & terbuka.", recipient.key)
                        return True
        return False

    # Cari di daftar percakapan DM sambil scroll container list ke bawah
    for attempt in range(6):
        if try_click_dm_item():
            return True
        if attempt < 5:
            try:
                list_loc = page.locator('[data-e2e="dm-new-conversation-list"]').first
                if list_loc.count() > 0:
                    box = list_loc.bounding_box()
                    if box:
                        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                        page.mouse.wheel(0, 500)
                else:
                    page.mouse.move(260, 420)
                    page.mouse.wheel(0, 500)
                page.wait_for_timeout(700)
            except Exception:
                break

    return False


def _find_message_input(page: Any) -> Any | None:
    for selector in MESSAGE_INPUT_SELECTORS:
        locator = page.locator(selector).first
        try:
            if locator.count() > 0 and locator.is_visible():
                return locator
        except Exception:
            continue
    return None


def _send_message_in_open_chat(page: Any, message_text: str) -> None:
    composer = _find_message_input(page)
    if composer is None:
        raise RuntimeError(
            "Kotak input pesan tidak ditemukan. Pastikan chat terbuka dan kamu bisa mengirim DM ke teman ini."
        )

    composer.click()
    page.wait_for_timeout(300)

    lines = message_text.splitlines()
    for idx, line in enumerate(lines):
        if line:
            page.keyboard.type(line, delay=25)
        if idx < len(lines) - 1:
            page.keyboard.press("Shift+Enter")

    page.wait_for_timeout(400)
    page.keyboard.press("Enter")
    page.wait_for_timeout(1200)

    try:
        remaining = composer.inner_text(timeout=1000).strip()
    except Exception:
        remaining = ""

    if remaining:
        for send_sel in SEND_BUTTON_SELECTORS:
            btn = page.locator(send_sel).first
            try:
                if btn.count() > 0 and btn.is_visible():
                    btn.click()
                    page.wait_for_timeout(1200)
                    break
            except Exception:
                continue


def _share_menu_has_items(page: Any) -> bool:
    try:
        group = page.locator('[data-e2e="share-group"]').first
        if group.count() == 0 or not group.is_visible():
            return False
        return group.locator('[data-e2e^="share-"]').count() > 0
    except Exception:
        return False


def _open_share_menu(page: Any) -> bool:
    share_selectors = [
        '[data-e2e="share-icon"]',
        '[data-e2e="share-btn"]',
        '[data-e2e="browse-share-icon"]',
        'button[aria-label*="Share" i]',
    ]
    for sel in share_selectors:
        loc = page.locator(sel).first
        try:
            if loc.count() == 0 or not loc.is_visible():
                continue
            # TikTok Web membuka menu Share saat hover; klik saat sudah terbuka justru menutupnya
            loc.hover()
            for _ in range(6):
                page.wait_for_timeout(450)
                if _share_menu_has_items(page):
                    return True
            loc.click()
            for _ in range(6):
                page.wait_for_timeout(450)
                if _share_menu_has_items(page):
                    return True
        except Exception:
            continue
    return _share_menu_has_items(page)


def _share_video_to_friend(page: Any, recipient: Recipient, logger: logging.Logger) -> bool:
    """Membagikan kartu video langsung lewat menu Share -> teman di halaman video TikTok."""
    if not _share_menu_has_items(page):
        if not _open_share_menu(page):
            return False

    group = page.locator('[data-e2e="share-group"]').first
    excluded_e2e = {
        "share-avatar",
        "share-repost",
        "share-copy",
        "share-whatsapp",
        "share-embed",
        "share-facebook",
        "share-telegram",
        "share-twitter",
        "share-linkedin",
        "share-email",
        "share-reddit",
        "share-line",
    }

    target_username = recipient.normalized_username.lower()
    lowered_terms = [t.lower() for t in recipient.search_terms]

    def find_target() -> Any | None:
        if target_username:
            exact = group.locator(f'[data-e2e="share-{target_username}"]').first
            try:
                if exact.count() > 0:
                    return exact
            except Exception:
                pass

        items = group.locator('[data-e2e^="share-"]')
        count = items.count()
        for idx in range(count):
            item = items.nth(idx)
            try:
                e2e_attr = (item.get_attribute("data-e2e") or "").lower()
                if not e2e_attr or e2e_attr in excluded_e2e:
                    continue
                if target_username and e2e_attr == f"share-{target_username}":
                    return item
                text = (item.inner_text(timeout=1000) or "").strip().lower()
                if text and any(term in text for term in lowered_terms):
                    return item
            except Exception:
                continue
        return None

    target = find_target()
    if target is None:
        return False

    target.scroll_into_view_if_needed()
    target.click()
    page.wait_for_timeout(1500)

    # Jika muncul dialog konfirmasi tombol Send/Kirim, klik tombol tersebut
    for send_sel in [
        'div[role="dialog"] button:has-text("Send")',
        'div[role="dialog"] button:has-text("Kirim")',
        '[data-e2e="share-send-btn"]',
    ]:
        btn = page.locator(send_sel).first
        try:
            if btn.count() > 0 and btn.is_visible() and btn.is_enabled():
                btn.click()
                page.wait_for_timeout(1200)
                break
        except Exception:
            continue

    logger.info("Kartu video berhasil di-share ke '%s'.", recipient.key)
    try:
        page.mouse.move(10, 10)
        page.wait_for_timeout(400)
    except Exception:
        pass
    return True


def _send_via_dm_fallback(
    page: Any, cfg: AppConfig, rec: Recipient, video_url: str, logger: logging.Logger
) -> None:
    if "/messages" not in (page.url or "").lower():
        page.goto(TIKTOK_MESSAGES_URL, wait_until="domcontentloaded")
        page.wait_for_timeout(3500)

    blocker = _detect_blocker_reason(page)
    if blocker:
        raise ManualActionRequiredError(blocker)

    if not _find_and_open_chat(page, rec, logger):
        raise RuntimeError(
            f"Teman '{rec.key}' tidak ditemukan di menu Share maupun daftar DM TikTok."
        )

    page.wait_for_timeout(1200)
    blocker = _detect_blocker_reason(page)
    if blocker:
        raise ManualActionRequiredError(blocker)

    msg = cfg.build_message(rec, video_url)
    if msg == video_url:
        msg = f"Sorry kalau kekirimnya link, soalnya lagi dikirim otomatis — kenz\n{video_url}"
    _send_message_in_open_chat(page, msg)


def run_send_streak(
    cfg: AppConfig,
    videos: list[str],
    state: AppState,
    logger: logging.Logger,
    *,
    dry_run: bool = False,
    force: bool = False,
    date_str: str | None = None,
) -> SendSummary:
    today = date_str or datetime.now().strftime("%Y-%m-%d")
    summary = SendSummary(date_str=today, sent=[], skipped=[], failed=[])

    recipients = cfg.enabled_recipients
    if not recipients:
        logger.warning(
            "Tidak ada penerima yang aktif (enabled: true) di config.json. Tidak ada pesan yang dikirim."
        )
        return summary

    pending: list[Recipient] = []
    for rec in recipients:
        if not force and state.is_sent_today(today, rec.key):
            logger.info("Lewati '%s' (sudah terkirim hari ini %s).", rec.key, today)
            summary.skipped.append(rec.key)
        else:
            pending.append(rec)

    if not pending:
        logger.info("Semua penerima aktif sudah menerima video streak hari ini (%s).", today)
        return summary

    if dry_run:
        logger.info("=== MODE DRY-RUN (browser tidak dibuka, state tidak diubah) ===")
        preview_state = AppState(
            next_video_index=state.next_video_index,
            daily_selected_video=dict(state.daily_selected_video),
            used_random_urls=list(state.used_random_urls),
            history=dict(state.history),
        )
        for rec in pending:
            video_url = preview_state.pick_video(
                videos, today, mode=cfg.rotation.mode, scope=cfg.rotation.scope
            )
            msg = cfg.build_message(rec, video_url)
            logger.info("[DRY-RUN] Akan kirim ke '%s' (pencarian: %s):\n%s", rec.key, rec.search_terms, msg)
            summary.sent.append(rec.key)
        return summary

    from playwright.sync_api import sync_playwright

    logger.info("Memulai pengiriman streak tanggal %s untuk %d penerima.", today, len(pending))

    try:
        with sync_playwright() as p:
            with _open_browser_context(p, cfg, logger) as context:
                page = context.pages[0] if context.pages else context.new_page()
                loaded_video_url = ""
                share_menu_available = True

                for idx, rec in enumerate(pending):
                    video_url = state.pick_video(
                        videos, today, mode=cfg.rotation.mode, scope=cfg.rotation.scope
                    )
                    logger.info("Memproses penerima '%s' -> %s", rec.key, video_url)

                    try:
                        shared = False
                        if share_menu_available:
                            if loaded_video_url != video_url:
                                page.goto(video_url, wait_until="domcontentloaded")
                                try:
                                    page.wait_for_selector('[data-e2e="share-icon"]', timeout=10000)
                                except Exception:
                                    share_menu_available = False
                                loaded_video_url = video_url

                            blocker = _detect_blocker_reason(page)
                            if blocker:
                                raise ManualActionRequiredError(blocker)

                            if share_menu_available:
                                shared = _share_video_to_friend(page, rec, logger)

                        if not shared:
                            logger.info(
                                "'%s' tidak tampil di daftar Share cepat; langsung kirim lewat DM.",
                                rec.key,
                            )
                            _send_via_dm_fallback(page, cfg, rec, video_url, logger)
                            loaded_video_url = ""

                        blocker_after = _detect_blocker_reason(page)
                        if blocker_after:
                            raise ManualActionRequiredError(blocker_after)

                        state.mark_result(today, rec.key, "sent", video_url)
                        state.save(cfg.state_path)
                        summary.sent.append(rec.key)
                        logger.info("BERHASIL mengirim streak ke '%s'.", rec.key)

                        if cfg.messaging.save_screenshots_on_success:
                            _save_screenshot(page, cfg.logs_dir, f"sent_{rec.key}", logger)

                    except ManualActionRequiredError as exc:
                        logger.error("AKSI MANUAL DIPERLUKAN saat memproses '%s': %s", rec.key, exc)
                        state.mark_result(today, rec.key, "failed", video_url, error=str(exc))
                        state.save(cfg.state_path)
                        if cfg.messaging.save_screenshots_on_error:
                            _save_screenshot(page, cfg.logs_dir, f"blocked_{rec.key}", logger)
                        summary.manual_action_required = str(exc)
                        return summary

                    except Exception as exc:
                        logger.error("GAGAL mengirim ke '%s': %s", rec.key, exc)
                        state.mark_result(today, rec.key, "failed", video_url, error=str(exc))
                        state.save(cfg.state_path)
                        summary.failed.append((rec.key, str(exc)))
                        if cfg.messaging.save_screenshots_on_error:
                            _save_screenshot(page, cfg.logs_dir, f"error_{rec.key}", logger)

                    if idx < len(pending) - 1 and cfg.messaging.delay_between_recipients_seconds > 0:
                        time.sleep(cfg.messaging.delay_between_recipients_seconds)
    except ManualActionRequiredError as exc:
        logger.error("AKSI MANUAL DIPERLUKAN: %s", exc)
        summary.manual_action_required = str(exc)

    return summary
