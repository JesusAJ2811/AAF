"""
AAF - Orquestador de la automatización con Playwright.

Flujo:
1. Lanza Chromium (headless=False para debug).
2. Carga sesión Google si existe.
3. Navega al formulario.
4. Detecta plataforma:
   - Google Forms → gforms_clicker.fill_google_form()
   - Otro → standard_filler.fill_standard_form()
5. Maneja multipágina (botón Siguiente).
6. Si submit=True, hace click en Enviar.
7. Captura screenshot final.

Retorna: {success, log, screenshot_b64, final_url, pages_processed, error}
"""
import base64
import logging
import os
import platform

logger = logging.getLogger(__name__)


def execute_automation(form_url: str, mappings: list, submit: bool = False,
                       only_submit: bool = False, context: str = "",
                       headless: bool = False, keep_open: bool = True) -> dict:
    log = []
    page = None
    try:
        from playwright.sync_api import sync_playwright

        # Detectamos plataforma desde la URL para decidir antes de abrir
        # el navegador si necesitamos perfil persistente.
        platform_pre = _detect_platform(form_url)
        needs_google = (platform_pre == "google_forms")

        with sync_playwright() as p:
            from modules.google_auth import build_browser_launch_config
            cfg = build_browser_launch_config()
            stealth = cfg.pop("stealth_script", "")

            browser = None
            browser_ctx = None
            attached_cdp = False  # True si nos pegamos al Chrome del usuario

            if needs_google:
                # ── PRIMER INTENTO: pegarnos al navegador del usuario via CDP ──
                # Si ya hay un navegador corriendo con --remote-debugging-port=9222,
                # nos conectamos a esa instancia y abrimos una pestaña ahí.
                # Usa SU sesión real, SUS cookies.
                cdp_browser = _try_connect_cdp(p, log)

                # ── SEGUNDO INTENTO: lanzar AUTOMÁTICAMENTE el navegador
                # por defecto del usuario y conectarnos via CDP. Así NO tiene
                # que iniciar sesión cada vez: usa su
                # navegador con su perfil que YA tiene la sesión Google.
                if cdp_browser is None:
                    try:
                        from modules.default_browser import (
                            detect_default_browser, is_browser_running, launch_with_cdp,
                        )
                        default_info = detect_default_browser()
                        if (default_info.get("success")
                                and default_info.get("chromium_based")
                                and default_info.get("exe_exists")):
                            if is_browser_running(default_info):
                                log.append(f"⚠️ Tu navegador por defecto ({default_info['name']}) "
                                           "ya está abierto. AAF no puede agregar el flag CDP "
                                           "en caliente — cerralo y volvé a ejecutar.")
                            else:
                                log.append(f"🚀 Lanzo tu navegador por defecto: {default_info['name']}")
                                lr = launch_with_cdp(default_info)
                                if lr.get("success"):
                                    cdp_browser = _try_connect_cdp(p, log)
                                else:
                                    log.append(f"⚠️ Falló el lanzamiento: {lr.get('error')}")
                        else:
                            err = default_info.get("error") or "detector no reconoció navegador"
                            log.append(f"ℹ️ No puedo usar el navegador por defecto: {err}")
                    except Exception as e:
                        log.append(f"ℹ️ Auto-lanzar navegador falló: {e}")

                if cdp_browser is not None:
                    browser = cdp_browser
                    contexts = browser.contexts
                    browser_ctx = contexts[0] if contexts else browser.new_context()
                    attached_cdp = True
                    log.append("🔗 Pegado al navegador del usuario via CDP. Usando tu sesión real.")
                else:
                    # ── FALLBACK: lanzar el navegador del usuario como
                    # PROCESO INDEPENDIENTE con CDP y conectarse vía CDP.
                    # Esto es la clave: si AAF lanza el navegador como
                    # subprocess detached y se conecta por CDP (no como
                    # dueño con launch_persistent_context), entonces al
                    # terminar Python el navegador SOBREVIVE y la pestaña
                    # queda viva. Si keep_open=True, esto es la única forma
                    # que funciona.
                    log.append("🔄 Voy a lanzar tu navegador con CDP como proceso independiente...")

                    try:
                        from modules.default_browser import detect_default_browser, is_browser_running
                        di = detect_default_browser()
                    except Exception as e:
                        di = {"success": False, "error": str(e)}

                    if not (di.get("success") and di.get("chromium_based") and di.get("exe_exists")):
                        log.append(f"❌ No pude detectar un navegador Chromium válido: "
                                   f"{di.get('error') or di.get('name')}")
                        if keep_open:
                            return {
                                "success": False, "log": log,
                                "screenshot_b64": "", "final_url": form_url,
                                "pages_processed": 0,
                                "error": "Sin navegador Chromium detectado para usar con CDP.",
                            }
                        # keep_open=False: el último recurso es perfil propio
                        # con Chromium (pestaña se cierra al final)
                        log.append("⚠️ FALLBACK FINAL: Chromium propio (pestaña se cierra al terminar)")
                        browser_ctx = p.chromium.launch_persistent_context(**dict(
                            user_data_dir=cfg["user_data_dir"], headless=headless,
                            args=cfg["args"], ignore_default_args=cfg["ignore_default_args"],
                            viewport=cfg["viewport"], user_agent=cfg["user_agent"],
                            locale=cfg["locale"], timezone_id=cfg["timezone_id"],
                            slow_mo=200,
                        ))
                    else:
                        # Decidir qué user-data-dir usar:
                        #   - Si tu navegador NO está corriendo: usar TU perfil real
                        #     (tenés tu sesión Google y todo lo demás).
                        #   - Si está corriendo: usar un perfil PROPIO de AAF
                        #     (google_profile/). Como es user-data-dir distinto,
                        #     Chromium acepta lanzar otra instancia paralela.
                        #     La primera vez tenés que loguearte en Google en esa
                        #     ventana; queda guardado para siempre.
                        exe = di["exe"]
                        running = is_browser_running(di)
                        if running:
                            udd = cfg["user_data_dir"]
                            log.append(f"ℹ️ {di['name']} ya está abierto con TU perfil. "
                                       f"Lanzo OTRA instancia con perfil propio de AAF "
                                       f"para que convivan.")
                            log.append(f"   Perfil AAF: {udd}")
                            log.append("⚠️ Si es la PRIMERA vez, vas a tener que iniciar sesión "
                                       "Google en la ventana de AAF. Las próximas veces no.")
                        else:
                            udd = di.get("user_data_dir") or cfg["user_data_dir"]
                            log.append(f"✅ {di['name']} está cerrado — uso TU perfil real "
                                       f"(con tu sesión Google ya activa)")
                            log.append(f"   Perfil: {udd}")

                        log.append(f"🚀 Lanzo {di['name']} con CDP: {exe}")

                        import subprocess, socket, time as _time
                        cmd = [exe, "--remote-debugging-port=9222",
                               f"--user-data-dir={udd}",
                               "--no-first-run",
                               "--no-default-browser-check"]
                        try:
                            if platform.system() == "Windows":
                                DETACHED = 0x00000008 | 0x00000200
                                subprocess.Popen(
                                    cmd, creationflags=DETACHED,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL,
                                )
                            else:
                                subprocess.Popen(
                                    cmd, start_new_session=True,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL,
                                    stdin=subprocess.DEVNULL,
                                )
                        except Exception as e:
                            log.append(f"❌ Falló subprocess.Popen: {e}")
                            return {
                                "success": False, "log": log,
                                "screenshot_b64": "", "final_url": form_url,
                                "pages_processed": 0,
                                "error": f"No pude lanzar {di['name']}: {e}",
                            }

                        # Esperar puerto CDP (hasta 12s)
                        deadline = _time.time() + 12
                        ok = False
                        while _time.time() < deadline:
                            try:
                                s = socket.create_connection(("127.0.0.1", 9222), timeout=0.5)
                                s.close()
                                ok = True
                                break
                            except Exception:
                                _time.sleep(0.4)
                        if not ok:
                            log.append("❌ El navegador no abrió el puerto CDP en 12s")
                            return {
                                "success": False, "log": log,
                                "screenshot_b64": "", "final_url": form_url,
                                "pages_processed": 0,
                                "error": ("Timeout esperando CDP. Si tu navegador estaba ya "
                                          "abierto con el MISMO user-data-dir, el flag se ignora."),
                            }

                        # Conectarse via CDP — desde ahora el navegador es independiente
                        cdp_browser = _try_connect_cdp(p, log)
                        if cdp_browser is None:
                            return {
                                "success": False, "log": log,
                                "screenshot_b64": "", "final_url": form_url,
                                "pages_processed": 0,
                                "error": "Lancé el navegador pero no pude conectar via CDP",
                            }
                        browser = cdp_browser
                        contexts = browser.contexts
                        browser_ctx = contexts[0] if contexts else browser.new_context()
                        attached_cdp = True
                        log.append(f"🔗 Pegado a {di['name']} (proceso independiente). "
                                   "La pestaña va a SOBREVIVIR al terminar AAF.")

                    if stealth and browser_ctx is not None and not attached_cdp:
                        try:
                            browser_ctx.add_init_script(stealth)
                        except Exception:
                            pass
            else:
                # Formularios públicos (Typeform, MS Forms, HTML estándar):
                # browser efímero sin perfil — más liviano.
                browser = p.chromium.launch(
                    headless=headless,
                    args=["--no-sandbox", "--disable-setuid-sandbox"],
                    slow_mo=200,
                )
                browser_ctx = browser.new_context(
                    viewport={"width": 1280, "height": 900},
                    user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                "AppleWebKit/537.36 (KHTML, like Gecko) "
                                "Chrome/124.0.0.0 Safari/537.36"),
                )

            # Tomar/crear pestaña. En CDP nunca queremos tomar una pestaña
            # existente del usuario (sería caos): abrimos una nueva.
            if attached_cdp:
                page = browser_ctx.new_page()
            else:
                page = browser_ctx.pages[0] if browser_ctx.pages else browser_ctx.new_page()

            try:
                # ── PRE-LOGIN GOOGLE EN LA MISMA VENTANA ─────────────────
                # Antes de tocar el formulario, llevamos al usuario (o a la
                # sesión guardada en el perfil) a accounts.google.com. Eso:
                #   1. Permite a Chrome cargar cookies del perfil persistente.
                #   2. Si no hay sesión, el usuario la hace acá MISMO; ningún
                #      truco con storage_state ni cookies a disco.
                #   3. Cuando navegamos al form, la sesión está viva en el
                #      proceso → Google la reconoce → modal "Accede a tu
                #      cuenta" no aparece (o si aparece, click ACCEDER va
                #      sin pedir password).
                # En modo CDP no hace falta: el Chrome del usuario ya tiene
                # su sesión normal de Google.
                if needs_google and not attached_cdp:
                    ok = _ensure_google_session(page, browser_ctx, log, headless)
                    if not ok:
                        shot = base64.b64encode(page.screenshot(full_page=True)).decode()
                        return {
                            "success": False, "log": log,
                            "screenshot_b64": shot,
                            "final_url": page.url,
                            "pages_processed": 0,
                            "error": ("No se pudo iniciar sesión en Google. "
                                      "Ejecutá en modo NO-headless para iniciar sesión manualmente."),
                        }

                log.append(f"🌐 Navegando a: {form_url}")
                page.goto(form_url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(3500)

                # ── HANDLER DEL MODAL "Accede a tu cuenta para continuar" ──
                # Aunque ya hicimos pre-login, algunos forms muestran este
                # modal igual (recolectan email forzado). Click en ACCEDER y
                # como ya hay sesión activa, Google lo cierra sin más.
                _handle_signin_modal(page, log)
                page.wait_for_timeout(2000)

                # ── HANDLER DEL MODAL "Accede a tu cuenta para continuar" ──
                # Google Forms muestra ese modal cuando el form pide email o
                # restringe acceso. NO es un redirect — el modal está encima
                # del form. Hay que hacer click en ACCEDER; si las cookies
                # están bien, Google completa el flujo y vuelve al form.
                _handle_signin_modal(page, log)
                page.wait_for_timeout(2000)

                # ── RECOVERY: si pese al pre-login el form nos manda a
                # accounts.google.com (caso raro: SSO de organización), damos
                # 3 min al usuario para que termine en la MISMA ventana ────
                cur_url = page.url or ""
                if "accounts.google.com" in cur_url or "/ServiceLogin" in cur_url:
                    log.append(f"🚪 Form pide login adicional: {cur_url}")
                    if headless:
                        return {
                            "success": False, "log": log,
                            "screenshot_b64": base64.b64encode(page.screenshot(full_page=True)).decode(),
                            "final_url": cur_url,
                            "pages_processed": 0,
                            "error": "Form requiere login adicional. Corré en modo NO-headless.",
                        }
                    log.append("⏳ Completá el login en la ventana (hasta 3 min)...")
                    deadline = __import__("time").time() + 180
                    while __import__("time").time() < deadline:
                        page.wait_for_timeout(2500)
                        cu = page.url or ""
                        if "accounts.google.com" not in cu and "/ServiceLogin" not in cu:
                            log.append(f"✅ Login completado, volviendo a: {form_url}")
                            try:
                                page.goto(form_url, wait_until="domcontentloaded", timeout=30000)
                                page.wait_for_timeout(2500)
                                _handle_signin_modal(page, log)
                            except Exception as e:
                                log.append(f"⚠️ No pude volver al form: {e}")
                            break
                    else:
                        return {
                            "success": False, "log": log,
                            "screenshot_b64": base64.b64encode(page.screenshot(full_page=True)).decode(),
                            "final_url": page.url,
                            "pages_processed": 0,
                            "error": "Timeout esperando login manual",
                        }

                _scroll_full(page)
                page.wait_for_timeout(1000)

                form_platform = _detect_platform(form_url)
                log.append(f"🔍 Plataforma: {form_platform}")

                if only_submit:
                    log.append("⏩ Solo enviando formulario...")
                    log.append(_submit_form(page, form_platform))
                    page.wait_for_timeout(2000)
                    shot = base64.b64encode(page.screenshot(full_page=True)).decode()
                    return {
                        "success": True, "log": log,
                        "screenshot_b64": shot,
                        "final_url": page.url,
                        "pages_processed": 1, "error": None,
                    }

                # ── PIPELINE PRINCIPAL ────────────────────────────────────
                pages_done = 0
                total_filled = 0

                while True:
                    pages_done += 1
                    _scroll_full(page)
                    page.wait_for_timeout(800)
                    log.append(f"📸 Página {pages_done}...")

                    if form_platform == "google_forms":
                        from modules.gforms_clicker import fill_google_form
                        filled = fill_google_form(page, mappings, log)
                    else:
                        from modules.standard_filler import fill_standard_form
                        filled = fill_standard_form(page, mappings, log)

                    total_filled += filled
                    log.append(f"✅ Página {pages_done}: {filled} campos llenados")

                    # Detectar botón "Siguiente"
                    next_clicked = _click_next_if_exists(page, form_platform, log)
                    if not next_clicked:
                        break
                    page.wait_for_timeout(2500)

                    if pages_done > 15:
                        log.append("⚠️ Límite de páginas alcanzado")
                        break

                log.append(f"📋 Total: {total_filled} campos en {pages_done} página(s)")
                shot_filled = base64.b64encode(page.screenshot(full_page=True)).decode()

                if submit:
                    log.append(_submit_form(page, form_platform))
                    page.wait_for_timeout(3000)
                else:
                    log.append("✋ Formulario LLENADO pero NO enviado. Revisalo y enviá vos cuando estés listo.")

                shot_final = base64.b64encode(page.screenshot(full_page=True)).decode()
                log.append(f"🏁 URL final: {page.url}")

                if keep_open and attached_cdp:
                    log.append("🖥️ La pestaña queda abierta en TU navegador. Cerrala cuando termines.")

                return {
                    "success": True, "log": log,
                    "screenshot_b64": shot_final,
                    "screenshot_filled": shot_filled,
                    "final_url": page.url,
                    "pages_processed": pages_done,
                    "fields_filled": total_filled,
                    "error": None,
                }

            except Exception as e:
                logger.error(f"Error automatización: {e}", exc_info=True)
                log.append(f"❌ Error: {str(e)}")
                shot = ""
                try:
                    shot = base64.b64encode(page.screenshot()).decode()
                except Exception:
                    pass
                return {
                    "success": False, "log": log,
                    "screenshot_b64": shot,
                    "final_url": form_url,
                    "pages_processed": 0,
                    "error": str(e),
                }
            finally:
                try:
                    if keep_open and attached_cdp:
                        # No cerrar nada: la pestaña queda viva en el navegador
                        # del usuario. Solo desconectamos el WebSocket de
                        # Playwright (browser.close() en modo CDP solo desconecta,
                        # NO mata el Chrome; pero por las dudas, ni eso hacemos
                        # acá si keep_open=True; el GC de Python lo limpia).
                        pass
                    elif attached_cdp:
                        # Sin keep_open: cerrar la pestaña pero no el navegador
                        try:
                            if page is not None:
                                page.close()
                        except Exception:
                            pass
                        try:
                            if browser is not None:
                                browser.close()
                        except Exception:
                            pass
                    elif browser is not None:
                        # Modo no-CDP, browser efímero: cerrar todo
                        browser.close()
                    elif browser_ctx is not None:
                        # Modo perfil persistente sin CDP: cerrar
                        if keep_open:
                            log.append("⚠️ La pestaña se cierra porque AAF no pudo "
                                       "conectarse vía CDP (no se cumplieron las "
                                       "condiciones para mantenerla abierta).")
                        browser_ctx.close()
                except Exception:
                    pass

    except ImportError as e:
        return {
            "success": False, "log": [f"❌ {e}"],
            "screenshot_b64": "", "final_url": form_url,
            "pages_processed": 0, "error": str(e),
        }


# ══════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════

def _try_connect_cdp(p, log: list, port: int = 9222):
    """
    Si el usuario tiene Chrome abierto con --remote-debugging-port=9222,
    nos pegamos a ese Chrome via CDP (Chrome DevTools Protocol). Eso usa
    la sesión REAL del usuario: sus cookies de Google, sus extensiones,
    todo. No hace falta Chromium aparte.

    `p` es el objeto Playwright activo (lo que viene de `sync_playwright()`).
    Devuelve el objeto `browser` o None si no hay nadie escuchando en el
    puerto.
    """
    import socket
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=0.8)
        s.close()
    except Exception:
        return None  # nadie escucha → silencio, fallback al flujo normal

    try:
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
        log.append(f"🔗 Conectado a Chrome existente via CDP (puerto {port})")
        return browser
    except Exception as e:
        log.append(f"⚠️ Chrome escuchaba en {port} pero no pude pegarme: {e}")
        return None


def _ensure_google_session(page, browser_ctx, log: list, headless: bool) -> bool:
    """
    Pre-login Google EN LA MISMA VENTANA que después abre el formulario.

    Va a accounts.google.com:
      - Si el perfil persistente ya tiene sesión, Chrome la levanta sola
        y la URL final es myaccount.google.com (o nos quedamos en
        accounts.google.com con avatar visible).
      - Si NO hay sesión:
          * headless=False → 5 min para que el usuario haga login a mano
            en la misma ventana. Cuando termina, las cookies están vivas
            en el proceso y el formulario las va a reconocer.
          * headless=True → fallamos con mensaje claro (sin UI no se
            puede pedir login).

    Devuelve True si quedó logueado.
    """
    log.append("🔐 Verificando sesión Google...")
    try:
        page.goto("https://accounts.google.com/",
                  wait_until="domcontentloaded", timeout=20000)
    except Exception as e:
        log.append(f"⚠️ No pude ir a accounts.google.com: {e}")
        return False

    page.wait_for_timeout(2500)

    if _is_google_logged_in(page, browser_ctx):
        try:
            cookies = browser_ctx.cookies("https://docs.google.com")
            log.append(f"✅ Sesión Google activa ({len(cookies)} cookies en docs.google.com)")
        except Exception:
            log.append("✅ Sesión Google activa")
        return True

    # No hay sesión
    if headless:
        log.append("❌ Sin sesión Google y modo headless: no puedo pedir login")
        return False

    log.append("⏳ Iniciá sesión en la ventana (tenés hasta 5 min)...")
    deadline = __import__("time").time() + 300
    while __import__("time").time() < deadline:
        page.wait_for_timeout(3000)
        try:
            if _is_google_logged_in(page, browser_ctx):
                log.append("✅ Sesión iniciada — paso al formulario")
                # Marcamos el flag de sesión activa
                try:
                    from modules.google_auth import AUTH_FLAG_PATH
                    import json, time as _t
                    with open(AUTH_FLAG_PATH, "w", encoding="utf-8") as f:
                        json.dump({"authenticated": True, "email": "",
                                   "ts": int(_t.time())}, f)
                except Exception:
                    pass
                return True
            if not browser_ctx.pages:
                log.append("❌ Ventana cerrada por el usuario")
                return False
        except Exception:
            pass

    log.append("❌ Timeout esperando login Google")
    return False


def _is_google_logged_in(page, browser_ctx) -> bool:
    """Detecta sesión Google por URL + cookies."""
    cur = ""
    try:
        cur = page.url or ""
    except Exception:
        pass

    # Señal fuerte: estamos en myaccount o mail.google
    if any(s in cur for s in ("myaccount.google.com", "mail.google.com")):
        return True

    # Señal por cookies de sesión (las que Google usa para identificar al usuario)
    try:
        cookies = browser_ctx.cookies(["https://accounts.google.com",
                                       "https://docs.google.com"])
        names = {c.get("name") for c in cookies}
        if names & {"SID", "SAPISID", "__Secure-1PSID", "__Secure-3PSID"}:
            # Pero si estamos parados en /signin* la cookie puede ser stale
            if "/signin" not in cur and "/ServiceLogin" not in cur:
                return True
    except Exception:
        pass

    # Señal por DOM: avatar visible
    try:
        avatar = page.query_selector("a[aria-label*='Google'], [aria-label*='cuenta de Google'], img[alt*='@']")
        if avatar and avatar.is_visible():
            return True
    except Exception:
        pass
    return False


def _handle_signin_modal(page, log: list) -> bool:
    """
    Detecta el modal de Google Forms 'Accede a tu cuenta para continuar' y
    hace click en el botón ACCEDER. Si las cookies están bien, Google
    completa el flujo OAuth y vuelve al formulario logueado.

    Aparece cuando el form:
      - Recolecta correos electrónicos.
      - Restringe respuestas a la organización.
      - Está marcado como "Solo usuarios autenticados".
    Devuelve True si encontró y procesó el modal.
    """
    # Textos del modal en distintos idiomas
    modal_texts = [
        "Accede a tu cuenta",
        "Para completar este formulario",
        "Sign in to continue",
        "Sign in to Google",
        "Inicia sesión",
        "Você precisa fazer login",
    ]
    found_modal = False
    for needle in modal_texts:
        try:
            el = page.query_selector(f"text={needle}")
            if el and el.is_visible():
                found_modal = True
                break
        except Exception:
            continue

    if not found_modal:
        return False

    log.append("🔓 Modal 'Accede a tu cuenta' detectado")

    # Botones a probar (orden = preferencia)
    button_texts = [
        "ACCEDER", "Acceder",
        "SIGN IN", "Sign in",
        "INICIAR SESIÓN", "Iniciar sesión",
        "Continuar", "CONTINUE",
    ]
    for btn_text in button_texts:
        for sel in (
            f"[role='button']:has-text('{btn_text}')",
            f"button:has-text('{btn_text}')",
            f"a:has-text('{btn_text}')",
        ):
            try:
                btn = page.query_selector(sel)
                if btn and btn.is_visible():
                    btn.scroll_into_view_if_needed()
                    page.wait_for_timeout(300)
                    btn.click()
                    log.append(f"➡️ Click en '{btn_text}'")
                    page.wait_for_timeout(4000)
                    # ¿Modal sigue ahí o se cerró?
                    try:
                        still = page.query_selector("text=Accede a tu cuenta")
                        if not still or not still.is_visible():
                            log.append("✅ Modal cerrado, sesión aplicada")
                            return True
                    except Exception:
                        pass
                    return True
            except Exception:
                continue
    log.append("⚠️ Modal detectado pero no encontré botón ACCEDER")
    return False


def _detect_platform(url: str) -> str:
    if "docs.google.com/forms" in url:
        return "google_forms"
    if "typeform.com" in url:
        return "typeform"
    if "forms.office.com" in url or "microsoft.com/forms" in url:
        return "microsoft_forms"
    if "jotform.com" in url:
        return "jotform"
    return "standard"


def _scroll_full(page):
    try:
        page.evaluate("""async () => {
            await new Promise(r => {
                let h = 0;
                const t = setInterval(() => {
                    window.scrollBy(0, 400);
                    h += 400;
                    if (h >= document.body.scrollHeight) {
                        clearInterval(t);
                        window.scrollTo(0, 0);
                        r();
                    }
                }, 80);
            });
        }""")
    except Exception:
        pass


def _click_next_if_exists(page, platform: str, log: list) -> bool:
    """Click 'Siguiente' si existe. Returns True si avanzó."""
    selectors_text = ["Siguiente", "Next", "Continuar", "Continue", "Avanzar"]

    for txt in selectors_text:
        try:
            # role=button con texto
            btn = page.query_selector(f"[role=button]:has-text('{txt}')")
            if btn and btn.is_visible() and not btn.is_disabled():
                # No confundir con Submit / Enviar
                btn_text = (btn.inner_text() or "").lower()
                if any(s in btn_text for s in ["enviar", "submit", "guardar", "save"]):
                    continue
                btn.scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                btn.click()
                log.append(f"➡️ Click '{txt}'")
                return True
        except Exception:
            pass
        try:
            btn = page.query_selector(f"button:has-text('{txt}')")
            if btn and btn.is_visible() and not btn.is_disabled():
                btn_text = (btn.inner_text() or "").lower()
                if any(s in btn_text for s in ["enviar", "submit"]):
                    continue
                btn.scroll_into_view_if_needed()
                page.wait_for_timeout(300)
                btn.click()
                log.append(f"➡️ Click '{txt}'")
                return True
        except Exception:
            pass

    return False


def _submit_form(page, platform: str) -> str:
    """Busca y hace click en el botón Enviar/Submit."""
    sel_list = [
        "[role=button]:has-text('Enviar')",
        "[role=button]:has-text('Submit')",
        "button:has-text('Enviar')",
        "button:has-text('Submit')",
        "button:has-text('Guardar')",
        "button[type=submit]",
        "input[type=submit]",
    ]
    for sel in sel_list:
        try:
            btn = page.query_selector(sel)
            if btn and btn.is_visible() and not btn.is_disabled():
                btn.scroll_into_view_if_needed()
                page.wait_for_timeout(400)
                btn.click()
                page.wait_for_timeout(3000)
                return "🚀 Formulario enviado"
        except Exception:
            continue
    # Último intento: submit() del form
    try:
        ok = page.evaluate("() => { const f = document.querySelector('form'); if (f) { f.submit(); return true; } return false; }")
        if ok:
            return "🚀 Enviado vía JS"
    except Exception as e:
        return f"⚠️ No se encontró botón de envío: {str(e)[:60]}"
    return "⚠️ Sin botón de envío"
