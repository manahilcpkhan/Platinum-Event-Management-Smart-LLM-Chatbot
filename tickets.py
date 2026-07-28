"""
tickets.py — Support Ticket Workflow Module
=============================================
Handles everything related to support-ticket generation for Platinum Event
Management, kept separate from main.py's conversation orchestration and from
google_services.py's booking/calendar logic.

Design notes (per the Support Ticket SOP KB + the category table provided):
- 6 ticket categories, each with a fixed SLA response time and owning team.
- "Live Event Emergency" and explicit human-escalation requests are handled
  as URGENT regardless of category, per the KB's Human Escalation Protocol.
- A ticket is deliberately NOT auto-resolved by the bot — this system's job
  is to correctly triage, log, and route, then tell the client what to
  expect (matching what a real support desk actually promises up front).
"""

import random
import string
import datetime
from typing import Optional


# ====================================================
# 📋 CATEGORY DEFINITIONS (from SOP KB + provided table)
# ====================================================
# Keys are the canonical category names used everywhere else in this module.
TICKET_CATEGORIES = {
    "booking_scheduling": {
        "label": "Booking & Scheduling Issue",
        "description": "Calendar sync errors, double bookings, rescheduling requests.",
        "priority": "HIGH",
        "team": "Consulting Operations",
    },
    "billing_discount": {
        "label": "Billing & Discount Inquiry",
        "description": "Promo code (EBPLATINUM10/ONYXTECH15) errors, invoice disputes, payment failures.",
        "priority": "MEDIUM",
        "team": "Finance & Billing",
    },
    "venue_amenities": {
        "label": "Venue & Amenities Request",
        "description": "Accessibility compliance, indoor/outdoor heating, layout modifications.",
        "priority": "MEDIUM",
        "team": "Venue Logistics",
    },
    "vendor_quality": {
        "label": "Vendor & Quality Complaint",
        "description": "Catering dietary changes, AV delays, decorator issues, staff conduct.",
        "priority": "HIGH",
        "team": "Quality Assurance",
    },
    "general_feedback": {
        "label": "General Request / Feedback",
        "description": "Post-event feedback, bespoke requests, corporate partnership inquiries.",
        "priority": "LOW",
        "team": "Customer Success",
    },
    "live_emergency": {
        "label": "Live Event Emergency",
        "description": "Active power failures, safety hazards, lockout situations during an ongoing event.",
        "priority": "URGENT",
        "team": "On-Call Operations Manager",
    },
    # EXTRA CATEGORY (not in the original table): explicit requests to talk
    # to a human are common enough, and different enough in nature from a
    # live emergency, that lumping them into "General" loses the SOP's own
    # distinct Human Escalation Protocol / TICK-HUMAN-XXXX handling.
    "human_escalation": {
        "label": "Human Escalation Request",
        "description": "Client explicitly requests a human manager or exhibits significant frustration.",
        "priority": "URGENT",
        "team": "Director of Client Relations",
    },
}

# SLA response/resolution windows per priority, per the SOP KB matrix.
SLA_TABLE = {
    "URGENT": {"response": "15 Minutes", "resolution": "1 Hour"},
    "HIGH": {"response": "1 Hour", "resolution": "4 Hours"},
    "MEDIUM": {"response": "4 Hours", "resolution": "24 Hours"},
    "LOW": {"response": "12 Hours", "resolution": "48 Hours"},
}

# Keyword hints used for lightweight category classification as a fallback /
# sanity-check alongside LLM-based classification (see main.py). Kept here so
# category logic lives in one place.
CATEGORY_KEYWORDS = {
    "booking_scheduling": ["reschedul", "double book", "calendar", "sync", "wrong date", "wrong time", "booking issue"],
    "billing_discount": ["promo", "discount", "ebplatinum10", "onyxtech15", "invoice", "refund", "charged", "payment", "billing"],
    "venue_amenities": ["accessib", "wheelchair", "heater", "heating", "layout", "sound level", "noise limit", "amenit"],
    "vendor_quality": ["caterer", "catering", "dietary", "av delay", "audio", "visual", "decorator", "staff conduct", "rude", "vendor"],
    "live_emergency": ["power outage", "power failure", "lockout", "fire", "safety hazard", "emergency", "happening right now", "ongoing event"],
    "human_escalation": ["talk to a human", "speak to a manager", "real person", "human agent", "escalate", "manager please"],
}

# Words that indicate heightened urgency regardless of category — used to
# auto-upgrade priority even when the category itself would normally be
# MEDIUM/LOW (e.g. a billing dispute where the client is furious and has
# been waiting a long time deserves faster handling than a routine one).
URGENCY_UPGRADE_KEYWORDS = [
    "still no response", "no one has replied", "waited for days", "very angry", "extremely frustrated",
    "unacceptable", "urgent", "asap", "immediately", "right now", "this is ridiculous", "furious", "last warning"
]

PRIORITY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "URGENT": 3}

# Key CRM/support contacts from the SOP KB — surfaced to the client only on
# escalation-adjacent tickets so they know who is handling it.
SUPPORT_ROSTER = {
    "booking_scheduling": {"name": "Sarah Jenkins", "title": "Director of Client Relations & High-Priority Escalations", "ext": "401", "email": "s.jenkins@platinumevents.com"},
    "billing_discount": {"name": "Sarah Jenkins", "title": "Director of Client Relations & High-Priority Escalations", "ext": "401", "email": "s.jenkins@platinumevents.com"},
    "venue_amenities": {"name": "David Miller", "title": "Operations & Technical Logistics Manager", "ext": "404", "email": "d.miller@platinumevents.com"},
    "vendor_quality": {"name": "Elena Rostova", "title": "Lead Wedding Coordinator & Catering Liaison", "ext": "403", "email": "e.rostova@platinumevents.com"},
    "general_feedback": {"name": "Sarah Jenkins", "title": "Director of Client Relations & High-Priority Escalations", "ext": "401", "email": "s.jenkins@platinumevents.com"},
    "live_emergency": {"name": "David Miller", "title": "Operations & Technical Logistics Manager", "ext": "404", "email": "d.miller@platinumevents.com"},
    "human_escalation": {"name": "Sarah Jenkins", "title": "Director of Client Relations & High-Priority Escalations", "ext": "401", "email": "s.jenkins@platinumevents.com"},
}

# Admin inbox that receives every ticket notification email (internal ops).
ADMIN_NOTIFICATION_EMAIL = "manahilkhan74425@gmail.com"


def generate_ticket_id() -> str:
    """Generates a unique-looking ticket ID, e.g. TICK-8F3A2C."""
    suffix = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
    return f"TICK-{suffix}"


def generate_escalation_ticket_id() -> str:
    """Per SOP: escalations use the TICK-HUMAN-XXXX naming convention specifically."""
    suffix = "".join(random.choices(string.digits, k=4))
    return f"TICK-HUMAN-{suffix}"


def classify_category_by_keywords(text: str) -> Optional[str]:
    """Lightweight keyword-based fallback classifier. The primary classification
    should come from the LLM (handled in main.py's extraction), but this gives
    a deterministic sanity-check / fallback if that ever returns nothing."""
    text_lower = text.lower()
    for category, keywords in CATEGORY_KEYWORDS.items():
        if any(kw in text_lower for kw in keywords):
            return category
    return None


def compute_priority(category: str, message_text: str, additional_context: str = "") -> str:
    """Determines the final priority for a ticket: starts from the category's
    default priority, then applies the urgency-upgrade rule if the client's
    language signals more urgency than the category alone would suggest."""
    base_priority = TICKET_CATEGORIES.get(category, {}).get("priority", "LOW")
    combined_text = f"{message_text} {additional_context}".lower()

    if any(kw in combined_text for kw in URGENCY_UPGRADE_KEYWORDS):
        # Upgrade by one tier, never downgrade, never exceed URGENT.
        upgraded_rank = min(PRIORITY_RANK[base_priority] + 1, PRIORITY_RANK["URGENT"])
        for level, rank in PRIORITY_RANK.items():
            if rank == upgraded_rank:
                return level
    return base_priority


def build_chat_summary(chat_history: list, max_turns: int = 20) -> str:
    """Condenses the raw chat_history log into a short, human-readable summary
    for whoever picks up the ticket, so they don't have to re-read the whole
    thread. Kept intentionally simple/extractive rather than another LLM call,
    to avoid adding latency/cost/failure-points to ticket creation itself."""
    if not chat_history:
        return "No prior conversation recorded."
    recent = chat_history[-max_turns:]
    lines = []
    for turn in recent:
        lines.append(f"- {turn}")
    return "\n".join(lines)


def build_ticket_record(
    category: str,
    client_name: str,
    client_email: str,
    client_phone: str,
    issue_description: str,
    chat_history: list,
    is_escalation: bool = False,
    linked_event_manager: Optional[str] = None,
) -> dict:
    """Assembles the complete ticket record used for both the Sheets row and
    the notification emails, so both stay in sync from a single source."""
    cat_info = TICKET_CATEGORIES.get(category, TICKET_CATEGORIES["general_feedback"])
    # If the caller has already determined this is an escalation (e.g. via
    # semantic classification of emotional distress/refund demands/explicit
    # human requests in main.py), force URGENT regardless of what this
    # module's own keyword-based compute_priority would otherwise return —
    # is_escalation is the authoritative signal here, not a keyword match.
    priority = "URGENT" if is_escalation else compute_priority(category, issue_description)
    sla = SLA_TABLE[priority]
    ticket_id = generate_escalation_ticket_id() if is_escalation else generate_ticket_id()

    assigned_contact = SUPPORT_ROSTER.get(category, SUPPORT_ROSTER["general_feedback"])
    # For live emergencies / urgent escalations tied to a specific booking,
    # the admin needs to know the CLIENT'S OWN assigned event manager (not
    # just the generic on-call roster contact), so they can loop in the
    # right person directly.
    if linked_event_manager and is_escalation:
        assigned_contact = {**assigned_contact, "client_event_manager": linked_event_manager}

    return {
        "ticket_id": ticket_id,
        "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "category": cat_info["label"],
        "category_key": category,
        "priority": priority,
        "team": cat_info["team"],
        "response_sla": sla["response"],
        "resolution_sla": sla["resolution"],
        "client_name": client_name or "N/A",
        "client_email": client_email or "N/A",
        "client_phone": client_phone or "N/A",
        "issue_description": issue_description,
        "chat_summary": build_chat_summary(chat_history),
        "status": "OPEN",
        "is_escalation": is_escalation,
        "assigned_contact": assigned_contact,
        "linked_event_manager": linked_event_manager,
    }


# ====================================================
# 👤 EVENT MANAGER ROSTER & ASSIGNMENT
# ====================================================
# NEW FEATURE: every confirmed booking is assigned a named event manager at
# booking time (not just a generic team). This lets urgent/live-event tickets
# reference the ACTUAL person already coordinating that client's event,
# rather than only a generic on-call contact.
EVENT_MANAGER_ROSTER = {
    "corporate": "Marcus Vance",     # Senior Corporate Event Director
    "conference": "Marcus Vance",
    "wedding": "Elena Rostova",       # Lead Wedding Coordinator & Catering Liaison
    "social": "Elena Rostova",
    "birthday": "Elena Rostova",
    "brand launch": "Marcus Vance",
    "default": "David Miller",       # Operations & Technical Logistics Manager — generalist fallback
}


def assign_event_manager(event_type: Optional[str]) -> str:
    """Assigns an event manager based on event type, per the KB roster.
    Falls back to the generalist Operations manager for anything unrecognized."""
    if not event_type:
        return EVENT_MANAGER_ROSTER["default"]
    key = event_type.strip().lower()
    for known_type, manager in EVENT_MANAGER_ROSTER.items():
        if known_type != "default" and known_type in key:
            return manager
    return EVENT_MANAGER_ROSTER["default"]


# ====================================================
# 🎟️ DISCOUNT CODE REGISTRY
# ====================================================
# NEW: structured, code-checkable registry (not just RAG-retrievable text),
# so the bot can actually validate/reissue codes deterministically instead
# of just describing them. Per instruction: payments run through Flywire.
VALID_DISCOUNT_CODES = {
    "EBPLATINUM10": {"percent_off": 5, "description": "Decor-Stage Setup discount"},
    "ONYXTECH15": {"percent_off": 5, "description": " seafood menu if Corporate/tech-partner discount"},
}

PAYMENT_GATEWAY_INSTRUCTIONS = (
    "Our payments are processed securely through Flywire. At checkout, select 'Flywire' as your "
    "payment method, enter your discount code in the promo code field BEFORE submitting payment "
    "details, and click 'Apply' — the discount should reflect in your total before you confirm. "
    "If the code still doesn't apply after that, we'll escalate it to our Finance team."
)


def generate_replacement_discount_code() -> str:
    """Issues a one-time replacement code when a known valid code fails to
    apply for a client (per instruction: try the existing code first, only
    issue a new one if the client confirms it's still not working)."""
    suffix = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
    return f"PLATFIX-{suffix}"


# ====================================================
# 🍽️ SELF-SERVICE CHANGE POLICY (menu / event detail changes)
# ====================================================
# NEW: placeholder flat-fee policy for self-service change requests, per
# instruction ("reasonable placeholder fees I can edit later"). Edit the
# amounts below to match real pricing whenever available.
CHANGE_FEE_POLICY = {
    "menu_selection": {"label": "Menu Selection Change", "fee": 75.00},
    "guest_count_increase": {"label": "Guest Count Increase", "fee": 15.00},  # per additional guest
    "location_change": {"label": "Venue/Location Change", "fee": 250.00},
    "date_time_change": {"label": "Date/Time Rescheduling", "fee": 100.00},
    "vibe_style_change": {"label": "Theme/Style Change", "fee": 50.00},
}


def compute_change_fee(change_type: str, quantity: int = 1) -> float:
    """Computes the fee for a given self-service change type. quantity is
    only meaningful for per-unit fees like guest_count_increase."""
    policy = CHANGE_FEE_POLICY.get(change_type)
    if not policy:
        return 0.00
    if change_type == "guest_count_increase":
        return round(policy["fee"] * max(quantity, 0), 2)
    return policy["fee"]

