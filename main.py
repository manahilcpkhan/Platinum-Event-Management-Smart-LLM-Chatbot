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
    send_cancellation_email
)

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

# def extract_entities_with_fallback(history_text: str, user_message: str, current_discovery: dict) -> dict:
#     prompt = f"""
#     You are an AI data extraction engine. Update the current profile based on the latest message.

#     CURRENT SAVED PROFILE STATUS:
#     - Client Name: {current_discovery.get('client_name') or 'Null'}
#     - Event Type: {current_discovery.get('event_type') or 'Null'}
#     - Guest Count: {current_discovery.get('guest_count') or 'Null'}
#     - Location Preference: {current_discovery.get('location_pref') or 'Null'}
#     - Indoor or Outdoor: {current_discovery.get('indoor_outdoor') or 'Null'}
#     - Vibe/Style: {current_discovery.get('vibe_style') or 'Null'}

#     CRITICAL DATE RULE:
#     - The current year is 2026. If the user mentions a date like "25 July" or "August 2" without a year, you MUST assume and extract it as 2026 (e.g., "2026-07-25"). Never extract a past year.

#     CRITICAL PARSING RULE:
#     - If the user explicitly states they have no preference, are open to suggestions, or want your ideas for a missing field, set that specific key parameter to "Open to suggestions".
#     - If they decline to give an email or phone during discovery (e.g., "no", "I don't want to", "skip", "no thanks"), set that field to "Declined" so we do not repeat ourselves.
#     - If the user explicitly agrees to the package, says it sounds good, or says they want to proceed with it, set "package_approved" to true.

#     History: {history_text}
#     Latest Message: {user_message}
#     """

#     if gemini_model:
#         try:
#             response = gemini_model.generate_content(
#                 prompt,
#                 generation_config={
#                     "response_mime_type": "application/json",
#                     "response_schema": EventEntities
#                 }
#             )
#             return json.loads(response.text.strip())
#         except Exception as gemini_err:
#             print(f"⚠️ [Extraction Fallback] Gemini failed: {gemini_err}. Trying Groq...")

#     if groq_client:
#         try:
#             groq_prompt = prompt + """
#             You MUST return a valid JSON object matching this schema exactly: {{
#                 "name": string or null,
#                 "email": string or null,
#                 "phone": string or null,
#                 "event_type": string or null,
#                 "event_date": "YYYY-MM-DD" or null,
#                 "event_time": "HH:MM" or null,
#                 "tracking_id": string or null,
#                 "cancel_identity": string or null,
#                 "guest_count": string or null,
#                 "location_pref": string or null,
#                 "indoor_outdoor": string or null,
#                 "vibe_style": string or null
#             }}
#             """
#             response = groq_client.chat.completions.create(
#                 model="llama-3.3-70b-versatile",
#                 messages=[{"role": "user", "content": groq_prompt}],
#                 response_format={"type": "json_object"},
#                 temperature=0.0
#             )
#             return json.loads(response.choices[0].message.content.strip())
#         except Exception as groq_err:
#             print(f"❌ [Extraction Critical Error] Both engines failed: {groq_err}")
            
#     return {}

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

def handle_post_booking_tasks_enriched(booking_data: dict, tracking_id: str, disc_data: dict):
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
        "atmosphere_vibe": disc_data.get("vibe_style")
    }
    
    try:
        log_lead_to_sheets(enriched_row)
    except Exception as e:
        print(f"⚠️ Google Sheets Enhanced Logging failed: {e}")

    try:
        spec_summary = (
            f"\n\n--- YOUR BESPOKE EVENT SPECIFICATIONS ---\n"
            f"Celebration Profile: {enriched_row['event_type']}\n"
            f"Expected Attendance: {enriched_row['guest_count']} guests\n"
            f"Target Location: {enriched_row['location_pref']}\n"
            f"Venue Layout: {enriched_row['setup_style']}\n"
            f"Ambiance Atmosphere: {enriched_row['atmosphere_vibe']}\n"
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
            "booking_data": {"name": None, "email": None, "phone": None, "event_type": None, "event_date": None, "event_time": None},
            "cancellation_data": {"tracking_id": None, "identifier": None},
            "discovery_data": {
                "client_name": None,
                "event_type": None,
                "guest_count": None,
                "location_pref": None,
                "indoor_outdoor": None,
                "vibe_style": None,
                "package_proposed": False,
                "email_sent_opt": False,
                "discount_claimed": False,
                "booking_declined": False
            },
            "chat_history": []
        }

    state = CONVERSATION_STATES[session_id]
    print(f"🧭 [session {session_id}] {'NEW SESSION CREATED' if is_new_session else 'existing session found'} | id(state)={id(state)} | current discovery_data BEFORE this turn: {state['discovery_data']}")
    state["chat_history"].append(f"User: {user_msg}")
    
    disc = state["discovery_data"]
    user_msg_lower = user_msg.lower()

    # Global intent mapping flags
    is_asking_status_or_lookup = any(word in user_msg_lower for word in ["confirm", "scheduled", "check my slot", "status", "verify", "my booking", "my consultation", "lookup", "id"])
    is_asking_general_qa = any(word in user_msg_lower for word in ["package", "detail", "tell me more", "included", "price", "cost", "options", "hours", "person", "visit", "business", "information", "available", "availability", "how much"])
    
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
        
    # Break out of loop constraints gracefully if asking lookups/info
    if (is_asking_status_or_lookup or is_asking_general_qa) and state["stage"] == "booking_loop":
        state["stage"] = "info_gathering"

    if state["stage"] != "post_booking_completed":
        booking_triggers = ["book", "schedule", "appointment", "reserve"]
        # IMPORTANT: soft affirmative words like "yes"/"sure"/"ok" must only
        # trigger booking once the funnel has actually reached the final
        # booking_prompt phase (email AND phone/discount both resolved).
        # Previously this gate was just disc["package_proposed"], which stays
        # True for the rest of the conversation the moment a package is
        # approved — so saying "sure" to the EMAIL question (or anything
        # else) prematurely jumped straight into booking_loop, skipping the
        # phone/discount step entirely.
        funnel_reached_booking_prompt = bool(disc.get("package_proposed")) and bool(disc.get("email_sent_opt")) and bool(disc.get("discount_claimed"))
        if funnel_reached_booking_prompt:
            booking_triggers.extend(["yes", "sure", "ok", "okay", "yep", "yeah", "let's do it", "consultation"])
        if any(word in user_msg_lower for word in booking_triggers) and not is_asking_status_or_lookup:
            state["stage"] = "booking_loop"
        elif any(word in user_msg_lower for word in ["cancel", "delete reservation", "remove slot"]):
            state["stage"] = "cancellation_loop"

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
        date_time_error = None
        b_date = state["booking_data"].get("event_date")
        b_time = state["booking_data"].get("event_time")
        if b_date and b_time:
            try:
                candidate_dt = datetime.datetime.strptime(f"{str(b_date).strip()} {str(b_time).strip()}", "%Y-%m-%d %H:%M")
                if candidate_dt < datetime.datetime.now():
                    date_time_error = "That date and time have already passed. Please provide a future date and time for your consultation."
                    state["booking_data"]["event_date"] = None
                    state["booking_data"]["event_time"] = None
            except ValueError:
                date_time_error = "I couldn't understand that date/time — please provide the date as YYYY-MM-DD and time as HH:MM."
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
                            "Tracking ID and the exact email or phone number used on that booking."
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

        # If we already have a known email/phone on file from earlier in the
        # conversation (booking_data), use it automatically instead of making
        # the user repeat something we already captured.
        if not state["cancellation_data"]["identifier"]:
            already_known_ident = state["booking_data"].get("email") or state["booking_data"].get("phone")
            if already_known_ident:
                state["cancellation_data"]["identifier"] = already_known_ident

        # Basic sanity check on the identifier: it must actually look like an
        # email or a phone number. Previously any extracted phrase (even a
        # non-identity sentence like "cancel the previous one") was accepted
        # as-is and sent straight to cancel_calendar_event, which was always
        # going to fail identity verification and leave the user stuck with
        # no way to correct it.
        # NOTE: Groq's extractor can return non-string values here (e.g. True
        # when the user says "it's the same as before") since there's no
        # strict schema enforcement — always coerce/guard before calling
        # string methods, or a single odd reply 500s the whole endpoint.
        def _looks_like_email_or_phone(val) -> bool:
            if not isinstance(val, str):
                return False
            v = val.strip()
            if "@" in v and "." in v.split("@")[-1]:
                return True
            digits = "".join(ch for ch in v if ch.isdigit())
            return len(digits) >= 7

        candidate_ident = extracted.get("cancel_identity")
        if candidate_ident and _looks_like_email_or_phone(candidate_ident):
            state["cancellation_data"]["identifier"] = candidate_ident
        elif candidate_ident is True or (isinstance(candidate_ident, str) and candidate_ident.strip().lower() in ["same", "same as before", "it's the same", "same one"]):
            # User said something like "same as before" instead of repeating
            # the value. Fall back to whichever contact info we already have
            # on file from earlier in the conversation.
            known_ident = state["booking_data"].get("email") or state["booking_data"].get("phone")
            if known_ident:
                state["cancellation_data"]["identifier"] = known_ident

        c_id = state["cancellation_data"]["tracking_id"]
        c_ident = state["cancellation_data"]["identifier"]

        if not c_id:
            c1_text = 'May I please have your unique Tracking ID to free up the slot?'
            state["chat_history"].append(f"Samantha: {c1_text}")
            async def c1(): yield f"data: {json.dumps({'text': c1_text})}\n\n"
            return StreamingResponse(c1(), media_type="text/event-stream")
        elif not c_ident:
            c2_text = 'Please specify the Email or Phone Number linked to that booking record (not a description — the actual email address or phone number).'
            state["chat_history"].append(f"Samantha: {c2_text}")
            async def c2(): yield f"data: {json.dumps({'text': c2_text})}\n\n"
            return StreamingResponse(c2(), media_type="text/event-stream")
        else:
            async def process_cancellation():
                release_json = json.dumps({'text': '⏳ Processing cancellation and updating records...\n\n'})
                yield f"data: {release_json}\n\n"
                result = cancel_calendar_event(c_id, c_ident)
                if result["status"] == "success":
                    response_text = f"❌ Cancellation Verified. Booking slot {c_id} has been cleared from our systems."
                    CONVERSATION_STATES[session_id]["stage"] = "info_gathering"
                    CONVERSATION_STATES[session_id]["cancellation_data"] = {"tracking_id": None, "identifier": None}
                else:
                    # Keep the tracking ID (it may still be correct) but clear the
                    # bad identifier so the user gets asked again instead of the
                    # same wrong value being silently retried forever.
                    response_text = (
                        f"⚠️ {result.get('message')} Please double-check and re-enter the exact email or "
                        f"phone number on that booking, or reply 'cancel' to start over."
                    )
                    CONVERSATION_STATES[session_id]["cancellation_data"]["identifier"] = None
                yield f"data: {json.dumps({'text': response_text})}\n\n"
            return StreamingResponse(process_cancellation(), media_type="text/event-stream")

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

    # HARDENED FIX: Don't just describe the profile and hope the LLM figures out
    # which field is next — compute it deterministically in code (same pattern
    # as the booking loop) and force the model to ask about that exact field.
    field_question_map = {
        "Client Name": "Ask for the client's full name.",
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
        if is_valid_entity(extracted.get("package_approved")) and extracted.get("package_approved") is True:
            disc["package_proposed"] = True

        if not disc.get("package_proposed"):
            funnel_phase = "package_pitch"
        elif extracted.get("package_approved") is False:
            # They explicitly said no to the pitched package this turn.
            disc["package_proposed"] = False  # force a new pitch next turn
            funnel_phase = "package_declined_retry"
        elif not disc.get("email_sent_opt"):
            funnel_phase = "lead_email"
        elif not disc.get("discount_claimed"):
            funnel_phase = "lead_phone"
        else:
            funnel_phase = "booking_prompt"

        funnel_directive_map = {
            "package_pitch": (
                "NEXT ACTION (MANDATORY): Present exactly ONE matching venue/package name, its key "
                "highlights, and its price from RELEVANT FACTS. End by asking ONLY whether they are "
                "interested in this specific package (yes/no) — do NOT mention email, brochure, phone, "
                "discount, or booking in this turn."
            ),
            "package_declined_retry": (
                "NEXT ACTION (MANDATORY): The user was not interested in the previous package. Present a "
                "DIFFERENT matching venue/package from RELEVANT FACTS this time, with its highlights and "
                "price. End by asking ONLY whether they are interested in this new package (yes/no) — do "
                "NOT mention email, brochure, phone, discount, or booking in this turn."
            ),
            "lead_email": (
                "NEXT ACTION (MANDATORY): The user is interested in the package. Ask ONLY whether they'd "
                "like a brochure with more details sent to their email. Do NOT mention phone or discount "
                "in this turn."
            ),
            "lead_phone": (
                "NEXT ACTION (MANDATORY): The user declined or skipped giving an email. Offer the 10% "
                "discount code EBPLATINUM10 in exchange for their phone number. Ask ONLY for their phone "
                "number this turn."
            ),
            "booking_prompt": (
                "NEXT ACTION (MANDATORY): Email and phone steps are both resolved (given or declined). "
                "Invite them to open the calendar and book a strategy call/consultation with our manager. "
                "Do not ask discovery, package, email, or phone questions again."
            ),
        }
        discovery_directive = funnel_directive_map[funnel_phase]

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
    3. EXTRA FILTER & BREVITY: If the user asks an irrelevant question, politely decline to answer. Keep your output under 2 sentences maximum. Do not use asterisks (*), markdown formatting, or bullet points.
    """

    # Dynamic RAG Search query execution based on state completion
    if not missing_discovery or is_asking_general_qa:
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