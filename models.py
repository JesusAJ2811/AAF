"""
AAF - Modelos de base de datos SQLAlchemy.
"""
from datetime import datetime
from flask_sqlalchemy import SQLAlchemy

db = SQLAlchemy()

class FieldMemory(db.Model):
    __tablename__ = "field_memory"
    id = db.Column(db.Integer, primary_key=True)
    field_label = db.Column(db.String(500), nullable=False)
    field_type = db.Column(db.String(50), nullable=False)
    value_assigned = db.Column(db.String(500), nullable=False)
    times_used = db.Column(db.Integer, default=1)
    confidence = db.Column(db.String(20), default="media")
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    last_used = db.Column(db.DateTime, default=datetime.utcnow)

class AutomationSession(db.Model):
    """Sesión de automatización completa."""
    __tablename__ = "automation_sessions"

    id = db.Column(db.Integer, primary_key=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    # ── Formulario destino ────────────────────────────────────────────────
    form_url = db.Column(db.String(2048), nullable=False)
    form_title = db.Column(db.String(512), nullable=True)
    form_field_count = db.Column(db.Integer, default=0)
    has_captcha = db.Column(db.Boolean, default=False)
    is_multipagina = db.Column(db.Boolean, default=False)

    # ── Fuente de datos ───────────────────────────────────────────────────
    # fill_mode: "ai" (solo IA) | "docs" (archivos subidos) | "web" (URL)
    fill_mode = db.Column(db.String(20), default="ai", nullable=False)
    info_url = db.Column(db.String(2048), nullable=True)
    document_filename = db.Column(db.String(255), nullable=True)
    source_files_json = db.Column(db.Text, nullable=True)   # JSON list de paths
    source_text_cache = db.Column(db.Text, nullable=True)   # texto consolidado

    # ── Contexto para la IA ───────────────────────────────────────────────
    form_context = db.Column(db.Text, nullable=True)
    persona_description = db.Column(db.Text, nullable=True)

    # ── Modo de ejecución ─────────────────────────────────────────────────
    # auto = envía sin preguntar | manual = valida antes
    execution_mode = db.Column(db.String(20), default="manual", nullable=False)

    # ── Repeticiones ──────────────────────────────────────────────────────
    repetition_index = db.Column(db.Integer, default=1)
    total_repetitions = db.Column(db.Integer, default=1)

    # ── Datos procesados (JSON strings) ───────────────────────────────────
    extracted_data_json = db.Column(db.Text, nullable=True)
    mappings_json = db.Column(db.Text, nullable=True)

    # ── Estado y resultado ────────────────────────────────────────────────
    # pending | analyzing | mapped | executing | completed | error
    status = db.Column(db.String(50), default="pending")
    automation_log = db.Column(db.Text, nullable=True)
    final_url = db.Column(db.String(2048), nullable=True)
    pages_processed = db.Column(db.Integer, default=0)
    error_message = db.Column(db.Text, nullable=True)

    def __repr__(self):
        return f"<AutomationSession id={self.id} status={self.status}>"


class FormField(db.Model):
    """Campo detectado en un formulario."""
    __tablename__ = "form_fields"

    id = db.Column(db.Integer, primary_key=True)
    session_id = db.Column(db.Integer, db.ForeignKey("automation_sessions.id"), nullable=False)

    field_id = db.Column(db.String(255), nullable=True)
    field_name = db.Column(db.String(255), nullable=True)
    field_type = db.Column(db.String(50), nullable=True)
    field_label = db.Column(db.String(512), nullable=True)
    field_required = db.Column(db.Boolean, default=False)
    field_selector = db.Column(db.String(512), nullable=True)
    field_options = db.Column(db.Text, nullable=True)   # JSON list
    mapped_value = db.Column(db.Text, nullable=True)
    mapping_confidence = db.Column(db.String(20), nullable=True)

    session = db.relationship("AutomationSession", backref=db.backref("fields", lazy=True))
