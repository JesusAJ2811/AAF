# AAF — Automatizador Avanzado de Formularios

Aplicación Flask que detecta, mapea y rellena formularios web (Google Forms y HTML estándar) a partir de IA, documentos (PDF / DOCX / imágenes) o una URL de información.

## Requisitos

- Python 3.10 o superior
- Google Chrome / Chromium (lo instala Playwright)
- Una API key de **OpenAI** (empieza con `sk-`) **o** **Google Gemini** (empieza con `AIza`)

## Instalación

```bash
# 1. Clonar / descomprimir y entrar al directorio
cd AAF_fixed

# 2. Crear entorno virtual
python -m venv venv
source venv/bin/activate          # Linux / macOS
# venv\Scripts\activate           # Windows

# 3. Instalar dependencias
pip install -r requirements.txt

# 4. Instalar Chromium para Playwright
playwright install chromium

# 5. Configurar variables de entorno
cp .env.example .env
# Edita .env y agrega tu API_KEY
```

### .env

```
API_KEY=sk-...                 # OpenAI  (o AIza... para Gemini)
SECRET_KEY=cambiame
DATABASE_URL=sqlite:///instance/aaf.db
```

## Ejecución

```bash
# (Solo la primera vez o tras actualizar el schema)
python migrate_db.py

python app.py
```

Abrí `http://127.0.0.1:5000` en tu navegador.

## Flujo

1. **Nueva automatización** → pegás la URL del formulario.
2. **Analizar** → AAF detecta los campos (Google Forms, HTML estándar, ARIA, OCR como último recurso).
3. **Fuente de datos** → elegís:
   - **IA**: describís un perfil/persona y la IA genera respuestas.
   - **Documentos**: subís PDF/DOCX/JPG y se extrae el texto.
   - **URL**: indicás una URL (Drive/Dropbox/HTML).
4. **Repeticiones** → cuántas veces ejecutar (1‒200). Si es modo IA y >1, podés generar respuestas distintas cada vez.
5. **Preview** → tabla editable. Los campos con opciones aparecen como select; los vacíos se pueden rellenar con IA bajo demanda.
6. **Ejecutar** → Playwright abre el formulario, llena los campos y captura screenshot.

## Estructura

```
AAF_fixed/
├── app.py                    # Flask app + todas las rutas/API
├── models.py                 # SQLAlchemy models
├── migrate_db.py             # ALTER TABLE para SQLite
├── requirements.txt
├── .env.example
├── modules/
│   ├── ai_client.py          # Cliente unificado OpenAI/Gemini
│   ├── form_analyzer.py      # Detección de campos (3 extractores + OCR)
│   ├── field_dedup.py        # Deduplicación segura (preserva gf_radio_/gf_check_)
│   ├── data_extractor.py     # URL, PDF, DOCX, imágenes
│   ├── smart_mapper.py       # Mapeo IA con validación de opciones
│   ├── gforms_clicker.py     # Click en Google Forms
│   ├── standard_filler.py    # Llenado de HTML estándar
│   ├── google_auth.py        # Storage state de Google
│   └── automation.py         # Orquestador
├── templates/
│   ├── base.html
│   ├── dashboard.html
│   ├── new_session.html
│   ├── processing.html       # Pipeline 4 pasos
│   ├── preview.html
│   ├── result.html
│   ├── google_auth.html
│   └── error.html
├── static/
│   └── css/aaf.css
├── uploads/                  # Archivos subidos por usuario
└── instance/
    └── aaf.db                # SQLite (creado al ejecutar)
```

## Bugs corregidos respecto a versiones anteriores

1. **Detección de 1 solo campo (`gf_radio_0`)** — el dedup tenía un set de prefijos generados (`gf_radio_`, `gf_check_`, etc.) y los preservaba en vez de colapsarlos. Ahora se conservan todos los `gf_radio_N`.
2. **Solo el primer campo llenado** — `gforms_clicker._build_mappings_by_label` ahora usa `setdefault(label, []).append(m)` en vez de sobreescribir.
3. **Opción incorrecta ("24" en vez de "18-25")** — `smart_mapper._find_option` valida la respuesta de la IA contra las opciones reales con 4 estrategias (exacta, contiene, rango numérico, overlap de keywords).
4. **CSRF 400** — todas las llamadas `fetch` mandan header `X-CSRFToken` y el meta tag `<meta name="csrf-token">` está en `base.html`.
5. **Gemini deprecado** — `ai_client.py` prueba `gemini-2.5-flash`, `gemini-2.5-pro`, `gemini-1.5-pro-latest`, etc., en orden.
6. **`proxies` kwarg en OpenAI** — `requirements.txt` fija `openai>=1.40.0`; `AIClient` solo pasa `api_key`.
7. **429 (quota)** — mensajes de error claros; fallback a `_local_map()` si la IA falla.
8. **Sin repeticiones / sin sección de docs/URL / IA siempre llenaba** — UI rediseñada: en el paso 2 elegís modo (IA, docs, URL) + número de repeticiones. El endpoint `/api/ai-fill-preview` SOLO llena los campos vacíos: si tus datos cubrieron todo, la IA no toca nada.
9. **Facebook / Crunchyroll** — `_standard_html_extractor` agrupa radios por `name`, sigue `closest('label')`, y solo cae a OCR si detecta `<2` campos.
10. **`BuildError: process_data`** — la ruta se renombró a `session_process` y el dashboard usa ese nombre.
11. **`csrf_exempt` ImportError** — no se usa; CSRF se valida vía header en todas las llamadas fetch.
12. **`Unexpected token '<'`** — `@app.errorhandler(CSRFError)` y los handlers 404/500 devuelven JSON cuando la ruta empieza con `/api/`.
13. **`onUrl is not defined`** — `processing.html` se reescribió desde cero con sintaxis limpia y un único event listener `DOMContentLoaded`.
14. **Extracción de PDF rota / IA inventaba datos** — `data_extractor.py` importaba `modules.pdf_parser` que **no existía**; el `try/except` silenciaba el `ImportError` y devolvía texto vacío. Como resultado el preview se llenaba con respuestas inventadas por la IA. Ahora:
    - Nuevo `modules/pdf_parser.py` con `pdfplumber` + `PyMuPDF` y rasterización a PNG cuando el PDF es escaneado (INE, identificaciones, comprobantes).
    - Nuevo `modules/ai_doc_mapper.py` que en una sola llamada manda a la IA el esquema de campos + texto del documento + imágenes (vision) y pide JSON `{id: valor_del_doc_o_null}` con la regla explícita **no inventar nada**.
    - Validación por tipo: CURP (regex 18 chars), RFC, email, teléfono MX, fecha; opciones radio matchean por exacto/normalizado/rango numérico.
    - Si la IA devuelve algo que no pasa validación, el campo queda vacío con `source: "rejected"` en vez de propagar basura.
15. **Login de Google bloqueado por anti-bot** — Google bloquea el flujo email/password en navegadores con flags de automation. Ahora `google_auth.py` usa `launch_persistent_context` con un user_data_dir dedicado en `google_profile/`, anti-detección (oculta `navigator.webdriver`, quita `--enable-automation`, canal Chrome real si está disponible) y **login manual** del usuario en la ventana. El perfil persiste indefinidamente; `automation.py` y `form_analyzer.py` reusan el mismo perfil.

## Autenticación con Google (opcional)

Para Google Forms que requieran cuenta:

1. Ir a `/google-auth`.
2. (Opcional) Escribir el email para precargarlo.
3. Hacer click en **Abrir Chrome para login** → se abre una ventana real de Chrome (no Chromium si Chrome está instalado) con un perfil dedicado en `google_profile/`.
4. Hacer login **manualmente** (incluyendo 2FA). AAF nunca recibe tu contraseña.
5. Cuando la URL llega a `myaccount.google.com` o aparece la cookie `__Secure-1PSID`, AAF marca la sesión como activa y cierra la ventana.
6. En todas las automatizaciones siguientes, AAF abre el mismo perfil → sesión viva sin volver a loguearte. Cuando Google rote tokens o expire la sesión, simplemente repetí los pasos 1-5.

> **Por qué el flujo viejo (email+password) ya no funciona:** Google detecta `navigator.webdriver=true` y `--enable-automation` que Playwright inyecta por defecto, y bloquea el login con el mensaje *"Este navegador o app puede no ser seguro"*. Además, el `storage_state` que guardábamos antes (solo cookies) era invalidado por Google a las pocas horas. Con `launch_persistent_context` persistimos todo el perfil de Chrome y la sesión dura tanto como duraría un login normal.

## Troubleshooting

- **`playwright._impl._errors.Error: Executable doesn't exist`** → corre `playwright install chromium`.
- **DB schema desactualizado** → corre `python migrate_db.py`.
- **API key inválida** → revisa `.env`; si es Gemini debe empezar con `AIza`, si es OpenAI con `sk-`.
- **Formulario no detectado** → activá la autenticación de Google si requiere login, o probá con la URL del `viewform` directamente.

## Licencia

Uso interno / educativo.
