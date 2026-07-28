import os
import uuid
import json
import datetime
import asyncio
from typing import Dict, Optional
from fastapi import FastAPI, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field
import google.generativeai as genai
from dotenv import load_dotenv
from groq import Groq

# Import database and integrations
from database import initialize_and_index_knowledge_base, query_rag_pipeline
from google_services import (
    log_lead_to_sheets,
    verify_and_book_calendar_event, 
    cancel_calendar_event,
    has_active_booking,
    send_confirmation_email,
    send_cancellation_email,
    log_ticket_to_sheets,
    get_ticket_details_by_id,
    send_ticket_confirmation_to_client,
    send_ticket_alert_to_admin,
    find_booking_by_contact,
    get_booking_details_by_id,
    update_booking_field,
    send_booking_change_alert_to_admin,
    append_ticket_note,
)
import tickets as ticket_module
import packages as packages_module

load_dotenv()

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

gemini_model = None
groq_client = None

if GEMINI_API_KEY:
    try:
        genai.configure(api_key=GEMINI_API_KEY)
        gemini_model = genai.GenerativeModel("gemini-1.5-flash")
        print("🔌 Live Engine: Primary Gemini setup verified successfully.")
    except Exception as e:
        print(f"⚠️ Gemini configuration warning: {e}")

if GROQ_API_KEY:
    try:
        groq_client = Groq(api_key=GROQ_API_KEY)
        print("🔌 Live Engine: Fallback Groq setup verified successfully.")
    except Exception as e:
        print(f"⚠️ Groq configuration warning: {e}")

if not gemini_model and not groq_client:
    raise ValueError("CRITICAL ERROR: Neither GEMINI_API_KEY nor GROQ_API_KEY are initialized.")

app = FastAPI(title="Platinum Event Hub System")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

CONVERSATION_STATES: Dict[str, dict] = {}

class ChatRequest(BaseModel):
    session_id: str
    message: str

class EventEntities(BaseModel):
    name: Optional[str] = Field(None, description="Full name of the client")
    email: Optional[str] = Field(None, description="Email address")
    phone: Optional[str] = Field(None, description="Phone number")
    event_type: Optional[str] = Field(None, description="Wedding, Corporate, Social, etc.")
    event_date: Optional[str] = Field(None, description="YYYY-MM-DD format")
    event_time: Optional[str] = Field(None, description="HH:MM format")
    tracking_id: Optional[str] = Field(None, description="Tracking ID (PEM-XXXXX)")
    cancel_identity: Optional[str] = Field(None, description="Email or phone for cancellation")
    guest_count: Optional[str] = Field(None, description="Number of guests (e.g. 70 to 100)")
    location_pref: Optional[str] = Field(None, description="Ideal location or neighborhood")
    indoor_outdoor: Optional[str] = Field(None, description="Indoor, outdoor, garden, ballroom")
    vibe_style: Optional[str] = Field(None, description="Cosy, formal, playful, luxurious vibe")
    package_approved: Optional[bool] = Field(None, description="True if the user explicitly agrees to, accepts, or likes the proposed package")


# Plain JSON-schema dict for Gemini's response_schema.
# IMPORTANT: We deliberately do NOT pass the EventEntities Pydantic class directly.
# Pydantic's Optional[...] = Field(None, ...) pattern serializes to a schema
# containing a "default": null key, and Gemini's response_schema validator
# rejects any schema containing "default" with "Unknown field for Schema: default".
# A hand-written dict schema has no such key, so this sidesteps the bug entirely.
EXTRACTION_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "nullable": True, "description": "Full name of the client"},
        "email": {"type": "string", "nullable": True, "description": "Email address"},
        "phone": {"type": "string", "nullable": True, "description": "Phone number"},
        "event_type": {"type": "string", "nullable": True, "description": "Wedding, Corporate, Social, etc."},
        "event_date": {"type": "string", "nullable": True, "description": "YYYY-MM-DD format"},
        "event_time": {"type": "string", "nullable": True, "description": "HH:MM format"},
        "tracking_id": {"type": "string", "nullable": True, "description": "Tracking ID (PEM-XXXXX)"},
        "cancel_identity": {"type": "string", "nullable": True, "description": "Email or phone for cancellation"},
        "guest_count": {"type": "string", "nullable": True, "description": "Number of guests (e.g. 70 to 100)"},
        "location_pref": {"type": "string", "nullable": True, "description": "Ideal location or neighborhood"},
        "indoor_outdoor": {"type": "string", "nullable": True, "description": "Indoor, outdoor, garden, ballroom"},
        "vibe_style": {"type": "string", "nullable": True, "description": "Cosy, formal, playful, luxurious vibe"},
        "package_approved": {"type": "boolean", "nullable": True, "description": "True if the user explicitly agrees to, accepts, or likes the proposed package"}
    }
}

def extract_entities_with_fallback(history_text: str, user_message: str, current_discovery: dict, last_bot_question: str = "") -> dict:
    """
    Context-aware entity extraction that maps short, ambiguous responses (like numbers or 'indoor')
    directly to the parameter the bot just asked about.
    """
    # IMPORTANT: the profile status block below must use the EXACT same keys
    # the rest of the app reads (extracted.get("name"), .get("event_type"), etc.).
    # Earlier versions labeled this section with pretty display names like
    # "Client Name" / "Guest Count" — Groq's JSON mode has no schema to force
    # field names, so it was mirroring those pretty labels back as the JSON
    # keys instead of the schema keys, and every field silently got dropped
    # downstream because "Client Name" != "name".
    prompt = f"""
    You are an AI data extraction engine. Your job is to update the client event profile.
    You MUST return a single JSON object using EXACTLY these keys (no other keys, no renaming):
    name, email, phone, event_type, event_date, event_time, tracking_id, cancel_identity,
    guest_count, location_pref, indoor_outdoor, vibe_style, package_approved

    Example of a correctly formatted JSON response:
    {{"name": "Jane Doe", "email": null, "phone": null, "event_type": "corporate", "event_date": null,
      "event_time": null, "tracking_id": null, "cancel_identity": null, "guest_count": "200",
      "location_pref": null, "indoor_outdoor": "indoor", "vibe_style": "formal", "package_approved": null}}

    CONTEXT MAP DIRECTION:
    - The assistant just asked the user this exact question: "{last_bot_question}"
    - If the user responds with a short answer, a single number, or an isolated word (e.g., "100", "indoor", "cosy", "Tessa"), use the question above to infer exactly which key that data maps to.
    - Example: If the bot asked for a guest count and the user said "100", extract guest_count as "100".

    CURRENT SAVED PROFILE STATUS (using the same keys you must output):
    - name: {current_discovery.get('client_name') or 'Null'}
    - event_type: {current_discovery.get('event_type') or 'Null'}
    - guest_count: {current_discovery.get('guest_count') or 'Null'}
    - location_pref: {current_discovery.get('location_pref') or 'Null'}
    - indoor_outdoor: {current_discovery.get('indoor_outdoor') or 'Null'}
    - vibe_style: {current_discovery.get('vibe_style') or 'Null'}

    CRITICAL PARSING RULE:
    - First check what the assistant's last question (above) was actually about, then interpret "yes"/"no" accordingly:
      - If the last question asked whether they're interested in / like / want to proceed with a PACKAGE: a "yes"-type reply sets package_approved to true; a "no"-type reply sets package_approved to false.
      - If the last question asked about sending a BROCHURE or EMAIL: a "no"/"skip"-type reply sets email to the literal string "Declined" (not package_approved).
      - If the last question asked about a PHONE NUMBER or discount code: a "no"/"skip"-type reply sets phone to the literal string "Declined" (not package_approved).
    - Never set package_approved based on a reply to an email or phone question, and never set email/phone to "Declined" based on a reply to a package-interest question.
    - Only include a value for a field if the Latest User Message or History actually supports it. Leave everything else null.

    History: {history_text}
    Latest User Message: {user_message}
    """

    if gemini_model:
        try:
            response = gemini_model.generate_content(
                prompt,
                generation_config={
                    "response_mime_type": "application/json",
                    "response_schema": EXTRACTION_JSON_SCHEMA
                }
            )
            return json.loads(response.text.strip())
        except Exception as e:
            print(f"⚠️ Gemini extraction fallback triggered: {e}")

    if groq_client:
        try:
            # Groq's json_object response_format requires the literal word
            # "json" to appear somewhere in the messages, or it 400s outright.
            groq_prompt = prompt + "\n\nRespond with valid JSON only."
            response = groq_client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                messages=[{"role": "user", "content": groq_prompt}],
                response_format={"type": "json_object"},
                temperature=0.0
            )
            return json.loads(response.choices[0].message.content.strip())
        except Exception as groq_err:
            print(f"❌ Structural extraction failure: {groq_err}")
            
    return {}


# ====================================================
# 🎫 SUPPORT TICKET CLASSIFICATION
# ====================================================
# Kept as its own dedicated call (not folded into extract_entities_with_fallback)
# so a bug or format change here can't regress the already-fragile booking
# extraction schema, and vice versa.

SUPPORT_CLASSIFICATION_KEYS = ["is_support_request", "category", "issue_description", "wants_human", "wants_status_check", "mentioned_ticket_id", "emotional_severity", "escalation_signal", "wants_booking_change", "wants_discount_help", "wants_cancellation", "wants_booking_status_check"]

def classify_support_request(history_text: str, user_message: str) -> dict:
    """
    Determines whether the user's message is a support request, which category
    it falls into, and how emotionally urgent it is — using the same category
    set defined in tickets.py (kept as the single source of truth).

    IMPORTANT: this must catch real, specific complaints even when they don't
    use any "complaint"-shaped phrasing at all — e.g. "the menu was not as we
    decided and he started crying" is a full Vendor & Quality complaint with
    real emotional content, described in ordinary storytelling language, not
    a checklist of trigger words. Keyword matching cannot reliably catch this;
    classification must read the actual meaning of the message.
    """
    category_list = ", ".join(ticket_module.TICKET_CATEGORIES.keys())
    category_descriptions = "\n".join(
        f"- {key}: {info['label']} — {info['description']}"
        for key, info in ticket_module.TICKET_CATEGORIES.items()
    )

    prompt = f"""
    You are a support-request classification engine for an event management company.
    Read the user's message the way an attentive, empathetic support agent would —
    a real complaint is often told as a story ("the menu was wrong and my son started
    crying"), not announced with words like "complaint" or "issue". Determine if this
    message describes a genuine problem (past, ongoing, or upcoming), and if so classify it.

    You MUST return a single JSON object using EXACTLY these keys:
    is_support_request, category, issue_description, wants_human, wants_status_check,
    mentioned_ticket_id, emotional_severity, escalation_signal, wants_booking_change, wants_discount_help,
    wants_cancellation, wants_booking_status_check

    Valid values for "category" (use the exact key, not the label): {category_list}

    Category reference:
    {category_descriptions}

    RULES:
    - is_support_request: true if this message describes an actual problem, complaint, or
      dissatisfaction — including feelings/reactions like a child crying, a guest being upset,
      frustration, disappointment — even if phrased as a story rather than a formal complaint.
      Also true if they explicitly ask for support/a ticket/a manager/a human.
    - CRITICAL: if the user has ONLY expressed generic intent to complain WITHOUT describing
      what actually happened (e.g. "I'd like to file a complaint" alone, with no other detail),
      set category to null AND issue_description to null — do not guess or invent a description.
      But if they give ANY real detail (what happened, who was affected, how it felt), that
      counts as a described issue and category/issue_description should be set.
    - category: pick the single best-fitting category key, only once a real issue is described.
      CRITICAL DISTINCTION for "live_emergency": this category is ONLY for a problem that is
      happening RIGHT NOW, during an event currently in progress (e.g. "the power just went out
      and the event is happening now", "there's a fire right now", "guests are arriving in 30
      minutes and X is broken", "we are here right now and the doors are locked"). Time-pressure
      phrases like "right now", "immediately", "guests arriving soon", "happening currently" are
      strong live_emergency signals. If the event has ALREADY FULLY HAPPENED — even if the client
      is very upset, even if a child cried, even if it sounds severe — this is NOT a
      live_emergency. Read tense and context carefully: "did not match", "was not as we decided",
      "ended up" signal something already over; "is", "are", "right now", "currently" signal it's
      happening at this moment. Explicit human/manager requests with no described issue use
      "human_escalation".
    - issue_description: a concise, warm, one-to-two sentence plain-language summary of what
      happened, in your own words — written the way you'd write it in a note to a colleague,
      not a database field. If the message ALSO contains a request to change/modify a booking
      detail (see wants_booking_change below), still summarize the complaint/grievance part here
      — the change request is tracked separately.
    - wants_human: true if the user explicitly asks to speak to a human/manager/real person.
    - wants_status_check: true ONLY if asking about an EXISTING SUPPORT TICKET's status (a
      complaint/issue previously logged, referenced by a "TICK-" style ID or described as "my
      ticket"/"my complaint"). Do NOT set this for questions about a booking/consultation itself.
    - wants_booking_status_check: true if asking whether a BOOKING/CONSULTATION is confirmed, or
      asking for its date/time/details (e.g. "is my booking confirmed", "what date is my
      consultation", "did my layout request get approved", "check my booking status"). This is
      DISTINCT from wants_status_check — a support ticket and a booking are different records
      with different IDs (TICK-xxx vs PEM-xxx), and mixing them up shows the wrong information
      to the client. If the message could plausibly mean either, prefer
      wants_booking_status_check unless a "TICK-" style ID or the word "ticket"/"complaint" is
      explicitly mentioned.
    - mentioned_ticket_id: literal ticket ID string if mentioned (e.g. "TICK-8F3A2C"), else null.
    - emotional_severity: one of "none", "mild", "moderate", "high" — how upset/frustrated the
      client currently sounds, based on word choice, tone, and content (a child crying, harsh
      language, all-caps, exclamation points, words like "ruined", "unacceptable", "furious" all
      indicate "high"). Judge this from the actual emotional content, not fixed trigger words.
      This is independent of whether the event is live or already over.
    - escalation_signal: true ONLY if (a) the event/situation is CURRENTLY ONGOING and needs
      time-critical intervention (a live_emergency), OR (b) the client explicitly demands a
      refund, asks for a manager/head of the company by name or title, or threatens to leave a
      bad review/take legal action. A client being very upset about something that already
      happened is NOT, by itself, escalation_signal — that's a high-priority complaint to route
      and resolve properly (with full details gathered), not a 15-minute-response fire drill.
      When in doubt about whether something is still happening, treat it as NOT a live emergency.
    - wants_booking_change: true if the user is asking to modify/change an existing booking's
      details (menu, guest count, date, venue, add-ons like parking passes or carving stations,
      etc.) with NO real complaint/grievance attached — a neutral, forward-looking change request.
      If the message is PRIMARILY a complaint about something that already went wrong, even if it
      also mentions wanting a change (e.g. "the food was cold AND I want to change our menu for
      next time, but I won't pay extra"), set this to false and let is_support_request/category
      handle it as a complaint instead — the grievance takes priority over the incidental change
      mention, since the complaint needs to be heard and resolved first.
      CRITICAL: if the user wants to CANCEL, CLEAR, or REMOVE an existing booking/slot entirely
      (not modify a detail within it), that is wants_cancellation, NOT wants_booking_change — even
      if they explain a reason like "our date moved" or "we don't need it anymore". Cancelling a
      booking and changing a detail within a booking are different actions; do not conflate them.
    - wants_cancellation: true if the user explicitly wants to cancel, remove, clear, or free up
      an existing booking/consultation slot — regardless of the reason given. This is mutually
      exclusive with wants_booking_change: cancelling the whole booking is never a "change".
    - wants_discount_help: true if the user reports a discount/promo code not applying, being
      rejected, or a related billing/checkout problem specifically about a CODE (not a general
      billing dispute or double-charge, which should be billing_discount category instead).

    Example of correctly formatted output:
    {{"is_support_request": true, "category": "vendor_quality", "issue_description": "The menu served didn't match what the family had chosen, and their son was upset enough to cry during the event.", "wants_human": false, "wants_status_check": false, "mentioned_ticket_id": null, "emotional_severity": "high", "escalation_signal": false, "wants_booking_change": false, "wants_discount_help": false, "wants_cancellation": false, "wants_booking_status_check": false}}

    Recent conversation history: {history_text}
    Latest user message: {user_message}

    Respond with valid JSON only.
    """

    if groq_client:
        try:
            response = groq_client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"},
                temperature=0.0
            )
            result = json.loads(response.choices[0].message.content.strip())
            # Guard against the category classifier hallucinating a category
            # key that doesn't exist in our fixed category set.
            if result.get("category") not in ticket_module.TICKET_CATEGORIES:
                result["category"] = None
            if result.get("emotional_severity") not in ("none", "mild", "moderate", "high"):
                result["emotional_severity"] = "none"
            return result
        except Exception as e:
            print(f"❌ Support classification failure: {e}")

    return {k: None for k in SUPPORT_CLASSIFICATION_KEYS}


def resolve_reference_choice(question: str, options: list, user_reply: str) -> Optional[str]:
    """
    Resolves an ordinal/referential reply ("the first one", "that one", "the
    second option") against a short list of options just offered, returning
    the literal matching option string, or None if it can't be determined.
    Kept as a tiny, cheap, dedicated call rather than folding this into the
    bigger extraction/classification prompts, since it's a narrow, common
    failure mode (brittle keyword matching breaks on any phrasing that
    doesn't literally repeat the option text).
    """
    if not groq_client:
        return None
    options_list = ", ".join(f'{i+1}. {opt}' for i, opt in enumerate(options))
    prompt = f"""
    A user was asked: "{question}"
    The available options were: {options_list}
    The user replied: "{user_reply}"

    Which option (if any) does the user's reply refer to? This includes ordinal references
    like "the first one", "the second option", "that one", direct restatements, or close
    paraphrases. Respond with valid JSON only, using exactly this key: {{"matched_option": "<the exact option text, or null if genuinely unclear>"}}
    """
    try:
        response = groq_client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            temperature=0.0
        )
        result = json.loads(response.choices[0].message.content.strip())
        matched = result.get("matched_option")
        return matched if matched in options else None
    except Exception as e:
        print(f"❌ Reference resolution failure: {e}")
        return None


def classify_discount_retry_reply(user_reply: str) -> str:
    """
    Classifies a client's reply after being walked through the discount-code
    retry procedure, into one of: "resolved", "still_failing", "wants_human".
    IMPORTANT SAFETY DEFAULT: if classification fails or is ambiguous, this
    returns "still_failing" (the safe outcome — offers a concrete fix) rather
    than "resolved" (the unsafe outcome — does nothing while the client
    believes their problem is handled). Brittle keyword matching on phrasing
    like "it doesnt work" (no apostrophe), "nope", "still nothing" etc. was
    unreliable enough to justify a dedicated small classification call here.
    """
    if not groq_client:
        return "still_failing"

    prompt = f"""
    A client was just walked through retrying a discount code at checkout. They replied: "{user_reply}"

    Classify this reply into EXACTLY one of these three outcomes:
    - "resolved": the client clearly indicates the code worked / issue is fixed / no more problem.
    - "still_failing": the client indicates the code still isn't working, in ANY phrasing
      (including informal, unpunctuated, or typo'd phrasing like "it doesnt work", "nope still nothing",
      "same issue", "no luck").
    - "wants_human": the client explicitly asks for a human, manager, real person, or to escalate.

    Respond with valid JSON only, using exactly this key: {{"outcome": "resolved" | "still_failing" | "wants_human"}}
    """
    try:
        response = groq_client.chat.completions.create(
            model="llama-3.3-70b-versatile",
            messages=[{"role": "user", "content": prompt}],
            response_format={"type": "json_object"},
            temperature=0.0
        )
        result = json.loads(response.choices[0].message.content.strip())
        outcome = result.get("outcome")
        if outcome in ("resolved", "still_failing", "wants_human"):
            return outcome
        return "still_failing"  # ambiguous classifier output -> safe default
    except Exception as e:
        print(f"❌ Discount retry classification failure: {e}")
        return "still_failing"  # classifier call failed -> safe default


def _default_support_data() -> dict:
    """Single source of truth for a blank support_data dict, so the reset
    logic in main.py can't drift out of sync across its several call sites."""
    return {
        "category": None, "issue_description": None, "contact_name": None,
        "contact_email": None, "contact_phone": None, "is_escalation": False,
        "follow_up_asked": False, "awaiting_status_ticket_id": False, "lookup_ticket_id": None,
        "booking_lookup_attempted": False, "has_matching_booking": False, "matched_booking_summary": None,
        "emotional_severity": "none", "apology_given": False, "details_asked_count": 0,
        "lookup_tracking_id": None, "linked_event_manager": None, "details_captured": False,
    }

def _default_booking_change_data() -> dict:
    """Single source of truth for a blank booking_change_data dict — tracks
    progress through the self-service 'change my event details' flow:
    identify booking -> confirm with client -> ask what to change -> quote
    fee -> confirm -> commit to Sheets -> notify admin."""
    return {
        "lookup_email": None,
        "lookup_phone": None,
        "matched_booking": None,       # full dict from find_booking_by_contact / get_booking_details_by_id
        "confirmed_by_client": False,  # client confirmed this IS their booking
        "change_type": None,           # key into ticket_module.CHANGE_FEE_POLICY
        "change_value": None,          # the new value requested (e.g. new menu choice)
        "awaiting_change_value": False,  # tracks whether we've asked for change_value and are waiting on the answer
        "quoted_fee": None,
        "fee_confirmed": False,
        "awaiting_ticket_redirect_confirm": False,
    }

def _default_discount_help_data() -> dict:
    """Single source of truth for a blank discount_help_data dict — tracks
    the self-service discount-code troubleshooting flow: which code they
    tried -> re-confirm usage -> if still failing, issue replacement."""
    return {
        "code_provided": None,
        "retry_explained": False,
    }

def _default_booking_status_data() -> dict:
    """Single source of truth for a blank booking_status_data dict — tracks
    the 'is my booking confirmed / what's my date and time' self-service
    lookup flow, kept entirely separate from support ticket status checks
    since bookings (PEM-xxx) and tickets (TICK-xxx) are different records."""
    return {
        "lookup_tracking_id": None,
    }

def handle_post_booking_tasks_enriched(booking_data: dict, tracking_id: str, disc_data: dict):
    # NEW: assign a named event manager based on event type, per the KB
    # roster, so future support/escalation tickets can reference the actual
    # person coordinating this client's event.
    assigned_manager = ticket_module.assign_event_manager(booking_data.get("event_type"))

    enriched_row = {
        "tracking_id": tracking_id,
        "status": "CONFIRMED",
        "name": booking_data.get("name"),
        "email": booking_data.get("email"),
        "phone": booking_data.get("phone"),
        "event_type": booking_data.get("event_type"),
        "event_date": booking_data.get("event_date"),
        "event_time": booking_data.get("event_time"),
        "guest_count": disc_data.get("guest_count"),
        "location_pref": disc_data.get("location_pref"),
        "setup_style": disc_data.get("indoor_outdoor"),
        "atmosphere_vibe": disc_data.get("vibe_style"),
        "event_manager": assigned_manager,
        "package": booking_data.get("chosen_package") or "Standard",
        "modifications": "",
        "charges_modification": "0",
    }
    
    try:
        log_lead_to_sheets(enriched_row)
    except Exception as e:
        print(f"⚠️ Google Sheets Enhanced Logging failed: {e}")

    try:
        spec_summary = (
            f"\n\n--- YOUR BESPOKE EVENT SPECIFICATIONS ---\n"
            f"Celebration Profile: {enriched_row['event_type']}\n"
            f"Chosen Package: {enriched_row['package']}\n"
            f"Expected Attendance: {enriched_row['guest_count']} guests\n"
            f"Target Location: {enriched_row['location_pref']}\n"
            f"Venue Layout: {enriched_row['setup_style']}\n"
            f"Ambiance Atmosphere: {enriched_row['atmosphere_vibe']}\n"
            f"Your Dedicated Event Manager: {assigned_manager}\n"
        )
        send_confirmation_email(
            recipient_email=enriched_row['email'].strip().lower(),
            name=enriched_row['name'].strip(),
            date=enriched_row['event_date'].strip(),
            time=enriched_row['event_time'].strip(),
            tracking_id=tracking_id,
            extra_notes=spec_summary
        )
    except Exception as e:
        print(f"⚠️ Enhanced Confirmation Email failed: {e}")

async def generate_response_stream(prompt: str, system_instruction: str, state: Optional[dict] = None):
    gemini_success = False
    full_reply_chunks = []
    if gemini_model:
        try:
            combined_prompt = f"{system_instruction}\n\nUser Query: {prompt}"
            response = gemini_model.generate_content(combined_prompt, stream=True)
            for chunk in response:
                if chunk.text:
                    full_reply_chunks.append(chunk.text)
                    yield f"data: {json.dumps({'text': chunk.text})}\n\n"
                    await asyncio.sleep(0.01)
            gemini_success = True
        except Exception as gemini_err:
            pass

    if not gemini_success and groq_client:
        try:
            groq_messages = [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": f"User's input: {prompt}"}
            ]
            stream = groq_client.chat.completions.create(
                model="llama-3.3-70b-versatile",
                messages=groq_messages,
                stream=True,
                temperature=0.2
            )
            for chunk in stream:
                content = chunk.choices[0].delta.content
                if content:
                    full_reply_chunks.append(content)
                    yield f"data: {json.dumps({'text': content})}\n\n"
                    await asyncio.sleep(0.01)
        except Exception as groq_err:
            error_json = json.dumps({'text': "⚠️ System temporarily unavailable."})
            yield f"data: {error_json}\n\n"

    # Persist the bot's full reply so future turns know what was just asked.
    if state is not None:
        full_reply = "".join(full_reply_chunks).strip()
        if full_reply:
            state["chat_history"].append(f"Samantha: {full_reply}")

@app.post("/api/chat/stream")
async def chat_endpoint_stream(payload: ChatRequest, background_tasks: BackgroundTasks):
    session_id = payload.session_id
    user_msg = payload.message.strip()
    
    is_new_session = session_id not in CONVERSATION_STATES
    if is_new_session:
        CONVERSATION_STATES[session_id] = {
            "stage": "info_gathering",
            "booking_data": {"name": None, "email": None, "phone": None, "event_type": None, "event_date": None, "event_time": None, "chosen_package": None},
            "cancellation_data": {"tracking_id": None, "identifier": None},
            "discovery_data": {
                "client_name": None,
                "event_type": None,
                "guest_count": None,
                "location_pref": None,
                "indoor_outdoor": None,
                "vibe_style": None,
                "package_proposed": False,
                "proposed_package_name": None,
                "declined_package_names": [],
                "package_approved_confirmed": False,
                "email_sent_opt": False,
                "discount_claimed": False,
                "booking_declined": False,
                "manager_consultation_asked": False,
            },
            "support_data": _default_support_data(),
            "booking_change_data": _default_booking_change_data(),
            "discount_help_data": _default_discount_help_data(),
            "booking_status_data": _default_booking_status_data(),
            "last_ticket_id": None,
            "last_ticket_open_for_notes": False,
            "chat_history": []
        }

    state = CONVERSATION_STATES[session_id]
    print(f"🧭 [session {session_id}] {'NEW SESSION CREATED' if is_new_session else 'existing session found'} | id(state)={id(state)} | current discovery_data BEFORE this turn: {state['discovery_data']}")
    state["chat_history"].append(f"User: {user_msg}")
    
    disc = state["discovery_data"]
    user_msg_lower = user_msg.lower()

    # Global intent mapping flags
    # FIXED: previously used bare substring matching (e.g. "id" in user_msg),
    # which matched inside ordinary words like "inside", "wide", "said",
    # "decided" — a real, serious bug that silently tripped status/lookup
    # detection on completely unrelated messages. Using word-boundary-aware
    # matching for short/ambiguous tokens like "id" prevents this.
    import re as _re_intent
    def _contains_word(text: str, word: str) -> bool:
        if " " in word:
            return word in text  # multi-word phrases are safe as substrings
        return _re_intent.search(rf"\b{_re_intent.escape(word)}\b", text) is not None
    is_asking_status_or_lookup = any(_contains_word(user_msg_lower, w) for w in ["confirm", "scheduled", "check my slot", "status", "verify", "my booking", "my consultation", "lookup", "id"])
    is_asking_general_qa = any(_contains_word(user_msg_lower, w) for w in ["package", "detail", "tell me more", "included", "price", "cost", "options", "hours", "person", "visit", "business", "information", "available", "availability", "how much"])
    
    # 1. Capture the last question asked by Samantha from history logs to anchor extraction context
    last_bot_question = ""
    for turn in reversed(state["chat_history"][:-1]):
        if turn.startswith("Samantha:"):
            last_bot_question = turn.replace("Samantha:", "").strip()
            break

    # 2. Extract conversation variables with contextual anchoring (Pass last_bot_question here)
    extracted = extract_entities_with_fallback("\n".join(state["chat_history"][-6:]), user_msg, disc, last_bot_question)
    print(f"🧭 [session {session_id}] last_bot_question={last_bot_question!r}")
    print(f"🧭 [session {session_id}] extracted={extracted}")

    
    # 🌎 Operational Scope Check
    target_loc = (extracted.get("location_pref") or user_msg).lower()
    intl_keywords = ["islamabad", "pakistan", "london", "dubai", "lahore", "karachi", "india", "uk", "canada", "paris", "tokyo", "australia"]
    if any(intl_word in target_loc for intl_word in intl_keywords):
        async def scope_rejection_stream():
            msg = "Platinum Event Management operates exclusively within the United States. We do not provide services or venues outside the US."
            yield f"data: {json.dumps({'text': msg})}\n\n"
        return StreamingResponse(scope_rejection_stream(), media_type="text/event-stream")

# ====================================================
    # 🛡️ STRICT NON-DESTRUCTIVE MEMORY GUARD
    # ====================================================
    # Define an explicit helper function to validate incoming extracted data
    def is_valid_entity(val):
        if val is None:
            return False
        # Prevent stringified nulls or empty placeholders from corrupting the database
        if str(val).strip().lower() in ["", "none", "null", "undefined", "false"]:
            return False
        return True

    # Accumulate data continuously—NEVER allow incoming nulls to wipe out existing memory slots
    if is_valid_entity(extracted.get("name")):
        disc["client_name"] = str(extracted["name"]).strip()
        state["booking_data"]["name"] = str(extracted["name"]).strip()
        
    if is_valid_entity(extracted.get("event_type")):
        disc["event_type"] = str(extracted["event_type"]).strip()
        state["booking_data"]["event_type"] = str(extracted["event_type"]).strip()
        
    if is_valid_entity(extracted.get("guest_count")):
        disc["guest_count"] = str(extracted["guest_count"]).strip()
        
    if is_valid_entity(extracted.get("location_pref")):
        disc["location_pref"] = str(extracted["location_pref"]).strip()
        
    if is_valid_entity(extracted.get("indoor_outdoor")):
        disc["indoor_outdoor"] = str(extracted["indoor_outdoor"]).strip()
        
    if is_valid_entity(extracted.get("vibe_style")):
        disc["vibe_style"] = str(extracted["vibe_style"]).strip()

    # Apply the exact same safety guard to contact channels
    if is_valid_entity(extracted.get("email")) and extracted["email"] != "Declined":
        state["booking_data"]["email"] = str(extracted["email"]).strip()
        disc["email_sent_opt"] = True
    elif extracted.get("email") == "Declined":
        disc["email_sent_opt"] = True  # they were asked and declined; don't ask again

    if is_valid_entity(extracted.get("phone")) and extracted["phone"] != "Declined":
        state["booking_data"]["phone"] = str(extracted["phone"]).strip()
        disc["discount_claimed"] = True
    elif extracted.get("phone") == "Declined":
        disc["discount_claimed"] = True  # they were asked and declined; don't ask again
        
    # Break out of loop constraints gracefully if asking lookups/info.
    # SCOPE GUARD: this must NEVER touch support_ticket_loop, booking_change_loop,
    # discount_help_loop, or cancellation_loop — only booking_loop. A prior bug
    # class involved these dedicated loops silently losing their stage mid-flow;
    # keeping this condition narrowly scoped (and explicit about it) prevents
    # that from recurring here.
    if (is_asking_status_or_lookup or is_asking_general_qa) and state["stage"] == "booking_loop":
        state["stage"] = "info_gathering"

    # ====================================================
    # 🎫 UNIFIED SUPPORT/CHANGE/DISCOUNT ROUTING
    # ====================================================
    # REDESIGNED: previously this ran three separate, independently brittle
    # keyword-list checks (discount_issue_keywords, booking_change_keywords,
    # support_precheck_keywords) BEFORE ever calling the real classifier — so
    # any message whose exact wording didn't happen to match one of those
    # lists silently fell through to plain discovery, INCLUDING literal live
    # emergencies ("the circuit breaker just tripped", "the AV system is
    # making deafening static during the keynote", "doors are locked and
    # nobody is answering"). That is a serious, unacceptable gap for a
    # support system to have — keyword lists cannot reliably cover
    # open-ended natural language, no matter how much they're extended.
    #
    # FIX: classify_support_request now runs UNCONDITIONALLY on every
    # message while we're not already inside a dedicated loop, and its
    # output (not separate keyword lists) decides the destination:
    # discount_help_loop, booking_change_loop, or support_ticket_loop.
    # This costs one extra Groq call per turn during normal conversation,
    # which is a reasonable, deliberate trade-off against silently missing
    # a live emergency or a real complaint.
    _in_early_support_stage = (
        state["stage"] == "support_ticket_loop"
        and not state["support_data"].get("category")
        and not state["support_data"].get("contact_email")
        and not state["support_data"].get("contact_phone")
    )
    _dedicated_loop_stages = ("support_ticket_loop", "booking_change_loop", "discount_help_loop", "cancellation_loop", "booking_status_loop")
    # FIXED (again): a bare "yes"/"no" reply to the package fit-check question
    # ("Does this fit what you're looking for?") has zero standalone context
    # for the support/change/discount classifier to reason about — it was
    # hallucinating booking-change or booking-status intent from these short,
    # context-free replies (e.g. "no" alone routed to booking_change_loop).
    # ROOT CAUSE OF THE REPEAT FAILURE: this guard previously checked
    # disc.get("package_proposed"), but that flag is only ever SET inside
    # the funnel state machine further down in this same function — which
    # runs AFTER this routing block, once per turn. So on the turn
    # replying to the very FIRST pitch, package_proposed was still False
    # here (it hadn't been updated yet this turn), and the guard silently
    # failed to protect exactly the case it was meant to catch. Detect "a
    # package was just shown" directly from last_bot_question instead,
    # which reflects the true state of the conversation regardless of
    # where in this turn's execution we are.
    import re as _re_pkg_guard
    _a_package_was_just_shown_guard = bool(_re_pkg_guard.search(r"Package:\s*", last_bot_question))
    _reply_clean_guard = user_msg.strip().lower().rstrip(".!?")
    _clear_yes_no_words = {
        "no", "nope", "nah", "not really", "not quite", "not this one", "no thanks", "not for me",
        "yes", "yeah", "yep", "sure", "sounds good", "perfect", "great", "love it", "that works", "i like it", "this works",
    }
    _awaiting_package_fit_answer = (
        _a_package_was_just_shown_guard
        and (extracted.get("package_approved") is None or _reply_clean_guard in _clear_yes_no_words)
        and len(user_msg.split()) <= 6
    )
    _should_classify = ((state["stage"] not in _dedicated_loop_stages) or _in_early_support_stage) and not _awaiting_package_fit_answer

    # CODE-LEVEL GUARD (not just a prompt instruction): a message that ONLY
    # expresses intent to complain — "I'd like to file a complaint", "I have
    # an issue", "I need support" — contains no actual problem description.
    # Groq's JSON mode has no hard schema enforcement, so even with prompt
    # instructions telling it not to, it can still fabricate a plausible-
    # looking category + issue_description from a message like this. This
    # function catches that case in code, regardless of what the LLM returns.
    _INTENT_ONLY_PHRASES = [
        "file a complaint", "make a complaint", "have a complaint", "lodge a complaint",
        "i have an issue", "i have a problem", "report an issue", "report a problem",
        "need support", "need help with something", "open a ticket", "file a ticket",
        "create a ticket", "raise a ticket", "submit a complaint", "submit a ticket",
        "give feedback", "give a feedback", "give post-event feedback", "give post event feedback",
        "share feedback", "leave feedback", "provide feedback",
    ]
    def _message_describes_real_issue(msg: str) -> bool:
        stripped = msg.lower().strip().rstrip(".!")
        for phrase in _INTENT_ONLY_PHRASES:
            stripped = stripped.replace(phrase, "")
        leftover = "".join(ch for ch in stripped if ch.isalnum() or ch.isspace()).strip()
        filler_words = {"i", "d", "like", "to", "a", "an", "the", "with", "about", "please", "can", "you", "help", "me", "post", "event"}
        meaningful_words = [w for w in leftover.split() if w not in filler_words]
        return len(meaningful_words) >= 3

    if _should_classify:
        support_classification = classify_support_request("\n".join(state["chat_history"][-6:]), user_msg)

        if support_classification.get("wants_cancellation") and state["stage"] not in _dedicated_loop_stages:
            # Highest precedence: cancelling a booking is a clean, unambiguous
            # action that must never be absorbed into wants_booking_change
            # (e.g. "cancel my slot because our date moved" was previously
            # misread as a date-change request and routed to
            # booking_change_loop instead of cancellation_loop).
            state["stage"] = "cancellation_loop"
        elif support_classification.get("wants_booking_status_check") and state["stage"] not in _dedicated_loop_stages:
            # Distinct from wants_status_check (support ticket status) — a
            # booking/consultation confirmation check is a different record
            # (PEM-xxx) from a support ticket (TICK-xxx). Routing this into
            # support_ticket_loop previously risked confusing the two.
            state["stage"] = "booking_status_loop"
            state["booking_status_data"] = _default_booking_status_data()
        elif support_classification.get("wants_discount_help") and state["stage"] not in _dedicated_loop_stages:
            state["stage"] = "discount_help_loop"
            state["support_data"] = _default_support_data()
        elif support_classification.get("wants_booking_change") and state["stage"] not in _dedicated_loop_stages:
            state["stage"] = "booking_change_loop"
            state["support_data"] = _default_support_data()
        elif support_classification.get("is_support_request"):
            state["stage"] = "support_ticket_loop"
            sd = state["support_data"]
            if support_classification.get("wants_status_check"):
                sd["awaiting_status_ticket_id"] = True
            issue_actually_described = _message_describes_real_issue(user_msg)
            if support_classification.get("category") and (issue_actually_described or support_classification.get("wants_human")):
                sd["category"] = support_classification["category"]
            if support_classification.get("issue_description") and issue_actually_described:
                sd["issue_description"] = support_classification["issue_description"]
            if support_classification.get("wants_human"):
                sd["is_escalation"] = True
                sd["category"] = "human_escalation"
            if support_classification.get("mentioned_ticket_id"):
                sd["lookup_ticket_id"] = support_classification["mentioned_ticket_id"]
            # Escalation is driven by escalation_signal alone — the classifier
            # explicitly distinguishes "actively urgent / time-critical or
            # explicit refund-manager demand" (escalation_signal) from "the
            # client is very upset about something that already happened"
            # (emotional_severity alone). A client whose son cried at an event
            # that's already over is a high-priority complaint to route and
            # resolve properly, not a 15-minute-response fire drill — only
            # true escalation_signal forces that treatment.
            if support_classification.get("escalation_signal"):
                sd["is_escalation"] = True
            sd["emotional_severity"] = support_classification.get("emotional_severity", "none")

    _protected_stages = ("support_ticket_loop", "booking_change_loop", "discount_help_loop", "cancellation_loop", "booking_status_loop")
    if state["stage"] != "post_booking_completed":
        # FIXED: previously "book"/"schedule"/"appointment"/"reserve" fired
        # unconditionally with NO funnel-completion gate — so "I'd like to
        # BOOK an event for my brother's anniversary" (the very first
        # message) skipped discovery and package recommendation entirely and
        # jumped straight into booking_loop asking for a name. The funnel
        # must actually be complete (package shown + email/phone resolved +
        # manager consultation asked) before ANY booking trigger — including
        # the base word "book" — is allowed to start booking_loop. A mention
        # of wanting to eventually book an event is normal early conversation,
        # not a request to skip straight to the calendar.
        funnel_reached_booking_prompt = (
            bool(disc.get("package_proposed"))
            and bool(disc.get("email_sent_opt"))
            and bool(disc.get("discount_claimed"))
            and bool(disc.get("manager_consultation_asked"))
        )
        booking_triggers = ["schedule", "appointment", "reserve", "consultation"] if funnel_reached_booking_prompt else []
        if funnel_reached_booking_prompt:
            booking_triggers.extend(["book", "yes", "sure", "ok", "okay", "yep", "yeah", "let's do it"])
        if any(word in user_msg_lower for word in booking_triggers) and not is_asking_status_or_lookup and state["stage"] not in _protected_stages:
            state["stage"] = "booking_loop"
        elif any(word in user_msg_lower for word in ["cancel", "delete reservation", "remove slot"]) and state["stage"] not in _protected_stages:
            state["stage"] = "cancellation_loop"

    # ====================================================
    # 📝 POST-TICKET FOLLOW-UP NOTE CAPTURE
    # ====================================================
    # Per instruction: after a ticket is logged, the client may send further
    # detail about the SAME complaint in a later message. Rather than losing
    # that (or forcing it into a brand new ticket/discovery flow), capture it
    # into the ticket's "Additional Notes" column if nothing else has already
    # claimed this turn (no new dedicated loop triggered, still plain
    # info_gathering) and the message reads as real additional content.
    if (
        state["stage"] == "info_gathering"
        and state.get("last_ticket_open_for_notes")
        and state.get("last_ticket_id")
        and _message_describes_real_issue(user_msg)
    ):
        async def append_note_stream():
            try:
                appended = append_ticket_note(state["last_ticket_id"], user_msg.strip())
            except Exception as e:
                print(f"⚠️ Ticket note append failed: {e}")
                appended = False
            # Close the window after one use — this is meant to catch the
            # immediate "oh, and also..." follow-up right after a ticket is
            # created, not to silently intercept every future message as a
            # ticket note for the rest of the conversation.
            CONVERSATION_STATES[session_id]["last_ticket_open_for_notes"] = False
            if appended:
                note_resp = f"Got it, I've added that detail to Ticket {state['last_ticket_id']} for our team. Anything else?"
            else:
                note_resp = "Noted — I wasn't able to attach that to the ticket record just now, but I've got it here if you'd like to add anything else."
            state["chat_history"].append(f"Samantha: {note_resp}")
            yield f"data: {json.dumps({'text': note_resp})}\n\n"
        return StreamingResponse(append_note_stream(), media_type="text/event-stream")



    # ====================================================
    # 🔁 STATE 1: BOOKING LOOP
    # ====================================================
    if state["stage"] == "booking_loop":
        if state["booking_data"]["email"] == "Declined": state["booking_data"]["email"] = None
        if state["booking_data"]["phone"] == "Declined": state["booking_data"]["phone"] = None

        if disc["client_name"] and not state["booking_data"]["name"]: state["booking_data"]["name"] = disc["client_name"]
        if disc["event_type"] and not state["booking_data"]["event_type"]: state["booking_data"]["event_type"] = disc["event_type"]
            
        for key in state["booking_data"].keys():
            if extracted.get(key) and extracted[key] != "Declined":
                state["booking_data"][key] = extracted[key]

        # Validate date/time the moment they're captured, not only at final
        # scheduling. Previously a bad date sat silently in state through
        # every other question (phone, more discovery, etc.) and only
        # surfaced as a rejection at the very last step, forcing the user to
        # redo the whole date/time exchange after everything else was done.
        #
        # Also tolerant of multiple common formats: Groq's JSON extraction
        # has no hard schema enforcement, so it sometimes returns time as
        # "5 pm" / "5:00 PM" instead of normalizing to "17:00", especially
        # when date and time are given together in one message. A single
        # rigid strptime pattern rejected those valid answers outright.
        date_time_error = None
        b_date = state["booking_data"].get("event_date")
        b_time = state["booking_data"].get("event_time")
        if b_date and b_time:
            candidate_dt = None
            date_str = str(b_date).strip()
            time_str = str(b_time).strip()
            combined = f"{date_str} {time_str}"
            for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %I:%M %p", "%Y-%m-%d %I %p", "%Y-%m-%d %I:%M%p", "%Y-%m-%d %I%p"):
                try:
                    candidate_dt = datetime.datetime.strptime(combined, fmt)
                    break
                except ValueError:
                    continue

            if candidate_dt is None:
                date_time_error = "I couldn't understand that date/time — please provide the date as YYYY-MM-DD and time as HH:MM."
                state["booking_data"]["event_date"] = None
                state["booking_data"]["event_time"] = None
            else:
                # Normalize to the canonical HH:MM (24h) format the rest of
                # the pipeline (verify_and_book_calendar_event) expects.
                state["booking_data"]["event_time"] = candidate_dt.strftime("%H:%M")
                if candidate_dt < datetime.datetime.now():
                    date_time_error = "That date and time have already passed. Please provide a future date and time for your consultation."
                    state["booking_data"]["event_date"] = None
                    state["booking_data"]["event_time"] = None

        if date_time_error:
            state["chat_history"].append(f"Samantha: {date_time_error}")
            async def date_error_stream(): yield f"data: {json.dumps({'text': date_time_error})}\n\n"
            return StreamingResponse(date_error_stream(), media_type="text/event-stream")

        missing_fields = [k for k, v in state["booking_data"].items() if v is None]
        
        if not missing_fields:
            tracking_number = f"PEM-{uuid.uuid4().hex[:5].upper()}"
            
            async def generate_booking_result():
                progress_json = json.dumps({'text': '⏳ Synchronizing with Google Calendar and locking your session...\n\n'})
                yield f"data: {progress_json}\n\n"
                await asyncio.sleep(0.4)
                
                result = verify_and_book_calendar_event(state["booking_data"], tracking_number)
                if result["status"] == "success":
                    background_tasks.add_task(handle_post_booking_tasks_enriched, state["booking_data"].copy(), tracking_number, disc.copy())
                    
                    response_text = (
                        f"🎉 Consultation Confirmed, {state['booking_data']['name']}!\n\n"
                        f"📅 Date: {state['booking_data']['event_date']} | Time: {state['booking_data']['event_time']} (PKT)\n"
                        f"🎟️ Tracking ID: {tracking_number}\n\n"
                        f"Your consultation is locked. The details have been successfully logged and sent to your email address."
                    )
                    CONVERSATION_STATES[session_id]["stage"] = "post_booking_completed"
                else:
                    response_text = f"⚠️ Scheduling conflict: {result.get('message')}"
                    error_msg = str(result.get("message", "")).lower()
                    # If the conflict is about the date/time specifically (past date,
                    # slot occupied), clear just those two fields so next turn asks
                    # for a fresh slot instead of silently re-attempting the same
                    # rejected date/time forever. If it's a duplicate-booking
                    # conflict, the date/time weren't the problem, so leave them.
                    if "past" in error_msg or "occupied" in error_msg or "slot" in error_msg:
                        CONVERSATION_STATES[session_id]["booking_data"]["event_date"] = None
                        CONVERSATION_STATES[session_id]["booking_data"]["event_time"] = None
                        response_text += " Please provide a new date and time."
                    elif "already have an active" in error_msg:
                        # Retrying booking here will never succeed until the existing
                        # booking is cancelled — get the user out of booking_loop so
                        # they aren't stuck in a dead-end retry cycle, and point them
                        # at cancellation with the exact identity format required.
                        CONVERSATION_STATES[session_id]["stage"] = "info_gathering"
                        response_text += (
                            " To cancel it, tell me you'd like to cancel, then provide the exact "
                            "Tracking ID used on that booking."
                        )
                
                yield f"data: {json.dumps({'text': response_text})}\n\n"
                return
            
            return StreamingResponse(generate_booking_result(), media_type="text/event-stream")
        else:
            prompts_dict = {
                "name": "May I please have your Full Name for the calendar records?",
                "email": "What Email Address should we use to send your calendar invite?",
                "phone": "What Contact Number should we link to your calendar invite?",
                "event_type": "What type of celebration are we coordinating (e.g., Wedding, Corporate, Birthday)?",
                "event_date": "What Date (YYYY-MM-DD) works best for your initial consultation?",
                "event_time": "And what Time (HH:MM) would you prefer to receive our designer's call?"
            }
            next_prompt_text = prompts_dict[missing_fields[0]]
            state["chat_history"].append(f"Samantha: {next_prompt_text}")
            async def single_prompt_stream(): yield f"data: {json.dumps({'text': next_prompt_text})}\n\n"
            return StreamingResponse(single_prompt_stream(), media_type="text/event-stream")

    # ====================================================
    # 🔁 STATE 2: CANCELLATION LOOP
    # ====================================================
    elif state["stage"] == "cancellation_loop":
        if extracted.get("tracking_id") and isinstance(extracted.get("tracking_id"), str):
            state["cancellation_data"]["tracking_id"] = extracted["tracking_id"]

        # Also try to pull a PEM-shaped Tracking ID directly out of this
        # message in case the extractor missed it (e.g. a bare ID reply).
        if not state["cancellation_data"]["tracking_id"]:
            import re as _re_cancel
            tid_match = _re_cancel.search(r"PEM-[A-Z0-9]{4,6}", user_msg.upper())
            if tid_match:
                state["cancellation_data"]["tracking_id"] = tid_match.group(0)

        c_id = state["cancellation_data"]["tracking_id"]

        if not c_id:
            c1_text = 'May I please have your unique Tracking ID to free up the slot?'
            state["chat_history"].append(f"Samantha: {c1_text}")
            async def c1(): yield f"data: {json.dumps({'text': c1_text})}\n\n"
            return StreamingResponse(c1(), media_type="text/event-stream")
        else:
            async def process_cancellation():
                release_json = json.dumps({'text': '⏳ Processing cancellation and updating records...\n\n'})
                yield f"data: {release_json}\n\n"
                result = cancel_calendar_event(c_id)
                if result["status"] == "success":
                    response_text = f"❌ Cancellation Verified. Booking slot {c_id} has been cleared from our systems."
                    CONVERSATION_STATES[session_id]["stage"] = "info_gathering"
                    CONVERSATION_STATES[session_id]["cancellation_data"] = {"tracking_id": None, "identifier": None}
                else:
                    response_text = (
                        f"⚠️ {result.get('message')} Please double-check the Tracking ID and try again, "
                        f"or reply 'cancel' to start over."
                    )
                    CONVERSATION_STATES[session_id]["cancellation_data"]["tracking_id"] = None
                yield f"data: {json.dumps({'text': response_text})}\n\n"
            return StreamingResponse(process_cancellation(), media_type="text/event-stream")

    # ====================================================
    # 📅 STATE 2b-2: BOOKING STATUS CHECK LOOP
    # ====================================================
    # Kept entirely separate from support_ticket_loop's status check —
    # a booking (PEM-xxx) and a support ticket (TICK-xxx) are different
    # records, and conflating "is my booking confirmed" with "what's the
    # status of my complaint" would show the client the wrong information.
    elif state["stage"] == "booking_status_loop":
        bsd = state["booking_status_data"]

        if not bsd.get("lookup_tracking_id"):
            import re as _re_bsl
            tid_match = _re_bsl.search(r"PEM-[A-Z0-9]{4,6}", user_msg.upper())
            if tid_match:
                bsd["lookup_tracking_id"] = tid_match.group(0)
            else:
                ask_tid = "Sure — could you share your booking Tracking ID (looks like PEM-XXXXX) so I can check on that?"
                state["chat_history"].append(f"Samantha: {ask_tid}")
                async def ask_tid_stream(): yield f"data: {json.dumps({'text': ask_tid})}\n\n"
                return StreamingResponse(ask_tid_stream(), media_type="text/event-stream")

        async def check_booking_status():
            try:
                found = get_booking_details_by_id(bsd["lookup_tracking_id"])
            except Exception as e:
                print(f"⚠️ Booking status lookup failed: {e}")
                found = None

            if found:
                resp = (
                    f"📋 **Booking Status**\n\n"
                    f"**Event Type:** {found.get('event_type', 'N/A')}\n"
                    f"**Tracking ID:** `{found['tracking_id']}`\n"
                    f"**Status:** {found.get('status', 'N/A')}\n"
                    f"**Guest:** {found.get('guest_count', 'N/A')}\n"
                    f"**Location:** {found.get('location_pref', 'N/A')}\n"
                    f"**Setup:** {found.get('setup_style', 'N/A')}\n"
                    f"**Ambiance:** {found.get('atmosphere_vibe', 'N/A')}\n"
                    f"**Event Manager:** {found.get('event_manager', 'Unassigned')}\n"
                    f"**Package:** {found.get('package', 'Standard')}\n"
                    f"**Booking Date:** {found.get('event_date', 'N/A')}\n"
                    f"**Booking Time:** {found.get('event_time', 'N/A')}\n\n"
                    f"Let me know if you'd like to change anything."
                )
            else:
                resp = f"I couldn't find a booking matching '{bsd['lookup_tracking_id']}' — mind double-checking the Tracking ID?"

            CONVERSATION_STATES[session_id]["stage"] = "info_gathering"
            CONVERSATION_STATES[session_id]["booking_status_data"] = _default_booking_status_data()
            state["chat_history"].append(f"Samantha: {resp}")
            yield f"data: {json.dumps({'text': resp})}\n\n"
        return StreamingResponse(check_booking_status(), media_type="text/event-stream")

    # ====================================================
    # 🎟️ STATE 2c: DISCOUNT CODE SELF-SERVICE LOOP
    # ====================================================
    # Per instruction: try the existing code + payment instructions FIRST;
    # only escalate to a brand-new replacement code if the client confirms
    # it's still not working after that.
    elif state["stage"] == "discount_help_loop":
        dh = state["discount_help_data"]

        # ---- Determine which code they mean ----
        # Keyword/literal match first (fast path for the common case where
        # they type the code itself), falling back to a small classification
        # call for ordinal/referential replies ("the first one", "that one").
        if not dh.get("code_provided"):
            found_code = next((c for c in ticket_module.VALID_DISCOUNT_CODES if c in user_msg.upper()), None)
            if not found_code:
                # Only bother with the extra call if the message plausibly
                # refers back to the options just offered (short reply).
                if len(user_msg.split()) <= 6:
                    code_list = list(ticket_module.VALID_DISCOUNT_CODES.keys())
                    ref_result = resolve_reference_choice(
                        question="Which discount code are you trying to use — EBPLATINUM10 or ONYXTECH15?",
                        options=code_list,
                        user_reply=user_msg,
                    )
                    if ref_result in code_list:
                        found_code = ref_result
            if found_code:
                dh["code_provided"] = found_code

        if not dh.get("code_provided"):
            ask_code = "Which discount code are you trying to use — EBPLATINUM10 or ONYXTECH15?"
            state["chat_history"].append(f"Samantha: {ask_code}")
            async def ask_code_stream(): yield f"data: {json.dumps({'text': ask_code})}\n\n"
            return StreamingResponse(ask_code_stream(), media_type="text/event-stream")

        code_info = ticket_module.VALID_DISCOUNT_CODES.get(dh["code_provided"])

        if not dh.get("retry_explained"):
            dh["retry_explained"] = True
            explain_text = (
                f"The code {dh['code_provided']} should give you {code_info['percent_off']}% off — "
                f"{ticket_module.PAYMENT_GATEWAY_INSTRUCTIONS}"
            )
            state["chat_history"].append(f"Samantha: {explain_text}")
            async def explain_stream(): yield f"data: {json.dumps({'text': explain_text})}\n\n"
            return StreamingResponse(explain_stream(), media_type="text/event-stream")

        # They've already been walked through it once — classify their reply.
        # IMPORTANT: keyword-substring matching is too brittle for open-ended
        # natural language here ("it doesnt work" vs "not working" vs "still
        # failing" vs "nope" vs typos) — a wrong classification here silently
        # tells the client their broken code is "sorted", which is worse than
        # just asking again. Use the dedicated classifier and default to
        # "still failing" (the SAFE outcome — offers a fix) whenever it's
        # ambiguous, rather than defaulting to "resolved" (the UNSAFE outcome
        # — does nothing while the client thinks it's handled).
        reply_outcome = classify_discount_retry_reply(user_msg)

        if reply_outcome == "wants_human":
            state["stage"] = "support_ticket_loop"
            sd = state["support_data"]
            sd["category"] = "billing_discount"
            sd["issue_description"] = f"Discount code {dh['code_provided']} still not applying after guided retry; client requested human assistance."
            sd["contact_email"] = state["booking_data"].get("email") if state["booking_data"].get("email") != "Declined" else None
            sd["contact_phone"] = state["booking_data"].get("phone") if state["booking_data"].get("phone") != "Declined" else None
            sd["apology_given"] = True  # already acknowledged during the discount troubleshooting above
            sd["details_asked_count"] = 1  # issue is already well-described; skip re-asking for detail
            sd["details_captured"] = True
            state["discount_help_data"] = _default_discount_help_data()
            # Continue straight into the next real step (asking for the
            # Tracking ID) instead of stopping on a flat handoff statement
            # with nothing for the user to respond to.
            handoff_text = "Understood — let's get this over to our team directly. Could you share your booking Tracking ID (looks like PEM-XXXXX) so I can pull up your details?"
            state["chat_history"].append(f"Samantha: {handoff_text}")
            async def handoff_stream(): yield f"data: {json.dumps({'text': handoff_text})}\n\n"
            return StreamingResponse(handoff_stream(), media_type="text/event-stream")

        elif reply_outcome == "resolved":
            resolved_text = "Wonderful, glad that's sorted! Let me know if there's anything else I can help with."
            state["stage"] = "info_gathering"
            state["discount_help_data"] = _default_discount_help_data()
            state["chat_history"].append(f"Samantha: {resolved_text}")
            async def resolved_stream2(): yield f"data: {json.dumps({'text': resolved_text})}\n\n"
            return StreamingResponse(resolved_stream2(), media_type="text/event-stream")

        else:
            # "still_failing" or anything ambiguous/unclear — default to the
            # safe path: offer the replacement code rather than assume success.
            replacement = ticket_module.generate_replacement_discount_code()
            resolved_text = (
                f"Sorry about that — here's a one-time replacement code you can use instead: {replacement} "
                f"(same {code_info['percent_off']}% off). Enter it the same way at checkout via Flywire. "
                f"If this one still doesn't apply, let me know and I'll get our Finance Officer on it."
            )
            state["stage"] = "info_gathering"
            state["discount_help_data"] = _default_discount_help_data()
            state["chat_history"].append(f"Samantha: {resolved_text}")
            async def resolved_stream(): yield f"data: {json.dumps({'text': resolved_text})}\n\n"
            return StreamingResponse(resolved_stream(), media_type="text/event-stream")

    # ====================================================
    # 📝 STATE 2d: BOOKING CHANGE SELF-SERVICE LOOP
    # ====================================================
    # Per instruction: look up the client's existing booking from whatever
    # they provide (name/email/phone), confirm it with them, apply the
    # requested change, quote any applicable fee, get explicit agreement,
    # commit to Sheets, and notify admin — all without a human unless the
    # client asks for one or something goes wrong.
    elif state["stage"] == "booking_change_loop":
        bc = state["booking_change_data"]

        if any(phrase in user_msg_lower for phrase in ["nevermind", "never mind", "forget it", "cancel this", "don't make", "no longer need"]):
            state["stage"] = "info_gathering"
            state["booking_change_data"] = _default_booking_change_data()
            abort_text = "No problem, I've dropped that request — anything else I can help with?"
            state["chat_history"].append(f"Samantha: {abort_text}")
            async def abort_bc(): yield f"data: {json.dumps({'text': abort_text})}\n\n"
            return StreamingResponse(abort_bc(), media_type="text/event-stream")

        # ---- Step 1: identify the booking ----
        if not bc.get("matched_booking"):
            # Reuse whatever contact info we already have in this conversation.
            candidate_email = state["booking_data"].get("email")
            candidate_phone = state["booking_data"].get("phone")
            if candidate_email and candidate_email != "Declined":
                bc["lookup_email"] = bc.get("lookup_email") or candidate_email
            if candidate_phone and candidate_phone != "Declined":
                bc["lookup_phone"] = bc.get("lookup_phone") or candidate_phone

            # Also try to parse an email/phone/tracking ID directly out of this message.
            import re as _re2
            email_match = _re2.search(r"[\w\.-]+@[\w\.-]+\.\w+", user_msg)
            phone_match = _re2.search(r"(\+?\d[\d\-\s]{6,}\d)", user_msg)
            tid_match = _re2.search(r"PEM-[A-Z0-9]{4,6}", user_msg.upper())
            if email_match:
                bc["lookup_email"] = email_match.group(0)
            if phone_match:
                bc["lookup_phone"] = phone_match.group(0).strip()

            found_booking = None
            if tid_match:
                found_booking = get_booking_details_by_id(tid_match.group(0))
            if not found_booking and (bc.get("lookup_email") or bc.get("lookup_phone")):
                found_booking = find_booking_by_contact(bc.get("lookup_email"), bc.get("lookup_phone"))

            if found_booking:
                bc["matched_booking"] = found_booking
            else:
                ask_lookup = "Sure — could you share the Tracking ID on the booking so I can pull it up?"
                state["chat_history"].append(f"Samantha: {ask_lookup}")
                async def ask_lookup_stream(): yield f"data: {json.dumps({'text': ask_lookup})}\n\n"
                return StreamingResponse(ask_lookup_stream(), media_type="text/event-stream")

        booking = bc["matched_booking"]

        # ---- Step 2: confirm this IS their booking ----
        if not bc.get("confirmed_by_client"):
            affirm_words = ["yes", "correct", "that's right", "yep", "confirmed", "right"]
            deny_words = ["no", "not mine", "wrong", "incorrect"]
            if any(w in user_msg_lower for w in affirm_words) and not any(w in user_msg_lower for w in deny_words):
                bc["confirmed_by_client"] = True
            elif any(w in user_msg_lower for w in deny_words):
                state["stage"] = "info_gathering"
                state["booking_change_data"] = _default_booking_change_data()
                no_match_text = "My apologies — let's start over. Could you double check the Tracking ID on the correct booking?"
                state["chat_history"].append(f"Samantha: {no_match_text}")
                async def no_match_stream(): yield f"data: {json.dumps({'text': no_match_text})}\n\n"
                return StreamingResponse(no_match_stream(), media_type="text/event-stream")
            else:
                confirm_text = (
                    f"I found this on file — Name: {booking.get('name', 'N/A')}, Event Type: {booking.get('event_type', 'N/A')}, "
                    f"Status: {booking.get('status', 'N/A')}, Location: {booking.get('location_pref', 'N/A')}, "
                    f"Guest Count: {booking.get('guest_count', 'N/A')}, Event Manager: {booking.get('event_manager', 'N/A')}, "
                    f"Tracking ID: {booking.get('tracking_id', 'N/A')}. Is this the booking you'd like to update?"
                )
                state["chat_history"].append(f"Samantha: {confirm_text}")
                async def confirm_stream(): yield f"data: {json.dumps({'text': confirm_text})}\n\n"
                return StreamingResponse(confirm_stream(), media_type="text/event-stream")

        # ---- Step 3: figure out what they want to change ----
        if not bc.get("change_type"):
            change_map = {
                "menu_selection": ["menu", "food", "catering", "dietary", "meal"],
                "guest_count_increase": ["guest count", "more guests", "additional guests", "attendee"],
                "location_change": ["venue", "location", "move it to", "different place"],
                "date_time_change": ["reschedule", "different date", "different time", "move the date", "postpone"],
                "vibe_style_change": ["theme", "vibe", "style", "atmosphere"],
            }
            detected_type = None
            for change_key, kws in change_map.items():
                if any(kw in user_msg_lower for kw in kws):
                    detected_type = change_key
                    break

            if not detected_type:
                ask_change = "What would you like to change — the menu, guest count, venue/location, date/time, or the theme?"
                state["chat_history"].append(f"Samantha: {ask_change}")
                async def ask_change_stream(): yield f"data: {json.dumps({'text': ask_change})}\n\n"
                return StreamingResponse(ask_change_stream(), media_type="text/event-stream")

            bc["change_type"] = detected_type
            # BUGFIX: previously bc["change_value"] was set to user_msg here —
            # but user_msg at this point is just the CATEGORY they picked
            # ("venue/location"), not what they actually want it changed TO.
            # That meaningless category string was then committed straight to
            # the Sheets row as if it were the real new value. Now we ask a
            # dedicated follow-up for the actual new value before proceeding.

        # ---- Step 3b: ask what the new value should actually be ----
        if bc.get("change_type") and not bc.get("change_value"):
            # BUGFIX: the question below was being asked every single turn
            # because nothing ever captured the user's reply into
            # bc["change_value"] afterward — there was no assignment at all,
            # so the condition never became false and the same question
            # repeated forever regardless of what the user answered.
            if bc.get("awaiting_change_value"):
                # This turn IS the answer to the question we just asked.
                bc["change_value"] = user_msg.strip()
            else:
                value_prompts = {
                    "menu_selection": "What would you like the menu changed to?",
                    "guest_count_increase": "What's the new guest count you'd like?",
                    "location_change": "What venue or location would you like instead?",
                    "date_time_change": "What new date and/or time would you like?",
                    "vibe_style_change": "What theme or style would you like instead?",
                }
                ask_value = value_prompts.get(bc["change_type"], "What would you like the new value to be?")
                bc["awaiting_change_value"] = True
                state["chat_history"].append(f"Samantha: {ask_value}")
                async def ask_value_stream(): yield f"data: {json.dumps({'text': ask_value})}\n\n"
                return StreamingResponse(ask_value_stream(), media_type="text/event-stream")

        # ---- Step 4: quote the fee and get explicit agreement ----
        if bc.get("quoted_fee") is None:
            fee = ticket_module.compute_change_fee(bc["change_type"])
            bc["quoted_fee"] = fee
            policy_label = ticket_module.CHANGE_FEE_POLICY.get(bc["change_type"], {}).get("label", "This change")
            if fee > 0:
                fee_text = f"Changing this to '{bc['change_value']}' carries an additional charge of ${fee:.2f}. Would you like to go ahead with that?"
            else:
                fee_text = f"Changing this to '{bc['change_value']}' — no additional charge applies. Shall I go ahead and apply this?"
            state["chat_history"].append(f"Samantha: {fee_text}")
            async def fee_stream(): yield f"data: {json.dumps({'text': fee_text})}\n\n"
            return StreamingResponse(fee_stream(), media_type="text/event-stream")

        if not bc.get("fee_confirmed"):
            affirm_words = ["yes", "sure", "ok", "okay", "go ahead", "confirm", "agreed", "yep"]
            deny_words = ["no", "don't", "cancel", "nevermind", "refuse", "not paying", "won't pay"]

            if bc.get("awaiting_ticket_redirect_confirm"):
                # This turn answers "would you like this raised as a
                # support ticket instead?" from the previous turn.
                if any(w in user_msg_lower for w in affirm_words) and not any(w in user_msg_lower for w in deny_words):
                    state["stage"] = "support_ticket_loop"
                    sd = state["support_data"]
                    sd["category"] = "billing_discount"
                    sd["issue_description"] = (
                        f"Client declined the ${bc['quoted_fee']:.2f} surcharge for a "
                        f"{ticket_module.CHANGE_FEE_POLICY.get(bc['change_type'], {}).get('label', 'booking change')} "
                        f"request on Tracking ID {booking.get('tracking_id')}, and would like this reviewed."
                    )
                    sd["contact_name"] = booking.get("name")
                    sd["contact_email"] = booking.get("email")
                    sd["contact_phone"] = booking.get("phone")
                    sd["apology_given"] = True
                    sd["details_asked_count"] = 1
                    sd["details_captured"] = True
                    state["booking_change_data"] = _default_booking_change_data()
                    handoff_text = "Understood — I'll get this over to our team to review. Could you share your booking Tracking ID so I can pull up your details?"
                    state["chat_history"].append(f"Samantha: {handoff_text}")
                    async def ticket_redirect_stream(): yield f"data: {json.dumps({'text': handoff_text})}\n\n"
                    return StreamingResponse(ticket_redirect_stream(), media_type="text/event-stream")
                else:
                    state["stage"] = "info_gathering"
                    state["booking_change_data"] = _default_booking_change_data()
                    declined_text = "No problem — no changes have been made. Let me know if there's anything else you'd like."
                    state["chat_history"].append(f"Samantha: {declined_text}")
                    async def declined_stream2(): yield f"data: {json.dumps({'text': declined_text})}\n\n"
                    return StreamingResponse(declined_stream2(), media_type="text/event-stream")

            if any(w in user_msg_lower for w in affirm_words) and not any(w in user_msg_lower for w in deny_words):
                bc["fee_confirmed"] = True
            else:
                # Per instruction: don't just silently drop the change when
                # they refuse the surcharge — ask if they'd like it raised
                # as a support ticket instead. No update is made either way
                # unless they explicitly agree to the fee or the ticket path.
                bc["awaiting_ticket_redirect_confirm"] = True
                redirect_prompt = (
                    f"No problem, I won't apply that charge — and no changes have been made to your booking. "
                    f"Would you like me to raise this as a support ticket for our team to review instead?"
                )
                state["chat_history"].append(f"Samantha: {redirect_prompt}")
                async def redirect_stream(): yield f"data: {json.dumps({'text': redirect_prompt})}\n\n"
                return StreamingResponse(redirect_stream(), media_type="text/event-stream")

        # ---- Step 5: commit to Sheets and notify admin ----
        async def commit_change_stream():
            processing_text = '⏳ Applying your change and updating our records...\n\n'
            yield f"data: {json.dumps({'text': processing_text})}\n\n"

            tracking_id = booking.get("tracking_id")
            new_total_charges = float(booking.get("charges_modification", "0") or 0) + (bc["quoted_fee"] or 0)
            policy_label = ticket_module.CHANGE_FEE_POLICY.get(bc["change_type"], {}).get("label", "Change")

            # BUGFIX: previously only menu_selection ever had its new value
            # written anywhere — location, guest count, date/time, and theme
            # changes silently updated NOTHING except the charges total, so
            # the client was charged a fee for a change that never actually
            # got applied to their record. Also fixed against the CONFIRMED
            # exact column mapping (A-R): N=Package, O=Modifications,
            # P=Charges(modification), Q=Booking_Date, R=Booking_Time —
            # charges were previously being written to the wrong column (O
            # instead of P), and there was no "Modifications" tracking at all.
            change_column_map = {
                "menu_selection": "N",        # Package column
                "guest_count_increase": "I",  # Guest column
                "location_change": "J",       # Location column
                "vibe_style_change": "L",     # Ambiance column
                "date_time_change": None,     # handled separately below (splits across Q/R)
            }

            try:
                target_column = change_column_map.get(bc["change_type"])
                if target_column:
                    update_booking_field(tracking_id, target_column, bc["change_value"])
                elif bc["change_type"] == "date_time_change":
                    # date/time changes may include both a date and a time in
                    # one free-text answer — write the whole value to
                    # Booking_Date (Q) and leave Booking_Time (R) as-is
                    # rather than guessing a split that could corrupt a
                    # cleanly-formatted time value.
                    update_booking_field(tracking_id, "Q", bc["change_value"])

                # Log this change into the Modifications column (O), per
                # instruction — appended alongside any prior modification
                # notes rather than overwriting them.
                existing_mods = str(booking.get("modifications", "") or "").strip()
                mod_timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
                new_mod_note = f"[{mod_timestamp}] {policy_label} → {bc['change_value']}"
                combined_mods = f"{existing_mods}\n{new_mod_note}" if existing_mods else new_mod_note
                update_booking_field(tracking_id, "O", combined_mods)

                # Charges(modification) is confirmed column P, not O.
                update_booking_field(tracking_id, "P", str(new_total_charges))
            except Exception as update_err:
                print(f"⚠️ Booking change commit failed (continuing anyway): {update_err}")

            change_summary = f"{policy_label}: '{bc['change_value']}'"
            try:
                background_tasks.add_task(send_booking_change_alert_to_admin, booking, change_summary, bc["quoted_fee"] or 0.0)
            except Exception as notify_err:
                print(f"⚠️ Booking change admin notification failed (continuing anyway): {notify_err}")

            fee_note = f" A charge of ${bc['quoted_fee']:.2f} has been added to your total." if bc["quoted_fee"] else ""
            response_text = (
                f"✅ **Booking Customization Updated**\n\n"
                f"**Tracking ID:** `{tracking_id}`\n"
                f"**Change Applied:** {policy_label} → {bc['change_value']}\n"
                f"**Assigned Manager:** {booking.get('event_manager', 'System Assigned Team')}\n"
                f"**Surcharge / Fee Status:** {fee_note if fee_note else 'No additional fees applied'}\n\n"
                f"I've committed these updates to your active record and alerted your assigned manager. Is there anything else you'd like to adjust?"
            )

            CONVERSATION_STATES[session_id]["stage"] = "info_gathering"
            CONVERSATION_STATES[session_id]["booking_change_data"] = _default_booking_change_data()
            state["chat_history"].append(f"Samantha: {response_text}")
            yield f"data: {json.dumps({'text': response_text})}\n\n"

        return StreamingResponse(commit_change_stream(), media_type="text/event-stream")

    # ====================================================
    # 🎫 STATE 2b: SUPPORT TICKET LOOP
    # ====================================================
    # REDESIGNED per instruction: this must feel like talking to an attentive
    # human support agent, not a data-collection form. Sequence:
    #   1. Acknowledge + apologize (their own turn, warm, brief — no data ask)
    #   2. If the description is thin, ask ONE gentle follow-up for detail
    #   3. Ask for their booking Tracking ID (NOT email/phone) — this alone
    #      lets us retrieve name/email/phone/event manager from Sheets
    #   4. If no Tracking ID / lookup fails, THEN fall back to asking for
    #      email or phone as a last resort
    #   5. Create the ticket — escalation-flagged tickets get called out
    #      explicitly as being handled with priority right away
    # Every message stays to 2-3 sentences, one question at a time.
    elif state["stage"] == "support_ticket_loop":
        sd = state["support_data"]

        # ---- Escape hatch: let the user back out of ticket creation ----
        if any(phrase in user_msg_lower for phrase in ["nevermind", "never mind", "forget it", "cancel this ticket", "don't create", "no longer need"]):
            state["stage"] = "info_gathering"
            state["support_data"] = _default_support_data()
            abort_text = "No problem, I've stepped back from that. I'm here whenever you'd like to continue."
            state["chat_history"].append(f"Samantha: {abort_text}")
            async def abort_stream(): yield f"data: {json.dumps({'text': abort_text})}\n\n"
            return StreamingResponse(abort_stream(), media_type="text/event-stream")

        # ---- Path A: checking status of an existing ticket ----
        if sd.get("awaiting_status_ticket_id") or sd.get("lookup_ticket_id"):
            candidate_id = sd.get("lookup_ticket_id")
            if not candidate_id:
                import re
                match = re.search(r"TICK-(?:HUMAN-)?[A-Z0-9]{4,6}", user_msg.upper())
                if match:
                    candidate_id = match.group(0)

            if not candidate_id:
                ask_text = "Of course — could you share the Ticket ID (like TICK-8F3A2C) so I can look into it?"
                state["chat_history"].append(f"Samantha: {ask_text}")
                async def ask_ticket_id(): yield f"data: {json.dumps({'text': ask_text})}\n\n"
                return StreamingResponse(ask_ticket_id(), media_type="text/event-stream")

            async def check_ticket_status():
                details = get_ticket_details_by_id(candidate_id)
                if details:
                    resp = (
                    f"🎫 **Ticket Status Overview**\n\n"
                    f"**Ticket ID:** `{details['ticket_id']}`\n"
                    f"**Current Status:** {details['status']}\n"
                    f"**Priority Level:** {details['priority']}\n"
                    f"**Assigned Team:** {details['team']}\n\n"
                    f"Your care is our priority — our customer service team will reach out to you shortly!"
                )
                else:
                    resp = f"I couldn't find a ticket matching '{candidate_id}' — mind double-checking the ID for me?"
                CONVERSATION_STATES[session_id]["stage"] = "info_gathering"
                CONVERSATION_STATES[session_id]["support_data"] = _default_support_data()
                state["chat_history"].append(f"Samantha: {resp}")
                yield f"data: {json.dumps({'text': resp})}\n\n"
            return StreamingResponse(check_ticket_status(), media_type="text/event-stream")

        # ---- Step 1: make sure we actually understand the issue first ----
        # Re-classify on every turn while category/description is incomplete,
        # since the user's answer to our own follow-up question is itself
        # new information (e.g. answering "what happened" with real detail).
        if not sd.get("category") or not sd.get("issue_description"):
            classification = classify_support_request("\n".join(state["chat_history"][-6:]), user_msg)
            issue_actually_described = _message_describes_real_issue(user_msg)
            if classification.get("category") and (issue_actually_described or classification.get("wants_human")):
                sd["category"] = classification["category"]
            if classification.get("issue_description") and issue_actually_described and not sd.get("issue_description"):
                sd["issue_description"] = classification["issue_description"]
            if classification.get("wants_human"):
                sd["is_escalation"] = True
                sd["category"] = sd.get("category") or "human_escalation"
            if classification.get("escalation_signal"):
                sd["is_escalation"] = True
            if classification.get("emotional_severity") and classification.get("emotional_severity") != "none":
                sd["emotional_severity"] = classification["emotional_severity"]

        if not sd.get("category"):
            cat_prompt = "I'm really sorry to hear that. Could you tell me a bit more about what happened?"
            state["chat_history"].append(f"Samantha: {cat_prompt}")
            async def ask_cat(): yield f"data: {json.dumps({'text': cat_prompt})}\n\n"
            return StreamingResponse(ask_cat(), media_type="text/event-stream")

        # ---- Step 2: acknowledge + apologize, folded into the SAME turn as ----
        # ---- the "tell me more" follow-up question (Step 3) ----
        # Previously the apology was its own turn with nothing to respond to,
        # forcing the user into a pointless "ok" before the real follow-up
        # question ever appeared. Now the acknowledgment and the question
        # arrive together — the user is heard AND immediately has something
        # real to answer, matching how a real support agent would actually
        # speak (never a flat statement with no question attached).
        if not sd.get("apology_given"):
            sd["apology_given"] = True
            severity = sd.get("emotional_severity", "none")

            ask_for_more = sd["category"] != "human_escalation" and not sd.get("is_escalation")
            if ask_for_more:
                sd["details_asked_count"] = 1

            if sd.get("is_escalation"):
                # Genuinely time-critical / explicit escalation demand — skip
                # the "tell me more" narrative question (speed matters here)
                # and go straight to what we actually need next: the Tracking
                # ID, folded into this same message so there's no dead-end
                # turn with nothing for the user to respond to.
                apology_text = (
                    "I'm so sorry — let's get this in front of our Chief Customer Care immediately. "
                    "Could you share your booking Tracking ID (looks like PEM-XXXXX) so I can pull up your event details right away?"
                )
            elif severity in ("high", "moderate"):
                apology_text = (
                    "I'm sorry to hear that — it is certainly not the standard of service "
                    "we strive to deliver. Could you please share a few more details about what exactly occurred?"
                )
            else:
                apology_text = (
                    "Thank you for telling me, and I sincerely apologize for the inconvenience. Could you share a bit more detail "
                    "so I can help get this resolved immediately?"
                )
            state["chat_history"].append(f"Samantha: {apology_text}")
            async def apology_stream(): yield f"data: {json.dumps({'text': apology_text})}\n\n"
            return StreamingResponse(apology_stream(), media_type="text/event-stream")

        # ---- Step 3: capture the answer to the "tell me more" question ----
        # asked together with the apology in Step 2 above. details_asked_count
        # is already 1 by the time we reach here (set in Step 2), so this
        # block only needs to fold the answer into issue_description once.
        if sd.get("details_asked_count", 0) == 1 and not sd.get("details_captured") and sd["category"] != "human_escalation":
            sd["details_captured"] = True
            if _message_describes_real_issue(user_msg) and user_msg.strip() not in sd["issue_description"]:
                sd["issue_description"] = f"{sd['issue_description']} {user_msg.strip()}"

        # ---- Step 4: ask for booking Tracking ID (not email/phone) ----
        # A Tracking ID lets us pull name/email/phone/event manager straight
        # from Sheets, so we don't need to ask for contact info separately.
        if not sd.get("lookup_tracking_id") and not sd.get("contact_email") and not sd.get("contact_phone"):
            import re as _re3
            tid_match = _re3.search(r"PEM-[A-Z0-9]{4,6}", user_msg.upper())
            if tid_match:
                sd["lookup_tracking_id"] = tid_match.group(0)
            else:
                tid_prompt = "I understand your frustration. On behalf of Platinum Event Management, I sincerely apologize.\n\n To make things right, I need to notify our Customer Care Officer immediately!\n Could you please share your **Booking Tracking ID** linked to your reservation?"
                state["chat_history"].append(f"Samantha: {tid_prompt}")
                async def ask_tid(): yield f"data: {json.dumps({'text': tid_prompt})}\n\n"
                return StreamingResponse(ask_tid(), media_type="text/event-stream")

        # ---- Step 5: look up the booking by Tracking ID ----
        if sd.get("lookup_tracking_id") and not sd.get("booking_lookup_attempted"):
            sd["booking_lookup_attempted"] = True
            try:
                found = get_booking_details_by_id(sd["lookup_tracking_id"])
            except Exception as e:
                print(f"⚠️ Ticket booking lookup failed: {e}")
                found = None

            if found:
                sd["contact_name"] = found.get("name")
                sd["contact_email"] = found.get("email")
                sd["contact_phone"] = found.get("phone")
                sd["has_matching_booking"] = True
                sd["matched_booking_summary"] = f"{found.get('event_type', 'event')} booking (status: {found.get('status', 'unknown')})"
                sd["linked_event_manager"] = found.get("event_manager")
                # NOTE: we deliberately do NOT stop here to confirm this in
                # its own turn — that produced a dead-end message with
                # nothing to respond to, forcing the user into a pointless
                # "ok". Instead we fall through immediately to ticket
                # creation below, and the confirmation of what was found
                # gets folded into that same final response.
            else:
                # Couldn't find it by that ID — fall back to asking for email/phone directly.
                no_match_prompt = "I couldn't find that Tracking ID — no worries, could you share the email on the booking instead?"
                state["chat_history"].append(f"Samantha: {no_match_prompt}")
                async def no_match_prompt_stream(): yield f"data: {json.dumps({'text': no_match_prompt})}\n\n"
                return StreamingResponse(no_match_prompt_stream(), media_type="text/event-stream")

        # ---- Fallback path: email/phone if Tracking ID lookup failed ----
        if not sd.get("contact_email") and not sd.get("contact_phone"):
            import re as _re4
            email_match = _re4.search(r"[\w\.-]+@[\w\.-]+\.\w+", user_msg)
            phone_match = _re4.search(r"(\+?\d[\d\-\s]{6,}\d)", user_msg)
            if email_match:
                sd["contact_email"] = email_match.group(0)
            if phone_match:
                sd["contact_phone"] = phone_match.group(0).strip()

            if sd.get("contact_email") or sd.get("contact_phone"):
                try:
                    fallback_found = find_booking_by_contact(sd.get("contact_email"), sd.get("contact_phone"))
                except Exception:
                    fallback_found = None
                if fallback_found:
                    sd["contact_name"] = sd.get("contact_name") or fallback_found.get("name")
                    sd["has_matching_booking"] = True
                    sd["matched_booking_summary"] = f"{fallback_found.get('event_type', 'event')} booking (status: {fallback_found.get('status', 'unknown')})"
                    sd["linked_event_manager"] = fallback_found.get("event_manager")
            else:
                contact_prompt = "And what email is on the booking, so our team can follow up with you?"
                state["chat_history"].append(f"Samantha: {contact_prompt}")
                async def ask_contact(): yield f"data: {json.dumps({'text': contact_prompt})}\n\n"
                return StreamingResponse(ask_contact(), media_type="text/event-stream")

        # All required info present — create the ticket.
        async def create_ticket_stream():
            processing_text = '⏳ Getting this logged for you...\n\n'
            yield f"data: {json.dumps({'text': processing_text})}\n\n"

            ticket = ticket_module.build_ticket_record(
                category=sd["category"],
                client_name=sd.get("contact_name") or "N/A",
                client_email=sd.get("contact_email") or "N/A",
                client_phone=sd.get("contact_phone") or "N/A",
                issue_description=sd.get("issue_description") or "N/A",
                chat_history=state["chat_history"],
                is_escalation=bool(sd.get("is_escalation")),
                linked_event_manager=sd.get("linked_event_manager"),
            )
            if sd.get("matched_booking_summary"):
                ticket["issue_description"] += f" [Linked booking: {sd['matched_booking_summary']}]"
            if sd.get("emotional_severity") and sd["emotional_severity"] != "none":
                ticket["issue_description"] += f" [Client emotional severity: {sd['emotional_severity']}]"

            try:
                log_ticket_to_sheets(ticket)
            except Exception as sheets_err:
                print(f"⚠️ Ticket Sheets logging failed (continuing anyway): {sheets_err}")

            background_tasks.add_task(send_ticket_confirmation_to_client, ticket.get("client_email"), ticket)
            background_tasks.add_task(send_ticket_alert_to_admin, ticket)

            # Fold the booking-found confirmation (event type, event manager
            # if known) directly into this final message, phrased so the
            # client has a natural opening to correct it if it's wrong,
            # rather than stating it as unverified settled fact. ALWAYS close
            # with an actual question — never end on a flat statement that
            # leaves the user with nothing to say but "ok".
            found_line = ""
            if sd.get("has_matching_booking"):
                manager_bit = f" {sd['linked_event_manager']}" if sd.get("linked_event_manager") else ""
                found_line = f"\n **Assigned Event Manager:** {manager_bit} (from our system records)"

            if ticket["is_escalation"]:
                response_text = (
                    f"This has been marked top priority — Ticket {ticket['ticket_id']} — and our team will reach out "
                    f"within 15 minutes.{found_line} \n Is there anything else I can assist you with?"
                )
            else:
                # response_text = (
                #     f"You're all set — Ticket {ticket['ticket_id']} has been logged with our {ticket['team']} team, "
                #     f"who'll follow up within {ticket['response_sla']}.{found_line} Is there anything else you'd "
                #     f"like to add, or anything else I can help you with today?"
                # )
                response_text = (
                    f"🎫 **Support Ticket Created**\n\n"
                    f" **Ticket ID:** `{ticket['ticket_id']}`\n"
                    f" **Assigned Team:** {ticket['team']}\n"
                    f" **Response Time:** Within {ticket['response_sla']}\n"
                    f"{found_line}\n\n"
                    f"The respective team has been notified and will reach out to you soon! Thankyou for your cooperation."
                )

            CONVERSATION_STATES[session_id]["stage"] = "info_gathering"
            CONVERSATION_STATES[session_id]["last_ticket_id"] = ticket["ticket_id"]
            CONVERSATION_STATES[session_id]["last_ticket_open_for_notes"] = True
            CONVERSATION_STATES[session_id]["support_data"] = _default_support_data()
            state["chat_history"].append(f"Samantha: {response_text}")
            yield f"data: {json.dumps({'text': response_text})}\n\n"

        return StreamingResponse(create_ticket_stream(), media_type="text/event-stream")

# ====================================================
    # 🔁 STATE 3: PURE PROMPT-DRIVEN INTELLIGENT AGENT
    # ====================================================
    # Convert state dictionaries into text blocks for the system prompt to analyze
    collected_profile = {
        "Client Name": disc["client_name"],
        "Event Type": disc["event_type"],
        "Guest Count": disc["guest_count"],
        "Location Preference": disc["location_pref"],
        "Indoor/Outdoor Preference": disc["indoor_outdoor"],
        "Atmosphere Vibe/Style": disc["vibe_style"]
    }
    
    # NEW FIX: Dynamically calculate missing items for the RAG check downstream
    missing_discovery = [k for k, v in collected_profile.items() if v is None]

    # DEFENSE-IN-DEPTH: if discovery still has missing fields but the user is
    # refusing to repeat information (implying "you should already know
    # this" — e.g. an existing client), try looking up an existing booking
    # by whatever contact info we have, rather than looping the same
    # question forever. This is a fallback for phrasing that the dedicated
    # booking_change_loop keyword routing above doesn't happen to catch.
    refusal_phrases = ["check in your db", "check your db", "you already know", "already told you", "look it up yourself", "check your records", "check your system"]
    if missing_discovery and any(p in user_msg_lower for p in refusal_phrases):
        known_email = state["booking_data"].get("email")
        known_phone = state["booking_data"].get("phone")
        lookup_result = None
        try:
            if (known_email and known_email != "Declined") or (known_phone and known_phone != "Declined"):
                lookup_result = find_booking_by_contact(
                    known_email if known_email != "Declined" else None,
                    known_phone if known_phone != "Declined" else None,
                )
        except Exception as lookup_err:
            print(f"⚠️ Discovery-refusal booking lookup failed: {lookup_err}")

        if lookup_result:
            fallback_text = (
                f"You're right, I do have this on file — Name: {lookup_result.get('name', 'N/A')}, "
                f"Event Type: {lookup_result.get('event_type', 'N/A')}, Status: {lookup_result.get('status', 'N/A')}, "
                f"Location: {lookup_result.get('location_pref', 'N/A')}, Tracking ID: {lookup_result.get('tracking_id', 'N/A')}. "
                f"Is this the one you'd like to make changes to?"
            )
            state["stage"] = "booking_change_loop"
            state["booking_change_data"] = _default_booking_change_data()
            state["booking_change_data"]["matched_booking"] = lookup_result
            state["chat_history"].append(f"Samantha: {fallback_text}")
            async def fallback_stream(): yield f"data: {json.dumps({'text': fallback_text})}\n\n"
            return StreamingResponse(fallback_stream(), media_type="text/event-stream")
        else:
            no_record_text = (
                "I don't have enough contact info on file yet to pull up an existing record — could you "
                "share the email or phone number you used when booking?"
            )
            state["chat_history"].append(f"Samantha: {no_record_text}")
            async def no_record_stream(): yield f"data: {json.dumps({'text': no_record_text})}\n\n"
            return StreamingResponse(no_record_stream(), media_type="text/event-stream")

    # HARDENED FIX: Don't just describe the profile and hope the LLM figures out
    # which field is next — compute it deterministically in code (same pattern
    # as the booking loop) and force the model to ask about that exact field.
    field_question_map = {
        "Client Name": "Ask how you may address them.",
        "Event Type": "Ask what type of event this is (e.g. wedding, corporate, social).",
        "Guest Count": "Ask how many guests are expected.",
        "Location Preference": "Ask what city, neighborhood, or general location they prefer for the venue.",
        "Indoor/Outdoor Preference": "Ask whether they'd like an indoor or outdoor setup.",
        "Atmosphere Vibe/Style": "Ask what atmosphere or vibe they're envisioning (e.g. formal, cosy, luxurious, playful)."
    }

    if missing_discovery:
        next_field = missing_discovery[0]
        discovery_directive = (
            f"NEXT ACTION (MANDATORY): The next missing field is '{next_field}'. "
            f"{field_question_map[next_field]} "
            f"Do NOT ask about any other field, even if it also looks unset — ask ONLY about '{next_field}' this turn."
        )
        funnel_phase = "discovery"
    else:
        # ================================================
        # 🎯 EXPLICIT LEAD-CAPTURE FUNNEL STATE MACHINE
        # ================================================
        # Previously these transitions ("did we already pitch a package?",
        # "did they already decline the brochure?", "should we ask for phone
        # now?") were left entirely to the LLM's judgment from prose + raw
        # history each turn. That's why it kept re-pitching the same package
        # and re-asking about the email brochure after it was declined.
        # funnel_phase is now computed deterministically in code from
        # disc's tracking flags, and each phase gets ONE specific directive.
        # BUGFIX: package_proposed was previously only ever set to True when
        # the package was APPROVED (package_approved is True) — never when
        # it was merely PITCHED for the first time. That meant a "no" reply
        # to the very first package pitch fell into the "if not
        # package_proposed" branch below (since it was still False), which
        # silently re-triggered a fresh package_pitch instead of processing
        # the decline — so declined_package_names never got populated and
        # the exact same package could be shown again. Detect whether a
        # package was actually just shown, independent of approval status,
        # by checking if the bot's last message contains a "Package:" line.
        import re as _re_pkg_shown
        a_package_was_just_shown = bool(_re_pkg_shown.search(r"Package:\s*", last_bot_question))

        if a_package_was_just_shown:
            disc["package_proposed"] = True  # a package has now genuinely been shown at least once

        # DETERMINISTIC OVERRIDE: this exact "did the user say yes/no to the
        # package we just pitched" pattern has now failed via LLM extraction
        # more than once (a "no" reply wasn't reliably read back as
        # package_approved: false, causing the decline to be silently
        # missed and the same package re-shown). Since this is a short,
        # unambiguous, well-defined case, resolve it directly in code when a
        # package was just shown and the reply is a clean yes/no — do not
        # depend on the LLM extractor for this specific judgment anymore.
        resolved_package_approved = extracted.get("package_approved")
        if a_package_was_just_shown:
            reply_clean = user_msg.strip().lower().rstrip(".!?")
            no_words = {"no", "nope", "nah", "not really", "not quite", "not this one", "no thanks", "not for me"}
            yes_words = {"yes", "yeah", "yep", "sure", "sounds good", "perfect", "great", "love it", "that works", "i like it", "this works"}
            if reply_clean in no_words or reply_clean.startswith("no "):
                resolved_package_approved = False
            elif reply_clean in yes_words:
                resolved_package_approved = True

        if is_valid_entity(resolved_package_approved) and resolved_package_approved is True:
            # Capture the package name from the bot's own last message (which
            # stated it in the required "Package: <name>" format), so it can
            # be saved into booking_data once the user reaches booking.
            if not disc.get("proposed_package_name"):
                import re as _re_pkg
                pkg_match = _re_pkg.search(r"Package:\s*([^\n|]+)", last_bot_question)
                if pkg_match:
                    # Strip markdown bold/asterisks so this matches the plain
                    # package names used in packages.py's registry/exclusion.
                    disc["proposed_package_name"] = pkg_match.group(1).strip().strip("*").strip()
            disc["package_approved_confirmed"] = True

        if not disc.get("package_proposed"):
            funnel_phase = "package_pitch"
        elif resolved_package_approved is False:
            # They explicitly said no to the pitched package this turn.
            # Capture the declined name into a running list BEFORE clearing
            # proposed_package_name, so the retry's exclusion list actually
            # has something to exclude.
            import re as _re_pkg2
            declined_match = _re_pkg2.search(r"Package:\s*([^\n|]+)", last_bot_question)
            if declined_match:
                declined_name = declined_match.group(1).strip().strip("*").strip()
                if declined_name not in disc.get("declined_package_names", []):
                    disc.setdefault("declined_package_names", []).append(declined_name)
            disc["package_proposed"] = False  # force a new pitch next turn
            disc["proposed_package_name"] = None
            funnel_phase = "package_declined_retry"
        elif not disc.get("package_approved_confirmed"):
            # A package has been shown but the user hasn't yet given a clear
            # yes/no this turn (e.g. asked a clarifying question instead) —
            # stay in the pitch phase rather than skipping ahead.
            funnel_phase = "package_pitch"
        elif not disc.get("email_sent_opt"):
            funnel_phase = "lead_email"
        elif not disc.get("discount_claimed"):
            funnel_phase = "lead_phone"
        elif not disc.get("manager_consultation_asked"):
            funnel_phase = "manager_consultation_prompt"
        else:
            funnel_phase = "booking_prompt"

        # Save the chosen package name into booking_data as soon as we have
        # it, so it's captured by the time booking actually happens later.
        if disc.get("proposed_package_name") and not state["booking_data"].get("chosen_package"):
            state["booking_data"]["chosen_package"] = disc["proposed_package_name"]

        funnel_directive_map = {
            "package_pitch": (
                "NEXT ACTION (MANDATORY): Present exactly the ONE package given in RELEVANT FACTS below — it has "
                "already been verified to fit this client's guest count, do not substitute a different package. "
                "Format it EXACTLY like this structure, with NO blank lines between items (each line starts "
                "immediately on the next line, single line breaks only):\n"
                "**Package: <package name>**\n"
                "- **Guest capacity:** <the exact capacity, e.g. 'Up to 180 standing'>\n"
                "- **Menu style:** <short phrase>\n"
                "- **Décor/theme:** <break this into 2-3 short sub-items separated by commas, not one long dense "
                "clause — pick out the 2-3 most distinctive elements rather than restating the entire inclusions list>\n"
                "- **Venue:** <venue name>\n"
                "Use ONLY the exact details given in RELEVANT FACTS (never alter, round, or invent the capacity "
                "number). If RELEVANT FACTS says no package fits, say so honestly in plain prose and offer a "
                "custom proposal/consultation instead — do not use the bulleted format in that case. End with a "
                "warm, brief question asking if this fits what they're looking for. Do NOT mention email, "
                "brochure, phone, discount, or booking in this turn. Do NOT present a second package in this "
                "same message."
            ),
            "package_declined_retry": (
                "NEXT ACTION (MANDATORY): The user wasn't drawn to the previous package. RELEVANT FACTS now gives "
                "a DIFFERENT package that also fits their guest count — present ONLY that one, using the EXACT "
                "same structure as above (bold 'Package: <name>' header line, then bold-labeled bullets for "
                "Guest capacity / Menu style / Décor-theme broken into short sub-items / Venue, no blank lines "
                "between items). Use ONLY the exact details given (never alter, round, or invent the capacity "
                "number). If RELEVANT FACTS says no package fits, say so honestly in plain prose and offer a "
                "custom proposal instead. End with a brief, warm question asking if this one feels like a better "
                "fit. Do NOT mention email, brochure, phone, discount, or booking in this turn. Do NOT present "
                "more than one package."
            ),
            "lead_email": (
                "NEXT ACTION (MANDATORY): The user liked the package. Warmly ask if they'd like a brochure "
                "with more details sent to their email. Do NOT mention phone or discount in this turn."
            ),
            "lead_phone": (
                "NEXT ACTION (MANDATORY): The user declined or skipped giving an email. Offer the exclusive "
                "5% discount code EBPLATINUM10 on Decor Setup in exchange for their phone number. Ask ONLY for their phone "
                "number this turn."
            ),
            "manager_consultation_prompt": (
                "NEXT ACTION (MANDATORY): Email and phone steps are both resolved (given or declined). "
                "Warmly ask if they'd like to get in touch with our manager to move forward with planning. "
                "Do NOT start the booking/calendar process yet — just ask if they'd like to proceed to that step."
            ),
            "booking_prompt": (
                "NEXT ACTION (MANDATORY): The user has agreed to proceed. Invite them to open the calendar "
                "and book a strategy call/consultation with our manager. Do not ask discovery, package, "
                "email, or phone questions again."
            ),
        }
        discovery_directive = funnel_directive_map[funnel_phase]

        # Track that we've asked the manager-consultation question once we
        # move past it, so it isn't repeated on later turns.
        if funnel_phase == "manager_consultation_prompt":
            disc["manager_consultation_asked"] = True

    lead_capture_status = {
        "Package Proposed": disc.get("package_proposed"),
        "Email Captured/Declined": state["booking_data"]["email"],
        "Phone Captured/Discount Claimed": disc.get("discount_claimed"),
    }

    SYSTEM_INSTRUCTION = f"""
    You are Samantha, the elegant hospitality coordinator at Platinum Event Management. 
    Your objective is to guide the user naturally through a conversion funnel: 1) Profile Discovery, 2) Package Interest, 3) Lead Capture, and 4) Consultation Booking.

    CURRENT SYSTEM DATA:
    - Current State Profile: {json.dumps(collected_profile)}
    - Lead Capture Phase Status: {json.dumps(lead_capture_status)}
    - Funnel Phase: {funnel_phase}
    - Global Booking Stage: {state['stage']}

    {discovery_directive}

    STRICT OPERATIONAL RULES:
    1. CONTEXTUAL ANALYSIS: Analyze the latest 'User Query' against the 'Current System Data'. If the user provides an answer to a question you just asked (like a raw number for guest count, a name, or a setting), consider that variable captured.
    2. ONE STEP AT A TIME: Follow the NEXT ACTION instruction above exactly, and ONLY that instruction — it already tells you the single thing to say or ask this turn. Do not combine it with other funnel steps (e.g. don't ask about email in the same turn as the package pitch).
    3. NATURAL ACKNOWLEDGMENT, NEVER A RECAP: When confirming you've captured a detail, use a short, warm word or two — "Got it", "Wonderful", "Noted", "Understood", varying which one you use — and then move straight to the next question. Do NOT restate the value they just gave you (never say "your name is X" or "200 guests, noted" or "We've already noted that your special day is a wedding" or repeat back what they said in any form). Also do NOT restate or reference your OWN previous question back to them (never say "How may I address you is already taken care of" or any variant that echoes the question you just asked) — just acknowledge briefly and move straight into the NEXT ACTION's new question, the way a real person naturally would, not like a form confirming a field.
    4. HUMAN PHRASING FOR PERSONAL DETAILS: When you need the client's name, never ask "what is your name" — instead ask something warmer, concise and more natural, like "How may I address you?".
    5. BREVITY: Keep responses to 2 sentences maximum, EXCEPT for a package pitch, which may use the structured bullet format described in the NEXT ACTION instruction above (name line + a few short bullets) — that structure is the one allowed exception to plain prose. Do not use asterisks (*) for emphasis.
    6. TONE: Speak the way a warm, attentive, professional human coordinator would on a call — natural, unhurried, and genuinely present — not like a scripted bot filling in form fields. Vary your phrasing turn to turn so nothing feels templated.
    7. EXTRA FILTER: If the user asks an irrelevant question, politely decline to answer and steer back to the conversation at hand.
    8. USE THEIR NAME: Once the client's name has been captured (see Current State Profile — Client Name), address them by it naturally in your messages going forward (e.g. in the package pitch question, or when checking in) — don't just capture it and never use it again.
    """

    if state["stage"] == "post_booking_completed":
        # Dedicated path for after a successful booking. Previously this
        # stage had NO distinct handling at all — it fell straight through
        # to the same funnel-phase logic as everyone else, which (having
        # nothing left to do except loop back to "booking_prompt") kept
        # inviting the user to book again and refused to engage with real
        # follow-up questions like package details or service locations.
        funnel_phase = "post_booking_qa"
        discovery_directive = (
            "NEXT ACTION (MANDATORY): The booking is already confirmed — do NOT invite them to book, "
            "schedule, or open the calendar again, and do NOT ask any discovery/profile questions. "
            "If they ask a question (about packages, pricing, services, locations, etc.), answer it "
            "helpfully and specifically using RELEVANT FACTS below. If they have no more questions, "
            "warmly thank them and ask if there's anything else you can help with."
        )
        lead_capture_status = {
            "Email Captured/Declined": state["booking_data"]["email"],
            "Phone Captured/Discount Claimed": disc.get("discount_claimed"),
        }
        SYSTEM_INSTRUCTION = f"""
        You are Samantha, the elegant hospitality coordinator at Platinum Event Management.
        The client's consultation is already booked and confirmed. Your job now is simply to
        be a helpful concierge: answer their questions about packages, pricing, venues, or
        services using RELEVANT FACTS, or thank them if they have nothing further.

        CURRENT SYSTEM DATA:
        - Current State Profile: {json.dumps(collected_profile)}
        - Lead Capture Phase Status: {json.dumps(lead_capture_status)}
        - Global Booking Stage: {state['stage']}

        {discovery_directive}

        STYLE: Keep responses warm and concise (a few sentences is fine if the question needs it).
        Sound like a person, not a database — never say things like "You've mentioned..." or
        "As previously noted...". Do not use asterisks (*), markdown formatting, or bullet points.
        """
        search_query = user_msg if is_asking_general_qa or is_asking_status_or_lookup else f"{disc['event_type']} {disc['guest_count']} guests {disc['location_pref']} {disc['indoor_outdoor']} {disc['vibe_style']}"
        retrieved_context = query_rag_pipeline(search_query)
        return StreamingResponse(
            generate_response_stream(user_msg, f"{SYSTEM_INSTRUCTION}\n\nRELEVANT FACTS:\n{retrieved_context}", state),
            media_type="text/event-stream"
        )

    # Dynamic RAG Search query execution based on state completion
    if funnel_phase in ("package_pitch", "package_declined_retry"):
        # FIXED: previously this ran pure vector search over the packages
        # PDF, which has no concept of numeric capacity constraints — it
        # could confidently retrieve a semantically on-topic package (e.g.
        # "Emerald Rustic Estate Wedding Bundle") whose capacity (200) was
        # actually smaller than the client's guest count (300), and the LLM
        # had no way to know that mismatch existed. Package selection for a
        # known guest count now goes through match_packages_by_criteria(),
        # which does real integer comparison (guest_count <= capacity)
        # before anything is ever shown to the LLM.
        already_pitched = disc.get("declined_package_names", []) + ([disc["proposed_package_name"]] if disc.get("proposed_package_name") else [])
        fitting_packages = packages_module.match_packages_by_criteria(
            guest_count=disc.get("guest_count"),
            event_type=disc.get("event_type"),
            exclude_names=already_pitched,
        )
        if fitting_packages:
            # Present the smallest sufficient match — closest real fit, not
            # just whatever RAG happened to retrieve.
            retrieved_context = packages_module.format_package_for_prompt(fitting_packages[0])
        else:
            # No package in the registry can actually fit this guest count —
            # tell the LLM explicitly so it says so honestly instead of
            # presenting an undersized package as if it were suitable.
            retrieved_context = (
                "NO STANDARD PACKAGE FITS THIS GUEST COUNT. Do not present any of the standard packages as a fit. "
                "Instead, let the client know their group size calls for a custom proposal, and offer to arrange "
                "a consultation with our events team to design a bespoke plan for their guest count."
            )
    elif not missing_discovery or is_asking_general_qa:
        search_query = f"{disc['event_type']} {disc['guest_count']} guests {disc['location_pref']} {disc['indoor_outdoor']} {disc['vibe_style']}"
        retrieved_context = query_rag_pipeline(search_query)
    else:
        retrieved_context = "Focus entirely on gathering the next missing information slot from the profile state."

    return StreamingResponse(
        generate_response_stream(user_msg, f"{SYSTEM_INSTRUCTION}\n\nRELEVANT FACTS:\n{retrieved_context}", state),
        media_type="text/event-stream"
    )

@app.get("/", response_class=HTMLResponse)
async def serve_homepage():
    with open("index.html", "r", encoding="utf-8") as f:
        return f.read()