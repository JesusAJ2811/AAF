"""
AAF - Cliente IA unificado.
Detecta el proveedor por el formato de API_KEY:
  - sk-...   → OpenAI (gpt-4o)
  - AIza...  → Gemini (intenta 2.5, 1.5-pro, 1.5-flash)

Compatible con openai>=1.40 (sin el bug del kwarg `proxies` de versiones viejas).
"""
import logging
import os
import re

logger = logging.getLogger(__name__)


class AIClient:
    def __init__(self):
        self._provider = None
        self._client = None
        self._model_name = None
        self._ready = False

    def _init(self):
        if self._ready:
            return
        api_key = os.environ.get("API_KEY", "").strip()
        if not api_key:
            raise ValueError("API_KEY no configurada en .env")
        if api_key.startswith("sk-"):
            self._init_openai(api_key)
        elif api_key.startswith("AIza"):
            self._init_gemini(api_key)
        else:
            # Intentar como OpenAI por defecto
            self._init_openai(api_key)
        self._ready = True

    # ── OpenAI ────────────────────────────────────────────────────────────
    def _init_openai(self, api_key: str):
        try:
            from openai import OpenAI
        except ImportError:
            raise ImportError("Instala con: pip install --upgrade openai")
        # Solo pasamos api_key — sin proxies ni nada exótico que rompa
        # con versiones viejas o nuevas de httpx
        self._client = OpenAI(api_key=api_key)
        self._provider = "openai"
        self._model_name = "gpt-4o"
        logger.info("IA: OpenAI gpt-4o lista")

    # ── Gemini ────────────────────────────────────────────────────────────
    def _init_gemini(self, api_key: str):
        try:
            import google.generativeai as genai
        except ImportError:
            raise ImportError("Instala con: pip install google-generativeai")
        genai.configure(api_key=api_key)
        # Modelos vigentes a 2026 — gemini-2.0-flash fue deprecado, no lo usamos
        candidates = [
            "gemini-2.5-flash",
            "gemini-2.5-pro",
            "gemini-1.5-pro-latest",
            "gemini-1.5-flash-latest",
            "gemini-1.5-pro",
            "gemini-1.5-flash",
        ]
        last_err = None
        for name in candidates:
            try:
                m = genai.GenerativeModel(name)
                # Probar con una llamada mínima
                m.generate_content("ok", generation_config={"max_output_tokens": 3})
                self._client = m
                self._provider = "gemini"
                self._model_name = name
                logger.info(f"IA: Gemini {name} lista")
                return
            except Exception as e:
                last_err = e
                continue
        raise ValueError(f"Ningún modelo Gemini disponible. Último error: {last_err}")

    # ── API pública ───────────────────────────────────────────────────────
    def complete(self, prompt: str, temperature: float = 0.1, max_tokens: int = 2000) -> str:
        self._init()
        if self._provider == "openai":
            resp = self._client.chat.completions.create(
                model=self._model_name,
                messages=[{"role": "user", "content": prompt}],
                max_tokens=max_tokens,
                temperature=temperature,
            )
            return resp.choices[0].message.content or ""
        else:
            resp = self._client.generate_content(
                prompt,
                generation_config={
                    "temperature": temperature,
                    "max_output_tokens": max_tokens,
                },
            )
            return getattr(resp, "text", "") or ""

    def complete_with_image(self, prompt: str, image_bytes: bytes,
                            temperature: float = 0.1, max_tokens: int = 4000) -> str:
        self._init()
        import base64
        b64 = base64.b64encode(image_bytes).decode("utf-8")
        if self._provider == "openai":
            resp = self._client.chat.completions.create(
                model=self._model_name,
                messages=[{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}
                ]}],
                max_tokens=max_tokens,
                temperature=temperature,
            )
            return resp.choices[0].message.content or ""
        else:
            resp = self._client.generate_content(
                [prompt, {"mime_type": "image/png", "data": b64}],
                generation_config={"temperature": temperature, "max_output_tokens": max_tokens},
            )
            return getattr(resp, "text", "") or ""

    @property
    def provider(self):
        self._init()
        return self._provider

    @property
    def model_name(self):
        self._init()
        return self._model_name


_client = None


def get_ai_client() -> AIClient:
    global _client
    if _client is None:
        _client = AIClient()
    return _client


def clean_json(raw: str) -> str:
    """
    Limpia respuestas IA para parsear JSON.
    Maneja: markdown fences, texto antes/después, múltiples bloques JSON
    pegados, comentarios //, comas finales antes de } o ].
    """
    if not raw:
        return "{}"
    raw = raw.strip()

    # 1. Quitar fences markdown (incluso si hay varios)
    raw = re.sub(r"```(?:json|javascript|js)?\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"```", "", raw)
    raw = raw.strip()

    # 2. Quitar comentarios estilo // (la IA a veces los mete)
    raw = re.sub(r"//[^\n\r]*", "", raw)

    # 3. Encontrar el primer { o [ y extraer JSON balanceado
    def _extract_balanced(s: str, open_ch: str, close_ch: str) -> str:
        start = s.find(open_ch)
        if start < 0:
            return ""
        depth = 0
        in_str = False
        escape = False
        for i in range(start, len(s)):
            c = s[i]
            if escape:
                escape = False
                continue
            if c == "\\":
                escape = True
                continue
            if c == '"' and not escape:
                in_str = not in_str
                continue
            if in_str:
                continue
            if c == open_ch:
                depth += 1
            elif c == close_ch:
                depth -= 1
                if depth == 0:
                    return s[start:i + 1]
        return ""

    # Probar objeto primero, luego array
    candidate = _extract_balanced(raw, "{", "}") or _extract_balanced(raw, "[", "]")
    if not candidate:
        # Último recurso: rango bruto
        s = raw.find("{")
        e = raw.rfind("}") + 1
        if s >= 0 and e > s:
            candidate = raw[s:e]
        else:
            return "{}"

    # 4. Quitar comas finales: ,} y ,]
    candidate = re.sub(r",(\s*[}\]])", r"\1", candidate)
    return candidate
