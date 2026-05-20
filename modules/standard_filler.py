"""
AAF - Filler para formularios HTML estándar (no Google Forms).
Facebook, Crunchyroll, contactos, registros, etc.

Estrategia:
1. Para cada mapping con valor, busca el campo por id/name/label/placeholder.
2. Selecciona el método de llenado según el tipo (input, textarea, select, radio, checkbox).
3. Fallback _fill_by_label si no encuentra match.
"""
import logging
import re

logger = logging.getLogger(__name__)


def fill_standard_form(page, mappings: list, log: list) -> int:
    """Llena un formulario HTML estándar. Retorna cantidad llenada."""
    filled = 0
    for m in (mappings or []):
        valor = (m.get("valor") or "").strip()
        if not valor:
            continue

        tipo = (m.get("tipo") or "text").lower()
        nombre = m.get("campo_nombre") or m.get("campo_id") or ""
        campo_id = m.get("campo_id") or ""

        success, msg = _fill_one(page, tipo, valor, nombre, campo_id, m)
        log.append(msg)
        if success:
            filled += 1
        page.wait_for_timeout(200)

    return filled


def _fill_one(page, tipo: str, valor: str, nombre: str, campo_id: str, mapping: dict) -> tuple:
    """Decide qué método usar según el tipo."""
    short = nombre[:40]
    try:
        if tipo == "select" or tipo == "listbox":
            return _fill_select(page, valor, nombre, campo_id, mapping)
        if tipo == "radio":
            return _fill_radio(page, valor, nombre, campo_id, mapping)
        if tipo == "checkbox" or tipo == "checkbox_group":
            return _fill_checkbox(page, valor, nombre, campo_id, mapping)
        if tipo == "textarea":
            return _fill_textarea(page, valor, nombre, campo_id)
        # Resto: text, email, tel, number, password, date, url...
        return _fill_input(page, valor, nombre, campo_id, tipo)
    except Exception as e:
        return False, f"⚠️ Error '{short}': {str(e)[:60]}"


# ══════════════════════════════════════════════════════════════════════════
# MÉTODOS POR TIPO
# ══════════════════════════════════════════════════════════════════════════

def _fill_input(page, valor: str, nombre: str, campo_id: str, tipo: str) -> tuple:
    short = nombre[:40]
    selectors = _build_selectors(campo_id, nombre)
    for sel in selectors:
        try:
            el = page.query_selector(sel)
            if not el or not el.is_visible() or el.is_disabled():
                continue
            el.scroll_into_view_if_needed()
            page.wait_for_timeout(120)
            try:
                el.fill(str(valor))
            except Exception:
                el.click()
                page.keyboard.press("Control+a")
                page.keyboard.type(str(valor), delay=25)
            return True, f"✍️ '{short}' = '{valor}'"
        except Exception:
            continue
    # Último intento: por label
    if _fill_by_label(page, nombre, valor):
        return True, f"✍️ '{short}' = '{valor}' (por label)"
    return False, f"⚪ '{short}' no encontrado"


def _fill_textarea(page, valor: str, nombre: str, campo_id: str) -> tuple:
    short = nombre[:40]
    selectors = _build_selectors(campo_id, nombre, prefer_textarea=True)
    for sel in selectors:
        try:
            el = page.query_selector(sel)
            if not el or not el.is_visible():
                continue
            el.scroll_into_view_if_needed()
            el.fill(str(valor))
            return True, f"📝 '{short}' = '{valor[:40]}'"
        except Exception:
            continue
    return False, f"⚪ Textarea '{short}' no encontrada"


def _fill_select(page, valor: str, nombre: str, campo_id: str, mapping: dict) -> tuple:
    short = nombre[:40]
    selectors = _build_selectors(campo_id, nombre, prefer_select=True)
    for sel in selectors:
        try:
            el = page.query_selector(sel)
            if not el or not el.is_visible():
                continue
            el.scroll_into_view_if_needed()
            try:
                page.select_option(sel, label=str(valor))
                return True, f"🔽 '{short}' = '{valor}'"
            except Exception:
                pass
            try:
                page.select_option(sel, value=str(valor))
                return True, f"🔽 '{short}' = '{valor}'"
            except Exception:
                pass
            # Búsqueda manual por texto
            options = mapping.get("options", []) or []
            for o in options:
                txt = o.get("text", "")
                if txt.lower() == str(valor).lower():
                    try:
                        page.select_option(sel, value=o.get("value", ""))
                        return True, f"🔽 '{short}' = '{valor}'"
                    except Exception:
                        pass
        except Exception:
            continue
    return False, f"⚪ Select '{short}' no encontrado"


def _fill_radio(page, valor: str, nombre: str, campo_id: str, mapping: dict) -> tuple:
    short = nombre[:40]
    options = mapping.get("options", []) or []
    target_text = str(valor).lower().strip()

    # 1. Por value attribute en el grupo
    for o in options:
        if o.get("text", "").lower() == target_text or o.get("value", "").lower() == target_text:
            value_attr = o.get("value", "")
            # name-based
            name_attr = mapping.get("name") or campo_id
            for sel in [
                f'input[type=radio][name="{name_attr}"][value="{value_attr}"]',
                f'input[type=radio][value="{value_attr}"]',
            ]:
                try:
                    el = page.query_selector(sel)
                    if el and el.is_visible():
                        el.scroll_into_view_if_needed()
                        el.click()
                        return True, f"🔘 '{short}' → '{valor}'"
                except Exception:
                    continue

    # 2. Por label que contiene el texto
    if _click_radio_by_label_text(page, valor):
        return True, f"🔘 '{short}' → '{valor}' (label)"

    return False, f"⚪ Radio '{short}'='{valor}' no encontrado"


def _fill_checkbox(page, valor: str, nombre: str, campo_id: str, mapping: dict) -> tuple:
    short = nombre[:40]
    # checkbox simple: marca según valor truthy
    truthy = str(valor).lower() in ("true", "1", "sí", "si", "yes", "on", nombre.lower())
    selectors = _build_selectors(campo_id, nombre)
    for sel in selectors:
        try:
            el = page.query_selector(sel)
            if not el or not el.is_visible():
                continue
            el.scroll_into_view_if_needed()
            is_checked = el.is_checked() if hasattr(el, "is_checked") else False
            if truthy and not is_checked:
                el.check()
            elif not truthy and is_checked:
                el.uncheck()
            return True, f"☑️ '{short}' = {truthy}"
        except Exception:
            continue
    return False, f"⚪ Checkbox '{short}' no encontrado"


# ══════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════

def _build_selectors(campo_id: str, nombre: str, prefer_textarea: bool = False,
                     prefer_select: bool = False) -> list:
    """Construye lista de selectores en orden de prioridad."""
    sels = []
    # ID real
    if campo_id and not any(campo_id.startswith(p) for p in
                            ("gf_radio_","gf_check_","gf_input_","ocr_","bf_","question_","field_")):
        try:
            esc = re.sub(r'[^a-zA-Z0-9_-]', '\\\\\\g<0>', campo_id)
            sels.append(f'#{esc}')
        except Exception:
            sels.append(f'[id="{campo_id}"]')
        sels.append(f'[name="{campo_id}"]')

    # Por name = nombre
    if nombre:
        sels.append(f'[name="{nombre}"]')
        sels.append(f'[aria-label*="{nombre[:30]}" i]')
        sels.append(f'[placeholder*="{nombre[:30]}" i]')

    # Genérico por tag
    if prefer_textarea:
        sels.append("textarea")
    elif prefer_select:
        sels.append("select")

    return sels


def _click_radio_by_label_text(page, target_text: str) -> bool:
    """Busca un <label> cuyo texto contiene el target y hace click."""
    try:
        result = page.evaluate(r"""
            (target) => {
                const tn = (target || '').toLowerCase().trim();
                const labels = document.querySelectorAll('label');
                for (const lbl of labels) {
                    const t = (lbl.innerText || '').trim().toLowerCase();
                    if (t.includes(tn) || tn.includes(t)) {
                        const radio = lbl.querySelector('input[type=radio]')
                                    || lbl.querySelector('[role=radio]');
                        if (radio) {
                            lbl.click();
                            return true;
                        }
                    }
                }
                return false;
            }
        """, target_text)
        return bool(result)
    except Exception:
        return False


def _fill_by_label(page, label_text: str, valor: str) -> bool:
    """
    Último recurso: busca un <label> cuyo texto coincide con label_text y
    llena el input asociado.
    """
    if not label_text:
        return False
    try:
        result = page.evaluate(r"""
            (data) => {
                const want = (data.label || '').toLowerCase().trim();
                const val = data.valor || '';
                if (!want) return false;

                const labels = document.querySelectorAll('label');
                for (const lbl of labels) {
                    const t = (lbl.innerText || '').trim().toLowerCase();
                    if (t === want || t.includes(want) || want.includes(t)) {
                        // Buscar input asociado
                        let target = null;
                        if (lbl.htmlFor) target = document.getElementById(lbl.htmlFor);
                        if (!target) target = lbl.querySelector('input, textarea, select');
                        if (target) {
                            if (target.tagName === 'SELECT') {
                                for (const opt of target.options) {
                                    if (opt.text.toLowerCase().includes(val.toLowerCase())) {
                                        target.value = opt.value;
                                        target.dispatchEvent(new Event('change', {bubbles:true}));
                                        return true;
                                    }
                                }
                            } else {
                                target.focus();
                                target.value = val;
                                target.dispatchEvent(new Event('input', {bubbles:true}));
                                target.dispatchEvent(new Event('change', {bubbles:true}));
                                return true;
                            }
                        }
                    }
                }
                return false;
            }
        """, {"label": label_text, "valor": valor})
        return bool(result)
    except Exception:
        return False
