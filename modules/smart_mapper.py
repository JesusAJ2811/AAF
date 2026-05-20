"""
AAF - Mapeo inteligente de datos a campos.
"""
import json
import logging
import re

logger = logging.getLogger(__name__)


def map_with_context(form_fields: list, extracted_data: dict, context: str = "", use_ai: bool = False) -> list:
    """Mapea campos usando datos extraídos."""
    if not form_fields:
        return []
    
    extracted_data = extracted_data or {}
    
    # IMPORTANTE: Si extracted_data tiene 'texto_completo', NO lo uses para mapear
    if "texto_completo" in extracted_data:
        logger.info("Ignorando 'texto_completo' para mapeo (solo se usa texto estructurado)")
        # No eliminar, solo no usarlo para valores
    
    mappings = []
    
    for f in form_fields:
        # Extraer datos del campo
        if isinstance(f, dict):
            fid = f.get("id", f.get("field_id", ""))
            label = f.get("label", f.get("field_label", f.get("name", "")))
            ftype = f.get("type", f.get("field_type", "text"))
            opts = f.get("options", [])
        else:
            fid = getattr(f, "field_id", getattr(f, "id", ""))
            label = getattr(f, "field_label", getattr(f, "label", getattr(f, "name", "")))
            ftype = getattr(f, "field_type", getattr(f, "type", "text"))
            opts = getattr(f, "field_options", getattr(f, "options", []))
        
        # Convertir opciones a strings planos
        clean_opts = []
        if isinstance(opts, str):
            try:
                opts = json.loads(opts)
            except:
                opts = []
        for o in (opts or []):
            if isinstance(o, dict):
                val = o.get("text") or o.get("value") or ""
                if val:
                    clean_opts.append(str(val))
            elif o:
                clean_opts.append(str(o))
        
        # Buscar valor
        valor = ""
        is_radio = fid.startswith("gf_radio_") or ftype == "radio"
        
        # Para campos radio con opciones
        if is_radio and clean_opts:
            # Intentar encontrar en extracted_data (usando label o id)
            for key, val in extracted_data.items():
                if key == "texto_completo":
                    continue
                if isinstance(val, str):
                    # Comparar con label
                    if label.lower() in key.lower() or key.lower() in label.lower():
                        # Buscar si ese valor está en las opciones
                        for opt in clean_opts:
                            if opt.lower() in val.lower() or val.lower() in opt.lower():
                                valor = opt
                                break
                    # Comparar por número (gf_radio_0)
                    if not valor and fid in key:
                        for opt in clean_opts:
                            if opt.lower() in val.lower() or val.lower() in opt.lower():
                                valor = opt
                                break
            
            # Si no encontró, usar primera opción
            if not valor and clean_opts:
                valor = clean_opts[0]
        
        # Para campos normales
        else:
            # Buscar por ID
            if fid and fid in extracted_data:
                valor = str(extracted_data[fid])
            # Buscar por label
            elif label and label in extracted_data:
                valor = str(extracted_data[label])
            # Búsqueda parcial
            else:
                for key, val in extracted_data.items():
                    if key == "texto_completo":
                        continue
                    if label.lower() in key.lower() or key.lower() in label.lower():
                        valor = str(val)
                        break
        
        # Si use_ai=True y no hay valor, intentar IA
        if not valor and use_ai:
            try:
                from modules.ai_client import get_ai_client
                client = get_ai_client()
                if client:
                    valor = _ai_generate_value(label, ftype, clean_opts, context, client)
            except Exception as e:
                logger.warning(f"IA falló: {e}")
        
        mapping = {
            "campo_id": fid,
            "campo_nombre": label,
            "valor": valor if valor else "",
            "tipo": "radio" if is_radio else ftype,
            "confianza": "alta" if valor else "baja",
            "options": clean_opts,
            "label": label,
            "field_type": "radio" if is_radio else ftype,
            "confidence": 0.9 if valor else 0.3,
        }
        mappings.append(mapping)
    
    filled = sum(1 for m in mappings if m.get("valor"))
    logger.info(f"Mapeo: {filled}/{len(mappings)} campos con valor")
    return mappings


def _ai_generate_value(label: str, ftype: str, options: list, context: str, client) -> str:
    """Genera valor con IA."""
    prompt = f"""Campo: {label}
Tipo: {ftype}
Opciones: {options if options else 'texto libre'}
Contexto: {context[:500]}

Responde SOLO con el valor apropiado (vacío si no sabes):"""
    
    raw = client.complete(prompt, temperature=0.3, max_tokens=100)
    valor = raw.strip().strip('"').strip("'")
    
    if options and valor:
        for opt in options:
            if valor.lower() in opt.lower() or opt.lower() in valor.lower():
                return opt
    return valor[:100] if valor else ""


def _normalize(mappings: list) -> list:
    """Normaliza para frontend (sin strip para evitar errores)."""
    conf_map = {"alta": 0.9, "media": 0.6, "baja": 0.3}
    for m in mappings:
        m["label"] = m.get("campo_nombre") or m.get("label") or m.get("campo_id", "")
        m["field_type"] = m.get("tipo") or m.get("field_type") or "text"
        c = m.get("confianza", "baja")
        m["confidence"] = conf_map.get(c, 0.5)
    return mappings


def deduplicate_mappings(mappings: list) -> list:
    """Elimina duplicados."""
    seen = set()
    unique = []
    for m in mappings:
        cid = m.get("campo_id", "")
        if cid and cid not in seen:
            seen.add(cid)
            unique.append(m)
        elif not cid:
            unique.append(m)
    return unique


def _find_option(value: str, options: list) -> str:
    """
    Encuentra la opción que mejor coincide con `value`.
    Estrategias en orden:
      1. Exacta (case-insensitive)
      2. Substring en cualquier dirección
      3. Normalizada sin acentos / símbolos
      4. Rango numérico ("24" entre opciones tipo "18-25")
      5. Overlap de keywords (≥50%)
    Devuelve la opción ORIGINAL (con mayúsculas/acentos) o "" si no hay match.

    Reemplaza el flujo viejo que validaba opciones contra la respuesta de
    la IA — ahora se reutiliza desde ai_doc_mapper y desde el endpoint
    /api/ai-fill-preview de app.py.
    """
    if not value or not options:
        return ""
    v = str(value).strip()
    if not v:
        return ""
    vlow = v.lower()

    # 1. Exacta
    for o in options:
        if str(o).strip().lower() == vlow:
            return o

    # 2. Substring
    for o in options:
        ol = str(o).strip().lower()
        if vlow in ol or ol in vlow:
            return o

    # 3. Normalizada
    import unicodedata
    def norm(s):
        s = unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode()
        s = re.sub(r"[^\w\s]", " ", s.lower())
        return re.sub(r"\s+", " ", s).strip()
    nv = norm(v)
    for o in options:
        if norm(o) == nv:
            return o

    # 4. Rango numérico "18-25", "18 a 25", "menos de 30", etc.
    try:
        n = float(re.sub(r"[^\d\.\-]", "", vlow))
        for o in options:
            ol = str(o)
            rng = re.findall(r"\d+", ol)
            if len(rng) == 2:
                lo, hi = int(rng[0]), int(rng[1])
                if lo <= n <= hi:
                    return o
            elif len(rng) == 1:
                num = int(rng[0])
                if "menos" in ol.lower() and n <= num:
                    return o
                if any(k in ol.lower() for k in ("más", "mas", "+")) and n >= num:
                    return o
    except (ValueError, TypeError):
        pass

    # 5. Overlap de palabras
    v_words = set(nv.split())
    best = ("", 0.0)
    for o in options:
        o_words = set(norm(o).split())
        if not o_words:
            continue
        ratio = len(v_words & o_words) / max(1, len(o_words))
        if ratio > best[1]:
            best = (o, ratio)
    if best[1] >= 0.5:
        return best[0]

    return ""