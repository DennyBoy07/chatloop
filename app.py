"""ChatLoop — free, clean-room, MIT-licensed chat marketing automation.

Channels: Instagram, Facebook Messenger, WhatsApp, TikTok, Telegram,
SMS (Twilio BYOK), Email (SMTP BYOK). Every channel ships with an offline
simulator so the whole product works with zero live accounts.

Stack: Python 3.11+ / Flask 3 / SQLite. Single command: python app.py
"""

import json
import os
import secrets
import sqlite3
import string
from datetime import datetime, timedelta
from functools import wraps

from flask import (Flask, g, jsonify, redirect, render_template, request,
                   session, url_for, Response, send_from_directory)
from werkzeug.security import check_password_hash, generate_password_hash

from engine import Engine, handle_inbound, TRIGGER_TYPES, trigger_matches
from ai import AIEngine, detect_intent

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(APP_DIR, "chatloop.db")
VERSION = "1.0.0"

app = Flask(__name__)
app.secret_key = os.environ.get("CHATLOOP_SECRET", "chatloop-dev-secret-change-me")
app.config["JSON_SORT_KEYS"] = False

CHANNELS = ["instagram", "facebook", "whatsapp", "tiktok", "telegram", "sms", "email"]
CHANNEL_LABELS = {
    "instagram": "Instagram", "facebook": "Facebook Messenger",
    "whatsapp": "WhatsApp", "tiktok": "TikTok", "telegram": "Telegram",
    "sms": "SMS", "email": "Email",
}
ROLES = ["owner", "admin", "editor", "agent", "viewer"]


# ------------------------------------------------------------------ database
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(exc=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
        password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'agent',
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS folders (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS channels (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        type TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
        simulator INTEGER NOT NULL DEFAULT 1, credentials TEXT NOT NULL DEFAULT '{}',
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS flows (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        folder TEXT NOT NULL DEFAULT 'General', status TEXT NOT NULL DEFAULT 'draft',
        version INTEGER NOT NULL DEFAULT 1,
        created TEXT NOT NULL DEFAULT (datetime('now')),
        updated TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS flow_versions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, flow_id INTEGER NOT NULL,
        version INTEGER NOT NULL, snapshot TEXT NOT NULL,
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS flow_steps (
        id INTEGER PRIMARY KEY AUTOINCREMENT, flow_id INTEGER NOT NULL,
        kind TEXT NOT NULL, data TEXT NOT NULL DEFAULT '{}',
        x INTEGER NOT NULL DEFAULT 0, y INTEGER NOT NULL DEFAULT 0,
        sort_order INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS triggers (
        id INTEGER PRIMARY KEY AUTOINCREMENT, flow_id INTEGER NOT NULL,
        type TEXT NOT NULL, config TEXT NOT NULL DEFAULT '{}',
        enabled INTEGER NOT NULL DEFAULT 1);
    CREATE TABLE IF NOT EXISTS contacts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, first_name TEXT,
        email TEXT, phone TEXT, channel TEXT, external_id TEXT,
        fields TEXT NOT NULL DEFAULT '{}', tags TEXT NOT NULL DEFAULT '[]',
        country TEXT, created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS fields (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        scope TEXT NOT NULL, type TEXT NOT NULL DEFAULT 'text',
        value TEXT NOT NULL DEFAULT '');
    CREATE TABLE IF NOT EXISTS conversations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id INTEGER NOT NULL,
        channel TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open',
        assigned_to TEXT, labels TEXT NOT NULL DEFAULT '[]',
        paused INTEGER NOT NULL DEFAULT 0,
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id INTEGER NOT NULL,
        channel TEXT NOT NULL, direction TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'text',
        text TEXT, created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS broadcasts (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        channel TEXT NOT NULL, message TEXT NOT NULL, segment TEXT NOT NULL DEFAULT '{}',
        scheduled_at TEXT, status TEXT NOT NULL DEFAULT 'draft',
        sent_count INTEGER NOT NULL DEFAULT 0,
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS sequences (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'draft',
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS sequence_steps (
        id INTEGER PRIMARY KEY AUTOINCREMENT, sequence_id INTEGER NOT NULL,
        delay_hours REAL NOT NULL DEFAULT 24, message TEXT NOT NULL,
        sort_order INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS sequence_enrollments (
        id INTEGER PRIMARY KEY AUTOINCREMENT, sequence_id INTEGER NOT NULL,
        contact_id INTEGER NOT NULL, next_step INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'active', next_at TEXT,
        UNIQUE(sequence_id, contact_id));
    CREATE TABLE IF NOT EXISTS growth_tools (
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, name TEXT NOT NULL,
        target_flow_id INTEGER, code TEXT UNIQUE, url TEXT,
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS landing_pages (
        id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT UNIQUE NOT NULL,
        title TEXT NOT NULL, text TEXT NOT NULL DEFAULT '', flow_id INTEGER,
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS products (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        price REAL NOT NULL DEFAULT 0, image_url TEXT, url TEXT,
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS coupons (
        id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE NOT NULL,
        discount TEXT NOT NULL, product_id INTEGER,
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS orders (
        id INTEGER PRIMARY KEY AUTOINCREMENT, contact_id INTEGER,
        product_id INTEGER, status TEXT NOT NULL DEFAULT 'pending',
        total REAL NOT NULL DEFAULT 0,
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS integrations (
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
        name TEXT NOT NULL, config TEXT NOT NULL DEFAULT '{}',
        enabled INTEGER NOT NULL DEFAULT 0,
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS api_keys (
        id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL, created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS analytics_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, flow_id INTEGER, contact_id INTEGER,
        event TEXT NOT NULL, detail TEXT, link TEXT, country TEXT,
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS conversion_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        contact_id INTEGER, value REAL NOT NULL DEFAULT 0,
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS webhook_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL,
        event TEXT NOT NULL, payload TEXT, status TEXT NOT NULL DEFAULT 'queued',
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS scheduled_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT, flow_id INTEGER, contact_id INTEGER,
        run_at TEXT NOT NULL, payload TEXT, status TEXT NOT NULL DEFAULT 'pending',
        created TEXT NOT NULL DEFAULT (datetime('now')));
    CREATE TABLE IF NOT EXISTS inbox_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
        condition_json TEXT NOT NULL DEFAULT '{}', assign_to TEXT, label TEXT,
        enabled INTEGER NOT NULL DEFAULT 1);
    """)
    db.commit()
    # Seed: default admin + channels + system fields + a demo contact.
    if db.execute("SELECT COUNT(*) c FROM users").fetchone()["c"] == 0:
        db.execute("INSERT INTO users (username, password_hash, role) VALUES (?, ?, 'owner')",
                   ("admin", generate_password_hash("chatloop")))
    if db.execute("SELECT COUNT(*) c FROM channels").fetchone()["c"] == 0:
        for ch in CHANNELS:
            db.execute("INSERT INTO channels (name, type) VALUES (?, ?)",
                       (CHANNEL_LABELS[ch], ch))
    if db.execute("SELECT COUNT(*) c FROM fields").fetchone()["c"] == 0:
        for name, scope in [("first_name", "system"), ("last_name", "system"),
                            ("full_name", "system"), ("channel", "system"),
                            ("language", "system"), ("timezone", "system"),
                            ("email", "system"), ("phone", "system"),
                            ("company_name", "bot"), ("support_email", "bot"),
                            ("website_url", "bot")]:
            db.execute("INSERT INTO fields (name, scope) VALUES (?, ?)", (name, scope))
    if db.execute("SELECT COUNT(*) c FROM settings").fetchone()["c"] == 0:
        defaults = {
            "ai_enabled": "0", "ai_api_key": "", "ai_api_base": "https://api.openai.com/v1",
            "ai_model": "gpt-4o-mini", "active_contact_limit": "100000",
            "overage_threshold": "", "overage_notify_email": "",
            "business_name": "ChatLoop Demo Business",
        }
        for k, v in defaults.items():
            db.execute("INSERT INTO settings (key, value) VALUES (?, ?)", (k, v))
    db.commit()
    db.close()


def get_setting(db, key, default=""):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(db, key, value):
    db.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
               "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
               (key, str(value)))
    db.commit()


def ai_engine(db):
    s = {r["key"]: r["value"]
         for r in db.execute("SELECT key, value FROM settings").fetchall()}
    return AIEngine(s)


def jload(value, default=None):
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------- auth
def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            return redirect(url_for("login", next=request.path))
        return f(*args, **kwargs)
    return wrapper


def role_required(*roles):
    def deco(f):
        @wraps(f)
        def wrapper(*args, **kwargs):
            if "user_id" not in session:
                return redirect(url_for("login"))
            if session.get("role") not in roles:
                return "Forbidden: your role cannot do this.", 403
            return f(*args, **kwargs)
        return wrapper
    return deco


def current_user(db):
    if "user_id" not in session:
        return None
    return db.execute("SELECT * FROM users WHERE id = ?",
                      (session["user_id"],)).fetchone()


@app.context_processor
def inject_globals():
    return {"channels": CHANNEL_LABELS, "version": VERSION,
            "user": session.get("username"), "role": session.get("role")}


app.jinja_env.filters["fromjson"] = lambda v: jload(v, {})


# ---------------------------------------------------------------- flow templates
FLOW_TEMPLATES = {
    "welcome": {
        "name": "Welcome Flow", "desc": "Greet new followers and offer a freebie.",
        "trigger": {"type": "follow_to_dm", "config": {}},
        "steps": [
            {"kind": "text", "data": {"text": "Hi {{first_name}}! Welcome — so glad you're here 🙌"}},
            {"kind": "text", "data": {"text": "Want our free starter guide? Tap below and I'll send it over.",
                                       "buttons": [{"label": "Yes, send it!", "value": "yes"},
                                                   {"label": "Maybe later", "value": "later"}]}},
            {"kind": "capture", "data": {"prompt": "What's your email so I can send the guide?", "field": "email", "capture_type": "email"}},
            {"kind": "action", "data": {"action": "add_tag", "tag": "lead"}},
            {"kind": "text", "data": {"text": "Done! Check your inbox — the guide is on its way 📩"}},
        ]},
    "lead_magnet": {
        "name": "Lead Magnet Delivery", "desc": "Comment a keyword, get the freebie in DM.",
        "trigger": {"type": "ig_comment_keyword", "config": {"keyword": "guide"}},
        "steps": [
            {"kind": "text", "data": {"text": "You got it, {{first_name}}! Here's your free guide 👇"}},
            {"kind": "capture", "data": {"prompt": "Drop your email and I'll send the download link:", "field": "email", "capture_type": "email"}},
            {"kind": "action", "data": {"action": "add_tag", "tag": "lead-magnet"}},
            {"kind": "text", "data": {"text": "Sent! Check your inbox (and spam, just in case) 📬"}},
        ]},
    "giveaway": {
        "name": "Giveaway Entry", "desc": "Comment to enter, collect entries, pick a winner flow.",
        "trigger": {"type": "ig_comment_any", "config": {}},
        "steps": [
            {"kind": "text", "data": {"text": "You're in, {{first_name}}! 🎉 Want a bonus entry? Follow us and reply DONE."}},
            {"kind": "capture", "data": {"prompt": "Reply DONE once you've followed:", "field": "followed", "capture_type": "text"}},
            {"kind": "action", "data": {"action": "add_tag", "tag": "giveaway-entrant"}},
            {"kind": "text", "data": {"text": "Bonus entry locked in! Winner announced Friday — good luck 🍀"}},
        ]},
    "faq": {
        "name": "FAQ Auto-Answer", "desc": "Answer common questions instantly in DM.",
        "trigger": {"type": "ig_dm_keyword", "config": {"keyword": "price"}},
        "steps": [
            {"kind": "text", "data": {"text": "Great question! Our plans start free — full pricing is on our website."}},
            {"kind": "text", "data": {"text": "Want me to send the link, or chat with a human instead?",
                                       "quick_replies": ["Send link", "Talk to human"]}},
            {"kind": "action", "data": {"action": "open_conversation"}},
        ]},
    "booking": {
        "name": "Booking Flow", "desc": "Collect a booking request and confirm the slot.",
        "trigger": {"type": "conversation_starter", "config": {"starter": "Book now"}},
        "steps": [
            {"kind": "text", "data": {"text": "Let's book you in, {{first_name}}! What day works best?"}},
            {"kind": "capture", "data": {"prompt": "Which day? (e.g. Friday)", "field": "booking_day", "capture_type": "text"}},
            {"kind": "capture", "data": {"prompt": "And what time?", "field": "booking_time", "capture_type": "text"}},
            {"kind": "action", "data": {"action": "notify_admin", "message": "New booking request"}},
            {"kind": "text", "data": {"text": "Booked! {{booking_day}} at {{booking_time}} — see you then 📅"}},
        ]},
    "cart_recovery": {
        "name": "Abandoned Cart Recovery", "desc": "Nudge shoppers who left items in their cart.",
        "trigger": {"type": "messenger_keyword", "config": {"keyword": "cart"}},
        "steps": [
            {"kind": "text", "data": {"text": "Hey {{first_name}} — you left something in your cart! 🛒"}},
            {"kind": "text", "data": {"text": "Here's 10% off to complete your order: WELCOME10",
                                       "buttons": [{"label": "Complete order", "value": "checkout"}]}},
            {"kind": "action", "data": {"action": "send_coupon", "code": "WELCOME10"}},
            {"kind": "delay", "data": {"seconds": 86400, "mode": "seconds"}},
            {"kind": "text", "data": {"text": "Last call — your cart expires soon! Still want it?"}},
        ]},
    "story_reply": {
        "name": "Story Reply Auto-DM", "desc": "Reply to story reactions with a DM.",
        "trigger": {"type": "ig_story_reply", "config": {}},
        "steps": [
            {"kind": "text", "data": {"text": "Thanks for replying to my story, {{first_name}}! 😊"}},
            {"kind": "ai_step", "data": {"goal": "keep the conversation going and learn what they need"}},
        ]},
    "comment_to_dm": {
        "name": "Comment-to-DM (Any Comment)", "desc": "DM everyone who comments on your posts.",
        "trigger": {"type": "ig_comment_any", "config": {}},
        "steps": [
            {"kind": "text", "data": {"text": "Thanks for commenting, {{first_name}}! I sent you the details in DM 📩"}},
            {"kind": "text", "data": {"text": "Want the link? Reply YES and I'll drop it here."}},
        ]},
    "whatsapp_welcome": {
        "name": "WhatsApp Welcome", "desc": "Welcome WhatsApp chats from click-to-WhatsApp ads.",
        "trigger": {"type": "ctwa_ad", "config": {}},
        "steps": [
            {"kind": "text", "data": {"text": "Hi {{first_name}}! Thanks for reaching out on WhatsApp 👋"}},
            {"kind": "capture", "data": {"prompt": "What are you looking for today?", "field": "interest", "capture_type": "text"}},
            {"kind": "action", "data": {"action": "add_tag", "tag": "whatsapp-lead"}},
            {"kind": "text", "data": {"text": "Got it — a teammate will follow up shortly!"}},
        ]},
    "tiktok_dm": {
        "name": "TikTok Comment-to-DM", "desc": "Turn TikTok comments into DMs.",
        "trigger": {"type": "tiktok_comment_dm", "config": {}},
        "steps": [
            {"kind": "text", "data": {"text": "Hey {{first_name}}! Thanks for the comment — DM sent with the link 🎵"}},
            {"kind": "text", "data": {"text": "Follow for more — new drops every week!"}},
        ]},
}


def instantiate_template(db, key, name=None):
    tpl = FLOW_TEMPLATES[key]
    cur = db.execute("INSERT INTO flows (name, status) VALUES (?, 'draft')",
                     (name or tpl["name"],))
    flow_id = cur.lastrowid
    db.execute("INSERT INTO triggers (flow_id, type, config) VALUES (?, ?, ?)",
               (flow_id, tpl["trigger"]["type"], json.dumps(tpl["trigger"]["config"])))
    for i, step in enumerate(tpl["steps"]):
        db.execute("INSERT INTO flow_steps (flow_id, kind, data, x, y, sort_order) "
                   "VALUES (?, ?, ?, ?, ?, ?)",
                   (flow_id, step["kind"], json.dumps(step["data"]),
                    40 + (i % 2) * 320, 40 + i * 110, i))
    db.commit()
    return flow_id


def snapshot_flow(db, flow_id):
    steps = [dict(r) for r in db.execute(
        "SELECT kind, data, x, y, sort_order FROM flow_steps WHERE flow_id = ? "
        "ORDER BY sort_order", (flow_id,)).fetchall()]
    trigs = [dict(r) for r in db.execute(
        "SELECT type, config FROM triggers WHERE flow_id = ?", (flow_id,)).fetchall()]
    return json.dumps({"steps": steps, "triggers": trigs})


# ---------------------------------------------------------------------- auth
@app.route("/login", methods=["GET", "POST"])
def login():
    db = get_db()
    if request.method == "POST":
        u = db.execute("SELECT * FROM users WHERE username = ?",
                       (request.form.get("username", ""),)).fetchone()
        if u and check_password_hash(u["password_hash"], request.form.get("password", "")):
            session["user_id"] = u["id"]
            session["username"] = u["username"]
            session["role"] = u["role"]
            return redirect(request.args.get("next") or url_for("dashboard"))
        return render_template("login.html", error="Wrong username or password.")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ------------------------------------------------------------------ dashboard
@app.route("/")
@login_required
def dashboard():
    db = get_db()
    stats = {
        "flows": db.execute("SELECT COUNT(*) c FROM flows").fetchone()["c"],
        "live_flows": db.execute("SELECT COUNT(*) c FROM flows WHERE status='live'").fetchone()["c"],
        "contacts": db.execute("SELECT COUNT(*) c FROM contacts").fetchone()["c"],
        "conversations": db.execute("SELECT COUNT(*) c FROM conversations").fetchone()["c"],
        "open_conversations": db.execute("SELECT COUNT(*) c FROM conversations WHERE status='open'").fetchone()["c"],
        "messages": db.execute("SELECT COUNT(*) c FROM messages").fetchone()["c"],
        "broadcasts": db.execute("SELECT COUNT(*) c FROM broadcasts").fetchone()["c"],
        "sequences": db.execute("SELECT COUNT(*) c FROM sequences").fetchone()["c"],
    }
    # Insights funnel: per-flow sent / completed.
    funnel = db.execute(
        "SELECT f.name, "
        "SUM(CASE WHEN a.event='sent' THEN 1 ELSE 0 END) sent, "
        "SUM(CASE WHEN a.event='completed' THEN 1 ELSE 0 END) completed "
        "FROM flows f LEFT JOIN analytics_events a ON a.flow_id = f.id "
        "GROUP BY f.id ORDER BY sent DESC LIMIT 8").fetchall()
    recent = db.execute(
        "SELECT m.*, c.name AS contact_name FROM messages m "
        "LEFT JOIN contacts c ON c.id = m.contact_id "
        "ORDER BY m.id DESC LIMIT 10").fetchall()
    # Overage check: active contacts this month vs limit.
    limit = int(get_setting(db, "active_contact_limit", "100000") or 100000)
    month_start = datetime.utcnow().replace(day=1).strftime("%Y-%m-%d")
    active = db.execute(
        "SELECT COUNT(DISTINCT contact_id) c FROM messages WHERE created >= ?",
        (month_start,)).fetchone()["c"]
    overage = active >= limit * 0.9
    return render_template("dashboard.html", stats=stats, funnel=funnel,
                           recent=recent, active=active, limit=limit,
                           overage=overage)


# ---------------------------------------------------------------------- flows
@app.route("/flows")
@login_required
def flows_list():
    db = get_db()
    q = request.args.get("q", "")
    folder = request.args.get("folder", "")
    rows = db.execute("SELECT f.*, (SELECT COUNT(*) FROM flow_steps s WHERE s.flow_id=f.id) steps, "
                      "(SELECT COUNT(*) FROM triggers t WHERE t.flow_id=f.id) triggers "
                      "FROM flows f ORDER BY f.updated DESC").fetchall()
    if q:
        rows = [r for r in rows if q.lower() in r["name"].lower()]
    if folder:
        rows = [r for r in rows if r["folder"] == folder]
    folders = db.execute("SELECT name FROM folders ORDER BY name").fetchall()
    return render_template("flows.html", flows=rows, folders=folders,
                           q=q, folder=folder)


@app.route("/flows/new", methods=["GET", "POST"])
@login_required
def flow_new():
    db = get_db()
    if request.method == "POST":
        name = request.form.get("name", "Untitled Flow").strip() or "Untitled Flow"
        folder = request.form.get("folder", "General").strip() or "General"
        cur = db.execute("INSERT INTO flows (name, folder) VALUES (?, ?)", (name, folder))
        flow_id = cur.lastrowid
        db.execute("INSERT INTO flow_steps (flow_id, kind, data, x, y, sort_order) "
                   "VALUES (?, 'text', ?, 40, 40, 0)",
                   (flow_id, json.dumps({"text": "Hi {{first_name}}!"})))
        db.commit()
        return redirect(url_for("flow_builder", flow_id=flow_id))
    return render_template("flow_new.html")


@app.route("/flows/<int:flow_id>")
@login_required
def flow_builder(flow_id):
    db = get_db()
    flow = db.execute("SELECT * FROM flows WHERE id = ?", (flow_id,)).fetchone()
    if not flow:
        return "Flow not found", 404
    steps = db.execute("SELECT * FROM flow_steps WHERE flow_id = ? ORDER BY sort_order",
                       (flow_id,)).fetchall()
    triggers = db.execute("SELECT * FROM triggers WHERE flow_id = ?", (flow_id,)).fetchall()
    versions = db.execute("SELECT * FROM flow_versions WHERE flow_id = ? ORDER BY version DESC",
                          (flow_id,)).fetchall()
    seqs = db.execute("SELECT id, name FROM sequences").fetchall()
    flows = db.execute("SELECT id, name FROM flows WHERE id != ?", (flow_id,)).fetchall()
    steps_json = [{"kind": s["kind"], "data": jload(s["data"], {}),
                   "x": s["x"], "y": s["y"]} for s in steps]
    return render_template("flow_builder.html", flow=flow, steps=steps,
                           triggers=triggers, versions=versions,
                           trigger_types=TRIGGER_TYPES, sequences=seqs, flows=flows,
                           steps_json=steps_json)


@app.route("/flows/<int:flow_id>/save", methods=["POST"])
@login_required
def flow_save(flow_id):
    db = get_db()
    data = request.get_json(force=True)
    flow = db.execute("SELECT * FROM flows WHERE id = ?", (flow_id,)).fetchone()
    if not flow:
        return jsonify({"error": "not found"}), 404
    # Version history: snapshot before overwrite.
    db.execute("INSERT INTO flow_versions (flow_id, version, snapshot) VALUES (?, ?, ?)",
               (flow_id, flow["version"], snapshot_flow(db, flow_id)))
    db.execute("DELETE FROM flow_steps WHERE flow_id = ?", (flow_id,))
    for i, s in enumerate(data.get("steps", [])):
        db.execute("INSERT INTO flow_steps (flow_id, kind, data, x, y, sort_order) "
                   "VALUES (?, ?, ?, ?, ?, ?)",
                   (flow_id, s.get("kind", "text"), json.dumps(s.get("data", {})),
                    int(s.get("x", 40)), int(s.get("y", 40 + i * 110)), i))
    db.execute("UPDATE flows SET name = ?, folder = ?, updated = datetime('now'), "
               "version = version + 1 WHERE id = ?",
               (data.get("name", flow["name"]), data.get("folder", flow["folder"]), flow_id))
    db.commit()
    return jsonify({"ok": True, "version": flow["version"] + 1})


@app.route("/flows/<int:flow_id>/status", methods=["POST"])
@login_required
def flow_status(flow_id):
    db = get_db()
    status = request.form.get("status", "draft")
    if status not in ("draft", "live", "paused"):
        return "bad status", 400
    db.execute("UPDATE flows SET status = ?, updated = datetime('now') WHERE id = ?",
               (status, flow_id))
    db.commit()
    return redirect(url_for("flows_list"))


@app.route("/flows/<int:flow_id>/duplicate", methods=["POST"])
@role_required("owner", "admin", "editor")
def flow_duplicate(flow_id):
    db = get_db()
    flow = db.execute("SELECT * FROM flows WHERE id = ?", (flow_id,)).fetchone()
    if not flow:
        return "not found", 404
    cur = db.execute("INSERT INTO flows (name, folder, status) VALUES (?, ?, 'draft')",
                     (flow["name"] + " (copy)", flow["folder"]))
    new_id = cur.lastrowid
    for s in db.execute("SELECT * FROM flow_steps WHERE flow_id = ?", (flow_id,)):
        db.execute("INSERT INTO flow_steps (flow_id, kind, data, x, y, sort_order) "
                   "VALUES (?, ?, ?, ?, ?, ?)",
                   (new_id, s["kind"], s["data"], s["x"], s["y"], s["sort_order"]))
    for t in db.execute("SELECT * FROM triggers WHERE flow_id = ?", (flow_id,)):
        db.execute("INSERT INTO triggers (flow_id, type, config) VALUES (?, ?, ?)",
                   (new_id, t["type"], t["config"]))
    db.commit()
    return redirect(url_for("flow_builder", flow_id=new_id))


@app.route("/flows/<int:flow_id>/delete", methods=["POST"])
@role_required("owner", "admin")
def flow_delete(flow_id):
    db = get_db()
    db.execute("DELETE FROM flow_steps WHERE flow_id = ?", (flow_id,))
    db.execute("DELETE FROM triggers WHERE flow_id = ?", (flow_id,))
    db.execute("DELETE FROM flows WHERE id = ?", (flow_id,))
    db.commit()
    return redirect(url_for("flows_list"))


@app.route("/flows/<int:flow_id>/restore/<int:version_id>", methods=["POST"])
@role_required("owner", "admin", "editor")
def flow_restore(flow_id, version_id):
    db = get_db()
    v = db.execute("SELECT * FROM flow_versions WHERE id = ? AND flow_id = ?",
                   (version_id, flow_id)).fetchone()
    if not v:
        return "not found", 404
    snap = json.loads(v["snapshot"])
    db.execute("DELETE FROM flow_steps WHERE flow_id = ?", (flow_id,))
    for s in snap.get("steps", []):
        db.execute("INSERT INTO flow_steps (flow_id, kind, data, x, y, sort_order) "
                   "VALUES (?, ?, ?, ?, ?, ?)",
                   (flow_id, s["kind"], s["data"], s["x"], s["y"], s["sort_order"]))
    db.execute("UPDATE flows SET version = version + 1 WHERE id = ?", (flow_id,))
    db.commit()
    return redirect(url_for("flow_builder", flow_id=flow_id))


# ------------------------------------------------------------------ templates
@app.route("/templates")
@login_required
def templates_list():
    return render_template("templates.html", templates=FLOW_TEMPLATES)


@app.route("/templates/<key>/use", methods=["POST"])
@login_required
def template_use(key):
    if key not in FLOW_TEMPLATES:
        return "unknown template", 404
    db = get_db()
    flow_id = instantiate_template(db, key)
    return redirect(url_for("flow_builder", flow_id=flow_id))


# ------------------------------------------------------------------ triggers
@app.route("/triggers", methods=["GET", "POST"])
@login_required
def triggers_list():
    db = get_db()
    if request.method == "POST":
        db.execute("INSERT INTO triggers (flow_id, type, config) VALUES (?, ?, ?)",
                   (request.form["flow_id"], request.form["type"],
                    json.dumps({"keyword": request.form.get("keyword", ""),
                                "starter": request.form.get("starter", ""),
                                "ad_id": request.form.get("ad_id", "")})))
        db.commit()
        return redirect(url_for("triggers_list"))
    rows = db.execute(
        "SELECT t.*, f.name AS flow_name FROM triggers t "
        "JOIN flows f ON f.id = t.flow_id ORDER BY t.id DESC").fetchall()
    flows = db.execute("SELECT id, name FROM flows ORDER BY name").fetchall()
    return render_template("triggers.html", triggers=rows, flows=flows,
                           trigger_types=TRIGGER_TYPES)


@app.route("/triggers/<int:tid>/delete", methods=["POST"])
@role_required("owner", "admin", "editor")
def trigger_delete(tid):
    db = get_db()
    db.execute("DELETE FROM triggers WHERE id = ?", (tid,))
    db.commit()
    return redirect(url_for("triggers_list"))


# ------------------------------------------------------------------ channels
@app.route("/channels", methods=["GET", "POST"])
@login_required
def channels_page():
    db = get_db()
    if request.method == "POST":
        ch_type = request.form.get("type")
        creds = {k: v for k, v in request.form.items()
                 if k not in ("type", "enabled", "simulator") and v}
        db.execute("UPDATE channels SET enabled = ?, simulator = ?, credentials = ? "
                   "WHERE type = ?",
                   (1 if request.form.get("enabled") else 0,
                    1 if request.form.get("simulator") else 0,
                    json.dumps(creds), ch_type))
        db.commit()
        return redirect(url_for("channels_page"))
    rows = db.execute("SELECT * FROM channels ORDER BY id").fetchall()
    return render_template("channels.html", channels=rows)


# ---------------------------------------------------------------------- inbox
@app.route("/inbox")
@login_required
def inbox():
    db = get_db()
    label = request.args.get("label", "")
    assignee = request.args.get("assignee", "")
    rows = db.execute(
        "SELECT cv.*, c.name AS contact_name, c.channel AS contact_channel, "
        "c.tags AS contact_tags FROM conversations cv "
        "JOIN contacts c ON c.id = cv.contact_id ORDER BY cv.id DESC").fetchall()
    if label:
        rows = [r for r in rows if label in jload(r["labels"], [])]
    if assignee:
        rows = [r for r in rows if r["assigned_to"] == assignee]
    users = db.execute("SELECT username FROM users ORDER BY username").fetchall()
    labels = set()
    for r in rows:
        labels.update(jload(r["labels"], []))
    return render_template("inbox.html", conversations=rows, users=users,
                           labels=sorted(labels), label=label, assignee=assignee)


@app.route("/inbox/<int:contact_id>", methods=["GET", "POST"])
@login_required
def conversation_view(contact_id):
    db = get_db()
    contact = db.execute("SELECT * FROM contacts WHERE id = ?", (contact_id,)).fetchone()
    if not contact:
        return "Contact not found", 404
    if request.method == "POST":
        action = request.form.get("action")
        conv = db.execute("SELECT * FROM conversations WHERE contact_id = ? "
                          "ORDER BY id DESC LIMIT 1", (contact_id,)).fetchone()
        if action == "reply":
            text = request.form.get("text", "").strip()
            if text:
                db.execute("INSERT INTO messages (contact_id, channel, direction, kind, text) "
                           "VALUES (?, ?, 'out', 'text', ?)",
                           (contact_id, contact["channel"], text))
                db.commit()
        elif action == "pause":
            if conv:
                db.execute("UPDATE conversations SET paused = 1 WHERE id = ?", (conv["id"],))
                db.commit()
        elif action == "resume":
            if conv:
                db.execute("UPDATE conversations SET paused = 0 WHERE id = ?", (conv["id"],))
                db.commit()
        elif action == "assign":
            if conv:
                db.execute("UPDATE conversations SET assigned_to = ? WHERE id = ?",
                           (request.form.get("assignee", ""), conv["id"]))
                db.commit()
        elif action == "label":
            if conv:
                labels = jload(conv["labels"], [])
                new = request.form.get("label", "").strip()
                if new and new not in labels:
                    labels.append(new)
                db.execute("UPDATE conversations SET labels = ? WHERE id = ?",
                           (json.dumps(labels), conv["id"]))
                db.commit()
        elif action == "close":
            if conv:
                db.execute("UPDATE conversations SET status = 'closed' WHERE id = ?", (conv["id"],))
                db.commit()
        return redirect(url_for("conversation_view", contact_id=contact_id))
    messages = db.execute("SELECT * FROM messages WHERE contact_id = ? ORDER BY id",
                          (contact_id,)).fetchall()
    conv = db.execute("SELECT * FROM conversations WHERE contact_id = ? ORDER BY id DESC LIMIT 1",
                      (contact_id,)).fetchone()
    users = db.execute("SELECT username FROM users ORDER BY username").fetchall()
    ai = ai_engine(db)
    suggestions = []
    if messages:
        last_in = [m for m in messages if m["direction"] == "in"]
        if last_in:
            suggestions = ai.inbox_suggest(last_in[-1]["text"])
    return render_template("conversation.html", contact=contact, messages=messages,
                           conv=conv, users=users, suggestions=suggestions)


@app.route("/inbox/rules", methods=["GET", "POST"])
@login_required
def inbox_rules():
    db = get_db()
    if request.method == "POST":
        db.execute("INSERT INTO inbox_rules (name, condition_json, assign_to, label) "
                   "VALUES (?, ?, ?, ?)",
                   (request.form.get("name"), json.dumps({
                       "channel": request.form.get("channel", ""),
                       "keyword": request.form.get("keyword", "")}),
                    request.form.get("assign_to", ""), request.form.get("label", "")))
        db.commit()
        return redirect(url_for("inbox_rules"))
    rules = db.execute("SELECT * FROM inbox_rules ORDER BY id DESC").fetchall()
    users = db.execute("SELECT username FROM users ORDER BY username").fetchall()
    return render_template("inbox_rules.html", rules=rules, users=users)


def apply_inbox_rules(db, contact_id, channel, text):
    """Auto-routing: first matching enabled rule assigns / labels the convo."""
    rules = db.execute("SELECT * FROM inbox_rules WHERE enabled = 1").fetchall()
    for rule in rules:
        cond = jload(rule["condition_json"], {})
        ok = True
        if cond.get("channel") and cond["channel"] != channel:
            ok = False
        if cond.get("keyword") and cond["keyword"].lower() not in (text or "").lower():
            ok = False
        if ok:
            conv = db.execute("SELECT * FROM conversations WHERE contact_id = ? "
                              "ORDER BY id DESC LIMIT 1", (contact_id,)).fetchone()
            if conv:
                labels = jload(conv["labels"], [])
                if rule["label"] and rule["label"] not in labels:
                    labels.append(rule["label"])
                db.execute("UPDATE conversations SET assigned_to = COALESCE(?, assigned_to), "
                           "labels = ? WHERE id = ?",
                           (rule["assign_to"] or None, json.dumps(labels), conv["id"]))
                db.commit()
            return rule["name"]
    return None


# ------------------------------------------------------------------ simulator
@app.route("/simulator", methods=["GET", "POST"])
@login_required
def simulator():
    db = get_db()
    result = None
    if request.method == "POST":
        channel = request.form.get("channel", "instagram")
        kind = request.form.get("kind", "dm")
        text = request.form.get("text", "")
        name = request.form.get("name", "Test User").strip() or "Test User"
        engine = Engine(db, ai=ai_engine(db))
        result = handle_inbound(db, engine, channel, kind, text,
                                external_id="sim-%s-%s" % (channel, name.lower().replace(" ", "-")),
                                name=name,
                                ad_id=request.form.get("ad_id") or None,
                                test_mode=True)
        apply_inbox_rules(db, result["contact_id"], channel, text)
        # Rewind: list comments the automation missed (no trigger matched).
        missed = db.execute(
            "SELECT COUNT(*) c FROM messages WHERE direction='in' AND kind IN "
            "('comment','story_reply','story_mention') AND contact_id NOT IN "
            "(SELECT contact_id FROM analytics_events WHERE event='completed')").fetchone()["c"]
        result["missed_comments"] = missed
    flows = db.execute("SELECT id, name, status FROM flows ORDER BY name").fetchall()
    triggers = db.execute(
        "SELECT t.*, f.name AS flow_name FROM triggers t JOIN flows f ON f.id=t.flow_id "
        "ORDER BY t.id DESC").fetchall()
    return render_template("simulator.html", flows=flows, triggers=triggers,
                           result=result, channels=CHANNEL_LABELS)


@app.route("/simulator/rewind", methods=["POST"])
@login_required
def simulator_rewind():
    """Rewind for missed comments: re-run trigger matching over recent inbound
    comments that never started a flow."""
    db = get_db()
    engine = Engine(db, ai=ai_engine(db))
    replayed = 0
    missed = db.execute(
        "SELECT DISTINCT contact_id, channel, kind, text FROM messages "
        "WHERE direction='in' AND kind IN ('comment','story_reply','story_mention') "
        "ORDER BY id DESC LIMIT 50").fetchall()
    for m in missed:
        event = {"channel": m["channel"], "kind": m["kind"], "text": m["text"]}
        flow_id, _ = find_triggered_flow(db, event)
        if flow_id:
            engine.run_flow(flow_id, m["contact_id"], inbound_text=m["text"])
            replayed += 1
    return jsonify({"replayed": replayed})


# ------------------------------------------------------------------- contacts
@app.route("/contacts")
@login_required
def contacts_list():
    db = get_db()
    q = request.args.get("q", "")
    tag = request.args.get("tag", "")
    rows = db.execute("SELECT * FROM contacts ORDER BY id DESC").fetchall()
    if q:
        rows = [r for r in rows if q.lower() in (r["name"] or "").lower()
                or q.lower() in (r["email"] or "").lower()]
    if tag:
        rows = [r for r in rows if tag in jload(r["tags"], [])]
    all_tags = set()
    for r in db.execute("SELECT tags FROM contacts").fetchall():
        all_tags.update(jload(r["tags"], []))
    return render_template("contacts.html", contacts=rows, tags=sorted(all_tags),
                           q=q, tag=tag)


@app.route("/contacts/<int:cid>")
@login_required
def contact_view(cid):
    db = get_db()
    c = db.execute("SELECT * FROM contacts WHERE id = ?", (cid,)).fetchone()
    if not c:
        return "not found", 404
    fields = db.execute("SELECT * FROM fields ORDER BY scope, name").fetchall()
    messages = db.execute("SELECT * FROM messages WHERE contact_id = ? ORDER BY id DESC LIMIT 30",
                          (cid,)).fetchall()
    return render_template("contact.html", contact=c, fields=fields, messages=messages)


@app.route("/contacts/<int:cid>/update", methods=["POST"])
@login_required
def contact_update(cid):
    db = get_db()
    c = db.execute("SELECT * FROM contacts WHERE id = ?", (cid,)).fetchone()
    if not c:
        return "not found", 404
    fields = jload(c["fields"], {})
    tags = jload(c["tags"], [])
    for k, v in request.form.items():
        if k.startswith("field_"):
            fields[k[6:]] = v
        elif k == "tags":
            tags = [t.strip() for t in v.split(",") if t.strip()]
    db.execute("UPDATE contacts SET name=?, email=?, phone=?, country=?, fields=?, tags=? "
               "WHERE id = ?",
               (request.form.get("name", c["name"]), request.form.get("email", c["email"]),
                request.form.get("phone", c["phone"]), request.form.get("country", c["country"]),
                json.dumps(fields), json.dumps(tags), cid))
    db.commit()
    return redirect(url_for("contact_view", cid=cid))


@app.route("/contacts/import", methods=["GET", "POST"])
@login_required
def contacts_import():
    db = get_db()
    imported = None
    if request.method == "POST":
        import csv, io
        text = ""
        if "file" in request.files and request.files["file"].filename:
            text = request.files["file"].read().decode("utf-8", "ignore")
        elif request.form.get("csv_text"):
            text = request.form["csv_text"]
        reader = csv.DictReader(io.StringIO(text))
        imported = 0
        for row in reader:
            name = (row.get("name") or row.get("first_name") or "").strip()
            email = (row.get("email") or "").strip()
            phone = (row.get("phone") or "").strip()
            channel = (row.get("channel") or "email").strip().lower()
            tags = [t.strip() for t in (row.get("tags") or "").split(";") if t.strip()]
            if not (name or email or phone):
                continue
            db.execute("INSERT INTO contacts (name, email, phone, channel, external_id, tags) "
                       "VALUES (?, ?, ?, ?, ?, ?)",
                       (name or email or phone, email, phone, channel,
                        "import-%s" % (email or phone or name), json.dumps(tags)))
            imported += 1
        db.commit()
    return render_template("import.html", imported=imported)


@app.route("/contacts/export")
@login_required
def contacts_export():
    import csv, io
    db = get_db()
    rows = db.execute("SELECT * FROM contacts ORDER BY id").fetchall()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["id", "name", "email", "phone", "channel", "country", "tags", "created"])
    for r in rows:
        w.writerow([r["id"], r["name"], r["email"], r["phone"], r["channel"],
                    r["country"], ",".join(jload(r["tags"], [])), r["created"]])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=chatloop-contacts.csv"})


@app.route("/fields", methods=["GET", "POST"])
@login_required
def fields_page():
    db = get_db()
    if request.method == "POST":
        db.execute("INSERT INTO fields (name, scope, type, value) VALUES (?, ?, ?, ?)",
                   (request.form["name"], request.form.get("scope", "user"),
                    request.form.get("type", "text"), request.form.get("value", "")))
        db.commit()
        return redirect(url_for("fields_page"))
    rows = db.execute("SELECT * FROM fields ORDER BY scope, name").fetchall()
    return render_template("fields.html", fields=rows)


@app.route("/segments")
@login_required
def segments_page():
    db = get_db()
    tag = request.args.get("tag", "")
    field = request.args.get("field", "")
    value = request.args.get("value", "")
    rows = db.execute("SELECT * FROM contacts ORDER BY id DESC").fetchall()
    if tag:
        rows = [r for r in rows if tag in jload(r["tags"], [])]
    if field and value:
        rows = [r for r in rows if str(jload(r["fields"], {}).get(field, "")) == value]
    all_tags = set()
    for r in db.execute("SELECT tags FROM contacts").fetchall():
        all_tags.update(jload(r["tags"], []))
    return render_template("segments.html", contacts=rows, tags=sorted(all_tags),
                           tag=tag, field=field, value=value)


# ------------------------------------------------------- broadcasts & sequences
@app.route("/broadcasts", methods=["GET", "POST"])
@login_required
def broadcasts_list():
    db = get_db()
    if request.method == "POST":
        db.execute("INSERT INTO broadcasts (name, channel, message, segment, scheduled_at, status) "
                   "VALUES (?, ?, ?, ?, ?, ?)",
                   (request.form.get("name"), request.form.get("channel", "instagram"),
                    request.form.get("message", ""),
                    json.dumps({"tag": request.form.get("tag", "")}),
                    request.form.get("scheduled_at") or None,
                    "scheduled" if request.form.get("scheduled_at") else "draft"))
        db.commit()
        return redirect(url_for("broadcasts_list"))
    rows = db.execute("SELECT * FROM broadcasts ORDER BY id DESC").fetchall()
    return render_template("broadcasts.html", broadcasts=rows)


@app.route("/broadcasts/<int:bid>/send", methods=["POST"])
@login_required
def broadcast_send(bid):
    db = get_db()
    b = db.execute("SELECT * FROM broadcasts WHERE id = ?", (bid,)).fetchone()
    if not b:
        return "not found", 404
    seg = jload(b["segment"], {})
    contacts = db.execute("SELECT * FROM contacts WHERE channel = ?", (b["channel"],)).fetchall()
    if seg.get("tag"):
        contacts = [c for c in contacts if seg["tag"] in jload(c["tags"], [])]
    # WhatsApp broadcasts use templates (no markup) — simulated send.
    for c in contacts:
        db.execute("INSERT INTO messages (contact_id, channel, direction, kind, text) "
                   "VALUES (?, ?, 'out', 'broadcast', ?)", (c["id"], b["channel"], b["message"]))
        db.execute("INSERT INTO analytics_events (flow_id, contact_id, event, detail) "
                   "VALUES (NULL, ?, 'broadcast_sent', ?)", (c["id"], b["name"]))
    db.execute("UPDATE broadcasts SET status='sent', sent_count=? WHERE id = ?",
               (len(contacts), bid))
    db.commit()
    return redirect(url_for("broadcasts_list"))


@app.route("/broadcasts/run-due", methods=["POST"])
@login_required
def broadcast_run_due():
    """Send scheduled broadcasts whose time has come."""
    db = get_db()
    now = datetime.utcnow().isoformat()
    due = db.execute("SELECT * FROM broadcasts WHERE status='scheduled' "
                     "AND scheduled_at IS NOT NULL AND scheduled_at <= ?",
                     (now,)).fetchall()
    sent = 0
    for b in due:
        seg = jload(b["segment"], {})
        contacts = db.execute("SELECT * FROM contacts WHERE channel = ?",
                              (b["channel"],)).fetchall()
        if seg.get("tag"):
            contacts = [c for c in contacts if seg["tag"] in jload(c["tags"], [])]
        for c in contacts:
            db.execute("INSERT INTO messages (contact_id, channel, direction, kind, text) "
                       "VALUES (?, ?, 'out', 'broadcast', ?)",
                       (c["id"], b["channel"], b["message"]))
        db.execute("UPDATE broadcasts SET status='sent', sent_count=? WHERE id = ?",
                   (len(contacts), b["id"]))
        sent += 1
    db.commit()
    return jsonify({"sent_broadcasts": sent})


@app.route("/broadcasts/<int:bid>/delete", methods=["POST"])
@role_required("owner", "admin", "editor")
def broadcast_delete(bid):
    db = get_db()
    db.execute("DELETE FROM broadcasts WHERE id = ?", (bid,))
    db.commit()
    return redirect(url_for("broadcasts_list"))


@app.route("/sequences", methods=["GET", "POST"])
@login_required
def sequences_list():
    db = get_db()
    if request.method == "POST":
        cur = db.execute("INSERT INTO sequences (name) VALUES (?)",
                         (request.form.get("name", "New Sequence"),))
        seq_id = cur.lastrowid
        msgs = [m for m in request.form.getlist("message") if m.strip()]
        delays = request.form.getlist("delay_hours")
        for i, m in enumerate(msgs):
            try:
                d = float(delays[i]) if i < len(delays) else 24
            except ValueError:
                d = 24
            db.execute("INSERT INTO sequence_steps (sequence_id, delay_hours, message, sort_order) "
                       "VALUES (?, ?, ?, ?)", (seq_id, d, m, i))
        db.commit()
        return redirect(url_for("sequences_list"))
    rows = db.execute("SELECT s.*, (SELECT COUNT(*) FROM sequence_steps st WHERE st.sequence_id=s.id) steps, "
                      "(SELECT COUNT(*) FROM sequence_enrollments e WHERE e.sequence_id=s.id AND e.status='active') active "
                      "FROM sequences s ORDER BY s.id DESC").fetchall()
    return render_template("sequences.html", sequences=rows)


@app.route("/sequences/<int:sid>")
@login_required
def sequence_view(sid):
    db = get_db()
    seq = db.execute("SELECT * FROM sequences WHERE id = ?", (sid,)).fetchone()
    if not seq:
        return "not found", 404
    steps = db.execute("SELECT * FROM sequence_steps WHERE sequence_id = ? ORDER BY sort_order",
                       (sid,)).fetchall()
    enroll = db.execute(
        "SELECT e.*, c.name AS contact_name FROM sequence_enrollments e "
        "JOIN contacts c ON c.id = e.contact_id WHERE e.sequence_id = ?", (sid,)).fetchall()
    return render_template("sequence.html", seq=seq, steps=steps, enrollments=enroll)


@app.route("/sequences/<int:sid>/status", methods=["POST"])
@login_required
def sequence_status(sid):
    db = get_db()
    db.execute("UPDATE sequences SET status = ? WHERE id = ?",
               (request.form.get("status", "draft"), sid))
    db.commit()
    return redirect(url_for("sequences_list"))


@app.route("/sequences/run-due", methods=["POST"])
@login_required
def sequences_run_due():
    """Deliver due drip steps (called by the scheduler / a button)."""
    db = get_db()
    now = datetime.utcnow().isoformat()
    due = db.execute(
        "SELECT e.*, s.name AS seq_name FROM sequence_enrollments e "
        "JOIN sequences s ON s.id = e.sequence_id "
        "WHERE e.status='active' AND (e.next_at IS NULL OR e.next_at <= ?)", (now,)).fetchall()
    sent = 0
    for e in due:
        step = db.execute("SELECT * FROM sequence_steps WHERE sequence_id = ? "
                          "ORDER BY sort_order LIMIT 1 OFFSET ?",
                          (e["sequence_id"], e["next_step"])).fetchone()
        if not step:
            db.execute("UPDATE sequence_enrollments SET status='completed' WHERE id = ?", (e["id"],))
            continue
        contact = db.execute("SELECT * FROM contacts WHERE id = ?", (e["contact_id"],)).fetchone()
        db.execute("INSERT INTO messages (contact_id, channel, direction, kind, text) "
                   "VALUES (?, ?, 'out', 'sequence', ?)",
                   (e["contact_id"], contact["channel"] if contact else "email", step["message"]))
        nxt = db.execute("SELECT * FROM sequence_steps WHERE sequence_id = ? "
                         "ORDER BY sort_order LIMIT 1 OFFSET ?",
                         (e["sequence_id"], e["next_step"] + 1)).fetchone()
        if nxt:
            next_at = (datetime.utcnow() + timedelta(hours=nxt["delay_hours"])).isoformat()
            db.execute("UPDATE sequence_enrollments SET next_step = next_step + 1, next_at = ? "
                       "WHERE id = ?", (next_at, e["id"]))
        else:
            db.execute("UPDATE sequence_enrollments SET next_step = next_step + 1, status='completed' "
                       "WHERE id = ?", (e["id"],))
        sent += 1
    db.commit()
    return jsonify({"sent": sent})


# ------------------------------------------------------------------ growth tools
@app.route("/growth", methods=["GET", "POST"])
@login_required
def growth_page():
    db = get_db()
    if request.method == "POST":
        kind = request.form.get("kind")
        name = request.form.get("name", kind)
        flow_id = request.form.get("target_flow_id") or None
        code = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(8))
        url = request.url_root.rstrip("/") + "/r/" + code
        if kind == "landing":
            slug = "".join(c for c in name.lower().replace(" ", "-") if c.isalnum() or c == "-")
            db.execute("INSERT INTO landing_pages (slug, title, text, flow_id) VALUES (?, ?, ?, ?)",
                       (slug, name, request.form.get("text", ""), flow_id))
            db.commit()
            return redirect(url_for("growth_page"))
        db.execute("INSERT INTO growth_tools (kind, name, target_flow_id, code, url) "
                   "VALUES (?, ?, ?, ?, ?)", (kind, name, flow_id, code, url))
        db.commit()
        return redirect(url_for("growth_page"))
    tools = db.execute("SELECT * FROM growth_tools ORDER BY id DESC").fetchall()
    pages = db.execute("SELECT * FROM landing_pages ORDER BY id DESC").fetchall()
    flows = db.execute("SELECT id, name FROM flows ORDER BY name").fetchall()
    return render_template("growth.html", tools=tools, pages=pages, flows=flows)


@app.route("/growth/<int:gid>/qr")
@login_required
def growth_qr(gid):
    db = get_db()
    tool = db.execute("SELECT * FROM growth_tools WHERE id = ?", (gid,)).fetchone()
    if not tool:
        return "not found", 404
    try:
        import qrcode, io, base64
        img = qrcode.make(tool["url"])
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        data = base64.b64encode(buf.getvalue()).decode()
        return render_template("qr.html", tool=tool, img="data:image/png;base64," + data)
    except ImportError:
        return render_template("qr.html", tool=tool, img=None)


@app.route("/growth/<int:gid>/delete", methods=["POST"])
@role_required("owner", "admin", "editor")
def growth_delete(gid):
    db = get_db()
    db.execute("DELETE FROM growth_tools WHERE id = ?", (gid,))
    db.commit()
    return redirect(url_for("growth_page"))


@app.route("/r/<code>")
def ref_url(code):
    """Public ref URL: opens the linked flow for a new visitor."""
    db = get_db()
    tool = db.execute("SELECT * FROM growth_tools WHERE code = ?", (code,)).fetchone()
    if not tool:
        return "Link not found", 404
    return render_template("ref_landing.html", tool=tool)


@app.route("/landing/<slug>", methods=["GET", "POST"])
def landing_page(slug):
    db = get_db()
    page = db.execute("SELECT * FROM landing_pages WHERE slug = ?", (slug,)).fetchone()
    if not page:
        return "Page not found", 404
    if request.method == "POST":
        name = request.form.get("name", "Landing visitor")
        email = request.form.get("email", "")
        cur = db.execute("INSERT INTO contacts (name, email, channel, external_id, tags) "
                         "VALUES (?, ?, 'email', ?, ?)",
                         (name, email, "landing-" + slug, json.dumps(["landing-page"])))
        db.commit()
        if page["flow_id"]:
            engine = Engine(db, ai=ai_engine(db))
            engine.run_flow(page["flow_id"], cur.lastrowid, inbound_text=email)
        return render_template("landing_thanks.html", page=page)
    return render_template("landing.html", page=page)


@app.route("/widget.js")
def widget_js():
    return Response(
        "(function(){var s=document.createElement('div');s.id='chatloop-widget';"
        "s.innerHTML='<a href=\"'+window.CHATLOOP_URL+'\" target=\"_blank\" "
        "style=\"position:fixed;bottom:20px;right:20px;background:#6c5ce7;color:#fff;"
        "padding:12px 18px;border-radius:24px;font-family:sans-serif;z-index:9999;"
        "text-decoration:none;box-shadow:0 4px 14px rgba(0,0,0,.25)\">💬 Chat with us</a>';"
        "document.body.appendChild(s);})();",
        mimetype="application/javascript")


@app.route("/widget-snippet")
@login_required
def widget_snippet():
    return render_template("widget_snippet.html", base=request.url_root.rstrip("/"))


# ------------------------------------------------------------------- ecommerce
@app.route("/ecommerce", methods=["GET", "POST"])
@login_required
def ecommerce_page():
    db = get_db()
    if request.method == "POST":
        form = request.form.get("form")
        if form == "product":
            db.execute("INSERT INTO products (name, price, image_url, url) VALUES (?, ?, ?, ?)",
                       (request.form["name"], float(request.form.get("price") or 0),
                        request.form.get("image_url", ""), request.form.get("url", "")))
        elif form == "coupon":
            db.execute("INSERT INTO coupons (code, discount, product_id) VALUES (?, ?, ?)",
                       (request.form["code"], request.form.get("discount", ""),
                        request.form.get("product_id") or None))
        elif form == "order":
            db.execute("INSERT INTO orders (contact_id, product_id, status, total) VALUES (?, ?, ?, ?)",
                       (request.form.get("contact_id") or None,
                        request.form.get("product_id") or None,
                        request.form.get("status", "pending"),
                        float(request.form.get("total") or 0)))
        db.commit()
        return redirect(url_for("ecommerce_page"))
    products = db.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
    coupons = db.execute("SELECT * FROM coupons ORDER BY id DESC").fetchall()
    orders = db.execute(
        "SELECT o.*, c.name AS contact_name, p.name AS product_name FROM orders o "
        "LEFT JOIN contacts c ON c.id=o.contact_id LEFT JOIN products p ON p.id=o.product_id "
        "ORDER BY o.id DESC").fetchall()
    contacts = db.execute("SELECT id, name FROM contacts ORDER BY name").fetchall()
    return render_template("ecommerce.html", products=products, coupons=coupons,
                           orders=orders, contacts=contacts)


@app.route("/ecommerce/cart-abandoned", methods=["POST"])
@login_required
def cart_abandoned():
    """Shopify-style abandoned cart: start the cart-recovery flow for a contact."""
    db = get_db()
    contact_id = request.form.get("contact_id")
    flow = db.execute("SELECT id FROM flows WHERE name LIKE '%Cart%' LIMIT 1").fetchone()
    if not flow:
        return jsonify({"error": "no cart recovery flow — create one from Templates"}), 400
    engine = Engine(db, ai=ai_engine(db))
    result = engine.run_flow(flow["id"], int(contact_id))
    return jsonify({"flow_id": flow["id"], "sent": len(result.get("out", []))})


@app.route("/catalog/<int:pid>")
def product_catalog(pid):
    db = get_db()
    p = db.execute("SELECT * FROM products WHERE id = ?", (pid,)).fetchone()
    if not p:
        return "Product not found", 404
    return render_template("product.html", product=p)


# ------------------------------------------------------------------- analytics
@app.route("/analytics")
@login_required
def analytics_page():
    db = get_db()
    per_flow = db.execute(
        "SELECT f.id, f.name, "
        "SUM(CASE WHEN a.event='sent' THEN 1 ELSE 0 END) sent, "
        "SUM(CASE WHEN a.event='completed' THEN 1 ELSE 0 END) completed, "
        "SUM(CASE WHEN a.event='broadcast_sent' THEN 1 ELSE 0 END) broadcast_sent "
        "FROM flows f LEFT JOIN analytics_events a ON a.flow_id = f.id "
        "GROUP BY f.id ORDER BY sent DESC").fetchall()
    # Link click tracking (links recorded in analytics_events.detail=link).
    clicks = db.execute(
        "SELECT link, COUNT(*) c FROM analytics_events WHERE event='link_click' "
        "AND link IS NOT NULL GROUP BY link ORDER BY c DESC LIMIT 10").fetchall()
    geo = db.execute(
        "SELECT country, COUNT(*) c FROM contacts WHERE country IS NOT NULL "
        "AND country != '' GROUP BY country ORDER BY c DESC LIMIT 10").fetchall()
    conversions = db.execute(
        "SELECT name, COUNT(*) c, COALESCE(SUM(value),0) total FROM conversion_events "
        "GROUP BY name ORDER BY c DESC").fetchall()
    daily = db.execute(
        "SELECT substr(created,1,10) day, COUNT(*) c FROM messages "
        "GROUP BY day ORDER BY day DESC LIMIT 14").fetchall()
    return render_template("analytics.html", per_flow=per_flow, clicks=clicks,
                           geo=geo, conversions=conversions, daily=daily)


@app.route("/analytics/track-click", methods=["POST"])
def track_click():
    db = get_db()
    link = request.form.get("link") or request.json.get("link") if request.is_json else request.form.get("link")
    db.execute("INSERT INTO analytics_events (event, detail, link) VALUES ('link_click', 'click', ?)",
               (link,))
    db.commit()
    return jsonify({"ok": True})


@app.route("/analytics/conversion", methods=["POST"])
@login_required
def conversion_add():
    db = get_db()
    db.execute("INSERT INTO conversion_events (name, contact_id, value) VALUES (?, ?, ?)",
               (request.form.get("name"), request.form.get("contact_id") or None,
                float(request.form.get("value") or 0)))
    db.commit()
    return redirect(url_for("analytics_page"))


# ---------------------------------------------------------------- integrations
INTEGRATION_DEFS = [
    ("google_sheets", "Google Sheets", "One row per new contact / field update (BYOK service account)."),
    ("mailchimp", "Mailchimp", "Sync contacts to a Mailchimp audience (BYOK API key)."),
    ("activecampaign", "ActiveCampaign", "Sync contacts + tags (BYOK API key)."),
    ("klaviyo", "Klaviyo", "Sync contacts + events (BYOK API key)."),
    ("kit", "Kit (ConvertKit)", "Add subscribers via API (BYOK API key)."),
    ("flodesk", "Flodesk", "Add subscribers via API (BYOK API key)."),
    ("hubspot", "HubSpot CRM", "Create/update CRM contacts (BYOK private app token)."),
    ("calendly", "Calendly", "Booking links + webhook for new bookings."),
    ("google_calendar", "Google Calendar", "Create booking events (BYOK OAuth)."),
    ("zapier", "Zapier", "Trigger a Zap from any flow step via webhook."),
    ("make", "Make (Integromat)", "Trigger a Make scenario from any flow step via webhook."),
    ("shopify", "Shopify", "Abandoned cart + order notifications (BYOK store + access token)."),
    ("stripe", "Stripe", "In-chat payments (BYOK secret key)."),
    ("paypal", "PayPal", "In-chat payments (BYOK client id + secret)."),
    ("hotmart", "Hotmart", "Digital-product sales webhooks."),
    ("twilio", "Twilio SMS", "Send SMS steps via Twilio (BYOK SID + token)."),
    ("smtp", "SMTP Email", "Send email steps via your SMTP server (BYOK)."),
]


@app.route("/integrations", methods=["GET", "POST"])
@login_required
def integrations_page():
    db = get_db()
    if request.method == "POST":
        kind = request.form.get("kind")
        cfg = {k: v for k, v in request.form.items() if k not in ("kind", "enabled") and v}
        row = db.execute("SELECT id FROM integrations WHERE kind = ?", (kind,)).fetchone()
        if row:
            db.execute("UPDATE integrations SET config = ?, enabled = ? WHERE id = ?",
                       (json.dumps(cfg), 1 if request.form.get("enabled") else 0, row["id"]))
        else:
            name = dict((k, n) for k, n, _ in INTEGRATION_DEFS).get(kind, kind)
            db.execute("INSERT INTO integrations (kind, name, config, enabled) VALUES (?, ?, ?, ?)",
                       (kind, name, json.dumps(cfg), 1 if request.form.get("enabled") else 0))
        db.commit()
        return redirect(url_for("integrations_page"))
    saved = {r["kind"]: r for r in db.execute("SELECT * FROM integrations").fetchall()}
    return render_template("integrations.html", defs=INTEGRATION_DEFS, saved=saved)


@app.route("/integrations/<kind>/sync", methods=["POST"])
@login_required
def integration_sync(kind):
    """Offline-safe sync: records what WOULD be sent; live sync needs the BYOK key."""
    db = get_db()
    row = db.execute("SELECT * FROM integrations WHERE kind = ?", (kind,)).fetchone()
    if not row or not row["enabled"]:
        return jsonify({"error": "integration not enabled"}), 400
    cfg = jload(row["config"], {})
    if not cfg.get("api_key") and not cfg.get("webhook_url") and kind not in ("zapier", "make"):
        return jsonify({"status": "simulated", "detail": "No API key saved — sync simulated offline. Add your own key to go live."})
    contacts = db.execute("SELECT COUNT(*) c FROM contacts").fetchone()["c"]
    db.execute("INSERT INTO webhook_logs (url, event, payload, status) VALUES (?, ?, ?, 'sent')",
               (cfg.get("webhook_url") or kind, "sync",
                json.dumps({"kind": kind, "contacts": contacts})))
    db.commit()
    return jsonify({"status": "synced", "contacts": contacts})


# ------------------------------------------------------------------ team/admin
@app.route("/team", methods=["GET", "POST"])
@role_required("owner", "admin")
def team_page():
    db = get_db()
    if request.method == "POST":
        if request.form.get("form") == "user":
            db.execute("INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                       (request.form["username"],
                        generate_password_hash(request.form.get("password", "chatloop")),
                        request.form.get("role", "agent")))
        elif request.form.get("form") == "folder":
            db.execute("INSERT INTO folders (name) VALUES (?)", (request.form["name"],))
        db.commit()
        return redirect(url_for("team_page"))
    users = db.execute("SELECT id, username, role, created FROM users ORDER BY id").fetchall()
    folders = db.execute("SELECT * FROM folders ORDER BY name").fetchall()
    return render_template("team.html", users=users, folders=folders, roles=ROLES)


@app.route("/team/user/<int:uid>/delete", methods=["POST"])
@role_required("owner")
def team_user_delete(uid):
    db = get_db()
    db.execute("DELETE FROM users WHERE id = ? AND id != ?", (uid, session.get("user_id")))
    db.commit()
    return redirect(url_for("team_page"))


# ---------------------------------------------------------------------- settings
@app.route("/settings", methods=["GET", "POST"])
@login_required
def settings_page():
    db = get_db()
    if request.method == "POST":
        for k in ("business_name", "ai_api_key", "ai_api_base", "ai_model",
                  "active_contact_limit", "overage_threshold", "overage_notify_email"):
            if k in request.form:
                set_setting(db, k, request.form[k])
        set_setting(db, "ai_enabled", "1" if request.form.get("ai_enabled") else "0")
        db.commit()
        return redirect(url_for("settings_page"))
    s = {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM settings").fetchall()}
    keys = db.execute("SELECT * FROM api_keys ORDER BY id DESC").fetchall()
    return render_template("settings.html", s=s, keys=keys)


@app.route("/settings/api-key", methods=["POST"])
@role_required("owner", "admin")
def api_key_create():
    db = get_db()
    key = "cl_" + secrets.token_hex(16)
    db.execute("INSERT INTO api_keys (key, name) VALUES (?, ?)",
               (key, request.form.get("name", "Default")))
    db.commit()
    return redirect(url_for("settings_page"))


@app.route("/settings/api-key/<int:kid>/delete", methods=["POST"])
@role_required("owner", "admin")
def api_key_delete(kid):
    db = get_db()
    db.execute("DELETE FROM api_keys WHERE id = ?", (kid,))
    db.commit()
    return redirect(url_for("settings_page"))


# ---------------------------------------------------------------------- AI pages
@app.route("/ai", methods=["GET", "POST"])
@login_required
def ai_page():
    db = get_db()
    result = None
    ai = ai_engine(db)
    if request.method == "POST":
        kind = request.form.get("kind")
        if kind == "improve":
            result = {"label": "Improved text",
                      "text": ai.improve_text(request.form.get("text", ""),
                                              request.form.get("tone", "friendly"))}
        elif kind == "build_flow":
            goal = request.form.get("goal", "")
            tpl_key = ai.build_flow_from_goal(goal)
            flow_id = instantiate_template(db, tpl_key)
            return redirect(url_for("flow_builder", flow_id=flow_id))
        elif kind == "reply":
            result = {"label": "AI reply",
                      "text": ai.reply(request.form.get("goal", "help the customer"),
                                       request.form.get("text", ""), {})}
        elif kind == "comment":
            result = {"label": "AI comment reply",
                      "text": ai.comment_reply(request.form.get("text", ""))}
        elif kind == "intent":
            result = {"label": "Detected intent",
                      "text": detect_intent(request.form.get("text", ""))}
        elif kind == "goal":
            result = {"label": "AI goal follow-up",
                      "text": ai.goal_followup(request.form.get("goal", "leads"), [])}
    return render_template("ai.html", result=result)


# ---------------------------------------------------------------------- REST API
def api_auth():
    db = get_db()
    key = request.headers.get("X-API-Key") or request.args.get("api_key")
    if not key:
        return None
    row = db.execute("SELECT * FROM api_keys WHERE key = ?", (key,)).fetchone()
    return row


@app.route("/api/v1/contacts", methods=["GET", "POST"])
def api_contacts():
    if not api_auth():
        return jsonify({"error": "unauthorized"}), 401
    db = get_db()
    if request.method == "POST":
        data = request.get_json(force=True)
        cur = db.execute("INSERT INTO contacts (name, email, phone, channel, external_id, tags) "
                         "VALUES (?, ?, ?, ?, ?, ?)",
                         (data.get("name"), data.get("email"), data.get("phone"),
                          data.get("channel", "email"), data.get("external_id", ""),
                          json.dumps(data.get("tags", []))))
        db.commit()
        return jsonify({"id": cur.lastrowid}), 201
    rows = db.execute("SELECT id, name, email, phone, channel, country, created FROM contacts "
                      "ORDER BY id DESC LIMIT 100").fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/v1/contacts/<int:cid>", methods=["GET", "PATCH", "DELETE"])
def api_contact(cid):
    if not api_auth():
        return jsonify({"error": "unauthorized"}), 401
    db = get_db()
    if request.method == "GET":
        row = db.execute("SELECT * FROM contacts WHERE id = ?", (cid,)).fetchone()
        if not row:
            return jsonify({"error": "not found"}), 404
        d = dict(row)
        d["fields"] = jload(d["fields"], {})
        d["tags"] = jload(d["tags"], [])
        return jsonify(d)
    if request.method == "PATCH":
        data = request.get_json(force=True)
        row = db.execute("SELECT * FROM contacts WHERE id = ?", (cid,)).fetchone()
        if not row:
            return jsonify({"error": "not found"}), 404
        fields = jload(row["fields"], {})
        fields.update(data.get("fields", {}))
        tags = data.get("tags", jload(row["tags"], []))
        db.execute("UPDATE contacts SET name=COALESCE(?,name), email=COALESCE(?,email), "
                   "phone=COALESCE(?,phone), fields=?, tags=? WHERE id = ?",
                   (data.get("name"), data.get("email"), data.get("phone"),
                    json.dumps(fields), json.dumps(tags), cid))
        db.commit()
        return jsonify({"ok": True})
    db.execute("DELETE FROM contacts WHERE id = ?", (cid,))
    db.commit()
    return jsonify({"ok": True})


@app.route("/api/v1/flows", methods=["GET"])
def api_flows():
    if not api_auth():
        return jsonify({"error": "unauthorized"}), 401
    db = get_db()
    rows = db.execute("SELECT id, name, folder, status, version FROM flows ORDER BY id").fetchall()
    return jsonify([dict(r) for r in rows])


@app.route("/api/v1/send", methods=["POST"])
def api_send():
    """Send a message to a contact (goes through the simulator when no live
    channel credentials are configured)."""
    if not api_auth():
        return jsonify({"error": "unauthorized"}), 401
    db = get_db()
    data = request.get_json(force=True)
    contact_id = data.get("contact_id")
    text = data.get("text", "")
    contact = db.execute("SELECT * FROM contacts WHERE id = ?", (contact_id,)).fetchone()
    if not contact:
        return jsonify({"error": "contact not found"}), 404
    db.execute("INSERT INTO messages (contact_id, channel, direction, kind, text) "
               "VALUES (?, ?, 'out', 'text', ?)", (contact_id, contact["channel"], text))
    db.commit()
    return jsonify({"ok": True, "simulated": True})


@app.route("/api/v1/broadcasts", methods=["POST"])
def api_broadcast():
    if not api_auth():
        return jsonify({"error": "unauthorized"}), 401
    db = get_db()
    data = request.get_json(force=True)
    cur = db.execute("INSERT INTO broadcasts (name, channel, message, segment, status) "
                     "VALUES (?, ?, ?, ?, 'draft')",
                     (data.get("name", "API broadcast"), data.get("channel", "instagram"),
                      data.get("message", ""), json.dumps(data.get("segment", {}))))
    db.commit()
    return jsonify({"id": cur.lastrowid}), 201


@app.route("/api/docs")
@login_required
def api_docs():
    return render_template("api_docs.html")


# ---------------------------------------------------------------------- webhooks
@app.route("/webhook/<channel>", methods=["GET", "POST"])
def webhook_inbound(channel):
    """Inbound webhook for a channel. GET verifies (Meta-style hub.challenge);
    POST accepts a JSON event and runs the flow engine. Without live
    credentials this is the simulator path — fully offline."""
    db = get_db()
    if request.method == "GET":
        return request.args.get("hub.challenge", "ok")
    data = request.get_json(force=True, silent=True) or {}
    kind = data.get("kind") or data.get("type") or "dm"
    text = data.get("text") or data.get("message") or ""
    name = data.get("name") or data.get("sender_name") or "Webhook user"
    external_id = data.get("external_id") or data.get("sender_id") or "webhook-anon"
    engine = Engine(db, ai=ai_engine(db))
    result = handle_inbound(db, engine, channel, kind, text,
                            external_id=external_id, name=name,
                            ad_id=data.get("ad_id"))
    apply_inbox_rules(db, result["contact_id"], channel, text)
    return jsonify({"matched": result["matched"], "flow_id": result.get("flow_id"),
                    "out": result.get("out", [])})


@app.route("/webhook-logs")
@login_required
def webhook_logs_page():
    db = get_db()
    rows = db.execute("SELECT * FROM webhook_logs ORDER BY id DESC LIMIT 50").fetchall()
    return render_template("webhook_logs.html", logs=rows)


# ---------------------------------------------------------------------- PWA
@app.route("/manifest.json")
def manifest():
    return jsonify({
        "name": "ChatLoop", "short_name": "ChatLoop",
        "start_url": "/", "display": "standalone",
        "background_color": "#ffffff", "theme_color": "#6c5ce7",
        "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
                  {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"}],
    })


@app.route("/sw.js")
def service_worker():
    return Response(
        "self.addEventListener('install',e=>{self.skipWaiting()});"
        "self.addEventListener('fetch',e=>{});",
        mimetype="application/javascript")


# ---------------------------------------------------------------------- main
if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", "5000"))
    print("ChatLoop %s — open http://127.0.0.1:%d (login: admin / chatloop)" % (VERSION, port))
    app.run(host="127.0.0.1", port=port, debug=False)
