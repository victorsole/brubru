"""
Daily Brief Email Service

Sends the EU daily brief to subscribers:
1. Welcome email (immediate, on subscription)
2. Daily digest (batch, after /news --save)

Recipients: registered Brubru users + pre-user email captures.
Unsubscribe: users set preferences.daily_brief_unsubscribed = true,
             pre-users are removed from pre_user_events.

Style rules:
- No em-dashes or "--", use colons and commas
- Real hyperlinks to real sources
- Every email gently drives users back to Brubru
"""

import logging
import smtplib
import urllib.parse
from datetime import date
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from typing import Dict, List, Optional

from services.email_service import EmailService

logger = logging.getLogger(__name__)

BRUBRU_URL = "https://brubru.beresol.eu"
BRUBRU_CHAT_URL = f"{BRUBRU_URL}/main"
BRUBRU_SIGNUP_URL = f"{BRUBRU_URL}/signup"
BRUBRU_LOGO = f"{BRUBRU_URL}/assets/brubru_mainlogo.png"
API_URL = "https://brubru-production.up.railway.app"


def _category_label(cat: str) -> str:
    labels = {
        "ec": "European Commission",
        "ep": "European Parliament",
        "council": "Council of the EU",
        "ecb": "European Central Bank",
        "agencies": "EU Agencies",
        "cor": "Committee of the Regions",
        "eesc": "Economic and Social Committee",
    }
    return labels.get(cat, "EU Institutions")


HEADLINE_HOVER_COLORS = [
    "#0693e3",  # Brubru blue
    "#9b51e0",  # purple
    "#059669",  # green
    "#d97706",  # amber
    "#dc2626",  # red
    "#0693e3",  # blue
    "#9b51e0",  # purple
    "#059669",  # green
    "#d97706",  # amber
    "#dc2626",  # red
]


def _build_headline_html(headline: str, url: str, source: str, category: str,
                         suggested_query: Optional[str] = None, index: int = 0,
                         brubru_feature_label: Optional[str] = None,
                         brubru_feature_url: Optional[str] = None) -> str:
    """Build a single headline row: headline + suggested question + Ask Brubru CTA + optional Brubru feature pill.

    If brubru_feature_label + brubru_feature_url are provided, a second pill is rendered
    alongside the "Ask Brubru" button pointing to the relevant canonical Brubru feature
    (EC Public Consultations, My EU Calendar, Legislative Tracker, Documents, Position
    Analysis, Amendments, Amendator, EU Law Comply, Tenderator, API, Dashboard).
    """
    source_label = source if source else _category_label(category)
    brubru_link = f"{BRUBRU_CHAT_URL}?q={urllib.parse.quote(suggested_query)}" if suggested_query else BRUBRU_CHAT_URL
    color = HEADLINE_HOVER_COLORS[index % len(HEADLINE_HOVER_COLORS)]

    feature_pill = ""
    if brubru_feature_label and brubru_feature_url:
        feature_pill = f"""
          <a href="{brubru_feature_url}" style="display: inline-block; margin-left: 6px; padding: 4px 12px; font-size: 12px; font-weight: 600; color: #ffffff; background: {color}; border: 1px solid {color}; border-radius: 4px; text-decoration: none;">
            {brubru_feature_label}
          </a>"""

    query_block = ""
    if suggested_query:
        query_block = f"""
        <div style="margin-top: 6px;">
          <a href="{brubru_link}" style="color: {color}; font-size: 14px; font-style: italic; text-decoration: none; line-height: 1.4;">
            &ldquo;{suggested_query}&rdquo;
          </a>
        </div>
        <div style="margin-top: 6px;">
          <a href="{brubru_link}" style="display: inline-block; padding: 4px 12px; font-size: 12px; font-weight: 600; color: {color}; border: 1px solid {color}; border-radius: 4px; text-decoration: none;">
            Ask Brubru
          </a>{feature_pill}
        </div>"""
    elif feature_pill:
        query_block = f"""
        <div style="margin-top: 6px;">{feature_pill}</div>"""

    return f"""
    <tr class="headline-row headline-{index}">
      <td style="padding: 14px 0; border-bottom: 1px solid #f3f4f6; border-left: 3px solid transparent; transition: border-color 0.2s;">
        <a href="{url}" class="headline-link-{index}" style="color: #111827; text-decoration: none; font-size: 15px; font-weight: 500; line-height: 1.4;">
          {headline}
        </a>
        {query_block}
        <div style="margin-top: 4px; font-size: 11px; color: #9ca3af;">
          <a href="{url}" style="color: #9ca3af; text-decoration: none;">{source_label}</a>
        </div>
      </td>
    </tr>"""


def _unsubscribe_url(email: str) -> str:
    """Build the unsubscribe URL for this email."""
    encoded = urllib.parse.quote(email)
    return f"{API_URL}/api/daily-brief/unsubscribe?email={encoded}"


def _build_brubru_news_html(news_items: List[str]) -> str:
    """Build the 'New in Brubru' section with a list of product news items."""
    if not news_items:
        return ""
    items_html = "".join(
        f'<li style="margin-bottom: 4px;">{item}</li>' for item in news_items
    )
    return f"""
      <!-- Brubru News -->
      <div style="margin-top: 20px; padding: 16px; background: #f0f9ff; border-radius: 8px; border: 1px solid #bae6fd;">
        <p style="font-size: 13px; font-weight: 600; color: #0693e3; margin: 0 0 8px 0;">
          New in Brubru
        </p>
        <ul style="font-size: 13px; color: #374151; line-height: 1.5; margin: 0; padding-left: 18px;">
          {items_html}
        </ul>
      </div>"""


def _build_week_ahead_html(week_items: List[str], closing: Optional[str] = None) -> str:
    """Build the 'Week ahead' section (Friday preview of the following week + closing line)."""
    if not week_items and not closing:
        return ""
    items_html = "".join(
        f'<li style="margin-bottom: 4px;">{item}</li>' for item in (week_items or [])
    )
    closing_html = (
        f'<p style="font-size: 13px; color: #374151; line-height: 1.5; margin: 10px 0 0 0; font-style: italic;">{closing}</p>'
        if closing else ""
    )
    list_html = (
        f'<ul style="font-size: 13px; color: #374151; line-height: 1.5; margin: 0; padding-left: 18px;">{items_html}</ul>'
        if items_html else ""
    )
    return f"""
      <!-- Week Ahead -->
      <div style="margin-top: 20px; padding: 16px; background: #fef7ed; border-radius: 8px; border: 1px solid #fed7aa;">
        <p style="font-size: 13px; font-weight: 600; color: #d97706; margin: 0 0 8px 0;">
          The week ahead
        </p>
        {list_html}
        {closing_html}
      </div>"""


def _build_brief_email_html(
    headlines: List[dict],
    brief_date: str,
    email: str,
    is_welcome: bool = False,
    is_registered_user: bool = False,
    brubru_news: Optional[List[str]] = None,
    week_ahead: Optional[List[str]] = None,
    week_ahead_closing: Optional[str] = None,
) -> str:
    """Build the full HTML email for the daily brief."""

    headline_rows = "\n".join(
        _build_headline_html(
            h["headline"], h["url"], h["source"], h["category"],
            h.get("suggested_query"), index=i,
            brubru_feature_label=h.get("brubru_feature_label"),
            brubru_feature_url=h.get("brubru_feature_url"),
        )
        for i, h in enumerate(headlines)
    )

    # Format date nicely
    try:
        d = date.fromisoformat(brief_date)
        formatted_date = d.strftime("%A, %d %B %Y")
    except (ValueError, TypeError):
        formatted_date = brief_date or "Today"

    if is_welcome:
        intro = """
        <p style="font-size: 15px; color: #374151; line-height: 1.6; margin: 0 0 8px 0;">
          Welcome to the Brubru Daily Brief. Every morning, we scan 44 EU institutional
          news portals and bring you the top headlines that matter for Brussels professionals.
        </p>
        <p style="font-size: 15px; color: #374151; line-height: 1.6; margin: 0 0 20px 0;">
          Here is your first brief:
        </p>"""
    else:
        intro = """
        <p style="font-size: 15px; color: #374151; line-height: 1.6; margin: 0 0 20px 0;">
          Good morning. Here is what is happening in the EU bubble today:
        </p>"""

    # Registered users see "Log in" CTA, pre-users see "Sign up free"
    if is_registered_user:
        bottom_nudge = f"""
      <p style="font-size: 13px; color: #6b7280; line-height: 1.5; margin: 0 0 12px 0;">
        Brubru tracks {_feature_line(False)}
      </p>
      <a href="{BRUBRU_CHAT_URL}" style="font-size: 13px; color: #0693e3; text-decoration: underline;">
        Open Brubru
      </a>"""
    else:
        bottom_nudge = f"""
      <p style="font-size: 13px; color: #6b7280; line-height: 1.5; margin: 0 0 12px 0;">
        Brubru tracks {_feature_line(is_welcome)}
      </p>
      <a href="{BRUBRU_SIGNUP_URL}" style="font-size: 13px; color: #0693e3; text-decoration: underline;">
        Sign up free, no credit card required
      </a>"""

    unsub_link = _unsubscribe_url(email)

    # Build hover CSS for each headline row
    hover_css = "\n".join(
        f"      .headline-{i} td:hover {{ border-left-color: {HEADLINE_HOVER_COLORS[i % len(HEADLINE_HOVER_COLORS)]} !important; }}\n"
        f"      .headline-{i} td:hover .headline-link-{i} {{ color: {HEADLINE_HOVER_COLORS[i % len(HEADLINE_HOVER_COLORS)]} !important; }}"
        for i in range(len(headlines))
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <style type="text/css">
      .cta-btn:hover {{
        background: linear-gradient(135deg, #0693e3 0%, #9b51e0 50%, #059669 100%) !important;
        box-shadow: 0 4px 12px rgba(6, 147, 227, 0.35) !important;
      }}
{hover_css}
  </style>
</head>
<body style="margin: 0; padding: 0; background: #f9fafb; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;">
  <div style="max-width: 560px; margin: 0 auto; padding: 32px 16px;">

    <!-- Header -->
    <div style="text-align: center; margin-bottom: 24px;">
      <a href="{BRUBRU_URL}">
        <img src="{BRUBRU_LOGO}" alt="Brubru" style="height: 40px; margin-bottom: 12px;" />
      </a>
      <h1 style="font-size: 20px; font-weight: 600; color: #111827; margin: 0 0 4px 0;">
        Daily EU Brief
      </h1>
      <p style="font-size: 13px; color: #9ca3af; margin: 0;">{formatted_date}</p>
    </div>

    <!-- Card -->
    <div style="background: #ffffff; border-radius: 12px; padding: 24px; border: 1px solid #e5e7eb;">
      {intro}

      <!-- Headlines -->
      <table width="100%" cellpadding="0" cellspacing="0" style="border-collapse: collapse;">
        {headline_rows}
      </table>

      {_build_brubru_news_html(brubru_news or [])}

      {_build_week_ahead_html(week_ahead or [], week_ahead_closing)}

      <!-- CTA -->
      <div style="text-align: center; margin-top: 24px;">
        <a href="{BRUBRU_CHAT_URL}" class="cta-btn" style="display: inline-block; padding: 12px 28px; background: #0693e3; color: #ffffff; text-decoration: none; border-radius: 8px; font-size: 14px; font-weight: 600; transition: background 0.3s, box-shadow 0.3s;">
          Ask Brubru anything about EU policy
        </a>
      </div>
    </div>

    <!-- Features nudge -->
    <div style="text-align: center; margin-top: 20px; padding: 16px;">
      {bottom_nudge}
    </div>

    <!-- Footer -->
    <div style="text-align: center; margin-top: 16px; padding-top: 16px; border-top: 1px solid #e5e7eb;">
      <p style="font-size: 11px; color: #9ca3af; margin: 0;">
        Brubru by <a href="https://beresol.eu" style="color: #9ca3af;">Beresol</a> &middot; Brussels, Belgium
      </p>
      <p style="margin: 12px 0 0 0;">
        <a href="{unsub_link}" style="display: inline-block; padding: 6px 16px; font-size: 12px; color: #6b7280; text-decoration: none; border: 1px solid #e5e7eb; border-radius: 6px;">
          Stop receiving this daily brief
        </a>
      </p>
    </div>

  </div>
</body>
</html>"""


def _feature_line(is_welcome: bool) -> str:
    # Dynamic counts from the actual knowledge base and database
    try:
        from knowledge_base.knowledge_loader import KnowledgeLoader
        kl = KnowledgeLoader()
        kl.load_all()
        guide_count = len(kl.guides)
    except Exception:
        guide_count = 120

    try:
        from core.database import SessionLocal
        db = SessionLocal()
        try:
            from sqlalchemy import text
            result = db.execute(text("SELECT COUNT(*) FROM legislative_carriages"))
            file_count = result.scalar() or 0
            db.close()
            # Round down to nearest hundred for cleaner display
            file_label = f"{(file_count // 100) * 100}+" if file_count >= 100 else str(file_count)
        finally:
            db.close()
    except Exception:
        file_label = "1,200+"

    features = [
        f"{file_label} legislative files",
        f"{guide_count} policy knowledge guides",
        "6 EU institutional calendars",
    ]
    if is_welcome:
        return (
            f"{features[0]}, {features[1]}, and {features[2]}. "
            "Use it to draft amendments, generate briefings, check compliance, and more."
        )
    return f"{features[0]}, {features[1]}, and {features[2]}."


def _fetch_headlines(db_session, limit: int = 5) -> tuple:
    """Fetch today's (or yesterday's) headlines. Returns (headlines_list, date_string).
    Default limit is 5 headlines; pass higher limit only when justified."""
    from models.daily_brief import DailyBrief
    from datetime import timedelta

    today = date.today().isoformat()
    items = (
        db_session.query(DailyBrief)
        .filter(DailyBrief.brief_date == today)
        .order_by(DailyBrief.priority.asc())
        .limit(limit)
        .all()
    )

    if not items:
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        items = (
            db_session.query(DailyBrief)
            .filter(DailyBrief.brief_date == yesterday)
            .order_by(DailyBrief.priority.asc())
            .limit(limit)
            .all()
        )
        brief_date = yesterday
    else:
        brief_date = today

    if not items:
        return [], ""

    headlines = [
        {
            "headline": item.headline,
            "url": item.url,
            "source": item.source,
            "category": item.category,
            "suggested_query": item.suggested_query,
        }
        for item in items
    ]
    return headlines, brief_date


def send_welcome_brief(email: str, db_session) -> bool:
    """Send the welcome email with today's brief. Called on email capture."""
    headlines, brief_date = _fetch_headlines(db_session)

    if not headlines:
        logger.warning("[EMAIL] No daily brief headlines found, skipping welcome email")
        return False

    html = _build_brief_email_html(headlines, brief_date, email, is_welcome=True)

    service = EmailService()
    return service.send(
        to=email,
        subject="Welcome to Brubru: your first EU Daily Brief",
        html_body=html,
    )


# Reserved / invalid addresses that will always bounce; never email them.
# Seed/test fixtures (e.g. v2_parl_*@example.com) leak into the users table and waste
# sends + risk Gmail throttling. Set 8 June 2026 after a Brubru Brief send produced 6
# @example.com DSN bounces.
# brubru.beresol.eu added 19 June 2026: dormant pre-provisioned prospect profiles
# (dormant-claim flow, migration 148) create users rows with synthetic
# `prospect+<slug>@brubru.beresol.eu` placeholder emails that have NO mailbox and
# always bounce "No Such User". (5 DSN bounces on the 19 June Brubru Brief.)
# Reserved TLDs checked by last label since 16 September 2026: the list used to be
# compared with the WHOLE domain, so `demo.invalid` passed although `.invalid` can never
# resolve (RFC 2606 / RFC 6761), and the State of the Union Brief bounced on it.
RESERVED_EMAIL_DOMAINS = ("example.com", "example.org", "example.net", "brubru.beresol.eu")
RESERVED_EMAIL_TLDS = ("test", "invalid", "localhost", "example")


def is_sendable_address(addr: Optional[str]) -> bool:
    """False for any address that can never receive mail or is a synthetic placeholder."""
    if not addr or "@" not in addr:
        return False
    local, _, domain = addr.strip().rpartition("@")
    local = local.strip().lower()
    domain = domain.strip().lower().rstrip(".")
    if not local or not domain:
        return False
    # Synthetic dormant-prospect placeholder local-parts (`prospect+...`) never have a
    # real mailbox even if a future profile uses a different domain.
    if local.startswith("prospect+"):
        return False
    if domain.rsplit(".", 1)[-1] in RESERVED_EMAIL_TLDS:
        return False
    return not any(domain == d or domain.endswith("." + d) for d in RESERVED_EMAIL_DOMAINS)


def _get_all_recipient_emails(db_session) -> tuple:
    """
    Get all daily brief recipients: registered users + pre-user captures.
    Excludes users who have unsubscribed (preferences.daily_brief_unsubscribed = true).
    Returns (list_of_email_strings, count_registered, count_preuser).
    """
    from models.user import User
    from models.pre_user_event import PreUserEvent
    from sqlalchemy import func

    # 0. Unsubscribe events apply to BOTH registered users and pre-users (the
    #    pre_user_events unsubscribe table is the single opt-out ledger). Previously
    #    this filter was applied to pre-users only, so an unsubscribe event for a
    #    REGISTERED address had no effect. Fixed 8 June 2026.
    unsub_rows = (
        db_session.query(
            func.distinct(PreUserEvent.event_metadata["email"].astext)
        )
        .filter(PreUserEvent.event_type.in_(["daily_brief_unsubscribe", "unsubscribe"]))
        .all()
    )
    unsubscribed = {r[0].lower() for r in unsub_rows if r[0]}

    # 1. Registered users who have NOT unsubscribed (prefs flag OR ledger event)
    #    and whose address is on a real, sendable domain.
    all_users = db_session.query(User.email, User.preferences).filter(User.email.isnot(None)).all()
    registered_emails = set()
    for email, prefs in all_users:
        if prefs and prefs.get("daily_brief_unsubscribed"):
            continue
        if email.lower() in unsubscribed:
            continue
        if not is_sendable_address(email):
            continue
        registered_emails.add(email)

    # 2. Pre-user captured emails
    preuser_rows = (
        db_session.query(
            func.distinct(PreUserEvent.event_metadata["email"].astext)
        )
        .filter(PreUserEvent.event_type == "email_captured")
        .all()
    )
    preuser_emails = {r[0] for r in preuser_rows if r[0]}

    # Remove pre-user emails that are already registered (avoid duplicates), any
    # with an unsubscribe event (case-insensitive), and any on a reserved domain.
    preuser_only = {e for e in (preuser_emails - registered_emails)
                    if e.lower() not in unsubscribed and is_sendable_address(e)}

    return registered_emails, preuser_only


def _get_already_sent(db_session, brief_date: str) -> set:
    """Get emails that already received today's brief (prevents duplicate sends on retries)."""
    from sqlalchemy import text
    rows = db_session.execute(
        text("SELECT email FROM daily_brief_sends WHERE brief_date = :d"),
        {"d": brief_date},
    ).fetchall()
    return {r[0] for r in rows}


def _record_sent(db_session, email: str, brief_date: str):
    """Record that this email received today's brief."""
    from sqlalchemy import text
    try:
        db_session.execute(
            text("INSERT INTO daily_brief_sends (email, brief_date) VALUES (:e, :d) ON CONFLICT DO NOTHING"),
            {"e": email, "d": brief_date},
        )
        db_session.commit()
    except Exception:
        db_session.rollback()


BCC_BATCH_SIZE = 90


def send_daily_brief_batch(db_session, brubru_news: Optional[List[str]] = None,
                           extra_recipients: Optional[List[str]] = None,
                           week_ahead: Optional[List[str]] = None,
                           week_ahead_closing: Optional[str] = None,
                           feature_map: Optional[Dict[int, Dict[str, str]]] = None) -> dict:
    """Send today's brief to all subscribers via BCC batching.

    Uses BCC batches of 90 recipients per SMTP connection to avoid Gmail
    rate limits (~100 individual sends per session). Greeting is generic
    ("Good morning") rather than personalised.

    Tracks successful sends per date to prevent duplicate emails on retries.

    Args:
        extra_recipients: Additional email addresses to include (e.g. from brussels.md campaign list)
    """
    headlines, brief_date = _fetch_headlines(db_session)

    if not headlines:
        return {"sent": 0, "error": "No headlines for today"}

    # Apply per-priority feature mappings if provided. Headlines are loaded in
    # priority ASC order, so index 0 = priority 1. feature_map keys are 1-based.
    if feature_map:
        for i, h in enumerate(headlines, start=1):
            fm = feature_map.get(i) or feature_map.get(h.get("priority"))
            if fm:
                h["brubru_feature_label"] = fm.get("label")
                h["brubru_feature_url"] = fm.get("url")

    registered_emails, preuser_emails = _get_all_recipient_emails(db_session)
    all_existing = registered_emails | preuser_emails
    extra_set = {e.strip().lower() for e in (extra_recipients or []) if e and e.strip()} - all_existing
    all_emails = list(registered_emails) + list(preuser_emails) + sorted(extra_set)

    if not all_emails:
        return {"sent": 0, "error": "No subscribers yet"}

    # Skip recipients who already received today's brief
    already_sent = _get_already_sent(db_session, brief_date)
    pending_emails = [e for e in all_emails if e not in already_sent]
    skipped = len(all_emails) - len(pending_emails)

    if not pending_emails:
        return {"sent": 0, "skipped": skipped, "error": "All recipients already received today's brief"}

    if skipped:
        logger.info(f"[INFO] Skipping {skipped} recipients who already received today's brief")

    # Build a single generic HTML (no personalisation)
    html = _build_brief_email_html(
        headlines, brief_date, "subscriber",
        is_welcome=False,
        is_registered_user=False,
        brubru_news=brubru_news,
        week_ahead=week_ahead,
        week_ahead_closing=week_ahead_closing,
    )

    from datetime import date as _date
    if isinstance(brief_date, str):
        try:
            _formatted = _date.fromisoformat(brief_date).strftime("%-d %B %Y")
        except ValueError:
            _formatted = brief_date
    else:
        _formatted = brief_date.strftime("%-d %B %Y") if hasattr(brief_date, "strftime") else str(brief_date)
    subject = f"Brubru Daily EU Brief - {_formatted}"
    service = EmailService()
    if service.mail_closed:
        return {"sent": 0, "failed": len(pending_emails), "skipped": skipped, "error": "SMTP is closed on this host"}
    sent = 0
    failed = 0

    # Send in BCC batches
    for i in range(0, len(pending_emails), BCC_BATCH_SIZE):
        batch = pending_emails[i:i + BCC_BATCH_SIZE]
        batch_num = (i // BCC_BATCH_SIZE) + 1
        total_batches = (len(pending_emails) + BCC_BATCH_SIZE - 1) // BCC_BATCH_SIZE

        msg = MIMEMultipart("alternative")
        msg["From"] = service._from_address()
        msg["To"] = service.user
        msg["Subject"] = subject

        text_fallback = f"{subject}\n\nView this email in HTML for the full content."
        msg.attach(MIMEText(text_fallback, "plain", "utf-8"))
        msg.attach(MIMEText(html, "html", "utf-8"))

        try:
            with smtplib.SMTP(service.host, service.port, timeout=30) as server:
                server.ehlo()
                server.starttls()
                server.ehlo()
                server.login(service.user, service.password)
                all_recipients = [service.user] + batch
                server.sendmail(service.user, all_recipients, msg.as_string())

            sent += len(batch)
            for email in batch:
                _record_sent(db_session, email, brief_date)
            logger.info(f"[OK] Batch {batch_num}/{total_batches}: {len(batch)} recipients sent")

        except Exception as e:
            failed += len(batch)
            logger.error(f"[ERROR] Batch {batch_num}/{total_batches} failed: {e}")

    db_session.commit()
    logger.info(f"[OK] Daily brief sent to {sent}/{len(pending_emails)} via BCC ({len(registered_emails)} users, {len(preuser_emails)} pre-users, {len(extra_set)} extra, {skipped} skipped)")
    return {
        "sent": sent,
        "failed": failed,
        "skipped": skipped,
        "registered_users": len(registered_emails),
        "pre_users": len(preuser_emails),
        "extra_recipients": len(extra_set),
        "total_recipients": len(all_emails),
    }
