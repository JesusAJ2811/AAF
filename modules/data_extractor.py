"""
AAF - Extractor de datos.

NOTA IMPORTANTE: la función `extract_structured_data` que vivía aquí (con
regex sobre 'clave: valor') generaba demasiados falsos positivos y arrastraba
encabezados/pies de PDF al mapeo. Hoy la usamos solo como fallback muy
conservador cuando NO se puede usar la IA (modo URL sin IA, por ejemplo).

Para documentos (PDF, imágenes, INE, etc.) el flujo principal pasa por
`modules.ai_doc_mapper.map_documents_to_fields`, que llama a la IA con
visión y valida cada campo. Eso evita que la app "invente" datos.
"""
import logging
import re
from typing import Dict

logger = logging.getLogger(__name__)


def extract_from_url(url: str) -> str:
    """Extrae texto plano de una URL."""
    try:
        import requests
        from bs4 import BeautifulSoup
        response = requests.get(url, timeout=30)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        text = soup.get_text()
        lines = (line.strip() for line in text.splitlines())
        chunks = (phrase.strip() for line in lines for phrase in line.split("  "))
        return "\n".join(c for c in chunks if c)
    except Exception as e:
        logger.error(f"Error extrayendo URL: {e}")
        return ""


def extract_from_file(filepath: str) -> str:
    """
    Extrae texto plano de archivos (PDF, DOCX, TXT).
    NO se usa para imágenes ni INEs escaneadas: para eso usa el pipeline
    ai_doc_mapper que pasa las imágenes a la IA con vision.
    """
    try:
        low = filepath.lower()
        if low.endswith(".pdf"):
            from modules.pdf_parser import extract_text_from_pdf
            return extract_text_from_pdf(filepath)
        if low.endswith(".docx"):
            import docx
            doc = docx.Document(filepath)
            return "\n".join(para.text for para in doc.paragraphs if para.text)
        if low.endswith((".txt", ".md", ".csv")):
            with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                return f.read()
        # Imágenes y demás: el texto plano no aplica; el pipeline IA las maneja.
        return ""
    except Exception as e:
        logger.error(f"Error extrayendo archivo {filepath}: {e}")
        return ""


def consolidate_sources(url_text: str, doc_text: str) -> str:
    parts = []
    if url_text:
        parts.append(f"=== URL ===\n{url_text}")
    if doc_text:
        parts.append(f"=== DOCUMENTO ===\n{doc_text}")
    return "\n\n".join(parts)


def extract_structured_data(text: str) -> Dict[str, str]:
    """
    Fallback CONSERVADOR. Solo se queda con líneas 'Clave: Valor' donde la
    clave parece razonable (sin números sueltos, sin párrafos enteros).
    Si dudás, NO devuelve nada — antes que arrastrar basura al mapeo.
    """
    if not text:
        return {}

    structured: Dict[str, str] = {}
    # Claves aceptadas: 1-5 palabras con letras
    valid_key = re.compile(r"^[A-Za-zÀ-ÿñÑ][A-Za-zÀ-ÿñÑ0-9\s]{1,40}$")

    for line in text.split("\n"):
        line = line.strip()
        if not line or len(line) > 200 or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key = key.strip()
        value = value.strip()
        if not value or len(value) > 200:
            continue
        if not valid_key.match(key):
            continue
        kl = key.lower()
        if any(skip in kl for skip in ("página", "page", "fecha:", "hora:")):
            continue
        norm_key = re.sub(r"\s+", "_", kl)[:50]
        if norm_key not in structured:
            structured[norm_key] = value

    logger.info(f"Extracción fallback (no-IA): {len(structured)} pares")
    return structured
