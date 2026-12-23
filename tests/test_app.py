"""ChatLoop tests — all offline, no network, no live accounts."""
import io
import json
import os
import random
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app as appmod
from engine import Engine, trigger_matches, find_triggered_flow, handle_inbound
from ai import AIEngine, detect_intent


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "test.db"
    appmod.DB_PATH = str(path)
    appmod.init_db()
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    yield conn
    conn.close()


@pytest.fixture()
def client(db):
    appmod.app.config["TESTING"] = True
    with appmod.app.test_client() as c:
        yield c


def login(client):
    return client.post("/login", data={"username": "admin", "password": "chatloop"},
                       follow_redirects=True)


def make_contact(db, name="Asha", channel="instagram", tags=None, fields=None):
    cur = db.execute(
        "INSERT INTO contacts (name, first_name, channel, external_id, fields, tags) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (name, name.split()[0], channel, "ext-" + name.lower(),
         json.dumps(fields or {}), json.dumps(tags or [])))
    db.commit()
    return cur.lastrowid


def make_flow(db, name="Test Flow", steps=None, trigger=None, status="live"):
    cur = db.execute("INSERT INTO flows (name, status) VALUES (?, ?)", (name, status))
    fid = cur.lastrowid
    for i, (kind, data) in enumerate(steps or [("text", {"text": "Hello {{first_name}}!"})]):
        db.execute("INSERT INTO flow_steps (flow_id, kind, data, x, y, sort_order) "
                   "VALUES (?, ?, ?, 40, 40, ?)", (fid, kind, json.dumps(data), i))
    if trigger:
        db.execute("INSERT INTO triggers (flow_id, type, config) VALUES (?, ?, ?)",
                   (fid, trigger[0], json.dumps(trigger[1] or {})))
    db.commit()
    return fid


# ------------------------------------------------------------------ triggers
@pytest.mark.parametrize("ttype,event,expected", [
    ("ig_comment_any", {"channel": "instagram", "kind": "comment", "text": "hi"}, True),
    ("ig_comment_any", {"channel": "instagram", "kind": "dm", "text": "hi"}, False),
    ("ig_comment_keyword", {"channel": "instagram", "kind": "comment", "text": "send guide please"}, True),
    ("ig_story_reply", {"channel": "instagram", "kind": "story_reply", "text": "❤️"}, True),
    ("ig_story_mention", {"channel": "instagram", "kind": "story_mention", "text": ""}, True),
    ("ig_dm_keyword", {"channel": "instagram", "kind": "dm", "text": "price please"}, True),
    ("follow_to_dm", {"channel": "instagram", "kind": "follow", "text": ""}, True),
    ("live_to_dm", {"channel": "instagram", "kind": "live_comment", "text": "hi"}, True),
    ("conversation_starter", {"channel": "instagram", "kind": "conversation_starter", "text": ""}, True),
    ("default_reply", {"channel": "instagram", "kind": "dm", "text": "random"}, True),
    ("fb_post_comment", {"channel": "facebook", "kind": "comment", "text": "nice"}, True),
    ("messenger_keyword", {"channel": "facebook", "kind": "dm", "text": "help"}, True),
    ("ctwa_ad", {"channel": "whatsapp", "kind": "ad_click", "text": "", "ad_id": "ad1"}, True),
    ("tiktok_comment_dm", {"channel": "tiktok", "kind": "comment", "text": "wow"}, True),
    ("tiktok_comment_dm", {"channel": "tiktok", "kind": "dm", "text": "hi"}, True),
])
def test_trigger_matching(ttype, event, expected):
    cfg = {"keyword": "guide"} if "keyword" in ttype else {}
    if ttype == "ig_dm_keyword":
        cfg = {"keyword": "price"}
    if ttype == "messenger_keyword":
        cfg = {"keyword": "help"}
    if ttype == "ctwa_ad":
        cfg = {"ad_id": "ad1"}
    assert trigger_matches({"type": ttype, "config": cfg}, event) is expected


def test_default_reply_is_fallback(db):
    make_flow(db, "Keyword", [("text", {"text": "kw"})],
              trigger=("ig_dm_keyword", {"keyword": "price"}))
    make_flow(db, "Fallback", [("text", {"text": "fallback"})],
              trigger=("default_reply", {}))
    fid, _ = find_triggered_flow(db, {"channel": "instagram", "kind": "dm", "text": "price?"})
    assert db.execute("SELECT name FROM flows WHERE id=?", (fid,)).fetchone()["name"] == "Keyword"
    fid, _ = find_triggered_flow(db, {"channel": "instagram", "kind": "dm", "text": "something else"})
    assert db.execute("SELECT name FROM flows WHERE id=?", (fid,)).fetchone()["name"] == "Fallback"


def test_no_trigger_no_flow(db):
    fid, trig = find_triggered_flow(db, {"channel": "instagram", "kind": "dm", "text": "hi"})
    assert fid is None and trig is None


# ------------------------------------------------------------------ engine
def test_flow_text_and_substitution(db):
    cid = make_contact(db, fields={"city": "Mumbai"})
    fid = make_flow(db, steps=[("text", {"text": "Hi {{first_name}} from {{city}}!"})])
    eng = Engine(db)
    out = eng.run_flow(fid, cid)
    assert out["out"][0]["text"] == "Hi Asha from Mumbai!"


def test_condition_branching(db):
    cid = make_contact(db, tags=["vip"])
    fid = make_flow(db, steps=[
        ("condition", {"condition": {"field": "tag", "operator": "has_tag", "value": "vip"},
                       "then_step": 1, "else_step": 2}),
        ("text", {"text": "VIP offer!"}),
        ("text", {"text": "Regular offer."}),
    ])
    eng = Engine(db)
    out = eng.run_flow(fid, cid)
    assert [m["text"] for m in out["out"]] == ["VIP offer!"]
    cid2 = make_contact(db, name="Ravi")
    out = eng.run_flow(fid, cid2)
    assert [m["text"] for m in out["out"]] == ["Regular offer."]


def test_randomizer_distribution(db):
    cid = make_contact(db)
    fid = make_flow(db, steps=[
        ("randomizer", {"variants": [1, 2], "weights": [50, 50]}),
        ("text", {"text": "A"}),
        ("text", {"text": "B"}),
    ])
    eng = Engine(db, rng=random.Random(42))
    seen = set()
    for _ in range(60):
        out = eng.run_flow(fid, cid)
        seen.add(out["out"][0]["text"])
    assert seen == {"A", "B"}  # both variants reached


def test_delay_records_scheduled_message(db):
    cid = make_contact(db)
    fid = make_flow(db, steps=[
        ("text", {"text": "first"}),
        ("delay", {"seconds": 3600, "mode": "seconds"}),
        ("text", {"text": "second"}),
    ])
    eng = Engine(db)
    out = eng.run_flow(fid, cid)
    assert any(a["action"] == "delay" and a["seconds"] == 3600 for a in out["actions"])
    assert db.execute("SELECT COUNT(*) c FROM scheduled_messages").fetchone()["c"] == 1


def test_wait_reply_stops_flow(db):
    cid = make_contact(db)
    fid = make_flow(db, steps=[
        ("text", {"text": "question?"}),
        ("delay", {"seconds": 0, "mode": "wait_reply"}),
        ("text", {"text": "after reply"}),
    ])
    eng = Engine(db)
    out = eng.run_flow(fid, cid)
    assert [m["text"] for m in out["out"]] == ["question?"]
    assert any(a["action"] == "wait_reply" for a in out["actions"])


def test_capture_stores_field(db):
    cid = make_contact(db)
    fid = make_flow(db, steps=[
        ("capture", {"prompt": "Email?", "field": "email", "capture_type": "email"}),
        ("text", {"text": "Thanks {{email}}"}),
    ])
    eng = Engine(db)
    out = eng.run_flow(fid, cid, inbound_text="asha@example.com")
    contact = eng.get_contact(cid)
    assert contact["fields"]["email"] == "asha@example.com"
    assert out["out"][-1]["text"] == "Thanks asha@example.com"


def test_action_steps(db):
    cid = make_contact(db)
    fid = make_flow(db, steps=[
        ("action", {"action": "add_tag", "tag": "lead"}),
        ("action", {"action": "set_field", "field": "interest", "value": "shoes"}),
        ("text", {"text": "done"}),
    ])
    eng = Engine(db)
    eng.run_flow(fid, cid)
    contact = eng.get_contact(cid)
    assert "lead" in contact["tags"]
    assert contact["fields"]["interest"] == "shoes"


def test_start_another_flow_chains(db):
    cid = make_contact(db)
    fid2 = make_flow(db, "Second", steps=[("text", {"text": "second flow"})])
    fid1 = make_flow(db, "First", steps=[
        ("text", {"text": "first flow"}),
        ("start_flow", {"flow_id": fid2}),
    ])
    eng = Engine(db)
    out = eng.run_flow(fid1, cid)
    assert [m["text"] for m in out["out"]] == ["first flow", "second flow"]


def test_human_takeover_pauses_flow(db):
    cid = make_contact(db)
    db.execute("INSERT INTO conversations (contact_id, channel, paused) VALUES (?, 'instagram', 1)",
               (cid,))
    db.commit()
    fid = make_flow(db)
    eng = Engine(db)
    out = eng.run_flow(fid, cid)
    assert out.get("paused") is True and out["out"] == []


def test_ai_step_offline(db):
    cid = make_contact(db)
    fid = make_flow(db, steps=[("ai_step", {"goal": "help the customer"})])
    eng = Engine(db, ai=AIEngine({}))
    out = eng.run_flow(fid, cid, inbound_text="how much does it cost?")
    assert out["out"] and "price" in out["out"][0]["text"].lower() or "plans" in out["out"][0]["text"].lower()


# ------------------------------------------------------------------ simulator
def test_simulator_runs_draft_flows_but_webhook_does_not(client, db):
    # Draft flow: simulator (test mode) matches it, live webhook does not.
    make_flow(db, "Draft Guide", [("text", {"text": "draft reply"})],
              trigger=("ig_comment_keyword", {"keyword": "guide"}), status="draft")
    eng = Engine(db, ai=AIEngine({}))
    result = handle_inbound(db, eng, "instagram", "comment", "send guide",
                            external_id="sim-9", name="Sim", test_mode=True)
    assert result["matched"] is True
    result = handle_inbound(db, eng, "instagram", "comment", "send guide",
                            external_id="sim-10", name="Sim2")
    assert result["matched"] is False


def test_simulator_end_to_end(db):
    make_flow(db, "Guide", [("text", {"text": "Here is your guide!"}),
                            ("action", {"action": "add_tag", "tag": "lead"})],
              trigger=("ig_comment_keyword", {"keyword": "guide"}))
    eng = Engine(db, ai=AIEngine({}))
    result = handle_inbound(db, eng, "instagram", "comment", "please send guide",
                            external_id="sim-1", name="Sim User")
    assert result["matched"] is True
    assert result["out"][0]["text"] == "Here is your guide!"
    contact = eng.get_contact(result["contact_id"])
    assert "lead" in contact["tags"]
    assert db.execute("SELECT COUNT(*) c FROM messages WHERE contact_id=?",
                      (result["contact_id"],)).fetchone()["c"] >= 2


def test_inbox_rules_auto_assign(db):
    cid = make_contact(db)
    db.execute("INSERT INTO conversations (contact_id, channel) VALUES (?, 'instagram')", (cid,))
    db.execute("INSERT INTO inbox_rules (name, condition_json, assign_to, label) "
               "VALUES ('pricing', ?, 'admin', 'sales')",
               (json.dumps({"channel": "instagram", "keyword": "price"}),))
    db.commit()
    rule = appmod.apply_inbox_rules(db, cid, "instagram", "what is the price?")
    assert rule == "pricing"
    conv = db.execute("SELECT * FROM conversations WHERE contact_id=?", (cid,)).fetchone()
    assert conv["assigned_to"] == "admin"
    assert "sales" in json.loads(conv["labels"])


# ------------------------------------------------------------------ contacts
def test_csv_import_and_export(client, db):
    login(client)
    csv_text = "name,email,phone,channel,tags\nAsha,asha@example.com,9999999999,instagram,lead;vip\nRavi,ravi@example.com,,whatsapp,lead\n"
    r = client.post("/contacts/import", data={"csv_text": csv_text}, follow_redirects=True)
    assert b"Imported 2" in r.data
    assert db.execute("SELECT COUNT(*) c FROM contacts").fetchone()["c"] == 2
    r = client.get("/contacts/export")
    assert r.status_code == 200
    assert b"asha@example.com" in r.data and b"ravi@example.com" in r.data


def test_segmentation_by_tag_and_field(client, db):
    make_contact(db, "Asha", tags=["lead"], fields={"interest": "shoes"})
    make_contact(db, "Ravi", tags=["customer"], fields={"interest": "hats"})
    login(client)
    r = client.get("/segments?tag=lead")
    assert b"Asha" in r.data and b"Ravi" not in r.data
    r = client.get("/segments?field=interest&value=hats")
    assert b"Ravi" in r.data and b"Asha" not in r.data


# ------------------------------------------------------------------ broadcasts / sequences
def test_broadcast_send_to_segment(client, db):
    make_contact(db, "Asha", channel="instagram", tags=["lead"])
    make_contact(db, "Ravi", channel="instagram", tags=["customer"])
    make_contact(db, "Meera", channel="whatsapp", tags=["lead"])
    login(client)
    client.post("/broadcasts", data={"name": "Sale", "channel": "instagram",
                                     "message": "Big sale!", "tag": "lead"})
    bid = db.execute("SELECT id FROM broadcasts").fetchone()["id"]
    client.post(f"/broadcasts/{bid}/send")
    b = db.execute("SELECT * FROM broadcasts WHERE id=?", (bid,)).fetchone()
    assert b["status"] == "sent" and b["sent_count"] == 1  # only Asha: IG + lead tag


def test_broadcast_run_due_sends_scheduled(client, db):
    make_contact(db, "Asha", channel="instagram", tags=["lead"])
    login(client)
    client.post("/broadcasts", data={"name": "Timed", "channel": "instagram",
                                     "message": "Hello!", "tag": "",
                                     "scheduled_at": "2020-01-01T00:00"})
    r = client.post("/broadcasts/run-due")
    assert r.get_json()["sent_broadcasts"] == 1
    b = db.execute("SELECT * FROM broadcasts").fetchone()
    assert b["status"] == "sent" and b["sent_count"] == 1


def test_sequence_enrollment_and_due_run(client, db):
    cid = make_contact(db)
    login(client)
    client.post("/sequences", data={"name": "Welcome drip",
                                    "message": ["Day 1 hello", "Day 2 follow-up"],
                                    "delay_hours": ["0", "24"]})
    sid = db.execute("SELECT id FROM sequences").fetchone()["id"]
    db.execute("INSERT INTO sequence_enrollments (sequence_id, contact_id, next_step, status) "
               "VALUES (?, ?, 0, 'active')", (sid, cid))
    db.commit()
    r = client.post("/sequences/run-due")
    assert r.get_json()["sent"] == 1
    assert db.execute("SELECT COUNT(*) c FROM messages WHERE kind='sequence'").fetchone()["c"] == 1


# ------------------------------------------------------------------ AI offline
def test_ai_intents_and_improver():
    assert detect_intent("how much does it cost?") == "pricing"
    assert detect_intent("can I book an appointment?") == "booking"
    assert detect_intent("hello there") == "greeting"
    ai = AIEngine({})
    assert "plans" in ai.reply("help", "what is the price?", {}).lower()
    improved = ai.improve_text("hello there", tone="friendly")
    assert improved.startswith("Hello")
    assert ai.comment_reply("thank you so much") != ""
    assert ai.inbox_suggest("what is the price?") != []
    assert ai.build_flow_from_goal("run a giveaway") == "giveaway"
    assert "follow" in ai.goal_followup("followers", []).lower()


# ------------------------------------------------------------------ web app + API
def test_login_required(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 302 and "/login" in r.headers["Location"]


def test_dashboard_and_pages_load(client):
    login(client)
    for path in ["/", "/flows", "/templates", "/triggers", "/channels", "/inbox",
                 "/simulator", "/contacts", "/broadcasts", "/sequences", "/growth",
                 "/ecommerce", "/analytics", "/integrations", "/ai", "/settings",
                 "/api/docs", "/webhook-logs", "/fields", "/segments"]:
        r = client.get(path)
        assert r.status_code == 200, path


def test_flow_builder_save_and_version(client, db):
    login(client)
    client.post("/flows/new", data={"name": "Builder Test", "folder": "General"})
    fid = db.execute("SELECT id FROM flows").fetchone()["id"]
    r = client.post(f"/flows/{fid}/save", json={
        "name": "Builder Test",
        "steps": [{"kind": "text", "data": {"text": "v2"}, "x": 40, "y": 40},
                  {"kind": "condition", "data": {"condition": {"field": "tag", "operator": "has_tag", "value": "vip"}}, "x": 360, "y": 40}]})
    assert r.status_code == 200 and r.get_json()["ok"] is True
    assert db.execute("SELECT COUNT(*) c FROM flow_versions WHERE flow_id=?", (fid,)).fetchone()["c"] == 1
    assert db.execute("SELECT COUNT(*) c FROM flow_steps WHERE flow_id=?", (fid,)).fetchone()["c"] == 2


def test_template_instantiation(client, db):
    login(client)
    r = client.post("/templates/giveaway/use", follow_redirects=True)
    assert r.status_code == 200
    assert db.execute("SELECT COUNT(*) c FROM flows").fetchone()["c"] == 1
    assert db.execute("SELECT COUNT(*) c FROM triggers").fetchone()["c"] == 1
    assert db.execute("SELECT COUNT(*) c FROM flow_steps").fetchone()["c"] == 4


def test_webhook_inbound_runs_flow(client, db):
    make_flow(db, "WA", [("text", {"text": "Welcome to WhatsApp!"})],
              trigger=("ctwa_ad", {"ad_id": "ad1"}))
    r = client.post("/webhook/whatsapp", json={"kind": "ad_click", "text": "",
                                               "name": "Ad Clicker", "external_id": "wa-1",
                                               "ad_id": "ad1"})
    assert r.status_code == 200
    data = r.get_json()
    assert data["matched"] is True
    assert data["out"][0]["text"] == "Welcome to WhatsApp!"
    r = client.get("/webhook/whatsapp?hub.challenge=abc123")
    assert r.data == b"abc123"


def test_rest_api_crud(client, db):
    db.execute("INSERT INTO api_keys (key, name) VALUES ('cl_testkey', 'test')")
    db.commit()
    h = {"X-API-Key": "cl_testkey"}
    r = client.post("/api/v1/contacts", json={"name": "API User", "email": "api@example.com",
                                              "channel": "telegram"}, headers=h)
    assert r.status_code == 201
    cid = r.get_json()["id"]
    r = client.get(f"/api/v1/contacts/{cid}", headers=h)
    assert r.get_json()["name"] == "API User"
    r = client.patch(f"/api/v1/contacts/{cid}", json={"tags": ["api"]}, headers=h)
    assert r.status_code == 200
    r = client.get("/api/v1/contacts", headers=h)
    assert len(r.get_json()) == 1
    r = client.post("/api/v1/send", json={"contact_id": cid, "text": "hello"}, headers=h)
    assert r.get_json()["ok"] is True
    r = client.get("/api/v1/contacts", headers={})
    assert r.status_code == 401
    r = client.delete(f"/api/v1/contacts/{cid}", headers=h)
    assert r.status_code == 200


def test_growth_qr_and_ref(client, db):
    login(client)
    client.post("/growth", data={"kind": "qr", "name": "Packaging QR", "target_flow_id": ""})
    tool = db.execute("SELECT * FROM growth_tools").fetchone()
    assert tool["code"] and tool["url"].endswith("/r/" + tool["code"])
    r = client.get(f"/r/{tool['code']}")
    assert r.status_code == 200
    r = client.get(f"/growth/{tool['id']}/qr")
    assert r.status_code == 200


def test_landing_page_optin_runs_flow(client, db):
    fid = make_flow(db, "Landing Flow", [("text", {"text": "Welcome!"})])
    db.execute("INSERT INTO landing_pages (slug, title, text, flow_id) VALUES ('free-guide', 'Free Guide', 'Get it', ?)",
               (fid,))
    db.commit()
    r = client.post("/landing/free-guide", data={"name": "Lena", "email": "lena@example.com"})
    assert r.status_code == 200 and b"You're in" in r.data
    assert db.execute("SELECT COUNT(*) c FROM contacts WHERE email='lena@example.com'").fetchone()["c"] == 1


def test_analytics_conversion(client, db):
    login(client)
    client.post("/analytics/conversion", data={"name": "purchase", "value": "49.99"})
    row = db.execute("SELECT * FROM conversion_events").fetchone()
    assert row["name"] == "purchase" and row["value"] == 49.99


def test_all_templates_instantiate(db):
    for key in appmod.FLOW_TEMPLATES:
        fid = appmod.instantiate_template(db, key)
        steps = db.execute("SELECT COUNT(*) c FROM flow_steps WHERE flow_id=?", (fid,)).fetchone()["c"]
        assert steps >= 2, key
    assert len(appmod.FLOW_TEMPLATES) >= 8
