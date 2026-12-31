import io
import ipaddress
import os
import re
import secrets
import hmac
import hashlib
import http.client
import socket
import struct
import subprocess
import tempfile
import shutil
from base64 import b64encode
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from contextlib import closing
from functools import wraps
from threading import BoundedSemaphore
from time import monotonic
from uuid import uuid4
from xml.sax.saxutils import escape

import bcrypt
import psycopg
from flask import Flask, Response, g, jsonify, request, send_file
from psycopg.rows import dict_row
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from reportlab.graphics.barcode import code128, createBarcodeDrawing
from reportlab.lib.colors import black, red, HexColor
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import KeepInFrame, PageBreak, Paragraph, SimpleDocTemplate, Table
from pptx import Presentation
from pptx.chart.data import ChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt


app = Flask(__name__)
app.secret_key = os.environ.get("APP_SESSION_SECRET", "change-this-local-session-secret")
dashboard_stream_slots = BoundedSemaphore(8)

PAGE_FORMATS = {
    "A4": (210, 297),
    "A5_PAYSAGE": (210, 148),
    "A5_PORTRAIT": (148, 210),
}
PDF_PRINTER_ID = "pdf"


def get_role_printer(printer_config, role):
    if role == "Magasinier":
        return {
            "model": printer_config.get("magasinier_model") or printer_config.get("model") or "Kyocera 1060",
            "ip_address": printer_config.get("magasinier_ip_address") or printer_config.get("ip_address"),
            "port": printer_config.get("magasinier_port") or printer_config.get("port") or 9100,
        }
    if role == "Operateur_Coupe":
        return {
            "model": printer_config.get("operateur_model") or "HP LaserJet Pro M404dn",
            "ip_address": printer_config.get("operateur_ip_address"),
            "port": printer_config.get("operateur_port") or 9100,
        }
    return {
        "model": printer_config.get("model") or "Kyocera 1060",
        "ip_address": printer_config.get("ip_address"),
        "port": printer_config.get("port") or 9100,
    }


def get_print_role(role, printer_id):
    if printer_id is None or printer_id == PDF_PRINTER_ID:
        return role
    if printer_id == "1":
        return "Magasinier"
    if printer_id == "2":
        return "Operateur_Coupe"
    raise ValueError("Choisissez l'imprimante 1 ou 2")


def normalize_page_format(value):
    format_name = clean_text(value).upper().replace("-", "_").replace(" ", "_")
    if format_name in ("A5", "A5_LANDSCAPE", "A5_PAYSAGE"):
        return "A5_PAYSAGE"
    if format_name in ("A5_PORTRAIT", "A5_P"):
        return "A5_PORTRAIT"
    if format_name in ("A4", "A4_PORTRAIT", "A4_P"):
        return "A4"
    return "A5_PAYSAGE"


def get_connection():
    return psycopg.connect(
        host=os.environ["DB_HOST"],
        port=int(os.environ.get("DB_PORT", "5432")),
        dbname=os.environ["DB_NAME"],
        user=os.environ["DB_USER"],
        password=os.environ["DB_PASSWORD"],
        row_factory=dict_row,
    )


def clean_text(value):
    return value.strip() if isinstance(value, str) else ""


def utc_now():
    return datetime.now(timezone.utc)


def get_session_secret():
    return os.environ.get("APP_SESSION_SECRET", "change-this-local-session-secret")


def generate_api_token(user_id):
    payload = str(user_id)
    signature = hmac.new(
        get_session_secret().encode("utf-8"),
        payload.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"{payload}.{signature}"


def verify_api_token(token):
    try:
        payload, signature = token.rsplit(".", 1)
        expected = hmac.new(
            get_session_secret().encode("utf-8"),
            payload.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        return int(payload)
    except (TypeError, ValueError):
        return None


def hash_password(password):
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def check_password(password, password_hash):
    try:
        return bcrypt.checkpw(password.encode("utf-8"), password_hash.encode("utf-8"))
    except (AttributeError, ValueError):
        return False


def init_db():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS utilisateurs (
                    id SERIAL PRIMARY KEY,
                    nom_complet TEXT NOT NULL,
                    matricule TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS articles_referentiel (
                    id SERIAL PRIMARY KEY,
                    projet TEXT NOT NULL,
                    version TEXT NOT NULL,
                    coiffe TEXT NOT NULL,
                    ligne TEXT NOT NULL,
                    reference TEXT NOT NULL,
                    designation TEXT NOT NULL DEFAULT '',
                    conditionnement_std INTEGER NOT NULL CHECK (conditionnement_std > 0),
                    seuil_critique INTEGER NOT NULL DEFAULT 0,
                    seuil_alerte INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (projet, version, coiffe, reference)
                )
                """
            )
            cur.execute(
                "ALTER TABLE articles_referentiel ADD COLUMN IF NOT EXISTS designation TEXT NOT NULL DEFAULT ''"
            )
            cur.execute(
                "CREATE INDEX IF NOT EXISTS idx_articles_reference_lower ON articles_referentiel (LOWER(reference))"
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS etiquettes_unites (
                    id BIGSERIAL PRIMARY KEY,
                    id_unique TEXT NOT NULL UNIQUE,
                    article_id INTEGER NOT NULL REFERENCES articles_referentiel(id),
                    quantite INTEGER NOT NULL CHECK (quantite > 0),
                    format_impression TEXT NOT NULL,
                    statut TEXT NOT NULL DEFAULT 'IMPRIMEE',
                    description_statut TEXT NOT NULL DEFAULT '',
                    date_impression TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    operateur_impression TEXT,
                    date_entree TIMESTAMPTZ,
                    operateur_entree TEXT,
                    date_sortie TIMESTAMPTZ,
                    operateur_sortie TEXT
                )
                """
            )
            cur.execute(
                """
                ALTER TABLE etiquettes_unites
                ADD COLUMN IF NOT EXISTS etat_traitement TEXT NOT NULL DEFAULT 'EN_COURS'
                """
            )
            cur.execute(
                """
                ALTER TABLE etiquettes_unites
                ADD COLUMN IF NOT EXISTS description_statut TEXT NOT NULL DEFAULT ''
                """
            )
            cur.execute(
                """
                ALTER TABLE etiquettes_unites
                ADD COLUMN IF NOT EXISTS numero_chariot BIGINT
                """
            )
            cur.execute(
                """
                ALTER TABLE etiquettes_unites ADD COLUMN IF NOT EXISTS recepteur_nom TEXT;
                ALTER TABLE etiquettes_unites ADD COLUMN IF NOT EXISTS recepteur_matricule TEXT;
                ALTER TABLE etiquettes_unites ADD COLUMN IF NOT EXISTS emplacement TEXT;
                ALTER TABLE etiquettes_unites ADD COLUMN IF NOT EXISTS emplacement_bloque BOOLEAN NOT NULL DEFAULT FALSE;
                DROP INDEX IF EXISTS idx_etiquettes_emplacement_occupe;
                CREATE INDEX IF NOT EXISTS idx_etiquettes_emplacement_stock
                    ON etiquettes_unites (UPPER(emplacement))
                    WHERE statut = 'EN_STOCK' AND emplacement IS NOT NULL;
                """
            )
            cur.execute(
                """
                CREATE OR REPLACE FUNCTION notify_stock_change() RETURNS trigger AS $$
                BEGIN
                    IF (TG_OP <> 'INSERT' AND OLD.statut = 'EN_STOCK')
                       OR (TG_OP <> 'DELETE' AND NEW.statut = 'EN_STOCK') THEN
                        PERFORM pg_notify('stock_changed', '');
                    END IF;
                    RETURN NULL;
                END;
                $$ LANGUAGE plpgsql;
                CREATE OR REPLACE TRIGGER notify_stock_change
                    AFTER INSERT OR DELETE OR UPDATE OF statut, etat_traitement, quantite, article_id, emplacement, emplacement_bloque
                    ON etiquettes_unites FOR EACH ROW EXECUTE FUNCTION notify_stock_change();
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS mouvements_logs (
                    id BIGSERIAL PRIMARY KEY,
                    etiquette_id BIGINT REFERENCES etiquettes_unites(id),
                    id_unique TEXT,
                    type_action TEXT NOT NULL,
                    message TEXT,
                    date_heure TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    operateur TEXT
                )
                """
            )
            cur.execute("""
                ALTER TABLE mouvements_logs ADD COLUMN IF NOT EXISTS quantite_mouvement INTEGER;
                ALTER TABLE mouvements_logs ADD COLUMN IF NOT EXISTS recepteur_nom TEXT;
                ALTER TABLE mouvements_logs ADD COLUMN IF NOT EXISTS recepteur_matricule TEXT;
            """)

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ecopack_sessions (
                    id SERIAL PRIMARY KEY,
                    reference TEXT NOT NULL,
                    destination TEXT NOT NULL DEFAULT 'A_TRIER',
                    statut TEXT NOT NULL DEFAULT 'OUVERT',
                    date_creation TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    date_cloture TIMESTAMPTZ,
                    operateur_creation TEXT,
                    operateur_cloture TEXT
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ecopack_items (
                    id BIGSERIAL PRIMARY KEY,
                    session_id INTEGER NOT NULL REFERENCES ecopack_sessions(id) ON DELETE CASCADE,
                    code_barres TEXT NOT NULL,
                    etiquette_id BIGINT REFERENCES etiquettes_unites(id),
                    article_id INTEGER REFERENCES articles_referentiel(id),
                    quantite INTEGER NOT NULL DEFAULT 1,
                    resolution TEXT NOT NULL DEFAULT 'INCONNU',
                    statut TEXT NOT NULL DEFAULT 'EN_ATTENTE',
                    destination TEXT NOT NULL DEFAULT 'A_TRIER',
                    note TEXT NOT NULL DEFAULT '',
                    date_scan TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    operateur TEXT
                )
                """
            )

            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS connexions_logs (
                    id BIGSERIAL PRIMARY KEY,
                    matricule TEXT NOT NULL,
                    nom_complet TEXT,
                    role TEXT,
                    ip TEXT,
                    succes BOOLEAN NOT NULL,
                    date_heure TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS printer_config (
                    id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
                    model TEXT NOT NULL DEFAULT 'Kyocera 1060',
                    ip_address TEXT DEFAULT '192.168.9.12',
                    port INTEGER NOT NULL DEFAULT 9100,
                    default_format TEXT NOT NULL DEFAULT 'A5_PAYSAGE',
                    label_width_mm INTEGER NOT NULL DEFAULT 210,
                    label_height_mm INTEGER NOT NULL DEFAULT 148,
                    enabled BOOLEAN NOT NULL DEFAULT FALSE,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cur.execute(
                "ALTER TABLE printer_config ADD COLUMN IF NOT EXISTS default_format TEXT NOT NULL DEFAULT 'A5_PAYSAGE'"
            )
            cur.execute(
                "ALTER TABLE printer_config ADD COLUMN IF NOT EXISTS label_width_mm INTEGER NOT NULL DEFAULT 210"
            )
            cur.execute(
                "ALTER TABLE printer_config ADD COLUMN IF NOT EXISTS label_height_mm INTEGER NOT NULL DEFAULT 148"
            )
            cur.execute(
                "ALTER TABLE printer_config ADD COLUMN IF NOT EXISTS magasinier_model TEXT NOT NULL DEFAULT 'Kyocera 1060'"
            )
            cur.execute(
                "ALTER TABLE printer_config ADD COLUMN IF NOT EXISTS magasinier_ip_address TEXT"
            )
            cur.execute(
                "ALTER TABLE printer_config ADD COLUMN IF NOT EXISTS magasinier_port INTEGER NOT NULL DEFAULT 9100"
            )
            cur.execute(
                "ALTER TABLE printer_config ADD COLUMN IF NOT EXISTS operateur_model TEXT NOT NULL DEFAULT 'HP LaserJet Pro M404dn'"
            )
            cur.execute(
                "ALTER TABLE printer_config ADD COLUMN IF NOT EXISTS operateur_ip_address TEXT"
            )
            cur.execute(
                "ALTER TABLE printer_config ADD COLUMN IF NOT EXISTS operateur_port INTEGER NOT NULL DEFAULT 9100"
            )
            cur.execute(
                """
                ALTER TABLE printer_config
                    ALTER COLUMN model SET DEFAULT 'Kyocera 1060',
                    ALTER COLUMN default_format SET DEFAULT 'A5_PAYSAGE',
                    ALTER COLUMN port SET DEFAULT 9100,
                    ALTER COLUMN label_width_mm SET DEFAULT 210,
                    ALTER COLUMN label_height_mm SET DEFAULT 148
                """
            )
            cur.execute(
                """
                UPDATE printer_config
                SET                 port = 9100
                WHERE id = 1 AND ip_address IS NULL AND port = 631
                """
            )
            cur.execute(
                """
                INSERT INTO printer_config (id, model)
                VALUES (1, 'Kyocera 1060')
                ON CONFLICT (id) DO NOTHING
                """
            )
            cur.execute(
                """
                UPDATE printer_config
                SET magasinier_model = COALESCE(NULLIF(magasinier_model, ''), 'Kyocera 1060'),
                    magasinier_ip_address = COALESCE(NULLIF(magasinier_ip_address, ''), '192.168.10.183'),
                    magasinier_port = 9100,
                    operateur_model = COALESCE(NULLIF(operateur_model, ''), 'HP LaserJet Pro M404dn'),
                    operateur_ip_address = COALESCE(NULLIF(operateur_ip_address, ''), '192.168.10.182'),
                    operateur_port = 9100
                WHERE id = 1
                """
            )

            cur.execute("SELECT COUNT(*) AS count FROM utilisateurs")
            if cur.fetchone()["count"] == 0:
                cur.execute(
                    """
                    INSERT INTO utilisateurs (nom_complet, matricule, password_hash, role)
                    VALUES
                        ('Administrateur atelier', 'ADMIN', %s, 'Administrateur'),
                        ('Opérateur Coupe', 'COUPE', %s, 'Operateur_Coupe'),
                        ('Magasinier', 'MAG', %s, 'Magasinier')
                    """,
                    (
                        hash_password(os.environ.get("APP_INITIAL_ADMIN_PASSWORD", "admin123")),
                        hash_password("coupe123"),
                        hash_password("mag123"),
                    ),
                )
            cur.execute(
                """
                INSERT INTO utilisateurs (nom_complet, matricule, password_hash, role)
                VALUES
                    ('Opérateur Coupe', 'COUPE', %s, 'Operateur_Coupe'),
                    ('Magasinier', 'MAG', %s, 'Magasinier')
                ON CONFLICT (matricule) DO UPDATE
                SET nom_complet = EXCLUDED.nom_complet,
                    password_hash = EXCLUDED.password_hash,
                    role = EXCLUDED.role
                """,
                (
                    hash_password("coupe123"),
                    hash_password("mag123"),
                ),
            )

            cur.execute("SELECT COUNT(*) AS count FROM articles_referentiel")
            if cur.fetchone()["count"] == 0:
                cur.execute(
                    """
                    INSERT INTO articles_referentiel
                        (projet, version, coiffe, ligne, reference, designation,
                         conditionnement_std, seuil_critique, seuil_alerte)
                    VALUES
                        ('VW', 'Golf 8', 'AA1234', 'AA', 'VW-AA-001', '', 20, 40, 100),
                        ('VW', 'Polo', 'BB2401', 'BB', 'VW-BB-2401', '', 15, 30, 75),
                        ('Skoda', 'Karoq', 'LK4589', 'LK', 'SK-LK-4589', '', 25, 50, 125),
                        ('Peugeot', '3008', 'P3008', 'P3', 'PG-P3-3008', '', 18, 36, 90)
                    """
                )


def current_user():
    return app.config.get("TEST_CURRENT_USER")


def get_bearer_user():
    auth = request.headers.get("Authorization", "")
    token = auth.removeprefix("Bearer ").strip()
    user_id = verify_api_token(token)
    if not user_id:
        return None
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, nom_complet, matricule, role FROM utilisateurs WHERE id = %s",
                (int(user_id),),
            )
            return cur.fetchone()


def require_auth(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user = g.bearer_user
        if not user:
            return jsonify({"error": "Authentification requise"}), 401
        return fn(user, *args, **kwargs)
    return wrapper


@app.before_request
def role_route_guard():
    path = request.path or ""
    user = get_bearer_user()
    g.bearer_user = user
    if not user:
        return None
    if request.endpoint == "reprint_label" and request.method == "POST":
        return None
    role = user.get("role")
    if role == "Magasinier":
        allowed_print_prefixes = (
            "/api/labels/",
            "/api/referentiel/",
            "/api/printer/status",
            "/api/me",
        )
        allowed_exact = (
            "/api/labels/preview",
            "/api/labels/print",
        )
        is_print_allowed = path in allowed_exact or path.startswith(allowed_print_prefixes)
        forbidden_prefixes = (
            "/api/scans",
            "/api/dashboard",
            "/api/ecopacks",
        )
        is_forbidden_admin = path.startswith("/api/admin") and not path.startswith("/api/admin/labels")
        if (not is_print_allowed and (path.startswith(forbidden_prefixes) or is_forbidden_admin)):
            return jsonify({"error": "Accès réservé à l'impression pour le rôle Magasinier"}), 403
    if role == "Operateur_Coupe":
        if path.startswith("/api/admin") or path.startswith("/api/dashboard") or path.startswith("/api/ecopacks"):
            return jsonify({"error": "Accès Administrateur requis"}), 403
    return None


def require_admin(fn):
    @wraps(fn)
    @require_auth
    def wrapper(user, *args, **kwargs):
        if user["role"] != "Administrateur":
            return jsonify({"error": "Droits administrateur requis"}), 403
        return fn(user, *args, **kwargs)
    return wrapper


@app.get("/api/health")
def health():
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        return jsonify({"status": "ok"})
    except Exception:
        app.logger.exception("Database health check failed")
        return jsonify({"status": "error"}), 503


def client_ip():
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or ""


def log_connexion(matricule, user, succes):
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO connexions_logs (matricule, nom_complet, role, ip, succes)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        matricule,
                        user["nom_complet"] if user else None,
                        user["role"] if user else None,
                        client_ip(),
                        succes,
                    ),
                )
    except Exception:
        app.logger.exception("Impossible d'enregistrer la connexion")


@app.post("/api/login")
def login():
    data = request.get_json(silent=True) or {}
    matricule = clean_text(data.get("matricule")).upper()
    password = clean_text(data.get("password"))
    if not matricule or not password:
        return jsonify({"error": "Matricule et mot de passe requis"}), 400

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, nom_complet, matricule, password_hash, role
                FROM utilisateurs
                WHERE matricule = %s
                """,
                (matricule,),
            )
            user = cur.fetchone()

    if not user:
        log_connexion(matricule, user, False)
        return jsonify({"error": "Identifiants incorrects"}), 401
    if user["role"] in ("Operateur_Coupe", "Magasinier"):
        log_connexion(matricule, user, False)
        return jsonify({"error": "Utilisez votre code-barres pour vous connecter"}), 403
    if not check_password(password, user["password_hash"]):
        log_connexion(matricule, user, False)
        return jsonify({"error": "Identifiants incorrects"}), 401

    log_connexion(matricule, user, True)
    token = generate_api_token(user["id"])
    return jsonify(
        {
            "token": token,
            "user": {
                "id": user["id"],
                "nom": user["nom_complet"],
                "matricule": user["matricule"],
                "role": user["role"],
            },
        }
    )


@app.post("/api/login-barcode")
def login_barcode():
    data = request.get_json(silent=True) or {}
    barcode = clean_text(data.get("barcode") or data.get("matricule")).upper()
    if not barcode:
        return jsonify({"error": "Code-barres requis"}), 400

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, nom_complet, matricule, role
                FROM utilisateurs
                WHERE matricule = %s
                """,
                (barcode,),
            )
            user = cur.fetchone()

    if not user:
        log_connexion(barcode, None, False)
        return jsonify({"error": "Code-barres inconnu"}), 401
    if user["role"] not in ("Operateur_Coupe", "Magasinier"):
        log_connexion(barcode, user, False)
        return jsonify({"error": "Ce code-barres ne permet pas une connexion administrateur"}), 403

    log_connexion(barcode, user, True)
    token = generate_api_token(user["id"])
    return jsonify(
        {
            "token": token,
            "user": {
                "id": user["id"],
                "nom": user["nom_complet"],
                "matricule": user["matricule"],
                "role": user["role"],
            },
        }
    )


@app.post("/api/logout")
@require_auth
def logout(user):
    auth = request.headers.get("Authorization", "")
    token = auth.removeprefix("Bearer ").strip()
    app.config.setdefault("API_TOKENS", {}).pop(token, None)
    return jsonify({"status": "ok"})


@app.get("/api/me")
@require_auth
def me(user):
    return jsonify(
        {
            "id": user["id"],
            "nom": user["nom_complet"],
            "matricule": user["matricule"],
            "role": user["role"],
        }
    )


@app.get("/api/referentiel/projects")
@require_auth
def projects(user):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT projet FROM articles_referentiel ORDER BY projet"
            )
            return jsonify([row["projet"] for row in cur.fetchall()])


@app.get("/api/referentiel/versions")
@require_auth
def versions(user):
    project = clean_text(request.args.get("project"))
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT version FROM articles_referentiel WHERE projet = %s ORDER BY version",
                (project,),
            )
            return jsonify([row["version"] for row in cur.fetchall()])


@app.get("/api/referentiel/coiffes")
@require_auth
def coiffes(user):
    project = clean_text(request.args.get("project"))
    version = clean_text(request.args.get("version"))
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT coiffe
                FROM articles_referentiel
                WHERE projet = %s AND version = %s
                ORDER BY coiffe
                """,
                (project, version),
            )
            return jsonify([row["coiffe"] for row in cur.fetchall()])


@app.get("/api/referentiel/references")
@require_auth
def references(user):
    project = clean_text(request.args.get("project"))
    version = clean_text(request.args.get("version"))
    coiffe = clean_text(request.args.get("coiffe"))
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, reference, conditionnement_std, seuil_critique, seuil_alerte
                FROM articles_referentiel
                WHERE projet = %s AND version = %s AND coiffe = %s
                ORDER BY reference
                """,
                (project, version, coiffe),
            )
            return jsonify(cur.fetchall())


@app.get("/api/referentiel/scan")
@require_auth
def scan_reference(user):
    reference = clean_text(request.args.get("reference"))
    if not reference:
        return jsonify({"error": "Saisissez une référence."}), 400
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, reference, projet, version, coiffe, conditionnement_std
                FROM articles_referentiel
                WHERE LOWER(reference) = LOWER(%s)
                ORDER BY projet, version, coiffe, id
                """,
                (reference,),
            )
            return jsonify(cur.fetchall())


def parse_print_quantity(value):
    if type(value) is int:
        quantity = value
    elif isinstance(value, str) and re.fullmatch(r"[0-9]{1,4}", value):
        quantity = int(value)
    else:
        raise ValueError("La quantité totale doit être un entier de 1 à 1000.")
    if not 1 <= quantity <= 1000:
        raise ValueError("La quantité totale doit être un entier de 1 à 1000.")
    return quantity


@app.post("/api/labels/preview")
@require_auth
def labels_preview(user):
    data = request.get_json(silent=True) or {}
    article_id = data.get("articleId")
    pdf_requested = request.accept_mimetypes.best_match(["application/json", "application/pdf"]) == "application/pdf"
    chariot = data.get("chariot")
    if pdf_requested and not re.fullmatch(r"[0-9]{1,18}", str(chariot)):
        return jsonify({"error": "Le numéro de chariot doit être un entier."}), 400
    try:
        quantity = parse_print_quantity(data.get("quantity"))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, projet, version, coiffe, ligne, reference, designation,
                       conditionnement_std, seuil_critique, seuil_alerte
                FROM articles_referentiel
                WHERE id = %s
                """,
                (article_id,),
            )
            article = cur.fetchone()
            if article and pdf_requested:
                cur.execute("SELECT default_format FROM printer_config WHERE id = 1")
                printer = cur.fetchone()
    if not article:
        return jsonify({"error": "Référence inconnue"}), 404

    cstd = article["conditionnement_std"]
    complete = quantity // cstd
    remainder = quantity % cstd
    labels = [{"quantity": cstd, "type": "complet"} for _ in range(complete)]
    if remainder:
        labels.append({"quantity": remainder, "type": "reliquat"})
    if pdf_requested:
        pdf = build_label_pdf(
            article, [label["quantity"] for label in labels], ["APERCU-00000000"] * len(labels),
            printer["default_format"] if printer else "A5_PAYSAGE",
            chariot=chariot, printed_by=user["nom_complet"],
        )
        response = send_file(io.BytesIO(pdf), mimetype="application/pdf", download_name="apercu-etiquettes.pdf")
        response.headers["Cache-Control"] = "no-store"
        return response
    return jsonify(
        {
            "article": article,
            "quantity": quantity,
            "cstd": cstd,
            "complete": complete,
            "remainder": remainder,
            "labels": labels,
        }
    )


@app.post("/api/labels/print")
@require_auth
def labels_print(user):
    data = request.get_json(silent=True) or {}
    article_id = data.get("articleId")
    chariot = data.get("chariot")
    if not re.fullmatch(r"[0-9]{1,18}", str(chariot)):
        return jsonify({"error": "Saisissez un numéro de chariot de 1 à 18 chiffres."}), 400
    label_format = normalize_page_format(data.get("format"))
    confirmed = bool(data.get("confirmed"))
    printer_id = data.get("printerId")
    direct = bool(data.get("direct")) and printer_id != PDF_PRINTER_ID

    try:
        print_role = get_print_role(user["role"], printer_id)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    try:
        quantity = parse_print_quantity(data.get("quantity"))
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, projet, version, coiffe, ligne, reference, designation,
                           conditionnement_std
                    FROM articles_referentiel
                    WHERE id = %s
                    """,
                    (article_id,),
                )
                article = cur.fetchone()
                if not article:
                    return jsonify({"error": "Référence inconnue"}), 404

                cstd = article["conditionnement_std"]
                complete = quantity // cstd
                remainder = quantity % cstd
                if remainder and not confirmed:
                    return jsonify(
                        {
                            "error": "Confirmation requise",
                            "confirmationRequired": True,
                            "message": f"{complete} étiquettes de {cstd} + 1 étiquette reliquat de {remainder}",
                        }
                    ), 409

                label_quantities = [cstd] * complete
                if remainder:
                    label_quantities.append(remainder)

                created = []
                for label_quantity in label_quantities:
                    unique_id = f"TC-{uuid4().hex[:12].upper()}"
                    cur.execute(
                        """
                        INSERT INTO etiquettes_unites
                            (id_unique, article_id, quantite, format_impression,
                             statut, operateur_impression, numero_chariot)
                        VALUES (%s, %s, %s, %s, 'IMPRIMEE', %s, %s)
                        RETURNING id, id_unique
                        """,
                        (unique_id, article["id"], label_quantity, label_format, user["nom_complet"], chariot),
                    )
                    row = cur.fetchone()
                    cur.execute(
                        """
                        INSERT INTO mouvements_logs
                            (etiquette_id, id_unique, type_action, message, operateur)
                        VALUES (%s, %s, 'IMPRESSION', %s, %s)
                        """,
                        (row["id"], unique_id, "Étiquette PDF A5 générée", user["nom_complet"]),
                    )
                    created.append(row["id_unique"])

                pdf = build_label_pdf(
                    article, label_quantities, created, label_format,
                    chariot=chariot, printed_by=user["nom_complet"],
                )
                if direct:
                    cur.execute(
                        """
                        SELECT enabled, ip_address, port, model,
                               magasinier_model, magasinier_ip_address, magasinier_port,
                               operateur_model, operateur_ip_address, operateur_port
                        FROM printer_config WHERE id = 1
                        """
                    )
                    printer = cur.fetchone()
                    if not printer or not printer["enabled"]:
                        raise ConnectionError("Impression directe désactivée : configurez et activez la file Kyocera")
                    role_printer = get_role_printer(printer, print_role)
                    if not role_printer["ip_address"]:
                        raise ConnectionError("Impression directe désactivée : aucune adresse IP configurée pour ce rôle")
                    if role_printer["model"] not in (
                        "Kyocera 1060",
                        "HP Color LaserJet Pro MFP 3303",
                        "HP LaserJet Pro M404dn",
                    ):
                        raise ConnectionError("Modèle d'imprimante non pris en charge")
                    print_pdf_direct(
                        pdf,
                        role_printer["ip_address"],
                        role_printer["port"],
                        label_format,
                    )
    except (ConnectionError, OSError, TimeoutError) as error:
        return jsonify({"error": f"Génération du PDF A5 impossible : {error}"}), 503

    if direct:
        return jsonify({
            "status": "printed",
            "printer": role_printer["model"],
            "labels": len(created),
            "ids": created,
        })

    return send_file(
        io.BytesIO(pdf),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"etiquettes-{article['reference']}.pdf",
    )


def validate_printer_ip(value):
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise ValueError("Adresse IP IPv4 invalide")
    if address.version != 4 or address.is_loopback or address.is_multicast or address.is_unspecified:
        raise ValueError("Adresse IP privée réseau requise")
    return str(address)


def probe_ipp_printer(host, port=631, timeout=5):
    def attribute(tag, name, value):
        name_bytes = name.encode("utf-8")
        value_bytes = value.encode("utf-8")
        data = bytes([tag])
        data += struct.pack(">H", len(name_bytes)) + name_bytes
        data += struct.pack(">H", len(value_bytes)) + value_bytes
        return data

    body = struct.pack(">BBHI", 1, 1, 0x000B, 1)
    body += b"\x01"
    body += attribute(0x47, "attributes-charset", "utf-8")
    body += attribute(0x48, "attributes-natural-language", "en")
    body += attribute(0x45, "printer-uri", f"ipp://{host}:{port}/ipp/print")
    body += attribute(0x44, "requested-attributes", "printer-make-and-model")
    body += attribute(0x44, "", "printer-info")
    body += attribute(0x44, "", "printer-uri-supported")
    body += b"\x03"

    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        connection.request(
            "POST",
            "/ipp/print",
            body=body,
            headers={"Content-Type": "application/ipp"},
        )
        response = connection.getresponse()
        payload = response.read(65536)
    finally:
        connection.close()

    if response.status != 200:
        raise ConnectionError(f"Réponse IPP HTTP {response.status}")
    if len(payload) < 8 or payload[0] not in (1, 2):
        raise ConnectionError("Réponse IPP invalide")
    ipp_status = struct.unpack(">H", payload[2:4])[0]
    if ipp_status != 0:
        raise ConnectionError(f"Réponse IPP refusée : 0x{ipp_status:04x}")

    values = {}
    offset = 8
    name = ""
    while offset < len(payload):
        tag = payload[offset]
        offset += 1
        if tag == 3:
            break
        if tag < 16:
            continue
        name_length = struct.unpack_from(">H", payload, offset)[0]
        offset += 2
        if name_length:
            name = payload[offset:offset + name_length].decode("utf-8", "replace")
        offset += name_length
        value_length = struct.unpack_from(">H", payload, offset)[0]
        offset += 2
        value = payload[offset:offset + value_length].decode("utf-8", "replace")
        offset += value_length
        if name:
            values.setdefault(name, []).append(value)

    make_model = " ".join(values.get("printer-make-and-model", [])).strip()
    printer_info = " ".join(values.get("printer-info", [])).strip()
    if not make_model:
        raise ConnectionError("IPP accessible, mais le modèle imprimante n'a pas été retourné")
    return make_model, printer_info


def probe_jetdirect_printer(host, port=9100, timeout=5):
    pjl = b"\x1b%-12345X@PJL INFO ID\r\n\x1b%-12345X"
    with socket.create_connection((host, port), timeout=timeout) as connection:
        connection.settimeout(timeout)
        connection.sendall(pjl)
        chunks = []
        while True:
            try:
                chunk = connection.recv(4096)
                if not chunk:
                    break
                chunks.append(chunk)
            except socket.timeout:
                break
    reply = b"".join(chunks).decode("ascii", "replace").strip()
    if not reply:
        raise ConnectionError("Port JetDirect accessible, mais aucune identité PJL retournée")
    return reply


def get_page_points(page_format="A5_PAYSAGE"):
    page_format = normalize_page_format(page_format)
    width_mm, height_mm = PAGE_FORMATS[page_format]
    return (
        int(round(width_mm / 25.4 * 72)),
        int(round(height_mm / 25.4 * 72)),
    )


def print_pdf_direct(pdf_bytes, host, port=9100, page_format="A5_PAYSAGE"):
    page_format = normalize_page_format(page_format)
    width_points, height_points = get_page_points(page_format)
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as pdf_file:
        pdf_file.write(pdf_bytes)
        pdf_path = pdf_file.name
    output_path = pdf_path + ".pcl"
    try:
        gs_binary = shutil.which("gs") or "/usr/bin/gs"
        payload = pdf_bytes
        job_mode = "PDF"
        if os.path.exists(gs_binary):
            try:
                result = subprocess.run(
                    [
                        gs_binary,
                        "-q",
                        "-dSAFER",
                        "-dBATCH",
                        "-dNOPAUSE",
                        "-dFIXEDMEDIA",
                        "-dPDFFitPage",
                        "-dAutoRotatePages=/None",
                        f"-dDEVICEWIDTHPOINTS={width_points}",
                        f"-dDEVICEHEIGHTPOINTS={height_points}",
                        "-sDEVICE=ljet4",
                        "-r300",
                        "-sOutputFile=" + output_path,
                        pdf_path,
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=60,
                )
                if result.returncode == 0:
                    with open(output_path, "rb") as pcl_file:
                        pcl_bytes = pcl_file.read()
                    if pcl_bytes:
                        payload = b"\x1bE" + pcl_bytes + b"\x1bE"
                        job_mode = "PCL"
            except (OSError, subprocess.SubprocessError):
                pass
        job_name = f"TC-{uuid4().hex[:20]}"
        uel = b"\x1b%-12345X"
        job = (
            uel
            + f'@PJL JOB NAME="{job_name}"\r\n@PJL ENTER LANGUAGE={job_mode}\r\n'.encode("ascii")
            + payload
            + uel
            + f'@PJL EOJ NAME="{job_name}"\r\n'.encode("ascii")
            + uel
        )
        destination = f"{host}:{port}"
        try:
            printer_socket = socket.create_connection((host, int(port)), timeout=8)
        except TimeoutError as error:
            raise ConnectionError(f"L’imprimante {destination} ne répond pas. Aucune donnée n’a été envoyée.") from error
        except OSError as error:
            raise ConnectionError(f"Connexion impossible à l’imprimante {destination} ({error.strerror or error}).") from error
        with printer_socket as connection:
            connection.settimeout(8)
            connection.sendall(job)
            received = b""
            try:
                connection.shutdown(socket.SHUT_WR)
            except OSError:
                pass
            try:
                while True:
                    chunk = connection.recv(4096)
                    if not chunk:
                        break
                    received += chunk
            except (OSError, socket.timeout):
                pass
            response_text = received.decode("ascii", "replace").upper()
            if "ERROR" in response_text or "OFFLINE" in response_text or "UNAVAILABLE" in response_text:
                raise ConnectionError(
                    f"L’imprimante {destination} a refusé le travail d’impression."
                )
        return job_mode
    finally:
        for path in (pdf_path, output_path):
            try:
                os.unlink(path)
            except OSError:
                pass


def build_label_pdf(
    article, quantities, unique_ids, page_format="A5_PAYSAGE", duplicate=False,
    *, chariot=None, printed_by=None, printed_at=None,
):
    output = io.BytesIO()
    page_format = normalize_page_format(page_format)
    width_mm, height_mm = PAGE_FORMATS[page_format]
    page_size = (width_mm * mm, height_mm * mm)
    pdf = canvas.Canvas(output, pagesize=page_size)
    width, height = page_size
    sage_green = HexColor("#20b765")
    printed_at = (printed_at or utc_now()).astimezone(ZoneInfo("Africa/Tunis")) if printed_by is not None else None

    def draw_fitted_field(text, x, y, size, max_width, *, centered=False):
        while size > 8 and pdf.stringWidth(text, "Helvetica-Bold", size) > max_width:
            size -= 0.5
        pdf.setFont("Helvetica-Bold", size)
        if pdf.stringWidth(text, "Helvetica-Bold", size) > max_width:
            while text and pdf.stringWidth(text + "...", "Helvetica-Bold", size) > max_width:
                text = text[:-1]
            text += "..."
        if centered:
            pdf.drawCentredString(x, y, text)
        else:
            pdf.drawString(x, y, text)

    def draw_print_details(x, y, available_width):
        pdf.setFillColor(black)
        draw_fitted_field(f"Imprimé le {printed_at:%d/%m/%Y à %H:%M}", x, y, 12, available_width)
        operator_text = f"Imprimé par {printed_by}"
        if pdf.stringWidth(operator_text, "Helvetica-Bold", 8) > available_width:
            draw_fitted_field("Imprimé par", x, y - 6 * mm, 9, available_width)
            draw_fitted_field(printed_by, x, y - 10 * mm, 10, available_width)
        else:
            draw_fitted_field(operator_text, x, y - 7 * mm, 12, available_width)
        pdf.setStrokeColor(sage_green)
        pdf.setLineWidth(1)
        pdf.setFont("Helvetica", 12)
        for index, label in enumerate(("Complet", "Incomplet")):
            box_y = y - (17 + index * 8) * mm
            pdf.rect(x, box_y, 7 * mm, 5 * mm)
            pdf.drawString(x + 10 * mm, box_y + 1 * mm, label)

    def fitted_barcode(value, available_width, bar_height):
        module_width = 0.34 * mm
        quiet_zone = 12 * module_width
        barcode = code128.Code128(
            value, barWidth=module_width, barHeight=bar_height, lquiet=quiet_zone, rquiet=quiet_zone,
        )
        if barcode.width > available_width:
            scale = available_width / barcode.width
            barcode = code128.Code128(
                value, barWidth=module_width * scale, barHeight=bar_height,
                lquiet=quiet_zone * scale, rquiet=quiet_zone * scale,
            )
        return barcode

    def draw_label_stub(x, right, top, bottom, quantity, unique_id):
        pdf.saveState()
        pdf.setStrokeColor(HexColor("#6b7280"))
        pdf.setLineWidth(0.7)
        pdf.setDash(3 * mm, 2 * mm)
        pdf.line(x, bottom, x, top)
        pdf.setDash()
        text_x = x + 4 * mm
        text_width = right - text_x - 2 * mm
        center = (x + right) / 2
        qr_size = 23 * mm
        qr_x = right - qr_size
        qr = createBarcodeDrawing("QR", value=unique_id, width=qr_size, height=qr_size, barLevel="M", barBorder=4)
        qr.drawOn(pdf, qr_x, top - qr_size)
        pdf.setFillColor(black)
        for index, (label, value) in enumerate((
            ("Project", article["projet"]),
            ("Version", article.get("version")),
            ("Référence", article["reference"]),
            ("Coiffe", article.get("coiffe")),
            ("Chariot n°", chariot),
            ("Quantité", f"{quantity} pcs"),
        )):
            label_y = top - (4 + index * 7.8 + (4 if index >= 2 else 0)) * mm
            value_width = qr_x - text_x - 1 * mm if index < 2 else text_width
            pdf.setFont("Helvetica", 8)
            pdf.drawString(text_x, label_y, label)
            draw_fitted_field(str(value) if value not in (None, "") else "–", text_x, label_y - 3.4 * mm, 10, value_width)

        bar_height = 18 * mm
        barcode = fitted_barcode(unique_id, 70 * mm, bar_height)
        barcode_y = bottom + 43 * mm - barcode.width / 2
        pdf.saveState()
        pdf.translate(x + 21 * mm, barcode_y)
        pdf.rotate(90)
        barcode.drawOn(pdf, 0, 0)
        pdf.restoreState()
        draw_fitted_field(unique_id, center, bottom + 2 * mm, 9, text_width, centered=True)

        stamp_x = x + 23 * mm
        stamp_y = barcode_y + barcode.lquiet
        stamp_width = right - stamp_x
        stamp_height = barcode.width - barcode.lquiet - barcode.rquiet
        stamp_center = stamp_x + stamp_width / 2
        pdf.setStrokeColor(black)
        pdf.setLineWidth(1)
        pdf.rect(stamp_x, stamp_y, stamp_width, stamp_height)
        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawCentredString(stamp_center, stamp_y + stamp_height - 5 * mm, "Tampon de")
        pdf.drawCentredString(stamp_center, stamp_y + stamp_height - 9 * mm, "validation")
        pdf.restoreState()

    for index, (quantity, unique_id) in enumerate(zip(quantities, unique_ids)):
        if index:
            pdf.showPage()

        if width > height:
            brand_blue = HexColor("#1d4e89")
            margin = 8 * mm
            top = height - margin
            bottom_y = margin
            bottom_height = 42 * mm
            bottom_top = bottom_y + bottom_height
            printable_right = width - margin
            stub_left = printable_right - 45 * mm
            main_right = stub_left - 4 * mm

            pdf.setStrokeColor(brand_blue)
            pdf.setLineWidth(1.5)
            pdf.rect(margin, margin, main_right - margin, height - 2 * margin)

            project_x = margin + 2 * mm
            project_y = top - 12 * mm
            pdf.setFillColor(black)
            project_text = f"Project : {article['projet']}"
            draw_fitted_field(project_text, project_x, project_y, 22, main_right - project_x - 50 * mm)

            if duplicate:
                chip_width = 36 * mm
                chip_height = 14 * mm
                chip_x = main_right - chip_width - 2 * mm
                chip_y = top - (15 if printed_at else 28) * mm
                pdf.setFillColor(brand_blue)
                pdf.roundRect(chip_x, chip_y, chip_width, chip_height, 3 * mm, fill=1, stroke=0)
                pdf.setFillColor(HexColor("#ffffff"))
                pdf.setFont("Helvetica-Bold", 11)
                pdf.drawCentredString(chip_x + chip_width / 2, chip_y + 4.2 * mm, "DUPLICATA")
                pdf.setFillColor(black)

            field_x = margin + 2 * mm
            field_y = top - 18 * mm
            field_step = 12 * mm
            pdf.setFillColor(black)
            full_field_width = main_right - field_x - 2 * mm
            details_x = main_right - 48 * mm
            left_field_width = details_x - field_x - 3 * mm if printed_at or duplicate else full_field_width
            coiffe_y = field_y - 2 * field_step
            draw_fitted_field(f"Version : {article.get('version', '')}", field_x, field_y, 22, left_field_width)
            draw_fitted_field(f"Reference : {article['reference']}", field_x, field_y - field_step, 22, left_field_width)
            draw_fitted_field(f"Coiffe : {article.get('coiffe', '')}", field_x, coiffe_y, 20, left_field_width)
            if printed_at:
                draw_print_details(details_x, top - (22 if duplicate else 15) * mm, 46 * mm)
            pdf.setFillColor(black)

            designation_text = f"Designation : {article.get('designation', '')}"
            designation_y = field_y - 3 * field_step
            draw_fitted_field(designation_text, field_x, designation_y, 16, full_field_width)
            pdf.setStrokeColor(brand_blue)
            pdf.setLineWidth(1)
            pdf.line(field_x, designation_y - 3 * mm, main_right - 2 * mm, designation_y - 3 * mm)

            bottom_zone_x = margin + 2 * mm
            bottom_zone_width = (full_field_width - 2 * mm) / 2
            bottom_zone_gap = 2 * mm
            quantity_zone_x = bottom_zone_x + bottom_zone_width + bottom_zone_gap
            quantity_zone_width = main_right - 2 * mm - quantity_zone_x

            if chariot is not None:
                chariot_center = bottom_zone_x + bottom_zone_width / 2
                pdf.setFont("Helvetica-Bold", 12)
                pdf.drawCentredString(chariot_center, bottom_top + 27 * mm, "Chariot n°")
                draw_fitted_field(
                    str(chariot), chariot_center, bottom_top + 6 * mm, 68,
                    bottom_zone_width - 6 * mm, centered=True,
                )

            stamp_width = min(62 * mm, quantity_zone_width)
            stamp_height = 27 * mm
            stamp_x = quantity_zone_x + (quantity_zone_width - stamp_width) / 2
            stamp_y = bottom_top + 2 * mm
            pdf.setStrokeColor(black)
            pdf.setLineWidth(1.3)
            pdf.rect(stamp_x, stamp_y, stamp_width, stamp_height)
            pdf.setFont("Helvetica-Bold", 13)
            pdf.drawCentredString(stamp_x + stamp_width / 2, stamp_y + stamp_height - 6 * mm, "Tampon de validation")

            pdf.setFillColor(HexColor("#ffffff"))
            pdf.setStrokeColor(brand_blue)
            pdf.setLineWidth(1)
            pdf.roundRect(bottom_zone_x, bottom_y, bottom_zone_width, bottom_height, 3 * mm, fill=1, stroke=1)
            pdf.roundRect(quantity_zone_x, bottom_y, quantity_zone_width, bottom_height, 3 * mm, fill=1, stroke=1)

            pdf.setFillColor(brand_blue)
            pdf.setFont("Helvetica-Bold", 16)
            pdf.drawCentredString(
                bottom_zone_x + bottom_zone_width / 2,
                bottom_y + bottom_height - 9 * mm,
                "Code-Barres",
            )
            pdf.drawCentredString(
                quantity_zone_x + quantity_zone_width / 2,
                bottom_y + bottom_height - 9 * mm,
                "Quantite",
            )

            barcode = fitted_barcode(unique_id, bottom_zone_width - 6 * mm, 19 * mm)
            barcode_x = bottom_zone_x + (bottom_zone_width - barcode.width) / 2
            barcode_y = bottom_y + 10 * mm
            barcode.drawOn(pdf, barcode_x, barcode_y)
            pdf.setFillColor(black)
            pdf.setFont("Helvetica-Bold", 10)
            pdf.drawCentredString(
                bottom_zone_x + bottom_zone_width / 2,
                bottom_y + 3 * mm,
                unique_id,
            )

            quantity_font_size = 36
            quantity_text = f"{quantity} pcs"
            while pdf.stringWidth(quantity_text, "Helvetica-Bold", quantity_font_size) > quantity_zone_width - 6 * mm:
                quantity_font_size -= 1
                if quantity_font_size <= 16:
                    break
            pdf.setFont("Helvetica-Bold", quantity_font_size)
            pdf.drawCentredString(
                quantity_zone_x + quantity_zone_width / 2,
                bottom_y + bottom_height / 2 - 5 * mm,
                quantity_text,
            )
            draw_label_stub(stub_left, printable_right, top, bottom_y, quantity, unique_id)
            continue

        margin = 8 * mm
        top = height - margin
        if width > height:
            stamp_width = 43 * mm
            stamp_x = width - margin - stamp_width
            left_width = stamp_x - margin - 10 * mm
        else:
            stamp_width = 42 * mm
            stamp_x = width - margin - stamp_width
            left_width = stamp_x - margin - 10 * mm
        max_text_width = left_width - 2 * margin

        def draw_fitted_text(text, y, initial_size):
            size = initial_size
            while size > 8 and pdf.stringWidth(text, "Helvetica-Bold", size) > max_text_width:
                size -= 0.5
            pdf.setFont("Helvetica-Bold", size)
            if pdf.stringWidth(text, "Helvetica-Bold", size) <= max_text_width:
                pdf.drawString(margin + 2 * mm, y, text)
                return

            remaining = text
            line_y = y
            while remaining:
                if pdf.stringWidth(remaining, "Helvetica-Bold", size) <= max_text_width:
                    pdf.drawString(margin + 2 * mm, line_y, remaining)
                    break
                split_at = len(remaining)
                for index in range(1, len(remaining) + 1):
                    if pdf.stringWidth(remaining[:index], "Helvetica-Bold", size) > max_text_width:
                        split_at = max(1, index - 1)
                        break
                split_at = min(split_at, len(remaining))
                split_text = remaining[:split_at]
                if " " in split_text:
                    last_space = split_text.rfind(" ")
                    if last_space > 0:
                        split_at = last_space
                        split_text = remaining[:split_at]
                pdf.drawString(margin + 2 * mm, line_y, split_text)
                remaining = remaining[split_at:].lstrip()
                line_y -= 5 * mm

        def draw_single_line(text, y, initial_size):
            size = initial_size
            while size > 8 and pdf.stringWidth(text, "Helvetica-Bold", size) > max_text_width:
                size -= 0.5
            pdf.setFont("Helvetica-Bold", size)
            if pdf.stringWidth(text, "Helvetica-Bold", size) <= max_text_width:
                pdf.drawString(margin + 2 * mm, y, text)
                return
            clipped = text
            while clipped and pdf.stringWidth(clipped + "...", "Helvetica-Bold", size) > max_text_width:
                clipped = clipped[:-1]
            pdf.drawString(margin + 2 * mm, y, clipped + "...")

        pdf.setStrokeColor(sage_green)
        pdf.setLineWidth(1.5)
        pdf.rect(margin, margin, width - 2 * margin, height - 2 * margin)

        pdf.setFillColor(black)
        field_step = 18 * mm if height >= 210 * mm else 10 * mm
        first_field_y = top - 18 * mm
        draw_fitted_text(f"Projet : {article['projet']}", first_field_y, 24)
        draw_fitted_text(f"Version : {article.get('version', '')}", first_field_y - field_step, 20)
        draw_fitted_text(f"Reference : {article['reference']}", first_field_y - 2 * field_step, 22)
        draw_fitted_text(f"Coiffe : {article.get('coiffe', '')}", first_field_y - 3 * field_step, 20)
        if article.get("designation"):
            draw_single_line(f"Designation : {article['designation']}", first_field_y - 4 * field_step, 16)
        if duplicate:
            pdf.setFillColor(red)
            pdf.setFont("Helvetica-Bold", 14)
            pdf.drawCentredString(margin + left_width / 2, top - 12 * mm, "DUPLICATA")
            pdf.setFillColor(black)

        if chariot is not None:
            draw_fitted_field(
                f"Chariot n° {chariot}", stamp_x - 12 * mm, top - 52 * mm, 12, stamp_width + 10 * mm,
            )
        if printed_at:
            draw_print_details(stamp_x - 12 * mm, top - 14 * mm, stamp_width + 10 * mm)

        stamp_height = 52 * mm
        stamp_y = height - margin - stamp_height - 2 * mm
        pdf.setStrokeColor(sage_green)
        pdf.setLineWidth(1.5)
        if not printed_at:
            pdf.rect(stamp_x, stamp_y, stamp_width, stamp_height)
            pdf.setFillColor(sage_green)
            pdf.setFont("Helvetica-Bold", 16)
            pdf.drawCentredString(stamp_x + stamp_width / 2, stamp_y + stamp_height - 11 * mm, "TAMPON")
            pdf.drawCentredString(stamp_x + stamp_width / 2, stamp_y + stamp_height - 18 * mm, "/ VISA")

        barcode_zone_x = margin + 2 * mm
        barcode_zone_y = margin
        barcode_zone_width = (left_width / 2) - 2 * mm
        barcode_zone_height = (height / 2) - margin
        pdf.setFillColor(HexColor("#ffffff"))
        pdf.setStrokeColor(HexColor("#94a3b8"))
        pdf.setLineWidth(0.8)
        pdf.roundRect(
            barcode_zone_x,
            barcode_zone_y,
            barcode_zone_width,
            barcode_zone_height,
            2 * mm,
            fill=1,
            stroke=1,
        )
        pdf.setFillColor(black)
        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawCentredString(
            barcode_zone_x + barcode_zone_width / 2,
            barcode_zone_y + barcode_zone_height - 5 * mm,
            "CODE-BARRES",
        )

        barcode_bar_width = 0.34
        barcode = code128.Code128(unique_id, barWidth=barcode_bar_width * mm, barHeight=28 * mm)
        while barcode.width > barcode_zone_width - 2 * mm and barcode_bar_width > 0.08:
            barcode_bar_width -= 0.02
            barcode = code128.Code128(unique_id, barWidth=barcode_bar_width * mm, barHeight=28 * mm)
        barcode_x = barcode_zone_x + (barcode_zone_width - barcode.width) / 2
        barcode_y = barcode_zone_y + (barcode_zone_height - barcode.height) / 2
        barcode.drawOn(pdf, barcode_x, barcode_y)

        pdf.setFillColor(black)
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawCentredString(
            barcode_zone_x + barcode_zone_width / 2,
            barcode_zone_y + 1.5 * mm,
            unique_id,
        )

        quantity_box_x = barcode_zone_x + barcode_zone_width + 4 * mm
        quantity_box_y = barcode_zone_y
        quantity_box_width = left_width - barcode_zone_width - 7 * mm
        quantity_box_height = barcode_zone_height
        pdf.setFillColor(HexColor("#eef9f3"))
        pdf.setStrokeColor(sage_green)
        pdf.setLineWidth(1)
        pdf.roundRect(
            quantity_box_x,
            quantity_box_y,
            quantity_box_width,
            quantity_box_height,
            2 * mm,
            fill=1,
            stroke=1,
        )
        pdf.setFillColor(black)
        quantity_text = f"Quantite : {quantity} pcs"
        quantity_font_size = 28
        while pdf.stringWidth(quantity_text, "Helvetica-Bold", quantity_font_size) > quantity_box_width - 4 * mm:
            quantity_font_size -= 1
            if quantity_font_size <= 8:
                break
        pdf.setFont("Helvetica-Bold", quantity_font_size)
        pdf.drawCentredString(
            quantity_box_x + quantity_box_width / 2,
            quantity_box_y + quantity_box_height / 2,
            quantity_text,
        )

    pdf.save()
    output.seek(0)
    return output.read()


@app.get("/api/labels")
@require_auth
def list_labels(user):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT e.id_unique, e.quantite, e.format_impression, e.statut, e.numero_chariot::text,
                       e.date_impression, e.operateur_impression,
                       a.projet, a.version, a.coiffe, a.reference,
                       a.conditionnement_std,
                       CASE
                           WHEN e.format_impression = 'A4' THEN 210
                           WHEN e.format_impression = 'A5_PORTRAIT' THEN 148
                           ELSE 210
                       END AS label_width_mm,
                       CASE
                           WHEN e.format_impression = 'A4' THEN 297
                           WHEN e.format_impression = 'A5_PORTRAIT' THEN 210
                           ELSE 148
                       END AS label_height_mm
                FROM etiquettes_unites e
                JOIN articles_referentiel a ON a.id = e.article_id
                ORDER BY e.date_impression DESC
                """,
            )
            return jsonify(cur.fetchall())


@app.get("/api/labels/<id_unique>/pdf")
@require_auth
def export_label_pdf(user, id_unique):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT e.id_unique, e.quantite, e.format_impression, e.numero_chariot::text,
                       e.date_impression, e.operateur_impression,
                       a.projet, a.version, a.coiffe, a.reference, a.designation
                FROM etiquettes_unites e
                JOIN articles_referentiel a ON a.id = e.article_id
                WHERE e.id_unique = %s
                """,
                (id_unique,),
            )
            label = cur.fetchone()
    if not label:
        return jsonify({"error": "Étiquette inconnue"}), 404

    pdf = build_label_pdf(
        label, [label["quantite"]], [label["id_unique"]],
        label["format_impression"], chariot=label.get("numero_chariot"),
        printed_by=label.get("operateur_impression") or "-",
        printed_at=label["date_impression"],
    )
    response = send_file(
        io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
        download_name=f"etiquette-{label['id_unique']}.pdf",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/api/admin/labels/<id_unique>/reprint")
@require_auth
def reprint_label(user, id_unique):
    data = request.get_json(silent=True) or {}
    preserve = bool(data.get("preserve", True))
    printer_id = data.get("printerId")
    correction = data.get("correction")
    if correction is not None:
        if not isinstance(correction, dict) or set(correction) != {"quantity", "cart"} or not preserve:
            return jsonify({"error": "Correction invalide"}), 400
        try:
            corrected_quantity = parse_print_quantity(correction["quantity"])
            cart_text = str(correction["cart"]).strip()
            if not cart_text.isascii() or not cart_text.isdigit() or len(cart_text) > 18:
                raise ValueError("Numéro de chariot invalide")
            corrected_cart = int(cart_text)
        except (ValueError, TypeError) as error:
            return jsonify({"error": str(error)}), 400
    direct = bool(data.get("direct")) and printer_id != PDF_PRINTER_ID
    try:
        print_role = get_print_role(user["role"], printer_id)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT e.*, a.projet, a.version, a.coiffe, a.reference, a.designation
                FROM etiquettes_unites e
                JOIN articles_referentiel a ON a.id = e.article_id
                WHERE e.id_unique = %s
                FOR UPDATE OF e
                """,
                (id_unique,),
            )
            label = cur.fetchone()
            if not label:
                return jsonify({"error": "Étiquette inconnue"}), 404
            if label["statut"] == "ANNULEE":
                return jsonify({"error": "Cette étiquette a été supprimée."}), 409

            cur.execute(
                """
                SELECT enabled, ip_address, port, model, default_format,
                       magasinier_model, magasinier_ip_address, magasinier_port,
                       operateur_model, operateur_ip_address, operateur_port
                FROM printer_config WHERE id = 1
                """
            )
            printer = cur.fetchone()
            page_format = normalize_page_format(printer.get("default_format") if printer else None)
            if direct:
                if not printer or not printer["enabled"]:
                    return jsonify({"error": "Impression directe désactivée : configurez et activez l'imprimante"}), 409
                role_printer = get_role_printer(printer, print_role)
                if not role_printer["ip_address"]:
                    return jsonify({"error": "Impression directe désactivée : aucune adresse IP configurée pour ce rôle"}), 409
                if role_printer["model"] not in (
                    "Kyocera 1060",
                    "HP Color LaserJet Pro MFP 3303",
                    "HP LaserJet Pro M404dn",
                ):
                    return jsonify({"error": "Modèle d'imprimante non pris en charge"}), 409

            if correction is not None:
                if label["statut"] != "IMPRIMEE" or label.get("date_entree") or label.get("date_sortie"):
                    return jsonify({"error": "Cette étiquette a déjà été utilisée dans un mouvement de stock."}), 409
                old_quantity, old_cart = label["quantite"], label.get("numero_chariot")
                cur.execute("UPDATE etiquettes_unites SET quantite = %s, numero_chariot = %s WHERE id = %s",
                            (corrected_quantity, corrected_cart, label["id"]))
                label["quantite"], label["numero_chariot"] = corrected_quantity, corrected_cart
                cur.execute(
                    "INSERT INTO mouvements_logs (etiquette_id, id_unique, type_action, message, operateur) VALUES (%s, %s, 'CORRECTION_ETIQUETTE', %s, %s)",
                    (label["id"], id_unique, f"Quantité : {old_quantity} → {corrected_quantity}, chariot : {old_cart} → {corrected_cart}", user["nom_complet"]),
                )


            if preserve:
                printed_id = label["id_unique"]
            else:
                printed_id = f"TC-{uuid4().hex[:12].upper()}"
                cur.execute(
                    """
                    INSERT INTO etiquettes_unites
                        (id_unique, article_id, quantite, format_impression,
                         statut, operateur_impression, numero_chariot)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        printed_id,
                        label["article_id"],
                        label["quantite"],
                        "A5",
                        label["statut"],
                        user["nom_complet"],
                        label.get("numero_chariot"),
                    ),
                )
                new_label = cur.fetchone()
            cur.execute(
                """
                INSERT INTO mouvements_logs
                    (etiquette_id, id_unique, type_action, message, operateur)
                VALUES (%s, %s, 'REIMPRESSION_DUPLICATA', %s, %s)
                """,
                (
                    label["id"],
                    printed_id,
                    "Réimpression DUPLICATA PDF A5",
                    user["nom_complet"],
                ),
            )
            pdf = build_label_pdf(
                label, [label["quantite"]], [printed_id], page_format,
                duplicate=not bool(data.get("remainingStock")), chariot=label.get("numero_chariot"),
                printed_by=user["nom_complet"],
            )
            if direct:
                try:
                    print_pdf_direct(
                        pdf,
                        role_printer["ip_address"],
                        role_printer["port"],
                        page_format,
                    )
                except (ConnectionError, OSError, TimeoutError) as error:
                    conn.rollback()
                    app.logger.warning("Réimpression de %s impossible : %s", id_unique, error)
                    return jsonify({"error": str(error)}), 503

    if direct:
        return jsonify({
            "status": "printed",
            "printer": role_printer["model"],
            "labels": 1,
            "id": printed_id,
        })
    return send_file(
        io.BytesIO(pdf),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"duplicata-{printed_id}.pdf",
    )


@app.delete("/api/labels/<id_unique>")
@require_auth
def delete_label(user, id_unique):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT id, statut, date_entree, date_sortie FROM etiquettes_unites WHERE id_unique = %s FOR UPDATE", (id_unique,))
            label = cur.fetchone()
            if not label:
                return jsonify({"error": "Étiquette inconnue"}), 404
            if label["statut"] != "IMPRIMEE" or label["date_entree"] or label["date_sortie"]:
                return jsonify({"error": "Cette étiquette ne peut pas être supprimée car elle a déjà été utilisée ou annulée."}), 409
            cur.execute("UPDATE etiquettes_unites SET statut = 'ANNULEE' WHERE id = %s", (label["id"],))
            cur.execute("INSERT INTO mouvements_logs (etiquette_id, id_unique, type_action, message, operateur) VALUES (%s, %s, 'SUPPRESSION_ETIQUETTE', %s, %s)",
                        (label["id"], id_unique, "Étiquette annulée depuis l'historique", user["nom_complet"]))
    return jsonify({"status": "deleted"})


@app.get("/api/scans/history")
@require_auth
def scan_history(user):
    limit = request.args.get("limit", "100")
    search = clean_text(request.args.get("search")).lower()
    project = clean_text(request.args.get("project"))
    date_from = clean_text(request.args.get("date_from"))
    date_to = clean_text(request.args.get("date_to"))
    action = clean_text(request.args.get("action")).upper()
    if not valid_history_dates(date_from, date_to):
        return jsonify({"error": "Période invalide."}), 400
    try:
        limit = min(max(int(limit), 1), 500)
    except (TypeError, ValueError):
        limit = 100

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT m.id,
                       m.id_unique,
                       m.type_action,
                       m.message,
                       m.date_heure,
                       m.operateur,
                       COALESCE(m.recepteur_nom, e.recepteur_nom) AS recepteur_nom,
                       COALESCE(m.recepteur_matricule, e.recepteur_matricule) AS recepteur_matricule,
                       e.etat_traitement,
                       COALESCE(e.description_statut, '') AS description_statut,
                       COALESCE(m.quantite_mouvement, e.quantite) AS quantite,
                       a.projet,
                       a.reference,
                       a.coiffe
                FROM mouvements_logs m
                LEFT JOIN etiquettes_unites e ON e.id = m.etiquette_id
                LEFT JOIN articles_referentiel a ON a.id = e.article_id
                WHERE m.type_action IN (
                    'ENTREE',
                    'SORTIE',
                    'CHANGEMENT_STATUT',
                    'AJUSTEMENT_STOCK',
                    'ERREUR_SCAN'
                )
                AND POSITION(%s IN LOWER(COALESCE(m.id_unique, ''))) > 0
                AND (%s = '' OR a.projet = %s)
                AND (%s = '' OR m.type_action = %s)
                AND (%s = '' OR m.date_heure::date >= NULLIF(%s, '')::date)
                AND (%s = '' OR m.date_heure::date <= NULLIF(%s, '')::date)
                ORDER BY m.date_heure DESC
                LIMIT %s
                """,
                (search, project, project, action, action, date_from, date_from,
                 date_to, date_to, limit),
            )
            return jsonify(cur.fetchall())


def valid_history_dates(date_from, date_to):
    try:
        if date_from:
            datetime.strptime(date_from, "%Y-%m-%d")
        if date_to:
            datetime.strptime(date_to, "%Y-%m-%d")
        return not (date_from and date_to and date_from > date_to)
    except ValueError:
        return False


@app.get("/api/scans/history/export.xlsx")
@require_auth
def export_scan_history(user):
    search = clean_text(request.args.get("search")).lower()
    project = clean_text(request.args.get("project"))
    date_from = clean_text(request.args.get("date_from"))
    date_to = clean_text(request.args.get("date_to"))
    action = clean_text(request.args.get("action")).upper()
    actions = {"ALL", "ENTREE", "SORTIE", "CHANGEMENT_STATUT", "AJUSTEMENT_STOCK", "ERREUR_SCAN"}
    if not valid_history_dates(date_from, date_to) or action not in actions:
        return jsonify({"error": "Filtres invalides."}), 400
    if action == "ERREUR_SCAN":
        return jsonify({"error": "Les erreurs de scan sont exclues de l'export."}), 400

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT m.date_heure, m.type_action, m.id_unique, a.projet,
                       a.reference, a.coiffe, COALESCE(m.quantite_mouvement, e.quantite) AS quantite, e.etat_traitement,
                       COALESCE(e.description_statut, '') AS description_statut,
                       m.message, m.operateur, COALESCE(m.recepteur_nom, e.recepteur_nom) AS recepteur_nom,
                       COALESCE(m.recepteur_matricule, e.recepteur_matricule) AS recepteur_matricule
                FROM mouvements_logs m
                LEFT JOIN etiquettes_unites e ON e.id = m.etiquette_id
                LEFT JOIN articles_referentiel a ON a.id = e.article_id
                WHERE m.type_action IN ('ENTREE', 'SORTIE', 'CHANGEMENT_STATUT', 'AJUSTEMENT_STOCK')
                  AND POSITION(%s IN LOWER(COALESCE(m.id_unique, ''))) > 0
                  AND (%s = '' OR a.projet = %s)
                  AND (%s = 'ALL' OR m.type_action = %s)
                  AND (%s = '' OR m.date_heure::date >= NULLIF(%s, '')::date)
                  AND (%s = '' OR m.date_heure::date <= NULLIF(%s, '')::date)
                ORDER BY m.date_heure DESC
                """,
                (search, project, project, action, action, date_from, date_from, date_to, date_to),
            )
            rows = cur.fetchall()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Historique mouvements"
    headers = ["Date / heure", "Action", "ID unique", "Projet", "Référence", "Coiffe",
               "Quantité", "Statut", "Description", "Opérateur", "Récepteur", "Matricule récepteur"]
    sheet.append(headers)
    for row in rows:
        action_labels = {"ENTREE": "Entrée", "SORTIE": "Sortie",
                         "CHANGEMENT_STATUT": "Changement statut", "AJUSTEMENT_STOCK": "Ajustement",
                         "ERREUR_SCAN": "Erreur scan"}
        sheet.append([
            format_datetime(row["date_heure"]), action_labels.get(row["type_action"], row["type_action"]),
            row["id_unique"] or "", row["projet"] or "", row["reference"] or "", row["coiffe"] or "",
            row["quantite"], row["etat_traitement"] or "", row["description_statut"] or row["message"] or "",
            row["operateur"] or "", row["recepteur_nom"] or "", row["recepteur_matricule"] or "",
        ])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column in sheet.columns:
        width = min(max(max(len(str(cell.value or "")) for cell in column) + 2, 12), 48)
        sheet.column_dimensions[column[0].column_letter].width = width
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return send_file(output, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name="historique-entrees-sorties.xlsx")


def normalize_stock_location(value):
    location = clean_text(value).upper()
    match = re.fullmatch(r"U([12])-([CI])-([A-Z])([0-9]+)", location) if len(location) <= 120 else None
    if match:
        row = int(match[4])
        if 1 <= row <= 9_007_199_254_740_991:
            return f"U{match[1]}-{match[2]}-{match[3]}{row}"
    return ""


STOCK_LOCATION_FORMAT_ERROR = "Emplacement invalide. Format attendu : U1-C-B1 ou U2-I-C4 (usine 1 ou 2, C complet ou I incomplet)."


def stock_location_is_blocked(cur, location):
    factory, _, place = location.split("-", 2)
    letter, row = place[0], place[1:]
    cur.execute(
        """
        SELECT 1 FROM etiquettes_unites
        WHERE statut = 'EN_STOCK' AND emplacement_bloque AND UPPER(BTRIM(emplacement)) ~ %s
        LIMIT 1
        """,
        (f"^{factory}-[CI]-{letter}0*{row}$",),
    )
    return cur.fetchone() is not None


def blocked_stock_location(location):
    return jsonify({"error": f"L’emplacement {location} est bloqué. Scannez un autre emplacement."}), 409


def validate_stock_location_status(cur, location, status, exclude_id=None):
    factory, kind, place = location.split("-", 2)
    expected = {"C": "COMPLET", "I": "INCOMPLET"}[kind]
    if status not in (expected, "EN_COURS"):
        return f"L’emplacement {location} accepte uniquement les chariots {expected.lower()}s."
    # Serialize assignments to the same physical slot before checking its contents.
    cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{factory}-{place}",))
    cur.execute(
        """
        SELECT 1 FROM etiquettes_unites
        WHERE statut = 'EN_STOCK'
          AND UPPER(BTRIM(emplacement)) ~ %s
          AND COALESCE(etat_traitement, 'EN_COURS') NOT IN (%s, 'EN_COURS')
          AND (%s::bigint IS NULL OR id <> %s::bigint)
        LIMIT 1
        """,
        (f"^{factory}-[CI]-{place[0]}0*{place[1:]}$", expected, exclude_id, exclude_id),
    )
    if cur.fetchone():
        return f"L’emplacement {location} contient déjà des chariots d’un autre statut."
    return None


@app.get("/api/scans/exit-preview/<id_unique>")
@require_auth
def exit_scan_preview(user, id_unique):
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("""
            SELECT e.statut, e.quantite, e.date_sortie, e.emplacement, e.emplacement_bloque,
                   e.operateur_sortie, e.recepteur_nom, e.recepteur_matricule, a.reference
            FROM etiquettes_unites e JOIN articles_referentiel a ON a.id = e.article_id
            WHERE e.id_unique = %s
        """, (id_unique,))
        label = cur.fetchone()
        if not label:
            return jsonify({"error": "Code-barres non reconnu par le système."}), 404
        if label["statut"] == "SORTIE":
            return jsonify({"error": "Cette étiquette est déjà sortie du stock.", "status": "SORTIE",
                            "message": "Cette étiquette est déjà sortie du stock.",
                            "emetteur": label.get("operateur_sortie"), "recepteurNom": label.get("recepteur_nom"),
                            "recepteurMatricule": label.get("recepteur_matricule")}), 409
        if label["statut"] == "IMPRIMEE":
            return jsonify({"error": "Cette étiquette est imprimée mais son entrée en stock n'a pas encore été enregistrée. Sélectionnez « Entrée magasin » et scannez son emplacement avant la sortie."}), 409
        if label["statut"] == "ANNULEE":
            return jsonify({"error": "Cette étiquette a été annulée et ne peut pas être sortie."}), 409
        if label["statut"] != "EN_STOCK":
            return jsonify({"error": f"Sortie impossible : statut de l'étiquette : {label['statut']}."}), 409
        if label["emplacement_bloque"] or (label["emplacement"] and
                stock_location_is_blocked(cur, normalize_stock_location(label["emplacement"]))):
            return jsonify({"error": "Sortie couture refusée : emplacement bloqué par l'administrateur."}), 409
        return jsonify({"quantityRequired": True, "availableQuantity": label["quantite"],
                        "id": id_unique, "reference": label["reference"]})


@app.post("/api/scans")
@require_auth
def scan(user):
    data = request.get_json(silent=True) or {}
    unique_id = clean_text(data.get("code"))
    mode = clean_text(data.get("mode")).upper()
    processing_status = clean_text(data.get("processingStatus")).upper()
    status_description = clean_text(data.get("statusDescription"))
    location = normalize_stock_location(data.get("emplacement"))
    receiver = data.get("receiver") or {}
    receiver_name = clean_text(receiver.get("name")) if isinstance(receiver, dict) else ""
    receiver_matricule = clean_text(receiver.get("matricule")) if isinstance(receiver, dict) else ""
    processing_status_labels = {
        "COMPLET": "Complet",
        "INCOMPLET": "Incomplet",
        "EN_COURS": "En cours de traitement",
    }
    if mode not in ("ENTREE", "SORTIE"):
        return jsonify({"error": "Mode ENTREE ou SORTIE requis"}), 400
    if not unique_id:
        return jsonify({"error": "Code-barres requis"}), 400
    if mode == "ENTREE":
        if "emplacement" in data and not location:
            return jsonify({"error": STOCK_LOCATION_FORMAT_ERROR}), 400
        if not processing_status:
            processing_status = "EN_COURS"
        if processing_status not in processing_status_labels:
            return jsonify({"error": "Statut de traitement invalide"}), 400

    now = utc_now()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT e.*, a.reference, a.projet, a.version, a.coiffe
                FROM etiquettes_unites e
                JOIN articles_referentiel a ON a.id = e.article_id
                WHERE e.id_unique = %s
                FOR UPDATE
                """,
                (unique_id,),
            )
            label = cur.fetchone()

            if not label:
                cur.execute(
                    """
                    INSERT INTO mouvements_logs
                        (etiquette_id, id_unique, type_action, message, operateur)
                    VALUES (NULL, %s, 'ERREUR_SCAN', 'Code-barres non reconnu', %s)
                    """,
                    (unique_id, user["nom_complet"]),
                )
                return jsonify(
                    {"valid": False, "status": "INCONNU", "message": "Code-barres non reconnu par le système"}
                ), 404

            if mode == "SORTIE" and label["statut"] == "SORTIE":
                result = {
                    "valid": False,
                    "status": "SORTIE",
                    "message": f"Étiquette déjà sortie du stock le {format_datetime(label['date_sortie'])}",
                    "emetteur": label.get("operateur_sortie") or "—",
                    "recepteurNom": label.get("recepteur_nom") or "—",
                    "recepteurMatricule": label.get("recepteur_matricule") or "—",
                }
                return jsonify(result), 409

            if mode == "SORTIE" and label["statut"] == "EN_STOCK" and data.get("exitQuantity") is None:
                return jsonify({"quantityRequired": True, "availableQuantity": label["quantite"],
                                "id": unique_id, "reference": label["reference"]})

            if mode == "SORTIE" and (not receiver_name or not receiver_matricule
                                     or len(receiver_name) > 150 or len(receiver_matricule) > 50):
                return jsonify({"error": "Veuillez saisir le nom et le matricule du réceptionnaire."}), 400

            if mode == "ENTREE":
                if label["statut"] == "IMPRIMEE":
                    if not location:
                        return jsonify({"locationRequired": True, "message": "Étiquette reconnue. Scannez l’emplacement."})
                    location_error = validate_stock_location_status(cur, location, processing_status)
                    if location_error:
                        return jsonify({"error": location_error}), 409
                    if stock_location_is_blocked(cur, location):
                        return blocked_stock_location(location)
                    cur.execute(
                            """
                            UPDATE etiquettes_unites
                            SET statut = 'EN_STOCK',
                                etat_traitement = %s,
                                description_statut = %s,
                                date_entree = %s,
                                operateur_entree = %s,
                                emplacement = %s,
                                emplacement_bloque = FALSE
                            WHERE id = %s
                            """,
                            (processing_status, status_description, now, user["nom_complet"], location, label["id"]),
                        )
                    cur.execute(
                        """
                        INSERT INTO mouvements_logs
                            (etiquette_id, id_unique, type_action, message, operateur)
                        VALUES (%s, %s, 'ENTREE', %s, %s)
                        """,
                        (
                            label["id"],
                            unique_id,
                            (
                                f"Entrée validée — {processing_status_labels[processing_status]}"
                                + f" — Emplacement {location}"
                                + (f" — {status_description}" if status_description else "")
                            ),
                            user["nom_complet"],
                        ),
                    )
                    result = {
                        "valid": True,
                        "status": "EN_STOCK",
                        "processingStatus": processing_status,
                        "processingStatusLabel": processing_status_labels[processing_status],
                        "statusDescription": status_description,
                        "message": (
                            f"Entrée validée — stock +{label['quantite']} — "
                            f"{processing_status_labels[processing_status]} — Emplacement {location}"
                        ),
                        "emplacement": location,
                        "quantity": label["quantite"],
                        "label": {
                            "id": unique_id,
                            "project": label["projet"],
                            "reference": label["reference"],
                            "coiffe": label["coiffe"],
                            "version": label["version"],
                        },
                    }
                elif label["statut"] == "EN_STOCK":
                    cur.execute(
                        """
                        INSERT INTO mouvements_logs
                            (etiquette_id, id_unique, type_action, message, operateur)
                        VALUES (%s, %s, 'ERREUR_SCAN', %s, %s)
                        """,
                        (
                            label["id"],
                            unique_id,
                            f"Étiquette déjà entrée en stock le {label['date_entree']}",
                            user["nom_complet"],
                        ),
                    )
                    result = {
                        "valid": False,
                        "status": "EN_STOCK",
                        "message": f"Étiquette déjà entrée en stock le {format_datetime(label['date_entree'])}",
                    }
                else:
                    cur.execute(
                        """
                        INSERT INTO mouvements_logs
                            (etiquette_id, id_unique, type_action, message, operateur)
                        VALUES (%s, %s, 'ERREUR_SCAN', %s, %s)
                        """,
                        (
                            label["id"],
                            unique_id,
                            f"Étiquette déjà sortie le {label['date_sortie']}",
                            user["nom_complet"],
                        ),
                    )
                    result = {
                        "valid": False,
                        "status": "SORTIE",
                        "message": f"Étiquette déjà sortie du stock le {format_datetime(label['date_sortie'])}",
                    }
            else:
                if label["statut"] == "EN_STOCK":
                    if label["emplacement_bloque"] or (
                        label.get("emplacement")
                        and stock_location_is_blocked(cur, normalize_stock_location(label["emplacement"]))
                    ):
                        cur.execute(
                            """
                            INSERT INTO mouvements_logs
                                (etiquette_id, id_unique, type_action, message, operateur)
                            VALUES (%s, %s, 'ERREUR_SCAN', %s, %s)
                            """,
                            (label["id"], unique_id, "Sortie couture refusée : emplacement bloqué par l’administrateur", user["nom_complet"]),
                        )
                        return jsonify({"error": "Sortie couture refusée : emplacement bloqué par l’administrateur."}), 409
                    quantity = data.get("exitQuantity")
                    expected_quantity = data.get("expectedQuantity")
                    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
                        return jsonify({"error": "La quantité à sortir doit être un entier positif."}), 400
                    if isinstance(expected_quantity, bool) or not isinstance(expected_quantity, int) or expected_quantity != label["quantite"]:
                        return jsonify({"error": "La quantité en stock a changé. Scannez de nouveau l'étiquette."}), 409
                    if quantity > label["quantite"]:
                        return jsonify({"error": f"Quantité disponible : {label['quantite']}."}), 400
                    remaining = label["quantite"] - quantity
                    # Preserve quantities on earlier events before changing the current label.
                    cur.execute("""
                        UPDATE mouvements_logs SET quantite_mouvement = %s
                        WHERE etiquette_id = %s AND quantite_mouvement IS NULL
                          AND type_action IN ('ENTREE', 'SORTIE')
                    """, (label["quantite"], label["id"]))
                    released_location = label.get("emplacement")
                    release_note = f" - Emplacement {released_location} libéré" if released_location and not remaining else ""
                    if remaining:
                        cur.execute("UPDATE etiquettes_unites SET quantite = %s WHERE id = %s", (remaining, label["id"]))
                    else:
                        cur.execute(
                        """
                        UPDATE etiquettes_unites
                        SET statut = 'SORTIE', date_sortie = %s, operateur_sortie = %s,
                            recepteur_nom = %s, recepteur_matricule = %s,
                            emplacement = NULL, emplacement_bloque = FALSE
                        WHERE id = %s
                        """,
                        (now, user["nom_complet"], receiver_name, receiver_matricule, label["id"]),
                    )
                    cur.execute(
                        """
                        INSERT INTO mouvements_logs
                            (etiquette_id, id_unique, type_action, message, operateur, quantite_mouvement, recepteur_nom, recepteur_matricule)
                        VALUES (%s, %s, 'SORTIE', %s, %s, %s, %s, %s)
                        """,
                        (label["id"], unique_id, f"Sortie de {quantity} - Reste {remaining} - Réceptionnaire : {receiver_name} ({receiver_matricule})" + release_note, user["nom_complet"], quantity, receiver_name, receiver_matricule),
                    )
                    processing_status = label.get("etat_traitement") or "EN_COURS"
                    processing_status_labels = {
                        "COMPLET": "Complet",
                        "INCOMPLET": "Incomplet",
                        "EN_COURS": "En cours de traitement",
                    }
                    result = {
                        "valid": True,
                        "status": "EN_STOCK" if remaining else "SORTIE",
                        "remainingQuantity": remaining,
                        "partialExit": remaining > 0,
                        "processingStatus": processing_status,
                        "processingStatusLabel": processing_status_labels.get(processing_status, "En cours de traitement"),
                        "statusDescription": label.get("description_statut") or "",
                        "message": f"Sortie validée : {quantity} pièce(s). Reste en stock : {remaining}." + release_note,
                        "emplacement": released_location,
                        "quantity": quantity,
                        "label": {
                            "id": unique_id,
                            "project": label["projet"],
                            "reference": label["reference"],
                            "coiffe": label["coiffe"],
                            "version": label["version"],
                        },
                    }
                elif label["statut"] == "IMPRIMEE":
                    cur.execute(
                        """
                        INSERT INTO mouvements_logs
                            (etiquette_id, id_unique, type_action, message, operateur)
                        VALUES (%s, %s, 'ERREUR_SCAN', 'Sortie impossible : étiquette jamais enregistrée en entrée', %s)
                        """,
                        (label["id"], unique_id, user["nom_complet"]),
                    )
                    result = {
                        "valid": False,
                        "status": "IMPRIMEE",
                        "message": "Sortie impossible : étiquette jamais enregistrée en entrée",
                    }
                else:
                    cur.execute(
                        """
                        INSERT INTO mouvements_logs
                            (etiquette_id, id_unique, type_action, message, operateur)
                        VALUES (%s, %s, 'ERREUR_SCAN', %s, %s)
                        """,
                        (
                            label["id"],
                            unique_id,
                            f"Étiquette déjà sortie le {label['date_sortie']}",
                            user["nom_complet"],
                        ),
                    )
                    result = {
                        "valid": False,
                        "status": "SORTIE",
                        "message": f"Étiquette déjà sortie du stock le {format_datetime(label['date_sortie'])}",
                    }
    return jsonify(result), (200 if result["valid"] else 409)


def format_datetime(value):
    if not value:
        return ""
    if hasattr(value, "strftime"):
        return value.strftime("%d/%m/%Y %H:%M")
    return str(value)


@app.post("/api/ecopacks/sessions")
@require_auth
def create_ecopack_session(user):
    data = request.get_json(silent=True) or {}
    reference = clean_text(data.get("reference"))
    destination = clean_text(data.get("destination")).upper() or "A_TRIER"
    allowed_destinations = {"A_TRIER", "MAGASIN", "COUTURE", "REPRISE", "QUARANTAINE", "REBUT"}
    if destination not in allowed_destinations:
        return jsonify({"error": "Destination de tri invalide"}), 400
    if not reference:
        reference = f"ECOPACK-{utc_now().strftime('%Y%m%d')}-{uuid4().hex[:8].upper()}"

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO ecopack_sessions
                    (reference, destination, operateur_creation)
                VALUES (%s, %s, %s)
                RETURNING id, reference, destination, statut, date_creation, date_cloture,
                          operateur_creation, operateur_cloture
                """,
                (reference, destination, user["nom_complet"]),
            )
            session = cur.fetchone()
    return jsonify(session), 201


@app.get("/api/ecopacks/sessions")
@require_auth
def list_ecopack_sessions(user):
    limit = min(max(int(request.args.get("limit", "50") or 50), 1), 200)
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT s.id, s.reference, s.destination, s.statut,
                       s.date_creation, s.date_cloture,
                       s.operateur_creation, s.operateur_cloture,
                       COUNT(i.id) AS articles,
                       COUNT(i.id) FILTER (WHERE i.resolution = 'INCONNU') AS anomalies
                FROM ecopack_sessions s
                LEFT JOIN ecopack_items i ON i.session_id = s.id
                GROUP BY s.id
                ORDER BY s.date_creation DESC
                LIMIT %s
                """,
                (limit,),
            )
            sessions = cur.fetchall()
    return jsonify(sessions)


@app.get("/api/ecopacks/sessions/<int:session_id>")
@require_auth
def get_ecopack_session(user, session_id):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, reference, destination, statut, date_creation, date_cloture,
                       operateur_creation, operateur_cloture
                FROM ecopack_sessions
                WHERE id = %s
                """,
                (session_id,),
            )
            session = cur.fetchone()
            if not session:
                return jsonify({"error": "Lot écopack introuvable"}), 404

            cur.execute(
                """
                SELECT i.id, i.code_barres, i.etiquette_id, i.article_id,
                       i.quantite, i.resolution, i.statut, i.destination, i.note,
                       i.date_scan, i.operateur,
                       a.projet, a.version, a.coiffe, a.reference,
                       e.id_unique
                FROM ecopack_items i
                LEFT JOIN articles_referentiel a ON a.id = i.article_id
                LEFT JOIN etiquettes_unites e ON e.id = i.etiquette_id
                WHERE i.session_id = %s
                ORDER BY i.date_scan DESC
                """,
                (session_id,),
            )
            items = cur.fetchall()

    return jsonify({
        "session": session,
        "items": items,
        "summary": {
            "articles": len(items),
            "connus": sum(1 for item in items if item["resolution"] == "CONNU"),
            "anomalies": sum(1 for item in items if item["resolution"] == "INCONNU"),
            "tries": sum(1 for item in items if item["statut"] == "TRIE"),
        },
    })


@app.post("/api/ecopacks/sessions/<int:session_id>/scan")
@require_auth
def scan_ecopack_item(user, session_id):
    data = request.get_json(silent=True) or {}
    code = clean_text(data.get("code"))
    if not code:
        return jsonify({"error": "Code-barres requis"}), 400

    now = utc_now()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, reference, destination, statut FROM ecopack_sessions WHERE id = %s",
                (session_id,),
            )
            session = cur.fetchone()
            if not session:
                return jsonify({"error": "Lot écopack introuvable"}), 404
            if session["statut"] != "OUVERT":
                return jsonify({"error": "Ce lot écopack est clôturé"}), 409

            cur.execute(
                """
                SELECT e.id AS etiquette_id, e.id_unique, e.quantite,
                       a.id AS article_id, a.projet, a.version, a.coiffe, a.reference
                FROM etiquettes_unites e
                JOIN articles_referentiel a ON a.id = e.article_id
                WHERE e.id_unique = %s
                """,
                (code,),
            )
            label = cur.fetchone()

            article = None
            if not label:
                cur.execute(
                    """
                    SELECT id AS article_id, projet, version, coiffe, reference
                    FROM articles_referentiel
                    WHERE UPPER(reference) = UPPER(%s)
                    LIMIT 1
                    """,
                    (code,),
                )
                article = cur.fetchone()

            if label:
                etiquette_id = label["etiquette_id"]
                article_id = label["article_id"]
                quantity = label["quantite"]
                resolution = "CONNU"
                project = label["projet"]
                version = label["version"]
                coiffe = label["coiffe"]
                reference = label["reference"]
                statut = "TRIE"
            elif article:
                etiquette_id = None
                article_id = article["article_id"]
                quantity = 1
                resolution = "CONNU"
                project = article["projet"]
                version = article["version"]
                coiffe = article["coiffe"]
                reference = article["reference"]
                statut = "TRIE"
            else:
                etiquette_id = None
                article_id = None
                quantity = 1
                resolution = "INCONNU"
                project = None
                version = None
                coiffe = None
                reference = None
                statut = "ANOMALIE"

            cur.execute(
                """
                INSERT INTO ecopack_items
                    (session_id, code_barres, etiquette_id, article_id, quantite,
                     resolution, statut, destination, date_scan, operateur)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id, code_barres, etiquette_id, article_id, quantite,
                          resolution, statut, destination, note, date_scan, operateur
                """,
                (
                    session_id,
                    code,
                    etiquette_id,
                    article_id,
                    quantity,
                    resolution,
                    statut,
                    session["destination"],
                    now,
                    user["nom_complet"],
                ),
            )
            item = cur.fetchone()

            cur.execute(
                """
                INSERT INTO mouvements_logs
                    (etiquette_id, id_unique, type_action, message, operateur)
                VALUES (%s, %s, 'ECOPACK_SCAN', %s, %s)
                """,
                (
                    etiquette_id,
                    code,
                    f"Scan écopack {session['reference']} — "
                    f"{'article reconnu' if resolution == 'CONNU' else 'code inconnu'}",
                    user["nom_complet"],
                ),
            )

    item.update({
        "project": project,
        "version": version,
        "coiffe": coiffe,
        "reference": reference,
        "id_unique": label["id_unique"] if label else (code if article else None),
    })
    return jsonify({
        "item": item,
        "message": (
            f"Article reconnu — {reference}"
            if resolution == "CONNU"
            else "Code inconnu : article à vérifier"
        ),
    }), 200


@app.post("/api/ecopacks/sessions/<int:session_id>/close")
@require_auth
def close_ecopack_session(user, session_id):
    now = utc_now()
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, reference, statut FROM ecopack_sessions WHERE id = %s",
                (session_id,),
            )
            session = cur.fetchone()
            if not session:
                return jsonify({"error": "Lot écopack introuvable"}), 404
            if session["statut"] != "OUVERT":
                return jsonify({"error": "Ce lot écopack est déjà clôturé"}), 409

            cur.execute(
                """
                UPDATE ecopack_sessions
                SET statut = 'CLOTURE', date_cloture = %s, operateur_cloture = %s
                WHERE id = %s
                """,
                (now, user["nom_complet"], session_id),
            )
            cur.execute(
                """
                INSERT INTO mouvements_logs
                    (etiquette_id, id_unique, type_action, message, operateur)
                VALUES (NULL, %s, 'ECOPACK_CLOSE', %s, %s)
                """,
                (
                    session["reference"],
                    f"Clôture du lot écopack {session['reference']}",
                    user["nom_complet"],
                ),
            )
    return jsonify({"status": "CLOTURE", "message": "Lot écopack clôturé"})


@app.post("/api/ecopacks/items/<int:item_id>")
@require_auth
def update_ecopack_item(user, item_id):
    data = request.get_json(silent=True) or {}
    statut = clean_text(data.get("status")).upper()
    destination = clean_text(data.get("destination")).upper()
    note = clean_text(data.get("note"))
    allowed_statuses = {"EN_ATTENTE", "TRIE", "ANOMALIE"}
    allowed_destinations = {"A_TRIER", "MAGASIN", "COUTURE", "REPRISE", "QUARANTAINE", "REBUT"}
    if statut not in allowed_statuses:
        return jsonify({"error": "Statut de tri invalide"}), 400
    if destination not in allowed_destinations:
        return jsonify({"error": "Destination de tri invalide"}), 400

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE ecopack_items
                SET statut = %s, destination = %s, note = %s
                WHERE id = %s
                RETURNING id, code_barres, resolution, statut, destination, note
                """,
                (statut, destination, note, item_id),
            )
            item = cur.fetchone()
            if not item:
                return jsonify({"error": "Article écopack introuvable"}), 404
    return jsonify(item)


@app.get("/api/dashboard/events")
@require_auth
def dashboard_events(user):
    def events():
        if not dashboard_stream_slots.acquire(blocking=False):
            return
        try:
            with get_connection() as conn:
                conn.autocommit = True
                conn.execute("LISTEN stock_changed")
                yield "data: stock\n\n"
                deadline = monotonic() + 300
                while monotonic() < deadline:
                    with closing(conn.notifies(timeout=15, stop_after=1)) as notifications:
                        changed = next(notifications, None) is not None
                    yield "data: stock\n\n" if changed else ": heartbeat\n\n"
        finally:
            dashboard_stream_slots.release()

    return Response(events(), mimetype="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform",
        "X-Accel-Buffering": "no",
    })


@app.get("/api/dashboard")
@require_auth
def dashboard(user):
    line = clean_text(request.args.get("line"))
    project = clean_text(request.args.get("project"))
    version = clean_text(request.args.get("version"))
    coiffe = clean_text(request.args.get("coiffe"))
    reference = clean_text(request.args.get("reference"))
    date_from = clean_text(request.args.get("date_from"))
    date_to = clean_text(request.args.get("date_to"))
    if not valid_history_dates(date_from, date_to):
        return jsonify({"error": "Période de dates invalide."}), 400
    with get_connection() as conn:
        with conn.cursor() as cur:
            params = []
            line_filter = ""
            if line:
                line_filter = "AND a.ligne = %s"
                params.append(line)
            for column, value in (
                ("a.projet", project),
                ("a.version", version),
                ("a.coiffe", coiffe),
                ("a.reference", reference),
            ):
                if value:
                    line_filter += f" AND {column} = %s"
                    params.append(value)

            cur.execute(
                f"""
                SELECT a.id, a.projet, a.version, a.coiffe, a.ligne, a.reference,
                       a.conditionnement_std, a.seuil_critique, a.seuil_alerte,
                       COALESCE(SUM(CASE WHEN e.statut = 'EN_STOCK' THEN e.quantite ELSE 0 END), 0) AS stock_pieces,
                       COALESCE(COUNT(CASE WHEN e.statut = 'EN_STOCK' THEN 1 END), 0) AS stock_box,
                       COALESCE(COUNT(CASE WHEN e.statut = 'EN_STOCK' AND COALESCE(e.etat_traitement, 'EN_COURS') = 'COMPLET' THEN 1 END), 0) AS complete_box,
                       COALESCE(COUNT(CASE WHEN e.statut = 'EN_STOCK' AND COALESCE(e.etat_traitement, 'EN_COURS') = 'INCOMPLET' THEN 1 END), 0) AS incomplete_box,
                       COALESCE(COUNT(CASE WHEN e.statut = 'EN_STOCK' AND COALESCE(e.etat_traitement, 'EN_COURS') = 'EN_COURS' THEN 1 END), 0) AS in_progress_box,
                       COALESCE(SUM(CASE WHEN e.statut = 'EN_STOCK' AND COALESCE(e.etat_traitement, 'EN_COURS') = 'COMPLET' THEN e.quantite ELSE 0 END), 0) AS complete_pieces,
                       COALESCE(SUM(CASE WHEN e.statut = 'EN_STOCK' AND COALESCE(e.etat_traitement, 'EN_COURS') = 'INCOMPLET' THEN e.quantite ELSE 0 END), 0) AS incomplete_pieces,
                       COALESCE(SUM(CASE WHEN e.statut = 'EN_STOCK' AND COALESCE(e.etat_traitement, 'EN_COURS') = 'EN_COURS' THEN e.quantite ELSE 0 END), 0) AS in_progress_pieces
                FROM articles_referentiel a
                LEFT JOIN etiquettes_unites e ON e.article_id = a.id
                    AND (%s = '' OR e.date_entree::date >= NULLIF(%s, '')::date)
                    AND (%s = '' OR e.date_entree::date <= NULLIF(%s, '')::date)
                WHERE 1 = 1 {line_filter}
                GROUP BY a.id
                ORDER BY
                    CASE
                        WHEN COALESCE(SUM(CASE WHEN e.statut = 'EN_STOCK' THEN e.quantite ELSE 0 END), 0) <= a.seuil_critique THEN 0
                        WHEN COALESCE(SUM(CASE WHEN e.statut = 'EN_STOCK' THEN e.quantite ELSE 0 END), 0) <= a.seuil_alerte THEN 1
                        ELSE 2
                    END,
                    stock_pieces ASC
                """,
                (date_from, date_from, date_to, date_to, *params),
            )
            references = cur.fetchall()

            cur.execute(
                f"""
                SELECT DISTINCT a.ligne
                FROM articles_referentiel a
                WHERE 1 = 1 {"AND a.ligne = %s" if line else ""}
                ORDER BY a.ligne
                """,
                (line,) if line else (),
            )
            lines = [row["ligne"] for row in cur.fetchall()]

            cur.execute(
                f"""
                SELECT
                    COALESCE(SUM(CASE WHEN e.statut = 'EN_STOCK' THEN e.quantite ELSE 0 END), 0) AS total_pieces,
                    COALESCE(COUNT(CASE WHEN e.statut = 'EN_STOCK' THEN 1 END), 0) AS total_box,
                    COUNT(CASE WHEN e.statut = 'EN_STOCK' AND COALESCE(e.etat_traitement, 'EN_COURS') = 'COMPLET' THEN 1 END) AS complete_box,
                    COUNT(CASE WHEN e.statut = 'EN_STOCK' AND COALESCE(e.etat_traitement, 'EN_COURS') = 'INCOMPLET' THEN 1 END) AS incomplete_box,
                    COUNT(CASE WHEN e.statut = 'EN_STOCK' AND COALESCE(e.etat_traitement, 'EN_COURS') = 'EN_COURS' THEN 1 END) AS in_progress_box,
                    COUNT(CASE
                        WHEN e.statut = 'EN_STOCK'
                         AND COALESCE((SELECT SUM(e2.quantite) FROM etiquettes_unites e2
                                       WHERE e2.article_id = e.article_id AND e2.statut = 'EN_STOCK'), 0) <=
                            (SELECT seuil_critique FROM articles_referentiel ar WHERE ar.id = e.article_id)
                        THEN 1
                    END) AS critical_box
                FROM etiquettes_unites e
                JOIN articles_referentiel a ON a.id = e.article_id
                WHERE 1 = 1 {line_filter.replace("a.", "a.")}
                  AND (%s = '' OR e.date_entree::date >= NULLIF(%s, '')::date)
                  AND (%s = '' OR e.date_entree::date <= NULLIF(%s, '')::date)
                """,
                (*params, date_from, date_from, date_to, date_to),
            )
            totals = cur.fetchone()

            cur.execute(
                """
                SELECT
                    COUNT(*) FILTER (WHERE type_action = 'ENTREE' AND date_heure >= CURRENT_DATE) AS entrees,
                    COUNT(*) FILTER (WHERE type_action = 'SORTIE' AND date_heure >= CURRENT_DATE) AS sorties
                FROM mouvements_logs
                """
            )
            movements = cur.fetchone()

    rows = []
    critical_count = 0
    for row in references:
        stock = int(row["stock_pieces"])
        if stock <= row["seuil_critique"]:
            status = "CRITIQUE"
            critical_count += 1
        elif stock <= row["seuil_alerte"]:
            status = "ALERTE"
        else:
            status = "NORMAL"
        rows.append(
            {
                "id": row["id"],
                "project": row["projet"],
                "version": row["version"],
                "coiffe": row["coiffe"],
                "line": row["ligne"],
                "reference": row["reference"],
                "stockPieces": stock,
                "stockBox": int(row["stock_box"]),
                "completeBox": int(row["complete_box"]),
                "incompleteBox": int(row["incomplete_box"]),
                "inProgressBox": int(row["in_progress_box"]),
                "completePieces": int(row["complete_pieces"]),
                "incompletePieces": int(row["incomplete_pieces"]),
                "inProgressPieces": int(row["in_progress_pieces"]),
                "thresholdCritical": row["seuil_critique"],
                "thresholdAlert": row["seuil_alerte"],
                "status": status,
            }
        )

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ligne FROM articles_referentiel ORDER BY ligne"
            )
            all_lines = [row["ligne"] for row in cur.fetchall()]

    return jsonify(
        {
            "lines": all_lines,
            "selectedLine": line,
            "kpis": {
                "pieces": int(totals["total_pieces"]),
                "boxes": int(totals["total_box"]),
                "completeBoxes": int(totals["complete_box"]),
                "incompleteBoxes": int(totals["incomplete_box"]),
                "inProgressBoxes": int(totals["in_progress_box"]),
                "criticalReferences": critical_count,
                "entriesToday": int(movements["entrees"]),
                "exitsToday": int(movements["sorties"]),
            },
            "references": rows,
        }
    )


@app.get("/api/dashboard/stock-details.xlsx")
@require_auth
def export_stock_details(user):
    date_from = clean_text(request.args.get("date_from"))
    date_to = clean_text(request.args.get("date_to"))
    if not valid_history_dates(date_from, date_to):
        return jsonify({"error": "Période de dates invalide."}), 400
    result = dashboard.__wrapped__(user).get_json()
    references = result["references"]
    article_ids = [row["id"] for row in references]
    labels = []
    if article_ids:
        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT e.id_unique, e.numero_chariot::text, e.emplacement, e.quantite,
                       e.etat_traitement, e.description_statut, e.date_entree, e.operateur_entree,
                       e.date_impression, e.operateur_impression,
                       a.projet, a.version, a.coiffe, a.ligne, a.reference
                FROM etiquettes_unites e
                JOIN articles_referentiel a ON a.id = e.article_id
                WHERE e.statut = 'EN_STOCK' AND e.article_id = ANY(%s)
                  AND (%s = '' OR e.date_entree::date >= NULLIF(%s, '')::date)
                  AND (%s = '' OR e.date_entree::date <= NULLIF(%s, '')::date)
                ORDER BY a.projet, a.reference, e.date_entree ASC NULLS LAST, e.id
                """, (article_ids, date_from, date_from, date_to, date_to)
            )
            labels = cur.fetchall()

    workbook = Workbook()
    workbook.properties.description = f"Stock actuel, date d'entrée du {date_from or 'début'} au {date_to or 'jour courant'}. Seuils comparés aux quantités de la sélection."
    info = workbook.create_sheet("Périmètre")
    info.append(["Critère", "Valeur"])
    info.append(["Période à partir du", date_from or "Sans limite"])
    info.append(["Période jusqu'au", date_to or "Sans limite"])
    for key, title in (("line", "Ligne"), ("project", "Projet"), ("version", "Version"), ("coiffe", "Coiffe"), ("reference", "Référence")):
        info.append([title, clean_text(request.args.get(key)) or "Tous"])
    info.append(["Périmètre", "Chariots actuellement en stock selon leur date d'entrée."])
    info.append(["Seuils", "Comparés aux quantités de la période sélectionnée."])
    summary = workbook.active
    summary.title = "Stock par référence"
    summary.append(["État", "Ligne", "Projet", "Version", "Coiffe", "Référence",
                    "Pièces", "Chariots", "Pièces complètes", "Pièces incomplètes",
                    "Pièces en cours", "Chariots complets", "Chariots incomplets",
                    "Chariots en cours", "Seuil alerte", "Seuil critique"])
    for row in references:
        summary.append([row["status"], row["line"], row["project"], row["version"], row["coiffe"], row["reference"],
                        row["stockPieces"], row["stockBox"], row["completePieces"], row["incompletePieces"],
                        row["inProgressPieces"], row["completeBox"], row["incompleteBox"], row["inProgressBox"],
                        row["thresholdAlert"], row["thresholdCritical"]])

    detail = workbook.create_sheet("Chariots en stock")
    detail.append(["ID unique", "N° chariot", "Emplacement", "Projet", "Version", "Coiffe", "Ligne", "Référence",
                   "Quantité", "Statut", "Observation", "Entrée en stock", "Opérateur entrée",
                   "Date impression", "Opérateur impression"])
    status_labels = {"COMPLET": "Complet", "INCOMPLET": "Incomplet", "EN_COURS": "En cours de traitement"}
    for row in labels:
        detail.append([row["id_unique"], row["numero_chariot"], row["emplacement"], row["projet"], row["version"],
                       row["coiffe"], row["ligne"], row["reference"], row["quantite"],
                       status_labels.get(row["etat_traitement"], row["etat_traitement"]), row["description_statut"],
                       format_datetime(row["date_entree"]) if row["date_entree"] else "",
                       row["operateur_entree"], format_datetime(row["date_impression"]) if row["date_impression"] else "",
                       row["operateur_impression"]])
    for sheet in (summary, detail, info):
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        sheet.row_dimensions[1].height = 26
        for cell in sheet[1]:
            cell.fill = PatternFill("solid", fgColor="0B6044")
            cell.font = Font(bold=True, color="FFFFFF")
            cell.alignment = Alignment(vertical="center")
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                if isinstance(cell.value, str):
                    cell.data_type = "s"
        for column in sheet.columns:
            sheet.column_dimensions[column[0].column_letter].width = min(45, max(14, max(len(str(cell.value or "")) for cell in column) + 2))
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    response = send_file(output, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                         as_attachment=True, download_name="details-stock.xlsx")
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/dashboard/stock-cell")
@require_auth
def dashboard_stock_cell(user):
    coiffe = request.args.get("coiffe")
    version = request.args.get("version")
    status = request.args.get("status")
    date_from = clean_text(request.args.get("date_from"))
    date_to = clean_text(request.args.get("date_to"))
    if not valid_history_dates(date_from, date_to):
        return jsonify({"error": "Période de dates invalide."}), 400
    if coiffe is None or version is None or status not in ("COMPLET", "INCOMPLET", "EN_COURS"):
        return jsonify({"error": "Sélection de stock invalide."}), 400

    filters = []
    params = [coiffe, version, status]
    for key, column in (("project", "a.projet"), ("line", "a.ligne")):
        value = request.args.get(key)
        if value:
            filters.append(f"AND {column} = %s")
            params.append(value)

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT e.numero_chariot::text, e.emplacement, e.id_unique, e.quantite,
                       a.projet, a.reference, a.designation, a.ligne,
                       e.date_entree, e.operateur_entree, e.date_impression,
                       e.operateur_impression, e.description_statut, e.etat_traitement
                FROM etiquettes_unites e
                JOIN articles_referentiel a ON a.id = e.article_id
                WHERE a.coiffe = %s AND a.version = %s
                  AND e.statut = 'EN_STOCK'
                  AND COALESCE(e.etat_traitement, 'EN_COURS') = %s
                  {" ".join(filters)}
                  AND (%s = '' OR e.date_entree::date >= NULLIF(%s, '')::date)
                  AND (%s = '' OR e.date_entree::date <= NULLIF(%s, '')::date)
                ORDER BY e.date_entree ASC NULLS LAST, e.id ASC
                """,
                (*params, date_from, date_from, date_to, date_to),
            )
            return jsonify(cur.fetchall())


@app.get("/api/admin/locations")
@require_admin
def stock_locations(user):
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT e.emplacement, e.emplacement_bloque, e.numero_chariot::text, e.id_unique, e.quantite,
                   e.date_entree, e.operateur_entree, e.date_impression, e.operateur_impression,
                   e.description_statut, e.etat_traitement, a.projet, a.reference, a.version, a.coiffe, a.ligne, a.designation
            FROM etiquettes_unites e
            JOIN articles_referentiel a ON a.id = e.article_id
            WHERE e.statut = 'EN_STOCK' AND e.emplacement IS NOT NULL
            ORDER BY e.date_entree ASC NULLS LAST, e.id ASC
            """
        )
        occupied = cur.fetchall()
        cur.execute("SELECT COUNT(*) AS total FROM etiquettes_unites WHERE statut = 'EN_STOCK' AND emplacement IS NULL")
        unassigned = cur.fetchone()["total"]
    return jsonify({"occupied": occupied, "unassigned": unassigned})


@app.get("/api/dashboard/report.pptx")
@require_auth
def dashboard_report(user):
    date_from = clean_text(request.args.get("date_from"))
    date_to = clean_text(request.args.get("date_to"))
    if not valid_history_dates(date_from, date_to):
        return jsonify({"error": "Période de dates invalide."}), 400
    result = dashboard.__wrapped__(user).get_json()
    references = result["references"]
    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)

    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    background = slide.background.fill
    background.solid()
    background.fore_color.rgb = RGBColor(248, 250, 252)

    title = slide.shapes.add_textbox(Inches(0.7), Inches(0.45), Inches(12), Inches(0.55))
    title_frame = title.text_frame
    title_frame.text = "Rapport stock découpe"
    title_frame.paragraphs[0].font.bold = True
    title_frame.paragraphs[0].font.size = Pt(26)
    title_frame.paragraphs[0].font.color.rgb = RGBColor(21, 83, 45)

    subtitle = slide.shapes.add_textbox(Inches(0.7), Inches(1.0), Inches(12), Inches(0.35))
    subtitle_frame = subtitle.text_frame
    subtitle_frame.text = f"Mis à jour le {datetime.now().strftime('%d/%m/%Y à %H:%M')}"
    if date_from or date_to:
        subtitle_frame.text += f" · Entrées du {date_from or 'début'} au {date_to or 'jour courant'}"
    subtitle_frame.paragraphs[0].font.size = Pt(11)
    subtitle_frame.paragraphs[0].font.color.rgb = RGBColor(100, 116, 139)

    kpis = [
        ("Pièces en stock", result["kpis"]["pieces"]),
        ("Box en stock", result["kpis"]["boxes"]),
        ("Références critiques", result["kpis"]["criticalReferences"]),
        ("Mouvements aujourd'hui", f'{result["kpis"]["entriesToday"]} / {result["kpis"]["exitsToday"]}'),
    ]
    for index, (label, value) in enumerate(kpis):
        left = Inches(0.7 + index * 3.08)
        box = slide.shapes.add_textbox(left, Inches(1.55), Inches(2.75), Inches(1.05))
        box.fill.solid()
        box.fill.fore_color.rgb = RGBColor(255, 255, 255)
        box.line.color.rgb = RGBColor(220, 228, 237)
        frame = box.text_frame
        frame.margin_left = Inches(0.18)
        frame.margin_top = Inches(0.15)
        paragraph = frame.paragraphs[0]
        paragraph.text = str(value)
        paragraph.font.bold = True
        paragraph.font.size = Pt(24)
        paragraph.font.color.rgb = RGBColor(21, 128, 61)
        paragraph = frame.add_paragraph()
        paragraph.text = label
        paragraph.font.size = Pt(11)
        paragraph.font.color.rgb = RGBColor(71, 85, 105)

    status_counts = {
        "Normal": sum(row["status"] == "NORMAL" for row in references),
        "Alerte": sum(row["status"] == "ALERTE" for row in references),
        "Critique": sum(row["status"] == "CRITIQUE" for row in references),
    }
    status_data = ChartData()
    status_data.categories = list(status_counts)
    status_data.add_series("Références", list(status_counts.values()))
    status_chart = slide.shapes.add_chart(
        XL_CHART_TYPE.DOUGHNUT, Inches(0.7), Inches(3.0), Inches(4.0), Inches(3.7), status_data
    ).chart
    status_chart.has_legend = True
    status_chart.legend.position = XL_LEGEND_POSITION.BOTTOM

    top_stock = sorted(references, key=lambda row: row["stockPieces"], reverse=True)[:8]
    stock_data = ChartData()
    stock_data.categories = [row["reference"] for row in top_stock]
    stock_data.add_series("Pièces", [row["stockPieces"] for row in top_stock])
    stock_chart = slide.shapes.add_chart(
        XL_CHART_TYPE.BAR_CLUSTERED, Inches(4.95), Inches(3.0), Inches(7.7), Inches(3.7), stock_data
    ).chart
    stock_chart.has_legend = False
    stock_chart.value_axis.has_major_gridlines = True
    stock_chart.category_axis.reverse_order = True

    detail_slide = presentation.slides.add_slide(presentation.slide_layouts[5])
    detail_slide.shapes.title.text = "Références à surveiller"
    table_rows = [row for row in references if row["status"] != "NORMAL"][:12]
    if table_rows:
        table = detail_slide.shapes.add_table(
            len(table_rows) + 1, 6, Inches(0.55), Inches(1.35), Inches(12.2), Inches(5.5)
        ).table
        widths = [1.35, 2.0, 2.0, 2.3, 1.6, 2.0]
        for column, width in zip(table.columns, widths):
            column.width = Inches(width)
        headers = ["État", "Projet", "Coiffe", "Référence", "Pièces", "Seuil"]
        for column, header in enumerate(headers):
            table.cell(0, column).text = header
        for row_index, row in enumerate(table_rows, 1):
            values = [
                row["status"], row["project"], row["coiffe"], row["reference"],
                str(row["stockPieces"]), f'{row["thresholdCritical"]} / {row["thresholdAlert"]}',
            ]
            for column, value in enumerate(values):
                table.cell(row_index, column).text = str(value)
        for row_index in range(len(table.rows)):
            for cell in table.rows[row_index].cells:
                for paragraph in cell.text_frame.paragraphs:
                    paragraph.font.size = Pt(11)
                    if row_index == 0:
                        paragraph.font.bold = True
                        paragraph.font.color.rgb = RGBColor(255, 255, 255)
                        cell.fill.solid()
                        cell.fill.fore_color.rgb = RGBColor(21, 128, 61)
    else:
        empty = detail_slide.shapes.add_textbox(Inches(1), Inches(3), Inches(11), Inches(1))
        empty.text_frame.text = "Aucune référence en alerte ou critique."
        empty.text_frame.paragraphs[0].alignment = PP_ALIGN.CENTER
        empty.text_frame.paragraphs[0].font.size = Pt(24)

    output = io.BytesIO()
    presentation.save(output)
    output.seek(0)
    return send_file(
        output,
        mimetype="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        as_attachment=True,
        download_name=f"rapport-stock-{datetime.now().strftime('%Y%m%d-%H%M')}.pptx",
    )


@app.get("/api/admin/users")
@require_admin
def list_users(user):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, nom_complet, matricule, role FROM utilisateurs ORDER BY nom_complet"
            )
            return jsonify(cur.fetchall())


@app.get("/api/admin/users/<int:target_id>/barcode.pdf")
@require_admin
def user_barcode_pdf(user, target_id):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, nom_complet, matricule, role FROM utilisateurs WHERE id = %s",
                (target_id,),
            )
            target = cur.fetchone()
    if not target:
        return jsonify({"error": "Utilisateur introuvable"}), 404
    if target["role"] not in ("Operateur_Coupe", "Magasinier"):
        return jsonify({"error": "Code-barres réservé aux rôles opérateur et magasinier"}), 403

    output = io.BytesIO()
    pdf = canvas.Canvas(output, pagesize=(100 * mm, 60 * mm))
    pdf.setFillColor(HexColor("#ffffff"))
    pdf.setFont("Helvetica-Bold", 10)
    pdf.drawCentredString(50 * mm, 53 * mm, "CODE-BARRES - ACCES ATELIER")
    pdf.setFillColor(HexColor("#1e293b"))
    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawCentredString(50 * mm, 46 * mm, str(target["nom_complet"]))
    barcode = code128.Code128(
        str(target["matricule"]),
        barWidth=0.45 * mm,
        barHeight=22 * mm,
    )
    barcode.drawOn(pdf, (100 * mm - barcode.width) / 2, 15 * mm)
    pdf.setFont("Helvetica-Bold", 13)
    pdf.drawCentredString(50 * mm, 8 * mm, str(target["matricule"]))
    pdf.save()
    output.seek(0)
    return send_file(
        output,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"code-barres-{target['matricule']}.pdf",
    )


@app.post("/api/admin/users")
@require_admin
def create_user(user):
    data = request.get_json(silent=True) or {}
    nom = clean_text(data.get("nom"))
    matricule = clean_text(data.get("matricule")).upper()
    role = clean_text(data.get("role"))
    password = clean_text(data.get("password"))
    if not nom or not matricule:
        return jsonify({"error": "Nom et matricule requis"}), 400
    if role not in ("Operateur_Coupe", "Magasinier", "Administrateur"):
        return jsonify({"error": "Rôle invalide"}), 400
    if role == "Administrateur" and len(password) < 6:
        return jsonify({"error": "Mot de passe administrateur requis (6 caractères minimum)"}), 400
    if role in ("Operateur_Coupe", "Magasinier"):
        password = secrets.token_urlsafe(32)
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO utilisateurs (nom_complet, matricule, password_hash, role)
                    VALUES (%s, %s, %s, %s)
                    RETURNING id, nom_complet, matricule, role
                    """,
                    (nom, matricule, hash_password(password), role),
                )
                created = cur.fetchone()
        return jsonify(created), 201
    except psycopg.errors.UniqueViolation:
        return jsonify({"error": "Ce matricule existe déjà"}), 409


@app.put("/api/admin/users/<int:target_id>")
@require_admin
def update_user(user, target_id):
    data = request.get_json(silent=True) or {}
    nom = clean_text(data.get("nom"))
    role = clean_text(data.get("role"))
    if role not in ("Operateur_Coupe", "Magasinier", "Administrateur"):
        return jsonify({"error": "Rôle invalide"}), 400
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, role FROM utilisateurs WHERE id = %s FOR UPDATE",
                (target_id,),
            )
            target = cur.fetchone()
            if not target:
                return jsonify({"error": "Utilisateur introuvable"}), 404
            if target["role"] == "Administrateur" and role != "Administrateur":
                cur.execute(
                    "SELECT COUNT(*) AS count FROM utilisateurs WHERE role = 'Administrateur'"
                )
                if cur.fetchone()["count"] <= 1:
                    return jsonify({"error": "Impossible de rétrograder le dernier administrateur"}), 400
            if nom:
                cur.execute(
                    "UPDATE utilisateurs SET nom_complet = %s, role = %s WHERE id = %s",
                    (nom, role, target_id),
                )
            else:
                cur.execute(
                    "UPDATE utilisateurs SET role = %s WHERE id = %s",
                    (role, target_id),
                )
            if role in ("Operateur_Coupe", "Magasinier"):
                cur.execute(
                    "UPDATE utilisateurs SET password_hash = %s WHERE id = %s",
                    (hash_password(secrets.token_urlsafe(32)), target_id),
                )
    return jsonify({"status": "ok"})


@app.post("/api/admin/users/<int:target_id>/password")
@require_admin
def reset_user_password(user, target_id):
    data = request.get_json(silent=True) or {}
    password = clean_text(data.get("password"))
    if not password or len(password) < 6:
        return jsonify({"error": "Mot de passe requis (6 caractères minimum)"}), 400
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT role FROM utilisateurs WHERE id = %s", (target_id,))
            target = cur.fetchone()
            if not target:
                return jsonify({"error": "Utilisateur introuvable"}), 404
            if target["role"] in ("Operateur_Coupe", "Magasinier"):
                return jsonify({"error": "Les comptes opérateur et magasinier utilisent uniquement le code-barres"}), 403
            cur.execute(
                "UPDATE utilisateurs SET password_hash = %s WHERE id = %s RETURNING id",
                (hash_password(password), target_id),
            )
            if not cur.fetchone():
                return jsonify({"error": "Utilisateur introuvable"}), 404
    return jsonify({"status": "ok"})


@app.delete("/api/admin/users/<int:target_id>")
@require_admin
def delete_user(user, target_id):
    if target_id == user["id"]:
        return jsonify({"error": "Impossible de supprimer votre propre compte"}), 400
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, role FROM utilisateurs WHERE id = %s FOR UPDATE",
                (target_id,),
            )
            target = cur.fetchone()
            if not target:
                return jsonify({"error": "Utilisateur introuvable"}), 404
            if target["role"] == "Administrateur":
                cur.execute(
                    "SELECT COUNT(*) AS count FROM utilisateurs WHERE role = 'Administrateur'"
                )
                if cur.fetchone()["count"] <= 1:
                    return jsonify({"error": "Impossible de supprimer le dernier administrateur"}), 400
            cur.execute("DELETE FROM utilisateurs WHERE id = %s", (target_id,))
    return jsonify({"status": "ok"})


@app.get("/api/admin/labels/status-template.xlsx")
@require_admin
def status_template(user):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT e.id_unique,
                       COALESCE(e.etat_traitement, 'EN_COURS') AS statut,
                       COALESCE(e.description_statut, '') AS description
                FROM etiquettes_unites e
                WHERE e.id_unique IS NOT NULL
                ORDER BY e.id DESC
                """
            )
            labels = cur.fetchall()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Statuts"
    sheet.append(["id_unique", "statut", "description"])
    for label in labels:
        sheet.append([
            label["id_unique"],
            label["statut"],
            label["description"] or "",
        ])
    sheet.freeze_panes = "A2"
    sheet.column_dimensions["A"].width = 24
    sheet.column_dimensions["B"].width = 16
    sheet.column_dimensions["C"].width = 50

    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return send_file(
        output,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name="modele-import-statuts.xlsx",
    )


@app.post("/api/admin/labels/status-import")
@require_admin
def import_statuses(user):
    if "file" not in request.files:
        return jsonify({"error": "Fichier Excel requis"}), 400
    file = request.files["file"]
    try:
        workbook = load_workbook(file, data_only=True)
        sheet = workbook.active
        rows = list(sheet.iter_rows(values_only=True))
    except Exception:
        return jsonify({"error": "Fichier Excel invalide"}), 400
    if not rows:
        return jsonify({"error": "Fichier vide"}), 400

    headers = [clean_text(value).lower().replace(" ", "_") for value in rows[0]]
    if "id_unique" not in headers or "statut" not in headers:
        if "status" in headers:
            headers = ["statut" if header == "status" else header for header in headers]
        else:
            return jsonify({"error": "Colonnes requises : id_unique, statut"}), 400

    status_labels = {
        "COMPLET": "Complet",
        "INCOMPLET": "Incomplet",
        "EN_COURS": "En cours de traitement",
    }
    updated = 0
    not_found = []
    rejected = []
    with get_connection() as conn:
        with conn.cursor() as cur:
            for values in rows[1:]:
                row = {}
                for index, header in enumerate(headers):
                    if header and header not in row:
                        row[header] = values[index] if index < len(values) else None
                id_unique = clean_text(row.get("id_unique")).upper()
                status_value = clean_text(row.get("statut")).upper().replace("-", "_").replace(" ", "_")
                if status_value in ("COMPLET", "COMPLETE", "DONE"):
                    status = "COMPLET"
                elif status_value in ("INCOMPLET", "INCOMPLETE"):
                    status = "INCOMPLET"
                elif status_value in ("EN_COURS", "ENCOURS", "IN_PROGRESS", "EN_COUR"):
                    status = "EN_COURS"
                else:
                    continue
                if not id_unique:
                    continue
                description = clean_text(row.get("description"))

                cur.execute(
                    """
                    SELECT id, etat_traitement, emplacement, statut
                    FROM etiquettes_unites
                    WHERE id_unique = %s
                    FOR UPDATE
                    """,
                    (id_unique,),
                )
                label = cur.fetchone()
                if not label:
                    not_found.append(id_unique)
                    continue

                if label["statut"] == "EN_STOCK" and label["emplacement"]:
                    location_error = validate_stock_location_status(
                        cur, label["emplacement"], status, label["id"]
                    )
                    if location_error:
                        rejected.append({"id_unique": id_unique, "error": location_error})
                        continue

                cur.execute(
                    """
                    UPDATE etiquettes_unites
                    SET etat_traitement = %s,
                        description_statut = %s
                    WHERE id = %s
                    """,
                    (status, description, label["id"]),
                )
                cur.execute(
                    """
                    INSERT INTO mouvements_logs
                        (etiquette_id, id_unique, type_action, message, operateur)
                    VALUES (%s, %s, 'CHANGEMENT_STATUT', %s, %s)
                    """,
                    (
                        label["id"],
                        id_unique,
                        f"Statut importé depuis Excel : {status_labels[status]}"
                        + (f" — {description}" if description else ""),
                        user["nom_complet"],
                    ),
                )
                updated += 1

    return jsonify({
        "status": "ok",
        "updated": updated,
        "notFound": not_found,
        "rejected": rejected,
        "received": max(0, len(rows) - 1),
    })


@app.put("/api/labels/<id_unique>/processing-status")
@require_auth
def update_processing_status(user, id_unique):
    data = request.get_json(silent=True) or {}
    status = clean_text(data.get("status")).upper()
    description = clean_text(data.get("description"))
    requested_location = clean_text(data.get("location"))
    location = normalize_stock_location(requested_location) if requested_location else None
    if requested_location and not location:
        return jsonify({"error": STOCK_LOCATION_FORMAT_ERROR}), 400
    labels = {
        "COMPLET": "Complet",
        "INCOMPLET": "Incomplet",
        "EN_COURS": "En cours de traitement",
    }
    if status not in labels:
        return jsonify({"error": "Statut de traitement invalide"}), 400

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT e.id, e.etat_traitement, e.emplacement, e.statut, e.emplacement_bloque
                FROM etiquettes_unites e
                WHERE e.id_unique = %s
                FOR UPDATE
                """,
                (id_unique,),
            )
            label = cur.fetchone()
            if not label:
                return jsonify({"error": "Étiquette introuvable"}), 404

            if location and label["statut"] != "EN_STOCK":
                return jsonify({"error": "Seul un chariot en stock peut changer d'emplacement."}), 409
            if location and label["emplacement_bloque"]:
                return jsonify({"error": "L'emplacement actuel est bloqué."}), 409
            effective_location = location or label["emplacement"]
            if label["statut"] == "EN_STOCK" and effective_location:
                location_error = validate_stock_location_status(
                    cur, effective_location, status, label["id"]
                )
                if location_error:
                    return jsonify({"error": location_error}), 409
                if location and stock_location_is_blocked(cur, location):
                    return blocked_stock_location(location)

            cur.execute(
                """
                UPDATE etiquettes_unites
                SET etat_traitement = %s,
                    description_statut = %s,
                    emplacement = %s
                WHERE id = %s
                """,
                (status, description, effective_location, label["id"]),
            )
            message = f"Statut modifié : {labels[status]}"
            if description:
                message += f" — {description}"
            if location and location != label["emplacement"]:
                message += f" - Emplacement : {label['emplacement'] or 'non renseigné'} vers {location}"
            cur.execute(
                """
                INSERT INTO mouvements_logs
                    (etiquette_id, id_unique, type_action, message, operateur)
                VALUES (%s, %s, 'CHANGEMENT_STATUT', %s, %s)
                """,
                (label["id"], id_unique, message, user["nom_complet"]),
            )
    return jsonify({
        "status": "ok",
        "processingStatus": status,
        "processingStatusLabel": labels[status],
        "statusDescription": description,
        "location": effective_location,
    })


@app.post("/api/admin/stock-adjustments")
@require_admin
def stock_adjustment(user):
    data = request.get_json(silent=True) or {}
    unique_id = clean_text(data.get("code"))
    status = clean_text(data.get("status")).upper()
    reason = clean_text(data.get("reason"))
    if not unique_id or not reason:
        return jsonify({"error": "Code et motif requis"}), 400
    if status not in ("IMPRIMEE", "EN_STOCK", "SORTIE"):
        return jsonify({"error": "Statut invalide"}), 400

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id FROM etiquettes_unites WHERE id_unique = %s FOR UPDATE",
                (unique_id,),
            )
            label = cur.fetchone()
            if not label:
                return jsonify({"error": "Étiquette inconnue"}), 404
            now = utc_now()
            cur.execute(
                """
                UPDATE etiquettes_unites
                SET statut = %s,
                    date_entree = CASE WHEN %s = 'EN_STOCK' THEN COALESCE(date_entree, %s) ELSE date_entree END,
                    date_sortie = CASE WHEN %s = 'SORTIE' THEN COALESCE(date_sortie, %s) ELSE date_sortie END,
                    emplacement = CASE WHEN %s = 'EN_STOCK' THEN emplacement ELSE NULL END
                WHERE id = %s
                """,
                (status, status, now, status, now, status, label["id"]),
            )
            cur.execute(
                """
                INSERT INTO mouvements_logs
                    (etiquette_id, id_unique, type_action, message, operateur)
                VALUES (%s, %s, 'AJUSTEMENT_STOCK', %s, %s)
                """,
                (label["id"], unique_id, reason, user["nom_complet"]),
            )
    return jsonify({"status": "ok"})


@app.patch("/api/admin/labels/<id_unique>/cart")
@require_admin
def assign_label_cart(user, id_unique):
    data = request.get_json(silent=True) or {}
    chariot = data.get("chariot")
    if not re.fullmatch(r"[0-9]{1,18}", str(chariot)):
        return jsonify({"error": "Saisissez un numéro de chariot de 1 à 18 chiffres."}), 400

    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE etiquettes_unites
                SET numero_chariot = %s
                WHERE id_unique = %s AND statut = 'EN_STOCK' AND numero_chariot IS NULL
                RETURNING id, numero_chariot::text
                """,
                (chariot, id_unique),
            )
            label = cur.fetchone()
            if not label:
                return jsonify({"error": "L’étiquette a changé. Rouvrez le détail du stock."}), 409
            cur.execute(
                """
                INSERT INTO mouvements_logs
                    (etiquette_id, id_unique, type_action, message, operateur)
                VALUES (%s, %s, 'MODIFICATION_CHARIOT', %s, %s)
                """,
                (label["id"], id_unique, f"Chariot n° {label['numero_chariot']} renseigné", user["nom_complet"]),
            )
    return jsonify({"numero_chariot": label["numero_chariot"]})


@app.patch("/api/admin/labels/<id_unique>/location")
@require_admin
def assign_label_location(user, id_unique):
    data = request.get_json(silent=True) or {}
    location = normalize_stock_location(data.get("emplacement"))
    if not location:
        return jsonify({"error": STOCK_LOCATION_FORMAT_ERROR}), 400

    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT etat_traitement FROM etiquettes_unites WHERE id_unique = %s AND statut = 'EN_STOCK' AND emplacement IS NULL FOR UPDATE",
            (id_unique,),
        )
        current_label = cur.fetchone()
        if not current_label:
            return jsonify({"error": "L’étiquette a changé. Rouvrez le détail du stock."}), 409
        location_error = validate_stock_location_status(cur, location, current_label["etat_traitement"])
        if location_error:
            return jsonify({"error": location_error}), 409
        if stock_location_is_blocked(cur, location):
            return blocked_stock_location(location)
        cur.execute(
                """
                UPDATE etiquettes_unites SET emplacement = %s
                WHERE id_unique = %s AND statut = 'EN_STOCK' AND emplacement IS NULL
                RETURNING id
                """,
                (location, id_unique),
            )
        label = cur.fetchone()
        if not label:
            return jsonify({"error": "L’étiquette a changé. Rouvrez le détail du stock."}), 409
        cur.execute(
                """
                INSERT INTO mouvements_logs
                    (etiquette_id, id_unique, type_action, message, operateur)
                VALUES (%s, %s, 'MODIFICATION_EMPLACEMENT', %s, %s)
                """,
                (label["id"], id_unique, f"Emplacement {location} renseigné", user["nom_complet"]),
        )
    return jsonify({"emplacement": location})


@app.patch("/api/admin/labels/<id_unique>/location-block")
@require_admin
def set_label_location_block(user, id_unique):
    data = request.get_json(silent=True) or {}
    blocked = data.get("blocked")
    if not isinstance(blocked, bool):
        return jsonify({"error": "Indiquez si l’emplacement doit être bloqué."}), 400

    with get_connection() as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT id, emplacement FROM etiquettes_unites
            WHERE id_unique = %s AND statut = 'EN_STOCK' AND emplacement IS NOT NULL
            FOR UPDATE
            """,
            (id_unique,),
        )
        label = cur.fetchone()
        if not label:
            return jsonify({"error": "L’emplacement n’est plus occupé. Actualisez la page."}), 409
        location = normalize_stock_location(label["emplacement"])
        factory, _, place = location.split("-", 2)
        cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"{factory}-{place}",))
        cur.execute(
            """
            UPDATE etiquettes_unites SET emplacement_bloque = %s
            WHERE statut = 'EN_STOCK' AND UPPER(BTRIM(emplacement)) ~ %s
            """,
            (blocked, f"^{factory}-[CI]-{place[0]}0*{place[1:]}$"),
        )
        action = "BLOCAGE_EMPLACEMENT" if blocked else "DEBLOCAGE_EMPLACEMENT"
        message = f"Emplacement {label['emplacement']} {'bloqué' if blocked else 'débloqué'}"
        cur.execute(
            """
            INSERT INTO mouvements_logs (etiquette_id, id_unique, type_action, message, operateur)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (label["id"], id_unique, action, message, user["nom_complet"]),
        )
    return jsonify({"emplacement": label["emplacement"], "blocked": blocked, "message": message})


@app.get("/api/admin/logins")
@require_admin
def admin_logins(user):
    limit = request.args.get("limit", "200")
    search = clean_text(request.args.get("search")).lower()
    try:
        limit = min(max(int(limit), 1), 500)
    except (TypeError, ValueError):
        limit = 200
    with get_connection() as conn:
        with conn.cursor() as cur:
            sql = """
                SELECT id, matricule, nom_complet, role, ip, succes, date_heure
                FROM connexions_logs
            """
            params = []
            if search:
                sql += """
                    WHERE POSITION(%s IN LOWER(COALESCE(matricule, ''))) > 0
                       OR POSITION(%s IN LOWER(COALESCE(nom_complet, ''))) > 0
                       OR POSITION(%s IN LOWER(COALESCE(role, ''))) > 0
                       OR POSITION(%s IN LOWER(COALESCE(ip, ''))) > 0
                """
                params.extend([search] * 4)
            sql += " ORDER BY date_heure DESC LIMIT %s"
            params.append(limit)
            cur.execute(sql, tuple(params))
            return jsonify(cur.fetchall())


@app.get("/api/admin/audit")
@require_admin
def admin_audit(user):
    limit = request.args.get("limit", "200")
    search = clean_text(request.args.get("search")).lower()
    try:
        limit = min(max(int(limit), 1), 500)
    except (TypeError, ValueError):
        limit = 200
    with get_connection() as conn:
        with conn.cursor() as cur:
            sql = """
                SELECT m.id, m.id_unique, m.type_action, m.message,
                       m.date_heure, m.operateur,
                       e.quantite,
                       a.projet,
                       a.reference,
                       a.coiffe
                FROM mouvements_logs m
                LEFT JOIN etiquettes_unites e ON e.id = m.etiquette_id
                LEFT JOIN articles_referentiel a ON a.id = e.article_id
            """
            params = []
            if search:
                sql += """
                    WHERE POSITION(%s IN LOWER(COALESCE(m.operateur, ''))) > 0
                       OR POSITION(%s IN LOWER(COALESCE(m.id_unique, ''))) > 0
                       OR POSITION(%s IN LOWER(COALESCE(m.type_action, ''))) > 0
                       OR POSITION(%s IN LOWER(COALESCE(m.message, ''))) > 0
                       OR POSITION(%s IN LOWER(COALESCE(a.projet, ''))) > 0
                       OR POSITION(%s IN LOWER(COALESCE(a.reference, ''))) > 0
                       OR POSITION(%s IN LOWER(COALESCE(a.coiffe, ''))) > 0
                """
                params.extend([search] * 7)
            sql += " ORDER BY m.date_heure DESC LIMIT %s"
            params.append(limit)
            cur.execute(sql, tuple(params))
            return jsonify(cur.fetchall())


@app.post("/api/admin/referentiel/import")
@require_admin
def import_referentiel(user):
    if "file" not in request.files:
        return jsonify({"error": "Fichier Excel requis"}), 400
    file = request.files["file"]
    try:
        workbook = load_workbook(file, data_only=True)
        sheet = workbook.active
        rows = list(sheet.iter_rows(values_only=True))
    except Exception:
        return jsonify({"error": "Fichier Excel invalide"}), 400
    if not rows:
        return jsonify({"error": "Fichier vide"}), 400

    headers = [clean_text(value).lower() for value in rows[0]]
    required = ["projet", "version", "coiffe", "reference", "conditionnement_std"]
    if not all(header in headers for header in required):
        return jsonify({"error": "Colonnes requises : projet, version, coiffe, reference, conditionnement_std"}), 400

    imported = 0
    labels_generated = 0
    with get_connection() as conn:
        with conn.cursor() as cur:
            for values in rows[1:]:
                row = {}
                for index, header in enumerate(headers):
                    if header and header not in row:
                        row[header] = values[index] if index < len(values) else None
                projet = clean_text(row.get("projet"))
                version = clean_text(row.get("version"))
                coiffe = clean_text(row.get("coiffe"))
                reference = clean_text(row.get("reference"))
                designation = clean_text(row.get("designation"))
                if not projet or not version or not coiffe or not reference:
                    continue
                try:
                    cstd = int(row.get("conditionnement_std"))
                    seuil_critique = int(row.get("seuil_critique") or 0)
                    seuil_alerte = int(row.get("seuil_alerte") or 0)
                except (TypeError, ValueError):
                    continue
                if cstd < 1:
                    continue
                ligne = coiffe[:2]
                cur.execute(
                    """
                    INSERT INTO articles_referentiel
                        (projet, version, coiffe, ligne, reference, designation,
                         conditionnement_std, seuil_critique, seuil_alerte)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (projet, version, coiffe, reference)
                    DO UPDATE SET
                        ligne = EXCLUDED.ligne,
                        designation = EXCLUDED.designation,
                        conditionnement_std = EXCLUDED.conditionnement_std,
                        seuil_critique = EXCLUDED.seuil_critique,
                        seuil_alerte = EXCLUDED.seuil_alerte
                    RETURNING id, conditionnement_std
                    """,
                    (projet, version, coiffe, ligne, reference, designation, cstd, seuil_critique, seuil_alerte),
                )
                article_row = cur.fetchone()
                imported += 1
                if not article_row:
                    continue

                try:
                    quantity = int(row.get("quantite_a_generer") or row.get("quantite") or 0)
                except (TypeError, ValueError):
                    quantity = 0
                if quantity < 1:
                    continue

                status_value = clean_text(
                    row.get("etat_traitement")
                    or row.get("statut_traitement")
                    or row.get("statut")
                ).upper().replace("-", "_").replace(" ", "_")
                if status_value in ("COMPLET", "COMPLETE"):
                    processing_status = "COMPLET"
                elif status_value in ("INCOMPLET", "INCOMPLETE"):
                    processing_status = "INCOMPLET"
                else:
                    processing_status = "EN_COURS"

                format_value = normalize_page_format(row.get("format_impression"))
                status_description = clean_text(row.get("description_statut"))
                cstd = int(article_row["conditionnement_std"])
                complete = quantity // cstd
                remainder = quantity % cstd
                label_quantities = [cstd] * complete
                if remainder:
                    label_quantities.append(remainder)

                for label_quantity in label_quantities:
                    unique_id = f"TC-{uuid4().hex[:12].upper()}"
                    cur.execute(
                        """
                        INSERT INTO etiquettes_unites
                            (id_unique, article_id, quantite, format_impression,
                             statut, etat_traitement, description_statut,
                             operateur_impression)
                        VALUES (%s, %s, %s, %s, 'IMPRIMEE', %s, %s, %s)
                        RETURNING id, id_unique
                        """,
                        (
                            unique_id,
                            article_row["id"],
                            label_quantity,
                            format_value,
                            processing_status,
                            status_description,
                            user["nom_complet"],
                        ),
                    )
                    label_row = cur.fetchone()
                    cur.execute(
                        """
                        INSERT INTO mouvements_logs
                            (etiquette_id, id_unique, type_action, message, operateur)
                        VALUES (%s, %s, 'IMPRESSION_IMPORT_EXCEL', %s, %s)
                        """,
                        (
                            label_row["id"],
                            unique_id,
                            f"Étiquette générée automatiquement depuis Excel — quantité {label_quantity}",
                            user["nom_complet"],
                        ),
                    )
                    labels_generated += 1
    return jsonify({
        "imported": imported,
        "labelsGenerated": labels_generated,
    })


def get_referentiel_rows():
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, projet, version, coiffe, reference, designation,
                       conditionnement_std, seuil_critique, seuil_alerte
                FROM articles_referentiel
                ORDER BY projet, version, coiffe, reference
                """
            )
            return cur.fetchall()


def reference_barcode(reference, width, height):
    if not reference or not all(" " <= char <= "~" for char in reference):
        return None
    return createBarcodeDrawing(
        "Code128", value=reference, width=width, height=height, quiet=True, humanReadable=False
    )


@app.get("/api/admin/referentiel/export.pdf")
@require_admin
def export_referentiel_pdf(user):
    fields = (
        "projet", "version", "coiffe", "reference", "designation",
        "conditionnement_std", "seuil_critique", "seuil_alerte",
    )
    headers = [
        "Projet", "Version", "Coiffe", "Référence", "Désignation",
        "Cond. std", "Seuil crit.", "Seuil alerte", "Code-barres",
    ]
    body_style = ParagraphStyle("Referentiel", fontSize=8, leading=10)
    title_style = ParagraphStyle(
        "ReferentielTitre", fontName="Helvetica-Bold", fontSize=16, leading=20, spaceAfter=10
    )
    rows = get_referentiel_rows()
    rows_per_page = 5
    col_widths = [43, 54, 69, 79, 118, 43, 47, 52, 280]
    table_style = [
        ("BACKGROUND", (0, 0), (-1, 0), HexColor("#dcfce7")),
        ("ROWBACKGROUNDS", (0, 1), (-2, -1), [HexColor("#ffffff"), HexColor("#f8fafc")]),
        ("BACKGROUND", (-1, 1), (-1, -1), HexColor("#ffffff")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ALIGN", (-1, 1), (-1, -1), "CENTER"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.5, HexColor("#d5deea")),
    ]
    story = []
    for start in range(0, len(rows), rows_per_page):
        if start:
            story.append(PageBreak())
        story.append(Paragraph(f"Référentiel découpe ({len(rows)})", title_style))
        table_data = [[Paragraph(header, body_style) for header in headers]]
        for row in rows[start:start + rows_per_page]:
            cells = []
            for field, width in zip(fields, col_widths):
                value = row[field] if row[field] is not None else "—"
                text = Paragraph(escape(str(value)), body_style)
                cells.append(KeepInFrame(width - 12, 74, [text], mode="shrink"))
            barcode = reference_barcode(row["reference"], width=266, height=66)
            cells.append(barcode or Paragraph("Non encodable", body_style))
            table_data.append(cells)
        story.append(Table(
            table_data, colWidths=col_widths, rowHeights=[24] + [80] * (len(table_data) - 1),
            style=table_style,
        ))
    if not rows:
        story.append(Paragraph("Aucune référence configurée.", title_style))
    output = io.BytesIO()
    SimpleDocTemplate(
        output, pagesize=landscape(A4), title="Référentiel découpe",
        leftMargin=20, rightMargin=20, topMargin=24, bottomMargin=24,
    ).build(story)
    output.seek(0)
    return send_file(
        output, mimetype="application/pdf", as_attachment=True,
        download_name="referentiel-decoupe-codes-barres.pdf",
    )


@app.get("/api/admin/referentiel/export")
@require_admin
def export_referentiel(user):
    rows = get_referentiel_rows()

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Referentiel"
    sheet.append(
        [
            "projet",
            "version",
            "coiffe",
            "reference",
            "designation",
            "conditionnement_std",
            "seuil_critique",
            "seuil_alerte",
            "quantite_a_generer",
            "format_impression",
            "etat_traitement",
            "description_statut",
        ]
    )
    for row in rows:
        sheet.append(
            [
                row["projet"],
                row["version"],
                row["coiffe"],
                row["reference"],
                row["designation"],
                row["conditionnement_std"],
                row["seuil_critique"],
                row["seuil_alerte"],
                "",
                "A5_PAYSAGE",
                "EN_COURS",
                "",
            ]
        )
    output = io.BytesIO()
    workbook.save(output)
    output.seek(0)
    return send_file(
        output,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name="referentiel-decoupe.xlsx",
    )


@app.get("/api/admin/referentiel")
@require_admin
def list_referentiel(user):
    rows = get_referentiel_rows()
    if request.args.get("codes_barres") == "1":
        for row in rows:
            barcode = reference_barcode(row["reference"], width=180, height=34)
            row["code_barres_svg"] = (
                b64encode(barcode.asString("svg").encode("utf-8")).decode("ascii") if barcode else None
            )
    return jsonify(rows)


@app.put("/api/admin/referentiel/<int:article_id>")
@require_admin
def update_referentiel(user, article_id):
    data = request.get_json(silent=True) or {}
    project = clean_text(data.get("projet"))
    version = clean_text(data.get("version"))
    coiffe = clean_text(data.get("coiffe"))
    reference = clean_text(data.get("reference"))
    designation = clean_text(data.get("designation"))
    try:
        cstd = int(data.get("conditionnement_std"))
        critical = int(data.get("seuil_critique"))
        warning = int(data.get("seuil_alerte"))
    except (TypeError, ValueError):
        return jsonify({"error": "Valeurs numériques invalides"}), 400
    if not all((project, version, coiffe, reference)):
        return jsonify({"error": "Projet, version, coiffe et référence sont obligatoires"}), 400
    if cstd < 1 or critical < 0 or warning < 0 or critical > warning:
        return jsonify({"error": "Seuils invalides : critique ≤ alerte et conditionnement > 0"}), 400
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE articles_referentiel
                    SET projet = %s, version = %s, coiffe = %s, ligne = %s,
                        reference = %s, designation = %s, conditionnement_std = %s,
                        seuil_critique = %s, seuil_alerte = %s
                    WHERE id = %s
                    RETURNING *
                    """,
                    (project, version, coiffe, coiffe[:2], reference, designation, cstd, critical, warning, article_id),
                )
                row = cur.fetchone()
                if not row:
                    return jsonify({"error": "Référence inconnue"}), 404
                return jsonify(row)
    except psycopg.errors.UniqueViolation:
        return jsonify({"error": "Cette combinaison projet/version/coiffe/référence existe déjà"}), 409


@app.delete("/api/admin/referentiel/<int:article_id>")
@require_admin
def delete_referentiel(user, article_id):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS count FROM etiquettes_unites WHERE article_id = %s",
                (article_id,),
            )
            if cur.fetchone()["count"]:
                return jsonify({"error": "Suppression impossible : des étiquettes sont déjà liées à cette référence"}), 409
            cur.execute("DELETE FROM articles_referentiel WHERE id = %s RETURNING id", (article_id,))
            if not cur.fetchone():
                return jsonify({"error": "Référence inconnue"}), 404
    return jsonify({"status": "deleted"})


@app.post("/api/admin/referentiel/delete")
@require_admin
def delete_many_referentiel(user):
    data = request.get_json(silent=True) or {}
    ids = data.get("ids")
    if not isinstance(ids, list) or not ids:
        return jsonify({"error": "Sélectionnez au moins une référence"}), 400
    try:
        ids = [int(value) for value in ids]
    except (TypeError, ValueError):
        return jsonify({"error": "Sélection invalide"}), 400
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) AS count FROM etiquettes_unites WHERE article_id = ANY(%s)",
                (ids,),
            )
            if cur.fetchone()["count"]:
                return jsonify({"error": "Au moins une référence sélectionnée possède déjà des étiquettes"}), 409
            cur.execute("DELETE FROM articles_referentiel WHERE id = ANY(%s)", (ids,))
            deleted = cur.rowcount
    return jsonify({"deleted": deleted})


@app.get("/api/printer/status")
@require_auth
def printer_status(user):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT model, enabled, ip_address, port,
                       ip_address IS NOT NULL AS configured,
                       default_format, label_width_mm, label_height_mm,
                       magasinier_model, magasinier_ip_address, magasinier_port,
                       operateur_model, operateur_ip_address, operateur_port
                FROM printer_config WHERE id = 1
                """
            )
            row = cur.fetchone()
            if not row:
                return jsonify({"error": "Configuration imprimante indisponible"}), 503
            role_printer = get_role_printer(row, user["role"])
            printers = []
            for printer_id, role, name in (
                ("1", "Magasinier", "Imprimante 1 — Magasinier"),
                ("2", "Operateur_Coupe", "Imprimante 2 — Opérateur Coupe"),
            ):
                destination = get_role_printer(row, role)
                printers.append({
                    **destination,
                    "id": printer_id,
                    "name": name,
                    "enabled": bool(row["enabled"] and destination["ip_address"]),
                })
            return jsonify({
                "model": role_printer["model"],
                "enabled": bool(row["enabled"] and role_printer["ip_address"]),
                "ip_address": role_printer["ip_address"],
                "port": role_printer["port"],
                "configured": bool(role_printer["ip_address"]),
                "default_format": row["default_format"],
                "label_width_mm": row["label_width_mm"],
                "label_height_mm": row["label_height_mm"],
                "printers": printers,
            })


@app.get("/api/admin/printer")
@require_admin
def get_printer_config(user):
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT model, ip_address, port, default_format,
                       label_width_mm, label_height_mm, enabled, updated_at,
                       magasinier_model, magasinier_ip_address, magasinier_port,
                       operateur_model, operateur_ip_address, operateur_port
                FROM printer_config WHERE id = 1
                """
            )
            return jsonify(cur.fetchone())


@app.put("/api/admin/printer")
@require_admin
def save_printer_config(user):
    data = request.get_json(silent=True) or {}
    model = clean_text(data.get("model")) or "Kyocera 1060"
    page_format = normalize_page_format(data.get("format") or data.get("defaultFormat"))
    width_mm, height_mm = PAGE_FORMATS[page_format]
    supplied_width = data.get("labelWidthMm")
    supplied_height = data.get("labelHeightMm")
    if supplied_width is not None or supplied_height is not None:
        try:
            supplied_width = int(supplied_width)
            supplied_height = int(supplied_height)
        except (TypeError, ValueError):
            return jsonify({"error": "Dimensions d'étiquette invalides"}), 400
        if (supplied_width, supplied_height) != (width_mm, height_mm):
            return jsonify({"error": f"Le format configuré est {page_format} : {width_mm} × {height_mm} mm."}), 400
    supported_models = (
        "Kyocera 1060",
        "HP Color LaserJet Pro MFP 3303",
        "HP LaserJet Pro M404dn",
    )
    if model not in supported_models:
        return jsonify({"error": "Modèle d'imprimante non pris en charge"}), 400
    ip_address = clean_text(data.get("ipAddress"))
    try:
        ip_address = validate_printer_ip(ip_address) if ip_address else None
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    magasinier_model = clean_text(data.get("magasinierModel")) or "Kyocera 1060"
    operateur_model = clean_text(data.get("operateurModel")) or "HP LaserJet Pro M404dn"
    if magasinier_model not in supported_models or operateur_model not in supported_models:
        return jsonify({"error": "Modèle d'imprimante non pris en charge"}), 400
    magasinier_ip = clean_text(data.get("magasinierIpAddress")) or ip_address
    operateur_ip = clean_text(data.get("operateurIpAddress"))
    try:
        magasinier_ip = validate_printer_ip(magasinier_ip) if magasinier_ip else None
        operateur_ip = validate_printer_ip(operateur_ip) if operateur_ip else None
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    try:
        port = int(data.get("port") or 9100)
    except (TypeError, ValueError):
        return jsonify({"error": "Port invalide"}), 400
    if not 1 <= port <= 65535:
        return jsonify({"error": "Port invalide"}), 400
    try:
        magasinier_port = int(data.get("magasinierPort") or port)
        operateur_port = int(data.get("operateurPort") or port)
    except (TypeError, ValueError):
        return jsonify({"error": "Port rôle invalide"}), 400
    if not 1 <= magasinier_port <= 65535 or not 1 <= operateur_port <= 65535:
        return jsonify({"error": "Port rôle invalide"}), 400
    enabled = bool(data.get("enabled"))
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE printer_config
                SET model = %s, ip_address = %s, port = %s,
                    label_width_mm = %s, label_height_mm = %s,
                    magasinier_model = %s, magasinier_ip_address = %s, magasinier_port = %s,
                    operateur_model = %s, operateur_ip_address = %s, operateur_port = %s,
                    default_format = %s, enabled = %s, updated_at = NOW()
                WHERE id = 1
                RETURNING model, ip_address, port, default_format, label_width_mm, label_height_mm,
                          enabled, updated_at, magasinier_model, magasinier_ip_address, magasinier_port,
                          operateur_model, operateur_ip_address, operateur_port
                """,
                (
                    model,
                    ip_address,
                    port,
                    width_mm,
                    height_mm,
                    magasinier_model,
                    magasinier_ip,
                    magasinier_port,
                    operateur_model,
                    operateur_ip,
                    operateur_port,
                    page_format,
                    enabled,
                ),
            )
            config = cur.fetchone()
    return jsonify(config)


@app.post("/api/admin/printer/test")
@require_admin
def test_printer(user):
    data = request.get_json(silent=True) or {}
    role = clean_text(data.get("role"))
    model = clean_text(data.get("model")) or "Kyocera 1060"
    ip_address = clean_text(data.get("ipAddress"))
    try:
        ip_address = validate_printer_ip(ip_address)
        port = int(data.get("port") or 9100)
        if not 1 <= port <= 65535:
            raise ValueError("Port invalide")
        if port == 631:
            make_model, printer_info = probe_ipp_printer(ip_address, port)
            model_upper = model.upper()
            make_model_upper = make_model.upper()
            is_kyocera = "KYOCERA" in make_model_upper
            is_hp = "HP " in make_model_upper or "HEWLETT" in make_model_upper
            model_matches = (
                ("KYOCERA" in model_upper and is_kyocera)
                or ("HP" in model_upper and is_hp)
            )
            message = (
                f"Service IPP détecté : {make_model}"
                if model_matches
                else f"Attention : l'adresse IPP identifie « {make_model} », pas « {model} »."
            )
            if printer_info:
                message += f" — {printer_info}"
        else:
            try:
                with socket.create_connection((ip_address, port), timeout=3):
                    pass
            except (OSError, TimeoutError) as error:
                raise ConnectionError(f"JetDirect inaccessible sur {ip_address}:{port} : {error}")
            make_model = f"{model} / JetDirect"
            is_kyocera = "KYOCERA" in model.upper()
            message = f"{model} accessible sur {ip_address}:{port}. Le port 9100 accepte la connexion."
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except (OSError, TimeoutError, ConnectionError, http.client.HTTPException) as error:
        return jsonify({"error": f"Imprimante inaccessible : {error}"}), 503
    return jsonify({
        "status": "connected",
        "model": make_model,
        "modelMatches": model_matches if port == 631 else True,
        "message": message,
    })


@app.post("/api/admin/printer/print-test")
@require_admin
def print_test_label(user):
    data = request.get_json(silent=True) or {}
    role = clean_text(data.get("role"))
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT enabled, ip_address, port, model, default_format,
                       magasinier_model, magasinier_ip_address, magasinier_port,
                       operateur_model, operateur_ip_address, operateur_port
                FROM printer_config WHERE id = 1
                """
            )
            printer = cur.fetchone()
    role_printer = get_role_printer(printer or {}, role)
    page_format = normalize_page_format(printer.get("default_format", "A5_PAYSAGE") if printer else "A5_PAYSAGE")
    article = {
        "projet": f"TEST {page_format.replace('_', ' ')}",
        "reference": printer["model"].replace(" ", "-") if printer else "IMPRIMANTE",
        "coiffe": "TEST",
    }
    pdf = build_label_pdf(article, [1], ["TEST-IMPRIMANTE"], page_format)
    if printer and printer["enabled"] and role_printer["ip_address"]:
        try:
            print_mode = print_pdf_direct(
                pdf,
                role_printer["ip_address"],
                role_printer["port"],
                page_format,
            )
        except (ConnectionError, OSError, TimeoutError) as error:
            return jsonify({"error": str(error)}), 503
        message = (
            f"Page test PCL 5 envoyée à {role_printer['model']}"
            if print_mode == "PCL"
            else f"Page test PDF/PJL envoyée à {role_printer['model']} (mode secours)"
        )
        return jsonify({
            "status": "printed",
            "printer": role_printer["model"],
            "mode": print_mode,
            "message": message,
        })
    return send_file(
        io.BytesIO(pdf),
        mimetype="application/pdf",
        as_attachment=True,
        download_name="test-kyocera-a5.pdf",
    )


with app.app_context():
    init_db()
