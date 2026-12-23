"""ChatLoop AI — bring-your-own-key slots with a deterministic offline
fallback so every AI feature is testable with no key and no network.

When an OpenAI-compatible API key is configured (Settings -> AI), requests
go to that endpoint. Otherwise the offline fallback answers from intent
rules and templates. Nothing here calls a paid service by default.
"""

import json
import re
import urllib.request

INTENTS = {
    "pricing": ["price", "cost", "how much", "pricing", "plan", "expensive", "cheap"],
    "hours": ["open", "hours", "when are you", "timing", "closed"],
    "location": ["where", "location", "address", "directions", "near"],
    "booking": ["book", "appointment", "reserve", "schedule", "slot"],
    "support": ["help", "problem", "issue", "broken", "refund", "cancel", "support"],
    "greeting": ["hi", "hello", "hey", "good morning", "good afternoon"],
    "thanks": ["thank", "thanks", "great", "awesome", "love it"],
    "buy": ["buy", "purchase", "order", "checkout", "discount", "coupon", "offer"],
}


def detect_intent(text):
    t = (text or "").lower()
    for intent, keywords in INTENTS.items():
        if any(k in t for k in keywords):
            return intent
    return "general"


class AIEngine:
    def __init__(self, settings=None):
        self.settings = settings or {}
        self.api_key = self.settings.get("ai_api_key", "")
        self.api_base = self.settings.get("ai_api_base",
                                          "https://api.openai.com/v1")
        self.model = self.settings.get("ai_model", "gpt-4o-mini")
        self.enabled = bool(self.settings.get("ai_enabled"))

    # -- live call (BYOK only) -------------------------------------------
    def _live(self, system, user):
        if not self.api_key:
            return None
        try:
            payload = json.dumps({
                "model": self.model,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}],
                "temperature": 0.7,
            }).encode()
            req = urllib.request.Request(
                self.api_base.rstrip("/") + "/chat/completions",
                data=payload,
                headers={"Authorization": "Bearer " + self.api_key,
                         "Content-Type": "application/json"},
                method="POST")
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode())
            return data["choices"][0]["message"]["content"].strip()
        except Exception:
            return None  # fall back to offline mode on any error

    # -- offline fallback --------------------------------------------------
    def _offline_reply(self, goal, text, contact):
        intent = detect_intent(text)
        name = (contact or {}).get("first_name") or (contact or {}).get("name") or "there"
        replies = {
            "pricing": "Hi %s! Our plans start free — you can see the full pricing on our website. Want me to send you the link?" % name,
            "hours": "Hi %s! We're open Mon–Sat, 9am–6pm. Anything else I can help with?" % name,
            "location": "Hi %s! You can find us via the link in our bio — want directions?" % name,
            "booking": "Great, %s — I can help you book. What day works best for you?" % name,
            "support": "Sorry about that, %s — I've flagged this for our team and someone will reply shortly." % name,
            "greeting": "Hi %s! Great to hear from you. How can I help today?" % name,
            "thanks": "You're very welcome, %s! Anything else?" % name,
            "buy": "Happy to help, %s! Here's the link to check out — let me know if you need anything." % name,
            "general": "Thanks for your message, %s! %s — could you tell me a little more so I can help?" % (name, goal or "I'm here to help"),
        }
        return replies[intent]

    def reply(self, goal, text, contact=None, bot_fields=None):
        """AI Replies / AI Step: answer a DM toward a goal."""
        if self.enabled:
            live = self._live(
                "You are a helpful business assistant. Goal: %s. Answer briefly, friendly, in the user's language." % goal,
                text or "")
            if live:
                return live
        return self._offline_reply(goal, text, contact or {})

    def comment_reply(self, comment, style_examples=None):
        """AI Comments: reply to a comment in the account's past style."""
        if self.enabled:
            live = self._live(
                "Reply to this social media comment briefly and warmly, in the account owner's voice.",
                comment or "")
            if live:
                return live
        intent = detect_intent(comment)
        if intent == "thanks":
            return "Thank you so much! Means a lot 🙌"
        if intent == "pricing":
            return "Thanks for asking! I'll DM you the details right now 📩"
        if intent == "buy":
            return "Yes! Link is in the bio — DM me if you need help 👆"
        return "Thanks for the comment! I've sent you a DM with more info 📩"

    def improve_text(self, text, tone="friendly"):
        """AI Text Improver: rewrite a message."""
        if self.enabled:
            live = self._live(
                "Rewrite this message to sound %s, keeping the meaning and any links/placeholders." % tone,
                text or "")
            if live:
                return live
        t = (text or "").strip()
        if not t:
            return t
        t = t[0].upper() + t[1:]
        if tone == "friendly" and "!" not in t:
            t = t.rstrip(".") + "! 😊"
        if tone == "short":
            t = re.sub(r"\s+", " ", t)
            if len(t) > 120:
                t = t[:117].rstrip() + "…"
        return t

    def goal_followup(self, goal, history):
        """AI Goals: next follow-up message toward a goal (leads/followers)."""
        steps = {
            "leads": "Quick one — want me to send you the free guide? Just reply YES and I'll DM it over 📩",
            "followers": "Loving this chat! If you found it useful, hit follow so you don't miss the next one 🙌",
            "sales": "Just checking in — the offer is still live today. Want me to hold one for you?",
            "booking": "Still thinking it over? I can hold a slot for you — which day suits you best?",
        }
        return steps.get((goal or "leads").lower(),
                         "Just following up — anything I can help with?")

    def build_flow_from_goal(self, description):
        """AI Flow Builder Assistant: generate a flow definition from a
        plain-language goal description (offline, template-based)."""
        desc = (description or "").lower()
        if any(k in desc for k in ("giveaway", "contest", "win")):
            kind = "giveaway"
        elif any(k in desc for k in ("lead magnet", "free guide", "ebook", "pdf")):
            kind = "lead_magnet"
        elif any(k in desc for k in ("cart", "abandoned", "checkout")):
            kind = "cart_recovery"
        elif any(k in desc for k in ("book", "appointment", "consult")):
            kind = "booking"
        elif any(k in desc for k in ("faq", "question", "support")):
            kind = "faq"
        elif any(k in desc for k in ("welcome", "new follower", "hello")):
            kind = "welcome"
        else:
            kind = "welcome"
        return kind

    def inbox_suggest(self, message):
        """Inbox AI: suggest a reply for a human agent."""
        intent = detect_intent(message)
        suggestions = {
            "pricing": ["Our plans start free — here's the pricing link.",
                        "Happy to walk you through the plans — which fits you best?"],
            "support": ["Sorry about that — let me look into it right away.",
                        "Thanks for flagging this, I'll get it sorted for you."],
            "booking": ["Sure — what day and time works for you?",
                        "I can book that in now, just confirm the time."],
            "greeting": ["Hi there! How can I help today?",
                         "Hey! Great to hear from you."],
        }
        return suggestions.get(intent, ["Thanks for reaching out! How can I help?",
                                        "Got it — let me check that for you."])
