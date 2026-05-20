"""
AAF - Mapeo IA documento → campos del formulario, con VALIDACIÓN.

Reemplaza el flujo viejo "extraer regex + matching por substring", que llenaba
campos con cualquier cosa y la IA después "inventaba" valores ausentes.

Flujo:
  1. Recibe la lista de campos del formulario + lista de paths de docs.
  2. Para cada doc:
       - PDF      -> pdf_parser.parse_pdf()  (texto + imágenes si es escaneado)
       - imagen   -> pdf_parser.extract_text_and_images_from_image()
       - DOCX/TXT -> texto plano
  3. Hace UNA llamada a la IA con:
       - El esquema EXACTO de campos del formulario (id, label, tipo, opciones).
       - El texto del documento.
       - Las imágenes del documento (vision) si las hay (INE, comprobantes...).
       - Instrucción explícita: "Si el dato NO aparece, devolveme null. No
         inventes nada."
  4. Valida cada respuesta:
       - Campos con opciones -> el valor debe ser texto EXACTO de una opción
         (matching robusto: exacto, normalizado, fuzzy keywords).
       - Email / CURP / RFC / teléfono MX / fecha -> regex.
       - Texto libre -> longitud razonable.
       Si no pasa validación -> queda vacío (con campo source="rejected").
  5. Devuelve mappings listos para guardar, con un flag `source` que distingue
     "extraído del documento" vs "no encontrado".

NO inventa valores nunca. Si la IA quiere completar campos vacíos, el usuario
tiene que pedirlo explícitamente (botón "Rellenar vacíos con IA" en preview).
"""
import json
import logging
import os
import re
from typing import Dict, List, Tuple

logger = logging.getLogger(__name__)


# ══════════════════════════════════════════════════════════════════════════
# API PRINCIPAL
# ══════════════════════════════════════════════════════════════════════════

def map_documents_to_fields(
    form_fields: List[dict],
    doc_paths: List[str],
    form_context: str = "",
    form_title: str = "",
) -> Tuple[List[dict], dict]:
    """
    Devuelve: (mappings, debug_info)

    mappings : lista lista para guardar como mappings_json.
               Cada item tiene los mismos campos que devuelve smart_mapper
               (campo_id, campo_nombre, valor, tipo, confianza, options,
               label, field_type, confidence) + extras:
                 - source : "doc" | "doc_validated" | "rejected" | "empty"
                 - source_doc : path del documento donde se encontró
                 - raw_value : valor crudo de la IA antes de validar
    debug_info : dict con métricas (texto extraído, llamadas IA, rechazos).
    """
    if not form_fields:
        return [], {"error": "no fields"}

    # ── 1. Extraer contenido de cada documento ──────────────────────────
    docs_payload = _load_documents(doc_paths)
    if not docs_payload["text"] and not docs_payload["images"]:
        logger.warning("No se pudo extraer nada de los documentos")
        return _empty_mappings(form_fields), {
            "error": "documentos sin contenido legible",
            "docs_loaded": 0,
        }

    # ── 2. Pedir a la IA un JSON estricto campo→valor ───────────────────
    try:
        from modules.ai_client import get_ai_client, clean_json
        client = get_ai_client()
    except Exception as e:
        logger.error(f"IA no disponible: {e}")
        return _empty_mappings(form_fields), {"error": f"IA no disponible: {e}"}

    schema = _build_schema(form_fields)
    prompt = _build_prompt(schema, docs_payload["text"], form_context, form_title)

    raw = ""
    try:
        if docs_payload["images"]:
            # vision: mandar la primera imagen (más representativa)
            raw = client.complete_with_image(
                prompt, docs_payload["images"][0],
                temperature=0.0, max_tokens=2500,
            )
        else:
            raw = client.complete(prompt, temperature=0.0, max_tokens=2500)
    except Exception as e:
        logger.error(f"Error llamando IA: {e}")
        return _empty_mappings(form_fields), {"error": str(e)}

    # ── 3. Parsear y VALIDAR ────────────────────────────────────────────
    try:
        parsed = json.loads(clean_json(raw))
    except Exception as e:
        logger.error(f"Respuesta IA no era JSON: {e}; raw[:200]={raw[:200]!r}")
        return _empty_mappings(form_fields), {"error": "respuesta IA no-JSON",
                                              "raw_preview": raw[:200]}

    ai_values = parsed.get("valores") or parsed.get("values") or parsed
    if isinstance(ai_values, list):
        # Acepta también [{id, valor}, ...]
        ai_values = {v.get("id"): v.get("valor") for v in ai_values
                     if isinstance(v, dict) and v.get("id")}

    mappings = []
    rejected = 0
    extracted = 0
    for f in form_fields:
        fid = f.get("id") or ""
        label = f.get("label") or ""
        ftype = f.get("type") or "text"
        opts = _normalize_options(f.get("options") or [])

        raw_val = ai_values.get(fid) if isinstance(ai_values, dict) else None
        validated, src = _validate(raw_val, ftype, opts, label)

        if src == "rejected":
            rejected += 1
        if validated:
            extracted += 1

        mappings.append({
            "campo_id": fid,
            "campo_nombre": label,
            "valor": validated or "",
            "tipo": ftype,
            "confianza": "alta" if validated else "baja",
            "options": opts,
            "label": label,
            "field_type": ftype,
            "confidence": 0.9 if validated else 0.2,
            "source": src,
            "source_doc": docs_payload["primary_source"] if validated else "",
            "raw_value": raw_val if raw_val is not None else "",
        })

    debug = {
        "extracted": extracted,
        "rejected": rejected,
        "total": len(form_fields),
        "docs_loaded": docs_payload["n_docs"],
        "used_vision": bool(docs_payload["images"]),
        "text_chars": len(docs_payload["text"]),
    }
    logger.info(f"AI doc mapper: {extracted}/{len(form_fields)} válidos, "
                f"{rejected} rechazados por validación")
    return mappings, debug


# ══════════════════════════════════════════════════════════════════════════
# CARGA DE DOCUMENTOS
# ══════════════════════════════════════════════════════════════════════════

def _load_documents(paths: List[str]) -> dict:
    """
    Devuelve {text, images, n_docs, primary_source}.
    Limita imágenes a 4 (no saturar al modelo vision).
    """
    text_parts = []
    images = []
    n_docs = 0
    primary_source = ""

    for p in paths or []:
        if not p or not os.path.exists(p):
            continue
        n_docs += 1
        if not primary_source:
            primary_source = os.path.basename(p)

        ext = p.lower().rsplit(".", 1)[-1] if "." in p else ""

        if ext == "pdf":
            from modules.pdf_parser import parse_pdf
            data = parse_pdf(p)
            if data["text"]:
                text_parts.append(f"=== {os.path.basename(p)} ===\n{data['text']}")
            if data["has_images"]:
                for img in data["page_images"][:4]:
                    if len(images) < 4:
                        images.append(img)

        elif ext in ("jpg", "jpeg", "png", "webp", "bmp"):
            from modules.pdf_parser import extract_text_and_images_from_image
            data = extract_text_and_images_from_image(p)
            for img in data["page_images"]:
                if len(images) < 4:
                    images.append(img)

        elif ext == "docx":
            try:
                import docx
                doc = docx.Document(p)
                t = "\n".join(par.text for par in doc.paragraphs if par.text)
                if t:
                    text_parts.append(f"=== {os.path.basename(p)} ===\n{t}")
            except Exception as e:
                logger.warning(f"docx falló: {e}")

        else:
            # txt y cualquier otro: lee como UTF-8
            try:
                with open(p, "r", encoding="utf-8", errors="ignore") as f:
                    t = f.read()
                if t.strip():
                    text_parts.append(f"=== {os.path.basename(p)} ===\n{t}")
            except Exception:
                pass

    return {
        "text": "\n\n".join(text_parts),
        "images": images,
        "n_docs": n_docs,
        "primary_source": primary_source,
    }


# ══════════════════════════════════════════════════════════════════════════
# PROMPT
# ══════════════════════════════════════════════════════════════════════════

def _build_schema(form_fields: List[dict]) -> List[dict]:
    """Esquema compacto de los campos para mandarle a la IA."""
    out = []
    for f in form_fields:
        item = {
            "id": f.get("id") or "",
            "pregunta": f.get("label") or "",
            "tipo": f.get("type") or "text",
        }
        opts = _normalize_options(f.get("options") or [])
        if opts:
            item["opciones"] = opts
        out.append(item)
    return out


def _build_prompt(schema: List[dict], doc_text: str,
                  form_context: str, form_title: str) -> str:
    """Prompt estricto: 'extrae solo lo que está; null si no aparece'."""
    # Truncamos texto del doc para no pasar el límite de tokens.
    doc_text = (doc_text or "")[:12000]

    contexto_line = f"\nCONTEXTO DEL FORMULARIO: {form_context}" if form_context else ""
    titulo_line = f"\nTÍTULO: {form_title}" if form_title else ""

    return f"""Eres un extractor de datos. Tu única tarea es LEER el documento adjunto
(texto y/o imágenes) y, para cada pregunta del formulario abajo, devolver
EL VALOR QUE APARECE EN EL DOCUMENTO.

REGLAS NO NEGOCIABLES:
1. Si el dato NO aparece literalmente en el documento, devolvé `null` para
   ese campo. NO inventes nombres, fechas, direcciones, CURP, RFC, ni nada.
2. Si el campo tiene "opciones", tu respuesta DEBE ser texto EXACTO de una
   de esas opciones (copiá la cadena tal cual). Si lo que dice el documento
   no coincide con ninguna opción, devolvé `null`.
3. Para campos como CURP / RFC / fecha / email / teléfono: devolvé el valor
   tal cual aparece (incluyendo formato).
4. Si el documento es una identificación oficial (INE, pasaporte, licencia),
   leé los campos visibles y mapealos a las preguntas correspondientes.
5. NO uses conocimiento general. Solo lo que está en el documento.
{titulo_line}{contexto_line}

ESQUEMA DE CAMPOS (devolveme un valor para cada `id`):
{json.dumps(schema, ensure_ascii=False, indent=2)}

CONTENIDO DEL DOCUMENTO:
\"\"\"
{doc_text if doc_text else "[Sin texto extraído — leé las imágenes adjuntas si las hay]"}
\"\"\"

RESPONDE SOLO con un JSON válido, sin markdown, con esta forma:
{{"valores":[{{"id":"<id_del_campo>","valor":"<valor_exacto_del_doc_o_null>"}}, ...]}}
""".strip()


# ══════════════════════════════════════════════════════════════════════════
# VALIDACIÓN
# ══════════════════════════════════════════════════════════════════════════

# Regex de validación. Si el label sugiere uno de estos tipos, el valor
# tiene que cumplir el regex; si no, lo rechazamos.
_CURP_RX = re.compile(r"^[A-Z]{4}\d{6}[HM][A-Z]{5}[A-Z0-9]\d$", re.I)
_RFC_RX = re.compile(r"^[A-ZÑ&]{3,4}\d{6}(?:[A-Z0-9]{3})?$", re.I)
_EMAIL_RX = re.compile(r"^[\w\.\-\+]+@[\w\.\-]+\.[A-Za-z]{2,}$")
_PHONE_MX_RX = re.compile(r"^[\+\(\)\s\-]*(?:\d[\s\-]*){10,15}$")
_DATE_RX = re.compile(
    r"^("
    r"\d{4}[-/]\d{1,2}[-/]\d{1,2}"          # 2024-05-10
    r"|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}"        # 10/05/2024
    r"|\d{1,2}\s+de\s+\w+\s+de\s+\d{4}"      # 10 de mayo de 2024
    r")$",
    re.I,
)


def _validate(raw_val, ftype: str, opts: List[str], label: str
              ) -> Tuple[str, str]:
    """Devuelve (valor_final, source). source ∈ doc|doc_validated|rejected|empty"""
    if raw_val is None:
        return "", "empty"
    if isinstance(raw_val, (list, dict)):
        raw_val = json.dumps(raw_val, ensure_ascii=False)
    v = str(raw_val).strip()
    if not v or v.lower() in ("null", "none", "n/a", "na", "-", "—"):
        return "", "empty"

    # 1. Opciones: tiene que coincidir con UNA
    if opts:
        m = _match_option(v, opts)
        if m:
            return m, "doc_validated"
        return "", "rejected"

    # 2. Tipo / nombre del campo sugiere validación específica
    label_low = (label or "").lower()

    if "curp" in label_low:
        clean = re.sub(r"\s+", "", v).upper()
        if _CURP_RX.match(clean):
            return clean, "doc_validated"
        return "", "rejected"

    if "rfc" in label_low:
        clean = re.sub(r"\s+", "", v).upper()
        if _RFC_RX.match(clean):
            return clean, "doc_validated"
        return "", "rejected"

    if "email" in label_low or "correo" in label_low or "e-mail" in label_low:
        if _EMAIL_RX.match(v):
            return v, "doc_validated"
        return "", "rejected"

    if any(k in label_low for k in ("teléfono", "telefono", "celular", "móvil",
                                    "movil", "whatsapp", "tel.")):
        if _PHONE_MX_RX.match(v) and len(re.sub(r"\D", "", v)) >= 10:
            return v, "doc_validated"
        return "", "rejected"

    if any(k in label_low for k in ("fecha", "nacimiento", "date")):
        if _DATE_RX.match(v):
            return v, "doc_validated"
        # Aceptamos pero sin etiquetar como validado fuerte
        if 6 <= len(v) <= 40:
            return v, "doc"
        return "", "rejected"

    # 3. Tipo numérico
    if ftype in ("number",):
        clean = v.replace(",", "").replace(" ", "")
        try:
            float(clean)
            return clean, "doc_validated"
        except ValueError:
            return "", "rejected"

    # 4. Texto libre: longitud razonable
    if 0 < len(v) <= 500:
        return v, "doc"
    return v[:500], "doc"


def _match_option(value: str, options: List[str]) -> str:
    """Match robusto contra lista de opciones."""
    if not value or not options:
        return ""
    v = value.strip().lower()
    # Exacto (case-insensitive)
    for o in options:
        if str(o).strip().lower() == v:
            return o
    # Substring en cualquier dirección
    for o in options:
        ol = str(o).strip().lower()
        if v in ol or ol in v:
            return o
    # Normalizado (sin acentos, sin signos)
    norm_v = _normalize(v)
    for o in options:
        if _normalize(str(o)) == norm_v:
            return o
    # Rango numérico ("24" → "18-25")
    try:
        n = float(re.sub(r"[^\d\.\-]", "", v) or "x")
        for o in options:
            ol = str(o)
            nums = re.findall(r"\d+", ol)
            if len(nums) == 2:
                lo, hi = int(nums[0]), int(nums[1])
                if lo <= n <= hi:
                    return o
            elif len(nums) == 1:
                num = int(nums[0])
                low_o = ol.lower()
                if any(k in low_o for k in ("menos", "<", "hasta")) and n <= num:
                    return o
                if any(k in low_o for k in ("más", "mas", ">", "+")) and n >= num:
                    return o
    except (ValueError, TypeError):
        pass
    # Overlap de palabras (>=50% en común)
    v_words = set(norm_v.split())
    if v_words:
        best = ("", 0.0)
        for o in options:
            o_words = set(_normalize(str(o)).split())
            if not o_words:
                continue
            ratio = len(v_words & o_words) / max(1, len(o_words))
            if ratio > best[1]:
                best = (o, ratio)
        if best[1] >= 0.5:
            return best[0]
    return ""


def _normalize(s: str) -> str:
    import unicodedata
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    s = re.sub(r"[^\w\s]", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def _normalize_options(opts) -> List[str]:
    """Aplana opciones a list[str]."""
    if isinstance(opts, str):
        try:
            opts = json.loads(opts)
        except Exception:
            return []
    out = []
    for o in opts or []:
        if isinstance(o, dict):
            v = o.get("text") or o.get("value") or o.get("label") or ""
            if v:
                out.append(str(v))
        elif o:
            out.append(str(o))
    return out


def _empty_mappings(form_fields: List[dict]) -> List[dict]:
    out = []
    for f in form_fields:
        out.append({
            "campo_id": f.get("id") or "",
            "campo_nombre": f.get("label") or "",
            "valor": "",
            "tipo": f.get("type") or "text",
            "confianza": "baja",
            "options": _normalize_options(f.get("options") or []),
            "label": f.get("label") or "",
            "field_type": f.get("type") or "text",
            "confidence": 0.2,
            "source": "empty",
            "source_doc": "",
            "raw_value": "",
        })
    return out
