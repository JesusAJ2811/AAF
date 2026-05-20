"""
AAF - Deduplicación de campos.

REGLAS CRÍTICAS:
- IDs que empiezan con gf_radio_, gf_check_, gf_input_, ocr_, bf_, question_, field_
  son IDs GENERADOS, NO IDs HTML reales. NUNCA se deduplican entre sí.
- Selectores genéricos ([role=radio], input, select) no sirven para deduplicar.
- Solo deduplicar por ID si es un ID HTML real (#email, #nombre, etc).
"""
import re
import logging
logger = logging.getLogger(__name__)

FIELD_SUGGESTIONS = [
    {"key": "nombre",           "label": "Nombre",               "tipo": "text",     "icono": "persona", "categoria": "Identidad"},
    {"key": "apellido",         "label": "Apellido",             "tipo": "text",     "icono": "persona", "categoria": "Identidad"},
    {"key": "nombre_completo",  "label": "Nombre completo",      "tipo": "text",     "icono": "persona", "categoria": "Identidad"},
    {"key": "edad",             "label": "Edad",                 "tipo": "number",   "icono": "fecha",   "categoria": "Identidad"},
    {"key": "email",            "label": "Correo electrónico",   "tipo": "email",    "icono": "correo",  "categoria": "Contacto"},
    {"key": "telefono",         "label": "Teléfono",             "tipo": "tel",      "icono": "tel",     "categoria": "Contacto"},
    {"key": "empresa",          "label": "Empresa",              "tipo": "text",     "icono": "empresa", "categoria": "Profesional"},
    {"key": "cargo",            "label": "Cargo",                "tipo": "text",     "icono": "trabajo", "categoria": "Profesional"},
    {"key": "mensaje",          "label": "Mensaje",              "tipo": "textarea", "icono": "msg",     "categoria": "Mensaje"},
]

# Selectores genéricos que NO identifican un campo único
GENERIC_SELECTORS = {
    "[role=radio]", "[role=checkbox]", "[role='radio']", "[role='checkbox']",
    "input[type=radio]", "input[type=checkbox]", "input[type='radio']",
    "input", "select", "textarea", "div", "",
}

# Prefijos de IDs generados automáticamente (no son IDs reales del HTML)
GENERATED_PREFIXES = (
    "gf_radio_", "gf_check_", "gf_input_", "gf_select_",
    "ocr_", "bf_", "question_", "field_",
)


def _is_generated(fid: str) -> bool:
    return any((fid or "").startswith(p) for p in GENERATED_PREFIXES)


def deduplicate_fields(fields: list) -> list:
    """
    Elimina SOLO duplicados reales.
    Campos con IDs generados (gf_radio_0, gf_radio_1, ...) son SIEMPRE únicos.
    """
    if not fields:
        return fields

    seen_real_ids = set()
    result = []

    for field in fields:
        fid = (field.get("id") or "").strip()

        # IDs generados automáticamente = siempre únicos
        if _is_generated(fid):
            result.append(field)
            continue

        # Selector genérico = no se puede usar para deduplicar
        selector = (field.get("selector") or "").strip()
        if selector in GENERIC_SELECTORS and not fid:
            result.append(field)
            continue

        # ID real específico — deduplicar solo estos
        if fid and fid not in seen_real_ids:
            seen_real_ids.add(fid)
            result.append(field)
        elif not fid:
            result.append(field)
        # else: duplicado real, descartar

    removed = len(fields) - len(result)
    if removed > 0:
        logger.info(f"Dedup fields: {removed} eliminados ({len(fields)} → {len(result)})")
    else:
        logger.info(f"Dedup fields: sin duplicados ({len(result)})")

    return result


def deduplicate_mappings(mappings: list) -> list:
    """Mappings de Google Forms nunca son duplicados entre sí."""
    if not mappings:
        return mappings

    seen = set()
    result = []

    for m in mappings:
        cid = (m.get("campo_id") or "").strip()
        if _is_generated(cid):
            result.append(m)
            continue
        if cid and cid not in seen:
            seen.add(cid)
            result.append(m)
        elif not cid:
            result.append(m)

    return result


def suggest_fields_for_form(detected_fields: list, extracted_data: dict) -> list:
    detected_labels = {
        _norm(f.get("label") or f.get("placeholder") or f.get("name") or "")
        for f in detected_fields
    }
    data_lower = {k.lower().replace("_", " "): v for k, v in (extracted_data or {}).items()}
    suggestions = []

    for s in FIELD_SUGGESTIONS:
        label_n = _norm(s["label"])
        already = any(label_n in d or d in label_n for d in detected_labels if d)
        if already:
            continue
        prefill = ""
        for dk, dv in data_lower.items():
            if s["key"].replace("_", " ") in dk or dk in s["key"].replace("_", " "):
                prefill = str(dv)
                break
        suggestions.append({**s, "prefill": prefill, "tiene_dato": bool(prefill)})

    return suggestions


def _norm(label: str) -> str:
    if not label:
        return ""
    label = label.lower().strip()
    label = re.sub(r"[^\w\s]", "", label)
    label = re.sub(r"\s+", " ", label)
    return label.strip()
