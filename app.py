"""
AAF - Automatizador Avanzado de Formularios.
Aplicación Flask principal.
"""
import json
import logging
import os
from datetime import datetime

from dotenv import load_dotenv
from flask import (Flask, Response, flash, jsonify, redirect, render_template,
                   request, url_for)
from flask_wtf.csrf import CSRFProtect, CSRFError
from werkzeug.utils import secure_filename

from models import AutomationSession, FormField, db

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("AAF")

UPLOAD_FOLDER = os.path.join(os.path.dirname(__file__), "uploads")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)


# ══════════════════════════════════════════════════════════════════════════
# FACTORY
# ══════════════════════════════════════════════════════════════════════════

def create_app() -> Flask:
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "aaf-dev-secret-cambia-esto")
    app.config["SQLALCHEMY_DATABASE_URI"] = os.environ.get("DATABASE_URL", "sqlite:///aaf.db")
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
    app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024
    app.config["WTF_CSRF_TIME_LIMIT"] = 3600 * 4  # 4 horas

    db.init_app(app)
    csrf = CSRFProtect(app)

    with app.app_context():
        db.create_all()
        logger.info("Base de datos inicializada")

    @app.context_processor
    def inject_globals():
        return {"now": datetime.now()}

    # ── Devolver JSON en errores CSRF para que fetch no rompa con "Unexpected token '<'"
    @app.errorhandler(CSRFError)
    def handle_csrf_error(e):
        logger.warning(f"CSRF error: {e.description}")
        if request.path.startswith("/api/") or _wants_json():
            return jsonify({"success": False, "error": "CSRF token inválido o expirado",
                           "csrf_error": True}), 400
        flash("Sesión expirada — recarga la página.", "warning")
        return redirect(url_for("index"))

    @app.errorhandler(404)
    def not_found(e):
        if request.path.startswith("/api/") or _wants_json():
            return jsonify({"success": False, "error": "No encontrado"}), 404
        return render_template("error.html", code=404, message="Página no encontrada"), 404

    @app.errorhandler(500)
    def server_error(e):
        logger.error(f"500: {e}", exc_info=True)
        if request.path.startswith("/api/") or _wants_json():
            return jsonify({"success": False, "error": str(e)}), 500
        return render_template("error.html", code=500, message="Error interno"), 500

    # ══════════════════════════════════════════════════════════════════════
    # PÁGINAS
    # ══════════════════════════════════════════════════════════════════════

    @app.route("/")
    def index():
        sessions = AutomationSession.query.order_by(
            AutomationSession.created_at.desc()
        ).limit(20).all()
        return render_template("dashboard.html", sessions=sessions)

    @app.route("/new", methods=["GET"])
    @app.route("/new-session", methods=["GET"])
    def new_session():
        return render_template("new_session.html")

    @app.route("/new", methods=["POST"])
    @app.route("/new-session", methods=["POST"])
    def create_session():
        try:
            form_url = (request.form.get("form_url") or "").strip()
            if not form_url:
                flash("La URL del formulario es requerida.", "danger")
                return redirect(url_for("new_session"))

            s = AutomationSession(
                form_url=form_url,
                status="pending",
                fill_mode="ai",
                execution_mode="manual",
                repetition_index=1,
                total_repetitions=1,
            )
            db.session.add(s)
            db.session.commit()
            return redirect(url_for("session_process", session_id=s.id))

        except Exception as e:
            logger.error(f"Error creando sesión: {e}", exc_info=True)
            flash(f"Error: {e}", "danger")
            return redirect(url_for("new_session"))

    @app.route("/process/<int:session_id>")
    @app.route("/session/<int:session_id>/process")
    def session_process(session_id):
        s = AutomationSession.query.get_or_404(session_id)
        return render_template("processing.html", session=s)

    @app.route("/preview/<int:session_id>")
    @app.route("/session/<int:session_id>/preview")
    def preview_session(session_id):
        s = AutomationSession.query.get_or_404(session_id)
        fields = FormField.query.filter_by(session_id=session_id).all()
        extracted_data = json.loads(s.extracted_data_json) if s.extracted_data_json else {}
        mappings = json.loads(s.mappings_json) if s.mappings_json else []
        from modules.smart_mapper import _normalize
        mappings = _normalize(mappings)
        return render_template(
            "preview.html", session=s, fields=fields,
            execution_mode=s.execution_mode,
            extracted_data=extracted_data, mappings=mappings,
        )

    @app.route("/result/<int:session_id>")
    def result(session_id):
        s = AutomationSession.query.get_or_404(session_id)
        return render_template("result.html", session=s)

    @app.route("/session/<int:session_id>/delete", methods=["POST"])
    def delete_session(session_id):
        s = AutomationSession.query.get_or_404(session_id)
        FormField.query.filter_by(session_id=session_id).delete()
        db.session.delete(s)
        db.session.commit()
        flash("Sesión eliminada.", "info")
        return redirect(url_for("index"))

    # ══════════════════════════════════════════════════════════════════════
    # API
    # ══════════════════════════════════════════════════════════════════════

    @app.route("/api/analyze-form/<int:session_id>", methods=["POST"])
    @app.route("/api/full-analyze/<int:session_id>", methods=["POST"])
    def api_analyze_form(session_id):
        """Analiza el formulario, detecta campos y los guarda en BD."""
        s = AutomationSession.query.get_or_404(session_id)
        try:
            from modules.form_analyzer import analyze_form
            from modules.field_dedup import deduplicate_fields

            s.status = "analyzing"
            db.session.commit()

            result = analyze_form(s.form_url)
            if not result.get("success"):
                s.status = "error"
                s.error_message = result.get("error", "Error desconocido")
                db.session.commit()
                return jsonify({
                    "success": False,
                    "error": result.get("error", "No se pudo analizar el formulario"),
                }), 500

            raw_fields = result.get("fields", [])
            # Después de obtener raw_fields, agrega:
            logger.info("=== CAMPOS CRUDOS DEL FORMULARIO ===")
            for i, f in enumerate(raw_fields[:5]):
                logger.info(f"Campo {i}: id={f.get('id')}, label={f.get('label')}, type={f.get('type')}")
            fields = deduplicate_fields(raw_fields)

            # Borrar campos previos y guardar nuevos
            FormField.query.filter_by(session_id=session_id).delete()
            for f in fields:
                ff = FormField(
                    session_id=session_id,
                    field_id=f.get("id") or "",
                    field_name=f.get("name") or "",
                    field_type=f.get("type") or "text",
                    field_label=f.get("label") or "",
                    field_required=bool(f.get("required")),
                    field_selector=f.get("selector") or "",
                    field_options=json.dumps(f.get("options", []), ensure_ascii=False),
                )
                db.session.add(ff)

            s.form_title = result.get("title", "")
            s.form_field_count = len(fields)
            s.has_captcha = bool(result.get("has_captcha"))
            s.is_multipagina = bool(result.get("pagination", {}).get("is_multipagina"))
            s.status = "pending"  # listo para mapeo
            db.session.commit()

            return jsonify({
                "success": True,
                "title": s.form_title,
                "field_count": len(fields),
                "fields": [f if isinstance(f, dict) else _field_to_dict(f) for f in fields],
                "has_captcha": s.has_captcha,
                "is_multipagina": s.is_multipagina,
            })

        except Exception as e:
            logger.error(f"Error analyze-form: {e}", exc_info=True)
            s.status = "error"
            s.error_message = str(e)
            db.session.commit()
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route("/api/update-session-config/<int:session_id>", methods=["POST"])
    def api_update_session_config(session_id):
        """Actualiza fill_mode, contexto, archivos subidos, info_url, repeticiones."""
        s = AutomationSession.query.get_or_404(session_id)
        try:
            # Soporta JSON y FormData (porque archivos van en FormData)
            if request.is_json:
                data = request.get_json(silent=True) or {}
                fill_mode = data.get("fill_mode", s.fill_mode or "ai")
                form_context = data.get("form_context") or s.form_context or ""
                info_url = data.get("info_url") or s.info_url or ""
                reps = int(data.get("repetitions") or s.total_repetitions or 1)
            else:
                fill_mode = request.form.get("fill_mode", s.fill_mode or "ai")
                form_context = request.form.get("form_context", s.form_context or "")
                info_url = request.form.get("info_url", s.info_url or "")
                reps = int(request.form.get("repetitions") or s.total_repetitions or 1)

            reps = max(1, min(100, reps))

            # Archivos subidos
            saved_paths = []
            if not request.is_json:
                files = request.files.getlist("source_files")
                for f in files:
                    if f and f.filename:
                        safe = secure_filename(f.filename)
                        # Anteponer session_id para evitar colisiones
                        safe = f"{session_id}_{safe}"
                        path = os.path.join(UPLOAD_FOLDER, safe)
                        f.save(path)
                        saved_paths.append(path)

            s.fill_mode = fill_mode
            s.form_context = form_context or None
            s.info_url = info_url or None
            s.total_repetitions = reps

            if saved_paths:
                prev = json.loads(s.source_files_json) if s.source_files_json else []
                merged = prev + saved_paths
                s.source_files_json = json.dumps(merged, ensure_ascii=False)

            db.session.commit()
            return jsonify({
                "success": True,
                "fill_mode": s.fill_mode,
                "files_saved": len(saved_paths),
                "total_files": len(json.loads(s.source_files_json)) if s.source_files_json else 0,
                "repetitions": s.total_repetitions,
            })

        except Exception as e:
            logger.error(f"Error update-session-config: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route("/api/extract-data/<int:session_id>", methods=["POST"])
    def api_extract_data(session_id):
        """
        Extrae datos de la fuente configurada (docs o URL).

        En modo `docs`:
          - Usa el pipeline IA (ai_doc_mapper) que lee texto + imágenes del
            documento con visión y devuelve valores POR CAMPO ya validados.
          - Guarda los mappings directamente en mappings_json para que el
            siguiente paso (/api/map-fields) sólo los confirme.

        En modo `web`:
          - Extrae texto plano de la URL (mismo flujo viejo, fallback regex
            conservador). NO inventa nada.
        """
        s = AutomationSession.query.get_or_404(session_id)
        try:
            from modules.data_extractor import consolidate_sources, extract_from_url, extract_structured_data

            # ── MODO DOCS: pipeline IA con validación ─────────────────────
            if s.fill_mode == "docs":
                paths = json.loads(s.source_files_json) if s.source_files_json else []
                paths = [p for p in paths if os.path.exists(p)]
                if not paths:
                    s.extracted_data_json = "{}"
                    db.session.commit()
                    return jsonify({"success": True, "data": {},
                                    "warning": "Sin documentos subidos"})

                fields = FormField.query.filter_by(session_id=session_id).all()
                if not fields:
                    return jsonify({"success": False,
                                    "error": "Primero hay que analizar el formulario"}), 400
                form_fields = [_field_to_dict(f) for f in fields]

                from modules.ai_doc_mapper import map_documents_to_fields
                mappings, debug = map_documents_to_fields(
                    form_fields=form_fields,
                    doc_paths=paths,
                    form_context=s.form_context or "",
                    form_title=s.form_title or "",
                )

                # Datos extraídos = sólo los valores que pasaron validación
                extracted = {m["campo_id"]: m["valor"]
                             for m in mappings if m.get("valor")}
                s.extracted_data_json = json.dumps(extracted, ensure_ascii=False)
                s.mappings_json = json.dumps(mappings, ensure_ascii=False)
                s.status = "mapped"
                db.session.commit()

                return jsonify({
                    "success": True,
                    "data": extracted,
                    "has_data": bool(extracted),
                    "mappings": mappings,
                    "debug": debug,
                    "warning": ("Ningún campo pudo extraerse del documento. "
                                "Editá manualmente en preview.") if not extracted else None,
                })

            # ── MODO WEB (URL): texto plano + regex conservador ───────────
            url_text = ""
            if s.fill_mode == "web" and s.info_url:
                url_text = extract_from_url(s.info_url)

            consolidated = consolidate_sources(url_text, "")
            s.source_text_cache = consolidated or ""

            if not consolidated.strip():
                s.extracted_data_json = "{}"
                db.session.commit()
                return jsonify({"success": True, "data": {},
                                "warning": "Sin fuente de datos"})

            structured = extract_structured_data(consolidated)
            s.extracted_data_json = json.dumps(structured, ensure_ascii=False)
            db.session.commit()

            return jsonify({
                "success": True,
                "data": structured,
                "has_data": bool(structured),
                "text_preview": consolidated[:500],
            })

        except Exception as e:
            logger.error(f"Error extract-data: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500
    @app.route("/api/map-fields/<int:session_id>", methods=["POST"])
    def api_map_fields(session_id):
        """Mapea datos extraídos a campos del formulario.

        - Si el modo es `docs`, los mappings ya los generó /api/extract-data
          usando el pipeline IA con validación. Acá sólo los devolvemos.
        - Si el modo es `web` o `ai`, mapeamos con smart_mapper como antes.
        """
        s = AutomationSession.query.get_or_404(session_id)
        fields = FormField.query.filter_by(session_id=session_id).all()
        if not fields:
            return jsonify({"success": False, "error": "Sin campos detectados"}), 400

        try:
            # MODO DOCS: confiar en lo que ya generó ai_doc_mapper
            if s.fill_mode == "docs" and s.mappings_json:
                mappings = json.loads(s.mappings_json)
                return jsonify({
                    "success": True,
                    "mappings": mappings,
                    "total": len(mappings),
                    "filled": sum(1 for m in mappings if m.get("valor")),
                    "from_ai_doc_mapper": True,
                })

            from modules.smart_mapper import map_with_context
            from modules.field_dedup import deduplicate_mappings

            form_fields = [_field_to_dict(f) for f in fields]
            extracted = json.loads(s.extracted_data_json) if s.extracted_data_json else {}
            context = s.form_context or ""

            mappings = map_with_context(form_fields, extracted, context)
            mappings = deduplicate_mappings(mappings)

            s.mappings_json = json.dumps(mappings, ensure_ascii=False)
            s.status = "mapped"
            db.session.commit()

            return jsonify({
                "success": True,
                "mappings": mappings,
                "total": len(mappings),
                "filled": sum(1 for m in mappings if m.get("valor")),
            })

        except Exception as e:
            logger.error(f"Error map-fields: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route("/api/update-mapping/<int:session_id>", methods=["POST"])
    def api_update_mapping(session_id):
        """Actualiza el valor de un campo individual desde el preview."""
        s = AutomationSession.query.get_or_404(session_id)
        data = request.get_json(silent=True) or {}
        mappings = json.loads(s.mappings_json) if s.mappings_json else []
        campo_id = data.get("campo_id", "")
        nuevo_valor = data.get("valor", "")
        for m in mappings:
            if m.get("campo_id") == campo_id:
                m["valor"] = nuevo_valor
                m["confianza"] = "alta"
                m["edited"] = True
                break
        else:
            return jsonify({"success": False, "error": "campo_id no encontrado"}), 404
        s.mappings_json = json.dumps(mappings, ensure_ascii=False)
        db.session.commit()
        return jsonify({"success": True, "campo_id": campo_id, "valor": nuevo_valor})

    @app.route("/api/ai-fill-preview/<int:session_id>", methods=["POST"])
    def api_ai_fill_preview(session_id):
        """
        La IA genera valores para los campos VACÍOS del preview.
        Solo se llama cuando no hay docs/URL — comportamiento descrito en el
        requisito #8: si hay datos, NO se rellena con IA.
        """
        s = AutomationSession.query.get_or_404(session_id)
        fields = FormField.query.filter_by(session_id=session_id).all()
        if not fields:
            return jsonify({"success": False, "error": "Sin campos"}), 400

        try:
            from modules.ai_client import get_ai_client, clean_json
            client = get_ai_client()

            mappings = json.loads(s.mappings_json) if s.mappings_json else []
            # Solo procesar campos vacíos
            empty = [m for m in mappings if not (m.get("valor") or "").strip()]
            if not empty:
                return jsonify({
                    "success": True, "updated": 0,
                    "message": "Todos los campos ya tienen valor",
                })

            campos_info = [{
                "id": m.get("campo_id"),
                "label": m.get("campo_nombre") or m.get("label"),
                "tipo": m.get("tipo") or m.get("field_type"),
                "opciones": [
                    (o.get("text") or o.get("value") or "") if isinstance(o, dict) else str(o)
                    for o in (m.get("options") or [])
                ],
            } for m in empty]

            prompt = f"""Formulario: "{s.form_title or s.form_url}"
{('Contexto: ' + s.form_context) if s.form_context else ''}

Genera valores REALISTAS en español mexicano para los siguientes campos vacíos.
Para campos con opciones: el valor DEBE ser texto EXACTO de una opción.

CAMPOS:
{json.dumps(campos_info, ensure_ascii=False, indent=2)}

Responde SOLO JSON sin markdown:
{{"valores":[{{"id":"id","valor":"valor"}}]}}"""

            raw = client.complete(prompt, temperature=0.4, max_tokens=2000)
            data = json.loads(clean_json(raw))
            valores = {v["id"]: v["valor"] for v in data.get("valores", []) if v.get("id")}

            updated = 0
            for m in mappings:
                fid = m.get("campo_id", "")
                if fid in valores and not (m.get("valor") or "").strip():
                    # Validar contra opciones si las hay
                    opts = m.get("options") or []
                    val = valores[fid]
                    if opts:
                        from modules.smart_mapper import _find_option
                        matched = _find_option(val, opts)
                        if matched:
                            val = matched
                    m["valor"] = val
                    m["ai_suggested"] = True
                    m["confianza"] = "media"
                    updated += 1

            s.mappings_json = json.dumps(mappings, ensure_ascii=False)
            db.session.commit()
            # Re-normalizar para refrescar campo confidence numérica
            from modules.smart_mapper import _normalize
            return jsonify({
                "success": True,
                "updated": updated,
                "mappings": _normalize(mappings),
            })

        except Exception as e:
            logger.error(f"Error ai-fill-preview: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route("/api/clone-session/<int:session_id>", methods=["POST"])
    def api_clone_session(session_id):
        """Clona una sesión para hacer múltiples repeticiones distintas."""
        s = AutomationSession.query.get_or_404(session_id)
        data = request.get_json(silent=True) or {}
        new_rep_index = int(data.get("repetition_index", 1))
        regenerate_with_ai = bool(data.get("regenerate", False))

        try:
            clone = AutomationSession(
                form_url=s.form_url,
                form_title=s.form_title,
                form_field_count=s.form_field_count,
                has_captcha=s.has_captcha,
                is_multipagina=s.is_multipagina,
                fill_mode=s.fill_mode,
                info_url=s.info_url,
                source_files_json=s.source_files_json,
                source_text_cache=s.source_text_cache,
                form_context=s.form_context,
                execution_mode=s.execution_mode,
                extracted_data_json=s.extracted_data_json,
                mappings_json=s.mappings_json,
                repetition_index=new_rep_index,
                total_repetitions=s.total_repetitions,
                status="mapped",
            )
            db.session.add(clone)
            db.session.flush()

            # Copiar campos
            for f in FormField.query.filter_by(session_id=session_id).all():
                db.session.add(FormField(
                    session_id=clone.id,
                    field_id=f.field_id, field_name=f.field_name,
                    field_type=f.field_type, field_label=f.field_label,
                    field_required=f.field_required, field_selector=f.field_selector,
                    field_options=f.field_options,
                ))

            db.session.commit()

            # Si se pide regenerar con IA, re-mapear para variar valores
            if regenerate_with_ai and s.fill_mode == "ai":
                try:
                    from modules.smart_mapper import map_with_context
                    fields = FormField.query.filter_by(session_id=clone.id).all()
                    form_fields = [_field_to_dict(f) for f in fields]
                    extracted = json.loads(clone.extracted_data_json) if clone.extracted_data_json else {}
                    ctx = (clone.form_context or "") + f"\n\nRepetición #{new_rep_index}: usa datos DIFERENTES a las anteriores."
                    mappings = map_with_context(form_fields, extracted, ctx)
                    clone.mappings_json = json.dumps(mappings, ensure_ascii=False)
                    db.session.commit()
                except Exception as e:
                    logger.warning(f"Re-mapeo en clon falló: {e}")

            return jsonify({
                "success": True,
                "new_session_id": clone.id,
                "repetition_index": new_rep_index,
            })
        except Exception as e:
            logger.error(f"Error clone-session: {e}", exc_info=True)
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route("/api/execute/<int:session_id>", methods=["POST"])
    def api_execute(session_id):
        """Ejecuta el llenado con Playwright."""
        s = AutomationSession.query.get_or_404(session_id)
        try:
            from modules.automation import execute_automation
            if not s.mappings_json:
                return jsonify({"success": False, "error": "Sin mapeo — primero ejecuta el mapeo"}), 400

            mappings = json.loads(s.mappings_json)
            s.status = "executing"
            db.session.commit()

            data = request.get_json(silent=True) or {}
            result = execute_automation(
                form_url=s.form_url,
                mappings=mappings,
                # DEFAULT: NO enviar y NO cerrar la pestaña. El usuario revisa
                # y envía a mano. Si quieren auto-submit, pasan auto_submit=true.
                submit=data.get("auto_submit", False),
                only_submit=data.get("only_submit", False),
                context=s.form_context or "",
                headless=data.get("headless", False),
                keep_open=data.get("keep_open", True),
            )

            s.status = "completed" if result.get("success") else "error"
            s.automation_log = "\n".join(result.get("log", []))
            s.final_url = result.get("final_url", "")
            s.pages_processed = result.get("pages_processed", 0)
            if not result.get("success"):
                s.error_message = result.get("error", "")
            db.session.commit()

            return jsonify({
                "success": result.get("success", False),
                "log": result.get("log", []),
                "screenshot_b64": result.get("screenshot_b64", ""),
                "final_url": result.get("final_url", ""),
                "pages_processed": result.get("pages_processed", 0),
                "fields_filled": result.get("fields_filled", 0),
                "error": result.get("error"),
            })

        except Exception as e:
            logger.error(f"Error execute: {e}", exc_info=True)
            s.status = "error"
            s.error_message = str(e)
            db.session.commit()
            return jsonify({"success": False, "error": str(e)}), 500

    @app.route("/api/export-json/<int:session_id>")
    def api_export_json(session_id):
        s = AutomationSession.query.get_or_404(session_id)
        mappings = json.loads(s.mappings_json) if s.mappings_json else []
        extracted = json.loads(s.extracted_data_json) if s.extracted_data_json else {}
        export = {
            "session_id": s.id,
            "form_url": s.form_url,
            "form_title": s.form_title,
            "fill_mode": s.fill_mode,
            "extracted_data": extracted,
            "field_mappings": mappings,
            "estadisticas": {
                "total": len(mappings),
                "con_valor": sum(1 for m in mappings if m.get("valor")),
            },
        }
        return Response(
            json.dumps(export, ensure_ascii=False, indent=2),
            mimetype="application/json",
            headers={"Content-Disposition": f"attachment; filename=aaf_{session_id}.json"},
        )

    @app.route("/api/suggestions/<int:session_id>")
    def api_suggestions(session_id):
        s = AutomationSession.query.get_or_404(session_id)
        from modules.field_dedup import suggest_fields_for_form
        fields = FormField.query.filter_by(session_id=session_id).all()
        detected = [{"label": f.field_label, "name": f.field_name, "type": f.field_type}
                   for f in fields]
        extracted = json.loads(s.extracted_data_json) if s.extracted_data_json else {}
        return jsonify({"success": True, "suggestions": suggest_fields_for_form(detected, extracted)})

    return app


# ══════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════

def _wants_json() -> bool:
    accept = (request.headers.get("Accept") or "").lower()
    if "application/json" in accept:
        return True
    xrw = (request.headers.get("X-Requested-With") or "").lower()
    return xrw == "xmlhttprequest"


def _field_to_dict(f) -> dict:
    """Convierte FormField a dict con la etiqueta real del campo."""
    if isinstance(f, dict):
        return {
            "id": f.get("id", f.get("field_id", "")),
            "label": f.get("label", f.get("field_label", f.get("campo_nombre", ""))),  # ← importante
            "type": f.get("type", f.get("field_type", "text")),
            "required": bool(f.get("required", False)),
            "options": f.get("options", []),
        }
    # Si es objeto SQLAlchemy
    return {
        "id": f.field_id or "",
        "label": f.field_label or f.field_name or "",  # ← priorizar field_label
        "type": f.field_type or "text",
        "required": bool(f.field_required),
        "options": json.loads(f.field_options) if f.field_options else [],
    }
# Punto de entrada
app = create_app()

if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=5000)
