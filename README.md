# ChatLoop — free chat marketing automation

A clean-room, MIT-licensed clone of ManyChat-style chat marketing automation:
comment-to-DM, WhatsApp flows, a visual Flow Builder, AI steps, a unified
inbox, broadcasts & drip sequences, growth tools, contacts/CRM, e-commerce,
analytics, integrations and a public REST API — all in one free app.

**No live account needed to try it.** Every channel ships with an offline
simulator, so you can run flows end-to-end with zero setup.

## Quick start

```bash
pip install -r requirements.txt
python app.py
# open http://127.0.0.1:5000 — login: admin / chatloop
```

Change the default password after first login (Team → add a new owner user,
then delete the default, or change it in the database). The SQLite database
`chatloop.db` is created automatically on first run.

## What it does

- **7 channels** — Instagram, Facebook Messenger, WhatsApp, TikTok, Telegram,
  SMS (Twilio BYOK), Email (SMTP BYOK). Each has a credentials slot plus a
  built-in offline simulator.
- **13 triggers** — comment-to-DM (any + keyword), story reply, story mention,
  DM keyword, follow-to-DM, live-to-DM, conversation starters, default reply,
  Facebook post comment, Messenger keyword, click-to-WhatsApp ads,
  TikTok comment/DM.
- **Visual Flow Builder** — drag-and-drop canvas (no paid libraries): text /
  image / video / gallery blocks, buttons & quick replies, data capture,
  conditions, randomizer (up to 6 variants, %), smart delays, action steps,
  start-another-flow, send SMS/email steps, AI steps, webhooks, notes,
  auto-arrange, version history, duplicate/copy, sub-flows (via start-flow),
  and a 10-template library (welcome, lead magnet, giveaway, FAQ, booking,
  cart recovery, story reply, comment-to-DM, WhatsApp welcome, TikTok DM).
- **AI (8 features)** — AI replies, AI comments, AI goals, AI step, AI
  flow-builder assistant, AI intents, AI text improver, Inbox AI. All are
  bring-your-own-key (OpenAI-compatible endpoint, Settings → AI) with a
  deterministic offline fallback, so everything is testable without a key.
  > Pricing caveat: one Dec 2026 source claims the original's AI is a
  > $29/mo add-on; most sources say Pro-included. ChatLoop's AI is free
  > (BYOK) either way.
- **Inbox** — unified multi-channel inbox, human takeover (pause automation),
  assignment, custom labels, inbox rules (auto-routing), multi-user, agent
  analytics. A responsive PWA (installable on your phone) stands in for
  native mobile apps.
- **Broadcasts & sequences** — broadcasts, scheduled broadcasts (POST
  `/broadcasts/run-due` sends the due ones), drip sequences, segmentation,
  WhatsApp template broadcasts.
- **Growth tools** — QR codes, ref URLs, landing pages, website widget embed
  snippet, Facebook Ads CTA, follow gate, Rewind for missed comments.
- **Contacts & CRM** — tags, user/bot/system fields, segmentation, unified
  cross-channel profiles, CSV import/export.
- **E-commerce** — Shopify abandoned-cart recovery flow + order notifications
  (BYOK), product catalog in chat, in-chat payments via Stripe/PayPal (BYOK),
  personalized coupons.
- **Analytics** — per-flow delivery/completion, conversion events, insights
  funnel, link click tracking, geographic analytics.
- **Integrations** — Google Sheets, Mailchimp, ActiveCampaign, Klaviyo, Kit,
  Flodesk, HubSpot, Calendly, Google Calendar, Zapier, Make, Shopify, Stripe,
  PayPal, Hotmart, Twilio, SMTP — all BYOK; sync is simulated offline until
  your own key is added.
- **Team & admin** — roles & permissions (owner/admin/editor/agent/viewer),
  multiple users/seats, folders, version history, overage/limit controls with
  a dashboard warning.
- **Public REST API** — contacts, flows, send, broadcasts (`/api/docs`),
  plus inbound webhooks at `/webhook/<channel>` (Meta-style
  `hub.challenge` verification on GET).

## Try a flow in 60 seconds

1. Log in, open **Templates**, use the **Lead Magnet** template.
2. Set the flow **live** (Flows → Go live).
3. Open the **Simulator**, choose Instagram → Comment, type `guide`, run.
4. Watch the bot reply, capture your email and tag you `lead`.
5. Open the **Inbox** to see the conversation.

## Tests

```bash
python -m pytest tests/ -q
# 46 tests, all offline: triggers, conditions, randomizer, delays,
# sequences, contacts/tags/fields, broadcasts, CSV import/export,
# REST API, simulator end-to-end, AI fallback, webhooks.
```

## Not yet tested — you can test it yourself

- Live Instagram / Messenger / WhatsApp / TikTok delivery (needs Meta App
  Review approval and your own page / WhatsApp Business number).
- Live TikTok DM automation (needs TikTok partner approval).
- Real-phone SMS delivery via Twilio (needs your own Twilio account).
- Real email sending via SMTP (needs your own SMTP server).
- Live Shopify / Stripe / PayPal / Google Sheets / Mailchimp etc. sync
  (needs your own API keys — the code paths are implemented, the live
  calls are not run here).
- Native mobile apps (ChatLoop ships a PWA instead; install it from your
  phone browser).

## Physical-only shortcomings

- Meta App Review / TikTok partner approval is your own account step;
  ChatLoop is an independent clone, not a Meta or TikTok partner.
- The template library has 10 flows; the original ships 50–60+.
- No native iOS/Android app (PWA instead).
- Live delivery needs your own accounts/keys — nothing here is a code gap.

## License

MIT. Clean-room code, own branding — no original branding, logos or copy
are used anywhere. See `COMPARISON.md` for the feature-by-feature
comparison against the original (100 features) and `RESEARCH.md` for the
original's feature inventory.
