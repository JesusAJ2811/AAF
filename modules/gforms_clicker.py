"""
AAF - Clicker para Google Forms.

Usa índice global de elementos (nth) — no depende de coordenadas porque éstas
cambian al hacer scroll. El índice en document.querySelectorAll('[role=radio]')
es estable.

Estructura de Google Forms:
  [data-params] (contenedor de pregunta)
    └── [role=heading] (texto)
    └── label > [role=radio] (opciones — el texto está en label.innerText)

Para CADA pregunta probamos 5 estrategias en orden para encontrar su valor:
  1. Label exacto (case-insensitive)
  2. Label parcial (uno contiene al otro)
  3. Por campo_id == container_index (gf_radio_N)
  4. Palabras clave en común
  5. IA con contexto de otras respuestas
"""
import logging
import re

logger = logging.getLogger(__name__)


def fill_google_form(page, mappings: list, log: list) -> int:
    """Llena un Google Form completo. Retorna cantidad de campos llenados."""
    filled = 0

    _scroll_load(page)
    page.wait_for_timeout(1500)

    questions = _extract_questions(page)
    log.append(f"📋 Google Forms: {len(questions)} preguntas detectadas")

    if not questions:
        log.append("⚠️ No se detectaron preguntas")
        return 0

    # Índices (multivalor: puede haber labels repetidos)
    by_label = {}      # label normalizado → lista de mappings
    by_campo_id = {}   # campo_id → mapping
    by_index = {}      # índice de orden → mapping

    for i, m in enumerate(mappings or []):
        nombre = (m.get("campo_nombre") or m.get("campo_id") or "").strip()
        cid = (m.get("campo_id") or "").strip()
        if nombre:
            key = nombre.lower()
            by_label.setdefault(key, []).append(m)
        if cid:
            by_campo_id[cid] = m
        by_index[i] = m

    for qi, q in enumerate(questions):
        valor = _find_value(q, qi, mappings or [], by_label, by_campo_id, by_index)

        if not valor:
            log.append(f"⚪ Sin valor para: '{q['question'][:50]}'")
            continue

        if q["type"] in ("radio", "scale"):
            success, msg = _click_radio(page, q, valor)
        elif q["type"] == "checkbox":
            success, msg = _click_checkbox(page, q, valor)
        else:
            success, msg = _fill_text(page, q, valor)

        log.append(msg)
        if success:
            filled += 1
        page.wait_for_timeout(350)

    return filled


# ══════════════════════════════════════════════════════════════════════════
# BÚSQUEDA DE VALOR PARA UNA PREGUNTA
# ══════════════════════════════════════════════════════════════════════════

def _find_value(q: dict, qi: int, mappings: list,
                by_label: dict, by_campo_id: dict, by_index: dict) -> str:
    """5 estrategias para encontrar el valor de una pregunta."""
    q_text = (q.get("question") or "").lower().strip()

    # 1. Label exacto
    if q_text in by_label:
        for m in by_label[q_text]:
            val = (m.get("valor") or "").strip()
            if val:
                return val

    # 2. Label parcial
    for label_key, ms in by_label.items():
        if not label_key:
            continue
        if label_key in q_text or q_text in label_key:
            for m in ms:
                val = (m.get("valor") or "").strip()
                if val:
                    return val

    # 3. campo_id == container_index → gf_radio_N
    qci = q.get("container_idx")
    if qci is not None:
        for prefix in ("gf_radio_", "gf_check_", "gf_input_"):
            cid = f"{prefix}{qci}"
            if cid in by_campo_id:
                val = (by_campo_id[cid].get("valor") or "").strip()
                if val:
                    return val

    # 4. Palabras clave en común (mínimo 2)
    STOP = {"que","de","el","la","los","las","un","una","es","en","a","y","o","se","te","tu","su","con","por","para"}
    q_words = set(re.findall(r'\w+', q_text)) - STOP
    best_val, best_score = "", 0
    for label_key, ms in by_label.items():
        l_words = set(re.findall(r'\w+', label_key)) - STOP
        score = len(q_words & l_words)
        if score > best_score:
            for m in ms:
                v = (m.get("valor") or "").strip()
                if v:
                    best_score = score
                    best_val = v
                    break
    if best_score >= 2 and best_val:
        return best_val

    # 5. Por índice de posición
    if qi in by_index:
        val = (by_index[qi].get("valor") or "").strip()
        if val:
            return val

    # 6. IA — último recurso para radio/checkbox/scale
    if q.get("options"):
        ai_val = _ai_pick(q["question"], q["options"], mappings)
        if ai_val:
            return ai_val

    return ""


# ══════════════════════════════════════════════════════════════════════════
# EXTRACCIÓN DE PREGUNTAS
# ══════════════════════════════════════════════════════════════════════════

def _extract_questions(page) -> list:
    """Extrae preguntas con índice global de cada opción."""
    return page.evaluate(r"""
    () => {
        const questions = [];
        let containers = Array.from(document.querySelectorAll('[data-params]'));
        if (containers.length === 0) {
            containers = Array.from(document.querySelectorAll('[jsmodel]'));
        }

        const allRadios = Array.from(document.querySelectorAll('[role=radio]'));
        const allChecks = Array.from(document.querySelectorAll('[role=checkbox]'));
        const allInputs = Array.from(document.querySelectorAll(
            'input[type=text], input[type=email], input[type=number], input[type=tel], textarea'
        ));

        const processed = new Set();
        let ci = 0;

        containers.forEach(container => {
            const key = container.outerHTML.substring(0, 60);
            if (processed.has(key)) return;
            processed.add(key);

            const heading = container.querySelector('[role=heading], .M7eMe, .z12JJ, h1, h2, h3, legend');
            if (!heading) return;
            const qText = (heading.innerText || '').trim().split('\n')[0].trim();
            if (!qText || qText.length < 2) return;

            // Radios
            const radios = Array.from(container.querySelectorAll('[role=radio]'));
            if (radios.length > 0) {
                const options = radios.map((r, i) => {
                    const lbl = r.closest('label');
                    let text = lbl ? lbl.innerText.trim().split('\n')[0].trim() : '';
                    if (!text) text = r.getAttribute('aria-label') || r.getAttribute('data-value') || ('Opción ' + (i+1));
                    return { text, global_index: allRadios.indexOf(r) };
                });
                questions.push({
                    question: qText, type: 'radio',
                    options, container_idx: ci,
                });
                ci++;
                return;
            }

            // Checkboxes
            const checks = Array.from(container.querySelectorAll('[role=checkbox]'));
            if (checks.length > 0) {
                const options = checks.map((c, i) => {
                    const lbl = c.closest('label');
                    let text = lbl ? lbl.innerText.trim().split('\n')[0].trim() : '';
                    if (!text) text = c.getAttribute('aria-label') || ('Opción ' + (i+1));
                    return { text, global_index: allChecks.indexOf(c) };
                });
                questions.push({
                    question: qText, type: 'checkbox',
                    options, container_idx: ci,
                });
                ci++;
                return;
            }

            // Text inputs
            const inp = container.querySelector(
                'input[type=text], input[type=email], input[type=number], input[type=tel], textarea'
            );
            if (inp) {
                questions.push({
                    question: qText, type: 'text', options: [],
                    input_global_index: allInputs.indexOf(inp),
                    container_idx: ci,
                });
                ci++;
            }
        });
        return questions;
    }
    """)


# ══════════════════════════════════════════════════════════════════════════
# ACCIONES
# ══════════════════════════════════════════════════════════════════════════

def _click_radio(page, question: dict, valor: str) -> tuple:
    options = question.get("options", [])
    q_short = question["question"][:50]

    opt = _match_opt(valor, options)
    if not opt:
        opt = _ai_pick_opt(question["question"], valor, options)

    if not opt:
        opts_text = [o["text"] for o in options]
        return False, f"⚠️ '{q_short}' — '{valor}' no coincide con {opts_text}"

    idx = opt["global_index"]
    try:
        page.evaluate(f"""
            () => {{
                const el = document.querySelectorAll('[role=radio]')[{idx}];
                if (el) el.scrollIntoView({{block:'center',behavior:'smooth'}});
            }}
        """)
        page.wait_for_timeout(400)
        page.evaluate(f"""
            () => {{
                const el = document.querySelectorAll('[role=radio]')[{idx}];
                if (el) {{
                    const lbl = el.closest('label');
                    if (lbl) lbl.click(); else el.click();
                }}
            }}
        """)
        page.wait_for_timeout(300)

        checked = page.evaluate(f"""
            () => document.querySelectorAll('[role=radio]')[{idx}]?.getAttribute('aria-checked')
        """)

        if checked != "true":
            # Fallback Playwright nativo
            el = page.locator('[role=radio]').nth(idx)
            el.scroll_into_view_if_needed()
            page.wait_for_timeout(200)
            el.click(timeout=3000)

        return True, f"🔘 '{q_short}' → '{opt['text']}'"
    except Exception as e:
        return False, f"⚠️ Error '{q_short}': {str(e)[:80]}"


def _click_checkbox(page, question: dict, valor: str) -> tuple:
    valores = [v.strip().lower() for v in str(valor).split(",")]
    q_short = question["question"][:50]
    clicked = []
    for opt in question.get("options", []):
        ot = opt["text"].lower()
        if any(v in ot or ot in v for v in valores):
            idx = opt["global_index"]
            try:
                page.evaluate(f"""
                    () => {{
                        const el = document.querySelectorAll('[role=checkbox]')[{idx}];
                        if (el) {{
                            el.scrollIntoView({{block:'center'}});
                            const lbl = el.closest('label');
                            if (lbl) lbl.click(); else el.click();
                        }}
                    }}
                """)
                page.wait_for_timeout(300)
                clicked.append(opt["text"])
            except Exception:
                pass
    if clicked:
        return True, f"☑️ '{q_short}' → {clicked}"
    return False, f"⚠️ Checkbox '{q_short}' sin coincidencias para '{valor}'"


def _fill_text(page, question: dict, valor: str) -> tuple:
    q_short = question["question"][:50]
    idx = question.get("input_global_index", 0)
    try:
        page.evaluate(f"""
            () => {{
                const inputs = document.querySelectorAll(
                    'input[type=text], input[type=email], input[type=number], input[type=tel], textarea'
                );
                const el = inputs[{idx}];
                if (el) el.scrollIntoView({{block:'center'}});
            }}
        """)
        page.wait_for_timeout(300)
        el = page.locator(
            'input[type=text], input[type=email], input[type=number], input[type=tel], textarea'
        ).nth(idx)
        el.click()
        page.wait_for_timeout(150)
        page.keyboard.press("Control+a")
        page.keyboard.type(str(valor), delay=35)
        return True, f"✍️ '{q_short}' = '{valor}'"
    except Exception as e:
        return False, f"⚠️ Error texto '{q_short}': {str(e)[:80]}"


# ══════════════════════════════════════════════════════════════════════════
# MATCHING DE OPCIONES (para click)
# ══════════════════════════════════════════════════════════════════════════

def _match_opt(valor: str, options: list) -> dict:
    """Encuentra la opción con mejor coincidencia. Igual que _find_option pero retorna dict."""
    if not valor or not options:
        return None
    v = str(valor).lower().strip()

    # Exacto
    for o in options:
        if o["text"].lower().strip() == v:
            return o

    # Contiene
    for o in options:
        t = o["text"].lower().strip()
        if v in t or t in v:
            return o

    # Rango numérico
    nums = re.findall(r'\d+', v)
    if nums:
        num = int(nums[0])
        for o in options:
            on = list(map(int, re.findall(r'\d+', o["text"])))
            if len(on) == 2 and on[0] <= num <= on[1]:
                return o
            tl = o["text"].lower()
            if len(on) == 1:
                if any(w in tl for w in ["más", "mas", "mayor", "+"]) and num >= on[0]:
                    return o
                if any(w in tl for w in ["menos", "menor"]) and num <= on[0]:
                    return o

    # Palabras clave
    STOP = {"de","el","la","y","o","un","una"}
    v_words = set(re.findall(r'\w+', v)) - STOP
    best, best_s = None, 0
    for o in options:
        t_words = set(re.findall(r'\w+', o["text"].lower())) - STOP
        s = len(v_words & t_words)
        if s > best_s:
            best_s, best = s, o
    if best_s > 0:
        return best

    return None


def _ai_pick(question: str, options: list, mappings: list) -> str:
    """IA elige la opción más apropiada para una pregunta."""
    try:
        from modules.ai_client import get_ai_client
        client = get_ai_client()
        opts_str = "\n".join(f"{i}. {o['text']}" for i, o in enumerate(options))
        ctx = "; ".join(f"{m.get('campo_nombre','')}={m.get('valor','')}"
                       for m in (mappings or []) if m.get("valor"))
        prompt = (
            f"Formulario. Contexto de otras respuestas: {ctx[:400]}\n"
            f"Pregunta: \"{question}\"\n"
            f"Opciones:\n{opts_str}\n"
            f"¿Cuál número (0-{len(options)-1}) es la más apropiada? Responde solo el número."
        )
        result = client.complete(prompt, temperature=0.1, max_tokens=10).strip()
        idx = int(re.findall(r'\d+', result)[0])
        if 0 <= idx < len(options):
            return options[idx]["text"]
    except Exception:
        pass
    return ""


def _ai_pick_opt(question: str, valor: str, options: list) -> dict:
    """IA elige la opción que corresponde al valor deseado."""
    try:
        from modules.ai_client import get_ai_client
        client = get_ai_client()
        opts_str = "\n".join(f"{i}. {o['text']}" for i, o in enumerate(options))
        prompt = (
            f"Pregunta: \"{question}\"\n"
            f"Respuesta deseada: \"{valor}\"\n"
            f"Opciones:\n{opts_str}\n"
            f"¿Cuál número (0-{len(options)-1}) corresponde mejor? Solo el número."
        )
        result = client.complete(prompt, temperature=0.1, max_tokens=10).strip()
        idx = int(re.findall(r'\d+', result)[0])
        if 0 <= idx < len(options):
            return options[idx]
    except Exception:
        pass
    return None


def _scroll_load(page):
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
        page.wait_for_timeout(600)
    except Exception:
        pass
