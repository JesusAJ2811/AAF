"""
AAF - Analizador de formularios.

Estrategias en orden:
  1. Si la URL es docs.google.com/forms → extractor especializado de Google Forms
  2. Cualquier otra URL → extractor HTML estándar
  3. Brute-force (último recurso): roles ARIA y contenteditable

Solo cae a OCR si TODAS las anteriores devolvieron menos de 2 campos.
"""
import base64
import logging

logger = logging.getLogger(__name__)


def analyze_form(url: str) -> dict:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            # ¿Hay sesión Google? -> usar perfil persistente; si no, modo headless normal
            use_persistent = False
            try:
                from modules.google_auth import is_authenticated, build_browser_launch_config
                if is_authenticated():
                    use_persistent = True
            except Exception:
                pass

            browser = None
            context = None

            if use_persistent:
                cfg = build_browser_launch_config()
                stealth = cfg.pop("stealth_script", "")
                launch_kwargs = dict(
                    user_data_dir=cfg["user_data_dir"],
                    headless=True,  # análisis siempre headless
                    args=cfg["args"],
                    ignore_default_args=cfg["ignore_default_args"],
                    viewport=cfg["viewport"],
                    user_agent=cfg["user_agent"],
                    locale=cfg["locale"],
                    timezone_id=cfg["timezone_id"],
                )
                try:
                    context = p.chromium.launch_persistent_context(
                        channel="chrome", **launch_kwargs
                    )
                except Exception:
                    context = p.chromium.launch_persistent_context(**launch_kwargs)
                if stealth:
                    try:
                        context.add_init_script(stealth)
                    except Exception:
                        pass
            else:
                browser = p.chromium.launch(
                    headless=True,
                    args=["--no-sandbox", "--disable-dev-shm-usage"],
                )
                context = browser.new_context(
                    viewport={"width": 1280, "height": 900},
                    user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                "AppleWebKit/537.36 (KHTML, like Gecko) "
                                "Chrome/124.0.0.0 Safari/537.36"),
                )

            page = context.pages[0] if context.pages else context.new_page()

            try:
                page.goto(url, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(3500)
                _scroll_full_page(page)
                page.wait_for_timeout(1500)

                screenshot_b64 = base64.b64encode(page.screenshot(full_page=True)).decode()
                title = page.title()

                fields = _extract_all_fields(page, url)

                # OCR solo como último recurso
                if len(fields) < 2:
                    logger.info(f"HTML detectó {len(fields)} campos — intentando OCR...")
                    try:
                        from modules.ocr_form_detector import detect_form_by_ocr
                        ocr_result = detect_form_by_ocr(page)
                        if ocr_result.get("success") and len(ocr_result.get("fields", [])) > len(fields):
                            fields = _ocr_fields_to_standard(ocr_result["fields"])
                            logger.info(f"OCR detectó {len(fields)} campos")
                    except Exception as e:
                        logger.warning(f"OCR no disponible: {e}")

                pagination = _detect_pagination(page)
                has_captcha = _detect_captcha(page)

                logger.info(f"Total campos: {len(fields)} | {title}")

                return {
                    "success": True, "url": page.url, "title": title,
                    "fields": fields, "pagination": pagination,
                    "has_captcha": has_captcha, "screenshot_b64": screenshot_b64,
                    "field_count": len(fields), "error": None,
                }

            except Exception as e:
                logger.error(f"Error analyze_form: {e}", exc_info=True)
                return {"success": False, "url": url, "fields": [], "pagination": {},
                        "has_captcha": False, "screenshot_b64": "", "field_count": 0,
                        "title": "", "error": str(e)}
            finally:
                try:
                    if browser is not None:
                        browser.close()
                    elif context is not None:
                        context.close()
                except Exception:
                    pass

    except ImportError:
        return {"success": False, "url": url, "fields": [], "pagination": {},
                "has_captcha": False, "screenshot_b64": "", "field_count": 0,
                "title": "", "error": "Playwright no instalado"}


# ══════════════════════════════════════════════════════════════════════════
# EXTRACTORES
# ══════════════════════════════════════════════════════════════════════════

def _extract_all_fields(page, url: str) -> list:
    """Decide qué extractor usar según la URL."""
    is_gforms = "docs.google.com/forms" in url or "docs.google.com/forms" in (page.url or "")
    if is_gforms:
        fields = _google_forms_extractor(page)
        if fields:
            logger.info(f"Google Forms: {len(fields)} campos")
            return fields

    # HTML estándar (Facebook, Crunchyroll, etc.)
    fields = _standard_html_extractor(page)
    if len(fields) >= 1:
        logger.info(f"HTML estándar: {len(fields)} campos")
        return fields

    # Brute force como último recurso (antes de OCR)
    fields = _brute_force_extractor(page)
    logger.info(f"Brute force: {len(fields)} campos")
    return fields


def _google_forms_extractor(page) -> list:
    """
    Extractor de Google Forms.
    El texto de cada opción está en label.innerText (NO en aria-label ni data-value).
    Guarda global_index = posición en document.querySelectorAll('[role=radio]').
    """
    return page.evaluate(r"""
    () => {
        const fields = [];
        let idx = 0;

        // Contenedores de preguntas
        let containers = Array.from(document.querySelectorAll('[data-params]'));

        // Fallback 1: jsmodel
        if (containers.length === 0) {
            containers = Array.from(document.querySelectorAll('[jsmodel]'));
        }

        // Fallback 2: agrupar por padre común de [role=radio]
        if (containers.length === 0) {
            const groups = new Map();
            document.querySelectorAll('[role=radio]').forEach(r => {
                let p = r.parentElement;
                for (let i = 0; i < 8; i++) {
                    if (!p) break;
                    if (p.querySelectorAll('[role=radio]').length >= 2
                        && p.querySelectorAll('[role=heading]').length >= 1) {
                        groups.set(p, true);
                        break;
                    }
                    p = p.parentElement;
                }
            });
            containers = Array.from(groups.keys());
        }

        const allRadios = Array.from(document.querySelectorAll('[role=radio]'));
        const allChecks = Array.from(document.querySelectorAll('[role=checkbox]'));
        const allTextInputs = Array.from(document.querySelectorAll(
            'input[type=text], input[type=email], input[type=number], input[type=tel], textarea, input:not([type])'
        ));

        const processed = new Set();

        containers.forEach(container => {
            const key = container.outerHTML.substring(0, 60);
            if (processed.has(key)) return;
            processed.add(key);

            // ── Texto de la pregunta ────────────────────────────────────────
            const HEADING_SELECTORS = [
                '[role="heading"]',
                '.M7eMe', '.z12JJ', '.oEBO1c',
                '.freebirdFormviewerViewItemsItemItemTitle',
                'h1', 'h2', 'h3', 'h4',
                'legend',
            ];
            let questionText = '';
            for (const sel of HEADING_SELECTORS) {
                const el = container.querySelector(sel);
                if (el && (el.innerText || '').trim().length > 1) {
                    questionText = el.innerText.trim().split('\n')[0].trim();
                    break;
                }
            }
            if (!questionText || questionText.length < 2) return;

            // ── RADIO BUTTONS ──────────────────────────────────────────────
            const radios = container.querySelectorAll('[role=radio]');
            if (radios.length > 0) {
                const options = [];
                const seen = new Set();
                radios.forEach((r, i) => {
                    // Primero label.innerText (lo más confiable)
                    let optText = '';
                    const lbl = r.closest('label');
                    if (lbl) {
                        optText = lbl.innerText.trim().split('\n')[0].trim();
                    }
                    // Fallback: aria-label / data-value
                    if (!optText) {
                        optText = r.getAttribute('aria-label')
                            || r.getAttribute('data-value')
                            || r.value || '';
                    }
                    if (!optText) optText = 'Opción ' + (i + 1);
                    if (seen.has(optText)) return;
                    seen.add(optText);
                    options.push({
                        value: optText,
                        text: optText,
                        index: i,
                        global_index: allRadios.indexOf(r),
                    });
                });

                if (options.length > 0) {
                    fields.push({
                        tag: 'div', type: 'radio',
                        id: 'gf_radio_' + idx,
                        name: 'question_' + idx,
                        label: questionText,
                        placeholder: '', required: false,
                        value: '', options,
                        selector: '[role=radio]',
                        visible: true, is_google_form: true,
                        container_index: idx,
                    });
                    idx++;
                    return;
                }
            }

            // ── CHECKBOXES ─────────────────────────────────────────────────
            const checks = container.querySelectorAll('[role=checkbox]');
            if (checks.length > 0) {
                const options = [];
                checks.forEach((c, i) => {
                    let optText = '';
                    const lbl = c.closest('label');
                    if (lbl) optText = lbl.innerText.trim().split('\n')[0].trim();
                    if (!optText) {
                        optText = c.getAttribute('aria-label') || c.value || ('Opción ' + (i + 1));
                    }
                    options.push({
                        value: optText,
                        text: optText,
                        index: i,
                        global_index: allChecks.indexOf(c),
                    });
                });
                fields.push({
                    tag: 'div', type: 'checkbox_group',
                    id: 'gf_check_' + idx, name: 'question_' + idx,
                    label: questionText, placeholder: '', required: false,
                    value: '', options,
                    selector: '[role=checkbox]',
                    visible: true, is_google_form: true,
                    container_index: idx,
                });
                idx++;
                return;
            }

            // ── INPUTS DE TEXTO ────────────────────────────────────────────
            const inputs = container.querySelectorAll(
                'input[type=text], input[type=email], input[type=number],'
                + 'input[type=tel], input[type=date], textarea, input:not([type])'
            );
            inputs.forEach(input => {
                const itype = input.type || (input.tagName === 'TEXTAREA' ? 'textarea' : 'text');
                fields.push({
                    tag: input.tagName.toLowerCase(),
                    type: itype,
                    id: input.id || ('gf_input_' + idx),
                    name: input.name || input.getAttribute('aria-label') || ('question_' + idx),
                    label: questionText,
                    placeholder: input.placeholder || '',
                    required: input.required || input.getAttribute('aria-required') === 'true',
                    value: input.value || '',
                    options: [],
                    selector: input.id ? '#' + CSS.escape(input.id)
                              : input.name ? '[name="' + input.name + '"]'
                              : input.tagName.toLowerCase(),
                    visible: true,
                    is_google_form: true,
                    container_index: idx,
                    text_global_index: allTextInputs.indexOf(input),
                });
                idx++;
            });
        });

        return fields;
    }
    """)


def _standard_html_extractor(page) -> list:
    """
    Extractor para formularios HTML estándar (Facebook, Crunchyroll, etc.).
    - Todos los input (excepto hidden/submit/button/reset/image), select, textarea
    - Label desde <label for>, aria-label, placeholder, name
    - Para radio: agrupa por name
    - Para select: extrae todas las options
    """
    return page.evaluate(r"""
    () => {
        const fields = [];
        const seenRadioNames = new Set();
        const seenIds = new Set();

        const inputs = document.querySelectorAll(
            'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=reset]):not([type=image]),'
            + 'select, textarea'
        );

        inputs.forEach(el => {
            const itype = (el.type || el.tagName.toLowerCase()).toLowerCase();

            // Radio: agrupar por name — solo procesar el primero del grupo
            if (itype === 'radio') {
                const name = el.name || '';
                if (!name) return;
                if (seenRadioNames.has(name)) return;
                seenRadioNames.add(name);
            }

            // Evitar duplicados por id real
            const realId = el.id || '';
            if (realId && seenIds.has(realId)) return;
            if (realId) seenIds.add(realId);

            // ── Label ──────────────────────────────────────────────────────
            let label = '';
            if (realId) {
                try {
                    const lEl = document.querySelector('label[for="' + CSS.escape(realId) + '"]');
                    if (lEl) label = (lEl.innerText || '').trim();
                } catch (e) {}
            }
            if (!label) {
                // Subir buscando un label que envuelva al input
                const parentLabel = el.closest('label');
                if (parentLabel) {
                    // Tomar el texto sin contar el del propio input
                    label = (parentLabel.innerText || '').trim().split('\n')[0].trim();
                }
            }
            if (!label) label = el.getAttribute('aria-label')
                || el.getAttribute('placeholder')
                || el.name || realId || '';

            // ── Opciones ───────────────────────────────────────────────────
            let options = [];
            if (el.tagName === 'SELECT') {
                options = Array.from(el.options)
                    .filter(o => o.value !== '' || o.text)
                    .map(o => ({ value: o.value, text: o.text || o.value }));
            } else if (itype === 'radio') {
                const name = el.name;
                if (name) {
                    try {
                        const group = document.querySelectorAll(
                            'input[type=radio][name="' + CSS.escape(name) + '"]'
                        );
                        group.forEach(r => {
                            let rLabel = '';
                            if (r.id) {
                                try {
                                    const rLEl = document.querySelector('label[for="' + CSS.escape(r.id) + '"]');
                                    if (rLEl) rLabel = (rLEl.innerText || '').trim();
                                } catch (e) {}
                            }
                            if (!rLabel) {
                                const pl = r.closest('label');
                                if (pl) rLabel = (pl.innerText || '').trim().split('\n')[0].trim();
                            }
                            if (!rLabel) rLabel = r.getAttribute('aria-label') || r.value || '';
                            if (!options.find(o => o.value === r.value)) {
                                options.push({ value: r.value, text: rLabel || r.value });
                            }
                        });
                    } catch (e) {}
                }
            } else if (itype === 'checkbox') {
                // Solo el checkbox individual — no agrupar
                options = [{ value: el.value || 'on', text: label }];
            }

            let selector = '';
            if (realId) {
                try { selector = '#' + CSS.escape(realId); }
                catch (e) { selector = '[id="' + realId + '"]'; }
            } else if (el.name) {
                selector = '[name="' + el.name + '"]';
            } else {
                selector = el.tagName.toLowerCase();
            }

            fields.push({
                tag: el.tagName.toLowerCase(),
                type: itype,
                id: realId || '',
                name: el.name || '',
                label: label,
                placeholder: el.placeholder || '',
                required: el.required || el.getAttribute('aria-required') === 'true',
                value: el.value || '',
                options,
                selector,
                visible: el.offsetParent !== null,
                is_google_form: false,
            });
        });

        return fields;
    }
    """)


def _brute_force_extractor(page) -> list:
    """Última opción HTML: cualquier cosa con role o contenteditable."""
    return page.evaluate(r"""
    () => {
        const fields = [];
        const interactive = document.querySelectorAll(
            '[role=radio], [role=checkbox], [role=textbox], [role=listbox], [role=combobox],'
            + '[contenteditable=true], [tabindex]:not([tabindex="-1"])'
        );
        const seen = new Set();
        interactive.forEach((el, i) => {
            const text = ((el.innerText || el.getAttribute('aria-label') || '').trim()).substring(0, 80);
            if (!text || seen.has(text)) return;
            seen.add(text);
            const role = el.getAttribute('role') || 'unknown';
            const typeMap = { radio: 'radio', checkbox: 'checkbox', textbox: 'text', listbox: 'select', combobox: 'select' };
            fields.push({
                tag: el.tagName.toLowerCase(),
                type: typeMap[role] || 'text',
                id: el.id || ('bf_' + i),
                name: 'field_' + i,
                label: text,
                placeholder: '', required: false,
                value: '', options: [],
                selector: el.id ? ('#' + CSS.escape(el.id)) : ('[role="' + role + '"]'),
                visible: el.offsetParent !== null,
                is_google_form: false,
            });
        });
        return fields;
    }
    """)


def _ocr_fields_to_standard(ocr_fields: list) -> list:
    """Convierte campos detectados por OCR al formato estándar."""
    result = []
    for i, f in enumerate(ocr_fields):
        options = [{"value": o.get("texto", ""), "text": o.get("texto", "")}
                   for o in f.get("opciones", [])]
        result.append({
            "tag": "div",
            "type": f.get("tipo", "text"),
            "id": f.get("id", f"ocr_{i}"),
            "name": f.get("id", f"ocr_{i}"),
            "label": f.get("pregunta", f"Campo {i+1}"),
            "placeholder": "",
            "required": False,
            "value": "",
            "options": options,
            "selector": "",
            "visible": True,
            "is_google_form": False,
            "ocr_x": f.get("pregunta_x", 0),
            "ocr_y": f.get("pregunta_y", 0),
            "ocr_opciones": f.get("opciones", []),
        })
    return result


# ══════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════

def _scroll_full_page(page):
    try:
        page.evaluate("""async () => {
            await new Promise(r => {
                let h = 0;
                const t = setInterval(() => {
                    window.scrollBy(0, 500);
                    h += 500;
                    if (h >= document.body.scrollHeight) {
                        clearInterval(t);
                        window.scrollTo(0, 0);
                        r();
                    }
                }, 100);
            });
        }""")
    except Exception:
        pass


def _detect_pagination(page) -> dict:
    try:
        return page.evaluate(r"""
        () => {
            const nextTexts = ['siguiente', 'next', 'continuar', 'continue', 'avanzar'];
            let nextBtn = null;
            const all = document.querySelectorAll('button, input[type=button], [role=button], a');
            for (const el of all) {
                const t = ((el.innerText || el.value || '') + '').toLowerCase().trim();
                if (nextTexts.some(nt => t === nt || (t.includes(nt) && t.length < 40))) {
                    nextBtn = { text: el.innerText || el.value };
                    break;
                }
            }
            const progressEl = document.querySelector('[aria-valuenow], .progress, [class*=progress]');
            return {
                is_multipagina: !!nextBtn,
                next_button: nextBtn,
                has_progress: !!progressEl,
            };
        }
        """)
    except Exception:
        return {"is_multipagina": False, "next_button": None, "has_progress": False}


def _detect_captcha(page) -> bool:
    try:
        return page.evaluate(r"""
        () => !!(
            document.querySelector('.g-recaptcha, [data-sitekey], #captcha, .captcha') ||
            document.querySelector('iframe[src*=recaptcha], iframe[src*=captcha], iframe[src*=hcaptcha]')
        )
        """)
    except Exception:
        return False
