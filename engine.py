"""ChatLoop flow engine — pure Python, no network, fully offline-testable.

Evaluates triggers against inbound events and executes flow steps:
text / image / video / gallery / buttons / quick replies, data capture,
conditions, randomizer, smart delays, actions, start-another-flow,
send SMS / email steps, AI steps (via the offline AI fallback), webhooks.
"""

import json
import random
import re
import time
from datetime import datetime, timedelta


def _j(value, default=None):
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _norm(text):
    return (text or "").strip().lower()


# ---------------------------------------------------------------- triggers
TRIGGER_TYPES = [
    "ig_comment_any", "ig_comment_keyword", "ig_story_reply", "ig_story_mention",
    "ig_dm_keyword", "follow_to_dm", "live_to_dm", "conversation_starter",
    "default_reply", "fb_post_comment", "messenger_keyword", "ctwa_ad",
    "tiktok_comment_dm",
]


def trigger_matches(trigger, event):
    """trigger: dict with type + config. event: dict with channel, kind, text,
    keyword, ad_id, is_follower_new, etc. Returns True when it fires."""
    ttype = trigger.get("type")
    cfg = _j(trigger.get("config"), {}) or {}
    channel = (event.get("channel") or "").lower()
    kind = (event.get("kind") or "").lower()
    text = _norm(event.get("text"))
    keyword = _norm(cfg.get("keyword"))

    if ttype == "ig_comment_any":
        return channel == "instagram" and kind == "comment"
    if ttype == "ig_comment_keyword":
        return (channel == "instagram" and kind == "comment"
                and (not keyword or keyword in text
                     or any(k in text for k in cfg.get("keywords", []))))
    if ttype == "ig_story_reply":
        return channel == "instagram" and kind == "story_reply"
    if ttype == "ig_story_mention":
        return channel == "instagram" and kind == "story_mention"
    if ttype == "ig_dm_keyword":
        return (channel == "instagram" and kind == "dm"
                and (not keyword or keyword in text))
    if ttype == "follow_to_dm":
        return channel == "instagram" and kind == "follow"
    if ttype == "live_to_dm":
        return channel == "instagram" and kind == "live_comment"
    if ttype == "conversation_starter":
        return kind == "conversation_starter" and (
            not cfg.get("starter") or _norm(cfg.get("starter")) == text
            or not text)
    if ttype == "default_reply":
        return kind == "dm"  # catch-all, evaluated last
    if ttype == "fb_post_comment":
        return channel == "facebook" and kind == "comment"
    if ttype == "messenger_keyword":
        return (channel == "facebook" and kind == "dm"
                and (not keyword or keyword in text))
    if ttype == "ctwa_ad":
        return (channel == "whatsapp" and kind == "ad_click"
                and (not cfg.get("ad_id") or cfg.get("ad_id") == event.get("ad_id")))
    if ttype == "tiktok_comment_dm":
        return channel == "tiktok" and kind in ("comment", "dm")
    return False


def find_triggered_flow(db, event, test_mode=False):
    """Return (flow, trigger) for the best matching trigger, or (None, None).
    Default-reply triggers are only used when nothing else matched.
    test_mode=True matches draft flows too (used by the Simulator)."""
    query = ("SELECT t.*, f.status AS flow_status FROM triggers t "
             "JOIN flows f ON f.id = t.flow_id")
    if not test_mode:
        query += " WHERE f.status = 'live'"
    rows = db.execute(query).fetchall()
    fallback = None
    for row in rows:
        trig = dict(row)
        if trigger_matches(trig, event):
            if trig["type"] == "default_reply":
                fallback = (trig, row)
            else:
                return row["flow_id"], trig
    if fallback:
        return fallback[1]["flow_id"], fallback[0]
    return None, None


# ------------------------------------------------------------------ steps
def _substitute(text, contact, bot_fields):
    """Replace {{first_name}} / {{field}} placeholders."""
    if not text:
        return text
    fields = dict(bot_fields or {})
    fields.update(contact.get("fields") or {})
    fields.setdefault("first_name", contact.get("first_name") or contact.get("name") or "there")
    fields.setdefault("name", contact.get("name") or "there")
    fields.setdefault("channel", contact.get("channel") or "")
    fields.setdefault("email", contact.get("email") or "")
    fields.setdefault("phone", contact.get("phone") or "")

    def repl(m):
        return str(fields.get(m.group(1).strip(), ""))

    return re.sub(r"\{\{\s*([^}]+)\s*\}\}", repl, text)


def _condition_holds(cond, contact, last_answer):
    """cond: {field, operator, value}. Operators: equals, contains, is_set,
    is_not_set, greater_than, less_than, has_tag, not_has_tag."""
    if not cond:
        return True
    field = cond.get("field", "")
    op = cond.get("operator", "equals")
    value = str(cond.get("value", ""))
    if field == "last_answer":
        actual = str(last_answer or "")
    elif field == "tag":
        tags = contact.get("tags") or []
        return (value in tags) if op in ("has_tag", "equals") else (value not in tags)
    else:
        actual = str((contact.get("fields") or {}).get(field, ""))
    if op == "equals":
        return actual.lower() == value.lower()
    if op == "contains":
        return value.lower() in actual.lower()
    if op == "is_set":
        return bool(actual)
    if op == "is_not_set":
        return not actual
    if op == "greater_than":
        try:
            return float(actual) > float(value)
        except ValueError:
            return False
    if op == "less_than":
        try:
            return float(actual) < float(value)
        except ValueError:
            return False
    return True


class Engine:
    """Executes one flow run for one contact. All side effects go through
    the `out` list of outbound messages and the `actions` list so the caller
    (web app / simulator / tests) can persist them."""

    def __init__(self, db, ai=None, rng=None):
        self.db = db
        self.ai = ai
        self.rng = rng or random.Random()

    # -- contact helpers -------------------------------------------------
    def get_contact(self, contact_id):
        row = self.db.execute(
            "SELECT * FROM contacts WHERE id = ?", (contact_id,)).fetchone()
        if not row:
            return None
        c = dict(row)
        c["fields"] = _j(c.get("fields"), {}) or {}
        c["tags"] = _j(c.get("tags"), []) or []
        return c

    def save_contact(self, contact):
        self.db.execute(
            "UPDATE contacts SET fields = ?, tags = ?, name = ?, email = ?, phone = ? "
            "WHERE id = ?",
            (json.dumps(contact.get("fields", {})), json.dumps(contact.get("tags", [])),
             contact.get("name"), contact.get("email"), contact.get("phone"),
             contact["id"]))
        self.db.commit()

    def bot_fields(self):
        rows = self.db.execute(
            "SELECT name, value FROM fields WHERE scope = 'bot'").fetchall()
        return {r["name"]: r["value"] for r in rows}

    # -- main run ---------------------------------------------------------
    def run_flow(self, flow_id, contact_id, inbound_text=None, event=None,
                 depth=0):
        """Run a flow. Returns dict with outbound messages, actions taken,
        and whether a human takeover paused it."""
        if depth > 5:
            return {"out": [], "actions": [], "error": "max flow chain depth"}
        flow = self.db.execute(
            "SELECT * FROM flows WHERE id = ?", (flow_id,)).fetchone()
        contact = self.get_contact(contact_id)
        if not flow or not contact:
            return {"out": [], "actions": [], "error": "flow or contact missing"}
        # Human takeover pauses automation.
        conv = self.db.execute(
            "SELECT paused FROM conversations WHERE contact_id = ? "
            "AND channel = ? ORDER BY id DESC LIMIT 1",
            (contact_id, contact["channel"])).fetchone()
        if conv and conv["paused"]:
            return {"out": [], "actions": [], "paused": True}
        steps = self.db.execute(
            "SELECT * FROM flow_steps WHERE flow_id = ? ORDER BY sort_order, id",
            (flow_id,)).fetchall()
        bot_fields = self.bot_fields()
        out, actions = [], []
        last_answer = inbound_text
        pending_capture = None
        skip_sort = set()
        i = 0
        while i < len(steps):
            step = dict(steps[i])
            if step["sort_order"] in skip_sort:
                skip_sort.discard(step["sort_order"])
                i += 1
                continue
            data = _j(step.get("data"), {}) or {}
            kind = step.get("kind")
            if kind in ("text", "image", "video", "gallery"):
                msg = {"kind": kind,
                       "text": _substitute(data.get("text", ""), contact, bot_fields),
                       "media_url": data.get("media_url", ""),
                       "items": data.get("items", []),
                       "buttons": data.get("buttons", []),
                       "quick_replies": data.get("quick_replies", [])}
                out.append(msg)
                self._log(flow_id, contact_id, "sent", kind)
            elif kind == "capture":
                pending_capture = data
                out.append({"kind": "capture_prompt",
                            "text": _substitute(data.get("prompt", "Please reply:"),
                                                contact, bot_fields),
                            "field": data.get("field", "answer"),
                            "capture_type": data.get("capture_type", "text")})
                # If an inbound answer was supplied with this run, store it now.
                if inbound_text is not None and data.get("field"):
                    contact["fields"][data["field"]] = inbound_text
                    last_answer = inbound_text
                    self.save_contact(contact)
                    inbound_text = None
            elif kind == "condition":
                nxt = None
                other = None
                if _condition_holds(data.get("condition"), contact, last_answer):
                    nxt = data.get("then_step")
                    other = data.get("else_step")
                else:
                    nxt = data.get("else_step")
                    other = data.get("then_step")
                if other is not None:
                    skip_sort.add(other)
                if nxt is not None:
                    # jump to the step with that sort_order
                    for j, s in enumerate(steps):
                        if s["sort_order"] == nxt:
                            i = j
                            break
                    else:
                        i += 1
                    continue
            elif kind == "randomizer":
                variants = data.get("variants") or []
                weights = data.get("weights") or [1] * len(variants)
                chosen = self._weighted_choice(variants, weights)
                actions.append({"action": "randomizer", "chosen": chosen})
                if chosen is not None:
                    for j, s in enumerate(steps):
                        if s["sort_order"] == chosen:
                            i = j
                            break
                    else:
                        i += 1
                    continue
            elif kind == "delay":
                seconds = int(data.get("seconds", 0))
                mode = data.get("mode", "seconds")
                if mode == "until_time" and data.get("time"):
                    target = data["time"]
                    actions.append({"action": "delay_until", "time": target})
                elif mode == "wait_reply":
                    actions.append({"action": "wait_reply"})
                    break  # stop here until the user replies
                else:
                    actions.append({"action": "delay", "seconds": seconds})
                    self.db.execute(
                        "INSERT INTO scheduled_messages (flow_id, contact_id, "
                        "run_at, payload) VALUES (?, ?, ?, ?)",
                        (flow_id, contact_id,
                         (datetime.utcnow() + timedelta(seconds=seconds)).isoformat(),
                         json.dumps({"resume_step": step["sort_order"] + 1})))
                    self.db.commit()
            elif kind == "action":
                self._do_action(data, contact, flow_id, actions, out)
            elif kind == "start_flow":
                target = data.get("flow_id")
                if target and target != flow_id:
                    sub = self.run_flow(target, contact_id, depth=depth + 1)
                    out.extend(sub.get("out", []))
                    actions.extend(sub.get("actions", []))
            elif kind == "send_sms":
                out.append({"kind": "sms",
                            "text": _substitute(data.get("text", ""), contact, bot_fields),
                            "channel": "sms", "simulated": True})
                actions.append({"action": "send_sms"})
            elif kind == "send_email":
                out.append({"kind": "email",
                            "text": _substitute(data.get("text", ""), contact, bot_fields),
                            "subject": data.get("subject", ""),
                            "channel": "email", "simulated": True})
                actions.append({"action": "send_email"})
            elif kind == "ai_step":
                reply = ""
                if self.ai:
                    reply = self.ai.reply(
                        data.get("goal", "collect information"),
                        inbound_text or last_answer or "",
                        contact, bot_fields)
                out.append({"kind": "text", "text": reply, "ai": True})
                self._log(flow_id, contact_id, "sent", "ai_step")
            elif kind == "webhook":
                actions.append({"action": "webhook", "url": data.get("url", ""),
                                "event": data.get("event", "flow_step")})
                self.db.execute(
                    "INSERT INTO webhook_logs (url, event, payload, status) "
                    "VALUES (?, ?, ?, ?)",
                    (data.get("url", ""), data.get("event", "flow_step"),
                     json.dumps({"flow_id": flow_id, "contact_id": contact_id}),
                     "queued"))
                self.db.commit()
            elif kind == "note":
                actions.append({"action": "note", "text": data.get("text", "")})
            i += 1
        self._log(flow_id, contact_id, "completed", "flow")
        return {"out": out, "actions": actions, "pending_capture": pending_capture}

    def _weighted_choice(self, variants, weights):
        if not variants:
            return None
        total = sum(weights) or 1
        pick = self.rng.random() * total
        acc = 0
        for v, w in zip(variants, weights):
            acc += w
            if pick <= acc:
                return v
        return variants[-1]

    def _do_action(self, data, contact, flow_id, actions, out):
        action = data.get("action")
        if action == "add_tag":
            tag = data.get("tag")
            if tag and tag not in contact["tags"]:
                contact["tags"].append(tag)
                self.save_contact(contact)
            actions.append({"action": "add_tag", "tag": tag})
        elif action == "remove_tag":
            tag = data.get("tag")
            if tag in contact["tags"]:
                contact["tags"].remove(tag)
                self.save_contact(contact)
            actions.append({"action": "remove_tag", "tag": tag})
        elif action == "set_field":
            contact["fields"][data.get("field", "")] = data.get("value", "")
            self.save_contact(contact)
            actions.append({"action": "set_field", "field": data.get("field")})
        elif action == "subscribe_sequence":
            seq_id = data.get("sequence_id")
            if seq_id:
                self.db.execute(
                    "INSERT OR IGNORE INTO sequence_enrollments "
                    "(sequence_id, contact_id, next_step, status) VALUES (?, ?, 0, 'active')",
                    (seq_id, contact["id"]))
                self.db.commit()
            actions.append({"action": "subscribe_sequence", "sequence_id": seq_id})
        elif action == "notify_admin":
            actions.append({"action": "notify_admin",
                            "message": data.get("message", "Flow action fired")})
        elif action == "open_conversation":
            self.db.execute(
                "UPDATE conversations SET status = 'open' WHERE contact_id = ?",
                (contact["id"],))
            self.db.commit()
            actions.append({"action": "open_conversation"})
        elif action == "add_to_sheet":
            actions.append({"action": "add_to_sheet",
                            "sheet": data.get("sheet", "Contacts")})
        elif action == "set_label":
            actions.append({"action": "set_label", "label": data.get("label")})
        elif action == "send_coupon":
            actions.append({"action": "send_coupon", "code": data.get("code")})
            out.append({"kind": "text",
                        "text": "Your coupon code: %s" % data.get("code", "")})

    def _log(self, flow_id, contact_id, event, detail):
        self.db.execute(
            "INSERT INTO analytics_events (flow_id, contact_id, event, detail) "
            "VALUES (?, ?, ?, ?)", (flow_id, contact_id, event, detail))
        self.db.commit()


def handle_inbound(db, engine, channel, kind, text, contact_id=None,
                   external_id=None, name=None, ad_id=None, test_mode=False):
    """Full inbound pipeline: find/create contact, match trigger, run flow.
    Returns dict describing what happened (used by simulator + webhooks)."""
    if contact_id is None:
        row = db.execute(
            "SELECT id FROM contacts WHERE channel = ? AND external_id = ?",
            (channel, external_id or "sim-%s" % (name or "anon"))).fetchone()
        if row:
            contact_id = row["id"]
        else:
            cur = db.execute(
                "INSERT INTO contacts (name, channel, external_id, fields, tags) "
                "VALUES (?, ?, ?, '{}', '[]')",
                (name or "Simulator user", channel,
                 external_id or "sim-%s" % (name or "anon")))
            db.commit()
            contact_id = cur.lastrowid
    contact = engine.get_contact(contact_id)
    event = {"channel": channel, "kind": kind, "text": text, "ad_id": ad_id}
    flow_id, trig = find_triggered_flow(db, event, test_mode=test_mode)
    db.execute(
        "INSERT INTO messages (contact_id, channel, direction, kind, text) "
        "VALUES (?, ?, 'in', ?, ?)", (contact_id, channel, kind, text or ""))
    db.execute(
        "INSERT OR IGNORE INTO conversations (contact_id, channel, status) "
        "VALUES (?, ?, 'open')", (contact_id, channel))
    db.commit()
    if not flow_id:
        return {"contact_id": contact_id, "flow_id": None, "out": [],
                "matched": False}
    result = engine.run_flow(flow_id, contact_id, inbound_text=text, event=event)
    for msg in result.get("out", []):
        db.execute(
            "INSERT INTO messages (contact_id, channel, direction, kind, text) "
            "VALUES (?, ?, 'out', ?, ?)",
            (contact_id, channel, msg.get("kind", "text"),
             msg.get("text", "")[:2000]))
    db.commit()
    return {"contact_id": contact_id, "flow_id": flow_id,
            "trigger": trig.get("type") if trig else None,
            "out": result.get("out", []), "actions": result.get("actions", []),
            "matched": True, "paused": result.get("paused", False)}
