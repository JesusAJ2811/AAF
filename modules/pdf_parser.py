"""
AAF - Parser robusto de PDFs.

Estrategia:
  1. pdfplumber para texto con orden de lectura y tablas (lo más fiel).
  2. PyMuPDF (fitz) como fallback si pdfplumber falla / devuelve texto vacío.
  3. Si el PDF tiene poco texto (PDF escaneado tipo INE), renderiza cada
     página como PNG para que la IA con visión pueda leerla.

Devuelve un dict con:
  - text        : str  -> texto plano consolidado de todas las páginas
  - pages_text  : list -> texto por página
  - page_images : list[bytes]  -> PNGs por página (solo si has_images)
  - has_images  : bool -> True si conviene mandarlo a IA vision
  - n_pages     : int
  - source      : "pdfplumber" | "pymupdf" | "ocr_only"
"""
import io
import logging
import os
from typing import Dict, List

logger = logging.getLogger(__name__)


# Umbral: si el texto extraído tiene menos de N caracteres por página,
# asumimos que el PDF es mayormente imagen (escaneado) y rasterizamos.
_MIN_CHARS_PER_PAGE = 80


def extract_text_from_pdf(filepath: str) -> str:
    """API simple de compatibilidad: solo devuelve el texto plano."""
    data = parse_pdf(filepath)
    return data.get("text", "")


def parse_pdf(filepath: str) -> Dict:
    """API completa: texto + imágenes por página si hace falta."""
    if not os.path.exists(filepath):
        logger.warning(f"PDF no existe: {filepath}")
        return _empty_result()

    pages_text: List[str] = []
    n_pages = 0
    source = "pdfplumber"

    # ── 1. pdfplumber ────────────────────────────────────────────────────
    try:
        import pdfplumber
        with pdfplumber.open(filepath) as pdf:
            n_pages = len(pdf.pages)
            for page in pdf.pages:
                try:
                    t = page.extract_text(x_tolerance=2, y_tolerance=2) or ""
                except Exception:
                    t = ""
                pages_text.append(t)
    except Exception as e:
        logger.warning(f"pdfplumber falló para {filepath}: {e}")
        pages_text = []

    # ── 2. PyMuPDF como fallback si pdfplumber no extrajo nada ──────────
    if not pages_text or sum(len(t) for t in pages_text) < 20:
        try:
            import fitz  # PyMuPDF
            doc = fitz.open(filepath)
            n_pages = doc.page_count
            pages_text = [doc[i].get_text("text") or "" for i in range(n_pages)]
            doc.close()
            source = "pymupdf"
        except Exception as e:
            logger.warning(f"PyMuPDF falló para {filepath}: {e}")

    full_text = "\n\n".join(pages_text).strip()

    # ── 3. ¿Es escaneado? ───────────────────────────────────────────────
    avg_chars = (len(full_text) / max(1, n_pages)) if n_pages else 0
    has_images = avg_chars < _MIN_CHARS_PER_PAGE

    page_images: List[bytes] = []
    if has_images:
        page_images = _render_pages_to_png(filepath)
        if page_images and not full_text:
            source = "ocr_only"

    logger.info(
        f"PDF parseado [{source}]: {n_pages} pag, {len(full_text)} chars, "
        f"has_images={has_images}, imgs={len(page_images)}"
    )

    return {
        "text": full_text,
        "pages_text": pages_text,
        "page_images": page_images,
        "has_images": has_images,
        "n_pages": n_pages,
        "source": source,
    }


def _render_pages_to_png(filepath: str, dpi: int = 180, max_pages: int = 5) -> List[bytes]:
    """
    Convierte hasta `max_pages` páginas a PNG (bytes) para mandarlas a IA vision.
    Limitamos para no sobrecargar a la IA con docs gigantes.
    """
    images: List[bytes] = []
    try:
        import fitz  # PyMuPDF
        doc = fitz.open(filepath)
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        n = min(doc.page_count, max_pages)
        for i in range(n):
            try:
                pix = doc[i].get_pixmap(matrix=mat, alpha=False)
                images.append(pix.tobytes("png"))
            except Exception as e:
                logger.warning(f"No pude renderizar página {i}: {e}")
        doc.close()
    except Exception as e:
        logger.warning(f"PyMuPDF no disponible para renderizar: {e}")
    return images


def _empty_result() -> Dict:
    return {
        "text": "",
        "pages_text": [],
        "page_images": [],
        "has_images": False,
        "n_pages": 0,
        "source": "none",
    }


def extract_text_and_images_from_image(filepath: str) -> Dict:
    """
    Para archivos que ya son imagen (JPG, PNG, WEBP) — los empaquetamos como si
    fueran un PDF escaneado de una sola página para que ai_doc_mapper los
    procese con vision igual que un INE.
    """
    try:
        with open(filepath, "rb") as f:
            data = f.read()
        # Si no es PNG, normalizamos con Pillow para que todo lo que mandemos
        # a la IA sea PNG (más compatible).
        if not filepath.lower().endswith(".png"):
            try:
                from PIL import Image
                buf = io.BytesIO()
                Image.open(io.BytesIO(data)).convert("RGB").save(buf, format="PNG")
                data = buf.getvalue()
            except Exception:
                pass
        return {
            "text": "",
            "pages_text": [],
            "page_images": [data],
            "has_images": True,
            "n_pages": 1,
            "source": "image",
        }
    except Exception as e:
        logger.error(f"No pude leer imagen {filepath}: {e}")
        return _empty_result()
