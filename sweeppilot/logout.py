"""Sign-out — membuang seluruh session yang tersimpan di mesin ini.

"Logout" di SweepPilot punya dua tahap:

1. **Sign-out server-side (best-effort)** — buka site dengan profile
   tersimpan lalu klik tombol *Log Out* milik site sendiri, supaya
   token JWT dicabut di server (bukan sekadar dilupakan lokal).
   Kalau tombolnya tidak ditemukan, tahap ini dilewati dengan jujur
   dilaporkan — logout lokal tetap berjalan.
2. **Wipe lokal** — hapus ``session.vault.json`` dan seluruh dir
   ``profile/``. Keduanya WAJIB hilang bersamaan: profile adalah
   carrier utama session (menghapus vault saja tidak mengeluarkan
   akun), sedangkan vault bisa me-restore session di mesin lain.

``.env`` TIDAK pernah disentuh — kredensial tetap ada supaya flight
berikutnya bisa login otomatis lagi. Flight berikutnya setelah logout:
boarding jatuh ke lapisan 3 (credential login dari ``.env``), ±20–60 s
lebih lama dari biasanya, lalu session baru tersimpan kembali.

Guard: kalau profile sedang dipakai (flight lain berjalan / browser
Chromium masih hidup), wipe dibatalkan dengan exit code 10 —
menghapus profile yang sedang terbuka korup dan bisa merusak run lain.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
from pathlib import Path

from sweeppilot import boarding
from sweeppilot.config import BotConfig
from sweeppilot.flightlog import setup_logging

log = logging.getLogger("sweeppilot.logout")

#: Exit code ketika profile terkunci oleh proses lain.
EXIT_PROFILE_BUSY = 10

#: Teks tombol sign-out yang dikenal di header site (case-insensitive
#: via regex).
_LOGOUT_LABELS = ("Log Out", "Logout", "Log out", "Sign Out", "Sign out")


def _account_from_vault(vault_path: Path) -> str | None:
    """Baca username/email akun dari vault — untuk ditampilkan sebelum wipe.

    Tidak pernah mencetak atau menyimpan isi token.
    """
    try:
        data = json.loads(vault_path.read_text(encoding="utf-8"))
        state = json.loads(
            data["localStorage"]["auth-storage"]).get("state", {})
        user = state.get("user") or {}
        name = user.get("username") or user.get("email")
        if name and user.get("email") and user["email"] != name:
            name = f"{name} ({user['email']})"
        return name
    except Exception:
        return None


# ---------------------------------------------------------- server sign-out
def _click_logout(page) -> bool:
    """Cari dan klik kontrol Log Out milik site; True jika berhasil diklik."""
    import re

    pattern = re.compile("|".join(map(re.escape, _LOGOUT_LABELS)), re.I)
    for role in ("menuitem", "button"):
        try:
            item = page.get_by_role(role, name=pattern)
            if item.count() > 0:
                item.first.click(timeout=4000)
                return True
        except Exception:
            continue

    # Kemungkinan tombolnya bersembunyi di dropdown profil — buka dulu.
    try:
        profile_link = page.locator("header a[href^='/users/']")
        if profile_link.count() > 0:
            profile_link.first.click(timeout=4000)
            page.wait_for_timeout(1200)
            for role in ("menuitem", "button"):
                item = page.get_by_role(role, name=pattern)
                if item.count() > 0:
                    item.first.click(timeout=4000)
                    return True
    except Exception as exc:
        log.debug("profile-menu probe failed: %s", exc)
    return False


def _server_signout(cfg: BotConfig, profile_dir: Path) -> bool | None:
    """Coba sign-out via UI site dengan profile yang masih ada.

    Returns:
        True  — tombol diklik dan auth-storage hilang (token dicabut server).
        False — dicoba tapi tidak terkonfirmasi (tombol tak ditemukan dsb.).
        None  — dilewati (tidak ada profile / tidak ada session tersimpan).
    """
    if not profile_dir.is_dir():
        return None
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        log.warning("playwright belum terpasang — lompat ke wipe lokal")
        return None

    try:
        with sync_playwright() as p:
            context = p.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=True,
                locale=cfg.locale,
                viewport={"width": cfg.viewport_width,
                          "height": cfg.viewport_height},
            )
            try:
                page = (context.pages[0] if context.pages
                        else context.new_page())
                page.goto(cfg.game_url, wait_until="domcontentloaded",
                          timeout=45000)
                page.wait_for_timeout(2500)
                if not boarding.has_auth_storage(page):
                    log.info("profile tidak menyimpan login — "
                             "tidak ada yang perlu dicabut server-side")
                    return None
                if not _click_logout(page):
                    log.info("tombol Log Out site tidak ditemukan — "
                             "logout lokal saja (token berakhir sendiri "
                             "saat expired)")
                    return False
                # tunggu site membersihkan auth-storage miliknya
                for _ in range(10):
                    page.wait_for_timeout(1000)
                    if not boarding.has_auth_storage(page):
                        log.info("sign-out server-side diterima site")
                        return True
                log.warning("klik Log Out terkirim, session belum "
                            "terkonfirmasi hilang")
                return False
            finally:
                context.close()
    except Exception as exc:
        msg = str(exc)
        if "ProcessSingleton" in msg or "already running" in msg.lower() \
                or "Target closed" in msg:
            raise RuntimeError(
                "profile sedang dipakai proses lain — matikan flight/"
                "browser yang memakai profile/ lalu ulangi --logout"
            ) from exc
        log.warning("sign-out server-side gagal (%s) — lanjut wipe lokal",
                    exc.splitlines()[0] if exc else exc)
        return False


# ---------------------------------------------------------------- wipe
def _force_rmtree(path: Path) -> None:
    """rmtree yang ikut membuka atribut read-only (kebiasaan Windows)."""

    def _onerror(func, target, exc_info):
        try:
            os.chmod(target, os.stat(target).st_mode | os.S_IWRITE)
            func(target)
        except Exception:
            raise

    shutil.rmtree(path, onerror=_onerror)


def _wipe_profile(profile_dir: Path) -> None:
    """Hapus profile/ dengan guard kunci: rename dulu, baru rmtree.

    ``os.rename`` di Windows gagal kalau ada handle terbuka di dalam dir
    (Chromium sedang berjalan) — jadi rename adalah detektor "profile
    sedang dipakai" yang atomik sebelum kita menghapus apa pun.
    """
    staging = profile_dir.with_name(profile_dir.name + ".wipe")
    if staging.exists():
        _force_rmtree(staging)
    try:
        os.rename(profile_dir, staging)
    except PermissionError as exc:
        raise RuntimeError(
            "profile/ sedang terkunci (flight lain berjalan?) — logout "
            "dibatalkan demi keamanan; ulangi setelah flight selesai"
        ) from exc
    try:
        _force_rmtree(staging)
    except Exception:
        # gagal menghapus total? kembalikan nama supaya tetap usable
        try:
            os.rename(staging, profile_dir)
        except OSError:
            pass
        raise


# ------------------------------------------------------------------ main
def run_logout(cfg: BotConfig, root: Path | None = None) -> int:
    """Jalankan seluruh proses sign-out; mengembalikan exit code."""
    root = root or Path(__file__).resolve().parent.parent
    vault_path = root / cfg.vault_path
    profile_dir = root / cfg.profile_dir

    setup_logging(cfg.console_log, None)
    log.info("deplaning — sign-out SweepPilot")

    if not vault_path.exists() and not profile_dir.exists():
        log.info("tidak ada session tersimpan — sudah logout")
        return 0

    account = _account_from_vault(vault_path)
    if account:
        log.info("akun tersimpan: %s", account)

    # 1) cabut token di server via UI site (best-effort)
    try:
        _server_signout(cfg, profile_dir)
    except RuntimeError as exc:
        log.error("%s", exc)
        return EXIT_PROFILE_BUSY

    # 2) vault dulu — kalau tahap profile gagal setelah ini, session
    #    tetap mati (profile tanpa vault hanya hidup selama tokennya
    #    belum expired, dan restore lintas mesin sudah tidak bisa).
    if vault_path.exists():
        vault_path.unlink()
        log.info("vault dihapus (%s)", vault_path.name)

    # 3) lalu profile — carrier utama session
    if profile_dir.exists():
        _wipe_profile(profile_dir)
        log.info("profile dihapus (%s/)", profile_dir.name)

    log.info("SIGN-OUT COMPLETE | login berikutnya otomatis dari .env "
             "(±20–60 s ekstra boarding)")
    return 0
