"""
AAF - Manejo de sesión Google con PERFIL PERSISTENTE.

Por qué cambiamos el enfoque:
  - Google bloquea el flujo email/password en navegadores con flags de
    automation (navigator.webdriver, --enable-automation). Muestra:
    "Este navegador o app puede no ser seguro."
  - storage_state (lo que usábamos antes) solo guarda cookies/localStorage;
    Google rota tokens y a las pocas horas pide login otra vez.

Solución:
  - launch_persistent_context con un user_data_dir DEDICADO de AAF.
    Persiste TODO el perfil de Chrome: cookies, history, fingerprint, indexedDB.
  - Anti-detección básica: --disable-blink-features=AutomationControlled +
    init_script que pone navigator.webdriver=undefined.
  - El usuario hace login MANUALMENTE en la ventana (incluyendo 2FA). No
    auto-llenamos password porque eso es lo que Google bloquea.
  - Se marca como autenticado con un archivo flag y cuando hace falta abrir
    el formulario, automation.py REUTILIZA el mismo user_data_dir.

API:
  - is_authenticated() -> bool
  - google_login_interactive(email_hint='') -> dict
  - get_user_data_dir() -> str   (lo usa automation.py)
  - clear_session() -> bool
  - build_browser_launch_config() -> dict
"""
import json
import logging
import os
import shutil
import time

logger = logging.getLogger(__name__)

_BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
USER_DATA_DIR = os.path.join(_BASE_DIR, "google_profile")
AUTH_FLAG_PATH = os.path.join(_BASE_DIR, "google_session.json")

# Script anti-detección: oculta navigator.webdriver y limpia signals
# que Google usa para detectar automation.
_STEALTH_SCRIPT = """
Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
Object.defineProperty(navigator, 'languages', {get: () => ['es-MX', 'es', 'en-US', 'en']});
window.chrome = window.chrome || { runtime: {} };
"""

_LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-sandbox",
    "--disable-setuid-sandbox",
    "--disable-dev-shm-usage",
    "--no-default-browser-check",
    "--no-first-run",
]


def is_authenticated() -> bool:
    """True si ya hicimos login al menos una vez en este perfil."""
    return os.path.exists(AUTH_FLAG_PATH) and os.path.isdir(USER_DATA_DIR)


def get_user_data_dir() -> str:
    """Lo usa automation.py para reutilizar el mismo perfil."""
    os.makedirs(USER_DATA_DIR, exist_ok=True)
    return USER_DATA_DIR


def google_login_interactive(email_hint: str = "", password: str = "") -> dict:
    """
    Abre una ventana real de Chrome con perfil persistente y deja que el
    usuario haga login manualmente. Detecta el éxito por la URL y guarda
    un flag para marcar la sesión como activa.

    `password` se acepta para compatibilidad con la API vieja pero se IGNORA
    (Google bloquea el auto-fill desde automation).
    """
    if password:
        logger.info("Password recibido pero se ignora: Google bloquea auto-fill.")

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"success": False, "error": "Playwright no instalado"}

    os.makedirs(USER_DATA_DIR, exist_ok=True)

    try:
        with sync_playwright() as p:
            launch_kwargs = dict(
                user_data_dir=USER_DATA_DIR,
                headless=False,
                args=_LAUNCH_ARGS,
                viewport={"width": 1280, "height": 900},
                user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/124.0.0.0 Safari/537.36"),
                locale="es-MX",
                timezone_id="America/Mexico_City",
                ignore_default_args=["--enable-automation"],
            )

            # Intenta Chrome real primero (mejor fingerprint),
            # cae a Chromium si no está instalado.
            context = None
            try:
                context = p.chromium.launch_persistent_context(
                    channel="chrome", **launch_kwargs
                )
                logger.info("Auth: usando Chrome real (channel='chrome')")
            except Exception as e:
                logger.info(f"Chrome real no disponible ({e}), uso Chromium")
                context = p.chromium.launch_persistent_context(**launch_kwargs)

            try:
                context.add_init_script(_STEALTH_SCRIPT)
            except Exception:
                pass

            page = context.pages[0] if context.pages else context.new_page()

            target = "https://accounts.google.com/"
            if email_hint:
                target = (
                    "https://accounts.google.com/signin/v2/identifier"
                    f"?continue=https://myaccount.google.com&Email={email_hint}"
                )

            try:
                page.goto(target, wait_until="domcontentloaded", timeout=30000)
            except Exception as e:
                logger.warning(f"goto inicial: {e}")

            logger.info("Esperando login manual del usuario (máx 5 min)...")
            logged_in = False
            user_email = ""
            deadline = time.time() + 300  # 5 min

            while time.time() < deadline:
                try:
                    cur = page.url or ""
                except Exception:
                    cur = ""

                if any(s in cur for s in (
                    "myaccount.google.com",
                    "mail.google.com",
                    "/u/0/",
                )):
                    logged_in = True
                    break

                try:
                    cookies = context.cookies("https://accounts.google.com")
                    if any(c.get("name") in ("SID", "SAPISID", "__Secure-1PSID")
                           for c in cookies):
                        logged_in = True
                        break
                except Exception:
                    pass

                try:
                    page.wait_for_timeout(2000)
                except Exception:
                    break
                if not context.pages:
                    break

            if logged_in:
                user_email = _read_user_email(context) or email_hint or ""

                # CRÍTICO: visitar docs.google.com para que las cookies de
                # ese dominio se seteen y persistan en el perfil. Sin esto,
                # cuando automation.py abra el formulario, Google va a pedir
                # login otra vez.
                try:
                    p2 = context.new_page()
                    p2.goto("https://docs.google.com/", wait_until="domcontentloaded", timeout=15000)
                    p2.wait_for_timeout(2500)
                    p2.close()
                except Exception as e:
                    logger.warning(f"No pude calentar cookies de docs.google.com: {e}")

                # Dejá que Chrome flushee cookies a disco antes de cerrar
                try:
                    page.wait_for_timeout(2500)
                except Exception:
                    pass

                with open(AUTH_FLAG_PATH, "w", encoding="utf-8") as f:
                    json.dump({
                        "authenticated": True,
                        "email": user_email,
                        "ts": int(time.time()),
                    }, f)
                logger.info(f"Sesión Google guardada: {user_email or 'sin email'}")

            try:
                context.close()
            except Exception:
                pass

            if logged_in:
                return {
                    "success": True,
                    "user": {"email": user_email or "desconocido"},
                    "message": (f"Sesión guardada para {user_email}"
                                if user_email else "Sesión guardada"),
                }
            return {"success": False, "error": "No se detectó login (timeout o ventana cerrada)"}

    except Exception as e:
        logger.error(f"Error google_login_interactive: {e}", exc_info=True)
        return {"success": False, "error": str(e)}


def _read_user_email(context) -> str:
    """Intenta obtener el email del usuario logueado."""
    try:
        page = context.new_page()
        page.goto("https://myaccount.google.com/email", timeout=15000)
        page.wait_for_timeout(1500)
        email_el = page.query_selector("[data-email], [aria-label*='@']")
        email = ""
        if email_el:
            email = (email_el.get_attribute("data-email")
                     or email_el.get_attribute("aria-label") or "")
        if not email:
            import re
            body = page.content() or ""
            m = re.search(r"[\w\.-]+@[\w\.-]+\.\w+", body)
            if m:
                email = m.group(0)
        try:
            page.close()
        except Exception:
            pass
        return (email or "").strip()
    except Exception:
        return ""


def clear_session() -> bool:
    """Borra perfil y flag. La próxima vez tendrá que volver a loguearse."""
    ok = False
    if os.path.exists(AUTH_FLAG_PATH):
        try:
            os.remove(AUTH_FLAG_PATH)
            ok = True
        except Exception as e:
            logger.warning(f"No pude borrar flag: {e}")
    if os.path.isdir(USER_DATA_DIR):
        try:
            shutil.rmtree(USER_DATA_DIR, ignore_errors=True)
            ok = True
        except Exception as e:
            logger.warning(f"No pude borrar perfil: {e}")
    return ok


# ── Compatibilidad con código viejo que importaba AUTH_STATE_PATH ─────────
AUTH_STATE_PATH = AUTH_FLAG_PATH


def build_browser_launch_config() -> dict:
    """
    Config para launch_persistent_context que comparten
    automation.py y form_analyzer.py cuando hay sesión Google.
    """
    return {
        "user_data_dir": get_user_data_dir(),
        "args": list(_LAUNCH_ARGS),
        "ignore_default_args": ["--enable-automation"],
        "viewport": {"width": 1280, "height": 900},
        "user_agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                       "Chrome/124.0.0.0 Safari/537.36"),
        "locale": "es-MX",
        "timezone_id": "America/Mexico_City",
        "stealth_script": _STEALTH_SCRIPT,
    }
