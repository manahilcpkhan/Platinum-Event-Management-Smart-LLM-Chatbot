import os
import re
import datetime
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build
from typing import Optional
import smtplib
from email.mime.text import MIMEText

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/calendar"
]

CREDENTIALS_FILE = "credentials.json"
SPREADSHEET_ID = "1K0UV_PuqM3xa7LxBhIcZRWvRsCdqXn9BXCztDtPqkrc"
CALENDAR_ID = "f9f3434f0ab4dca8fe9fd3ad50b4ec19d8017b266b30fb1998314c58b63a4eac@group.calendar.google.com"

# Timezone configurations
TARGET_TIMEZONE = 'Asia/Karachi'
TIMEZONE_OFFSET = "+05:00"

def get_google_credentials():
    if not os.path.exists(CREDENTIALS_FILE):
        raise FileNotFoundError("Missing credentials.json configuration for Google API authentication.")
    return Credentials.from_service_account_file(CREDENTIALS_FILE, scopes=SCOPES)


# ==========================================
# 📊 GOOGLE SHEETS INTERFACE
# ==========================================

def log_lead_to_sheets(lead_data: dict):
    # \"\"\"Appends captured lead info and custom specifications to the tracking master sheet.\"\"\"
    try:
        creds = get_google_credentials()
        service = build("sheets", "v4", credentials=creds).spreadsheets()
        
        # Confirmed exact column mapping (A-R):
        # A Timestamp, B Name, C Email, D Phone, E Company, F Event Type,
        # G Tracking ID, H Status, I Guest, J Location, K Setup, L Ambiance,
        # M event_manager, N Package, O Modifications, P Charges(modification),
        # Q Booking_Date, R Booking_Time.
        # BUGFIX: previous version had no "Modifications" column at all (a
        # genuinely separate field from "Package"), and wrote the charge
        # total to the wrong column (O) instead of the correct P.
        row_values = [
            datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            lead_data.get("name", "N/A"),
            lead_data.get("email", "N/A"),
            lead_data.get("phone", "N/A"),
            lead_data.get("company", "N/A"),
            lead_data.get("event_type", "N/A"),
            lead_data.get("tracking_id", "LEAD_CAPTURE"),
            lead_data.get("status", "CONFIRMED"),
            lead_data.get("guest_count", "N/A"),
            lead_data.get("location_pref", "N/A"),
            lead_data.get("setup_style", "N/A"),
            lead_data.get("atmosphere_vibe", "N/A"),
            lead_data.get("event_manager", "Unassigned"),
            lead_data.get("package", "Standard"),
            lead_data.get("modifications", ""),
            lead_data.get("charges_modification", "0"),
            lead_data.get("event_date", "N/A"),
            lead_data.get("event_time", "N/A"),
        ]
        
        body = {"values": [row_values]}
        service.values().append(
            spreadsheetId=SPREADSHEET_ID,
            range="Sheet1!A:R",  # Confirmed exact range through column R
            valueInputOption="USER_ENTERED",
            insertDataOption="INSERT_ROWS",
            body=body
        ).execute()
        print("Logged complete specifications to Google Sheets successfully.")
        return True
    except Exception as e:
        print(f"Sheets integration failure: {e}")
        return False


def has_active_booking(email: str, phone: str) -> bool:
    # \"\"\"Checks the Google Sheet to see if a user with this email or phone already has a CONFIRMED booking.\"\"\"
    try:
        creds = get_google_credentials()
        service = build("sheets", "v4", credentials=creds).spreadsheets()
        
        result = service.values().get(
            spreadsheetId=SPREADSHEET_ID,
            range="Sheet1!A:R"
        ).execute()
        
        rows = result.get("values", [])
        if not rows:
            return False
            
        for row in rows:
            if len(row) >= 8:
                row_email = row[2].strip().lower()
                row_phone = row[3].strip()
                row_status = row[7].strip().upper()
                
                if (row_email == email.lower().strip() or row_phone == phone.strip()) and row_status == "CONFIRMED":
                    return True
        return False
    except Exception as e:
        print(f"Error checking duplicate user bookings: {e}")
        return False


def update_sheet_status_to_cancelled(tracking_id: str) -> bool:
    # \"\"\"Finds the tracking ID row in Google Sheets and updates its Status column to CANCELLED.\"\"\"
    try:
        creds = get_google_credentials()
        service = build("sheets", "v4", credentials=creds).spreadsheets()
        
        result = service.values().get(
            spreadsheetId=SPREADSHEET_ID,
            range="Sheet1!A:H"
        ).execute()
        
        rows = result.get("values", [])
        for idx, row in enumerate(rows):
            if len(row) > 6 and row[6].strip().upper() == tracking_id.strip().upper():
                row_number = idx + 1
                service.values().update(
                    spreadsheetId=SPREADSHEET_ID,
                    range=f"Sheet1!H{row_number}",
                    valueInputOption="USER_ENTERED",
                    body={"values": [["CANCELLED"]]}
                ).execute()
                print(f"Sheet row {row_number} successfully updated to CANCELLED.")
                return True
        print(f"Tracking ID {tracking_id} not found in Google Sheets.")
        return False
    except Exception as e:
        print(f"Failed to update cancellation in Sheets: {e}")
        return False


def get_booking_details_by_id(tracking_id: str) -> Optional[dict]:
    # \"\"\"Searches Google Sheets for a specific Tracking ID.\"\"\"
    try:
        creds = get_google_credentials()
        service = build("sheets", "v4", credentials=creds).spreadsheets()
        
        result = service.values().get(
            spreadsheetId=SPREADSHEET_ID,
            range="Sheet1!A:R"
        ).execute()
        
        rows = result.get("values", [])
        for row in rows:
            if len(row) >= 8 and row[6].strip().upper() == tracking_id.strip().upper():
                # Confirmed exact indices: 12=event_manager, 13=Package,
                # 14=Modifications, 15=Charges(modification), 16=Booking_Date,
                # 17=Booking_Time.
                return {
                    "timestamp": row[0],
                    "name": row[1],
                    "email": row[2],
                    "phone": row[3],
                    "event_type": row[5],
                    "tracking_id": row[6],
                    "status": row[7],
                    "guest_count": row[8] if len(row) > 8 else "N/A",
                    "location_pref": row[9] if len(row) > 9 else "N/A",
                    "setup_style": row[10] if len(row) > 10 else "N/A",
                    "atmosphere_vibe": row[11] if len(row) > 11 else "N/A",
                    "event_manager": row[12] if len(row) > 12 else "Unassigned",
                    "package": row[13] if len(row) > 13 else "Standard",
                    "modifications": row[14] if len(row) > 14 else "",
                    "charges_modification": row[15] if len(row) > 15 else "0",
                    "event_date": row[16] if len(row) > 16 else "N/A",
                    "event_time": row[17] if len(row) > 17 else "N/A",
                }
        return None
    except Exception as e:
        print(f"Failed to fetch booking details: {e}")
        return None


def find_booking_by_contact(email: Optional[str] = None, phone: Optional[str] = None) -> Optional[dict]:
    # \"\"\"NEW: Looks up a booking by email and/or phone number, without requiring
    # a tracking ID. Returns the most recent CONFIRMED booking matching either
    # field, or the most recent booking of any status if none are confirmed.
    # This lets the bot surface a client's own booking details (to confirm
    # context for a complaint or a change request) even when they only have
    # their contact info on hand, not their tracking ID.\"\"\"
    if not email and not phone:
        return None
    try:
        creds = get_google_credentials()
        service = build("sheets", "v4", credentials=creds).spreadsheets()

        result = service.values().get(
            spreadsheetId=SPREADSHEET_ID,
            range="Sheet1!A:R"
        ).execute()

        rows = result.get("values", [])
        email_norm = (email or "").strip().lower()
        phone_norm = (phone or "").strip()

        matches = []
        for row in rows:
            if len(row) < 8:
                continue
            row_email = row[2].strip().lower()
            row_phone = row[3].strip()
            if (email_norm and row_email == email_norm) or (phone_norm and row_phone == phone_norm):
                matches.append(row)

        if not matches:
            return None

        # Prefer the most recent CONFIRMED booking; fall back to the most
        # recent row of any status if nothing is currently confirmed.
        confirmed = [r for r in matches if len(r) > 7 and r[7].strip().upper() == "CONFIRMED"]
        chosen = (confirmed or matches)[-1]

        return {
            "timestamp": chosen[0],
            "name": chosen[1],
            "email": chosen[2],
            "phone": chosen[3],
            "event_type": chosen[5] if len(chosen) > 5 else "N/A",
            "tracking_id": chosen[6] if len(chosen) > 6 else "N/A",
            "status": chosen[7] if len(chosen) > 7 else "N/A",
            "guest_count": chosen[8] if len(chosen) > 8 else "N/A",
            "location_pref": chosen[9] if len(chosen) > 9 else "N/A",
            "setup_style": chosen[10] if len(chosen) > 10 else "N/A",
            "atmosphere_vibe": chosen[11] if len(chosen) > 11 else "N/A",
            "event_manager": chosen[12] if len(chosen) > 12 else "Unassigned",
            "package": chosen[13] if len(chosen) > 13 else "Standard",
            "modifications": chosen[14] if len(chosen) > 14 else "",
            "charges_modification": chosen[15] if len(chosen) > 15 else "0",
            "event_date": chosen[16] if len(chosen) > 16 else "N/A",
            "event_time": chosen[17] if len(chosen) > 17 else "N/A",
        }
    except Exception as e:
        print(f"Failed to find booking by contact info: {e}")
        return None


def update_booking_field(tracking_id: str, column_letter: str, new_value: str) -> bool:
    # \"\"\"NEW: Generic single-field updater for an existing booking row, used
    # for committing self-service changes (menu selection, extra charges)
    # once the client has confirmed and agreed to any associated cost.\"\"\"
    try:
        creds = get_google_credentials()
        service = build("sheets", "v4", credentials=creds).spreadsheets()

        result = service.values().get(
            spreadsheetId=SPREADSHEET_ID,
            range="Sheet1!A:R"
        ).execute()

        rows = result.get("values", [])
        for idx, row in enumerate(rows):
            if len(row) > 6 and row[6].strip().upper() == tracking_id.strip().upper():
                row_number = idx + 1
                service.values().update(
                    spreadsheetId=SPREADSHEET_ID,
                    range=f"Sheet1!{column_letter}{row_number}",
                    valueInputOption="USER_ENTERED",
                    body={"values": [[new_value]]}
                ).execute()
                return True
        print(f"Tracking ID {tracking_id} not found for field update.")
        return False
    except Exception as e:
        print(f"Failed to update booking field: {e}")
        return False


# ==========================================
# 🎫 SUPPORT TICKET SHEETS INTERFACE
# ==========================================
# Support tickets are logged to a SEPARATE tab ("SupportTickets") in the same
# spreadsheet, per instruction, so they never collide with the booking/lead
# tracking rows in Sheet1.

TICKETS_SHEET_NAME = "SupportTickets"
TICKETS_HEADER_ROW = [
    "Timestamp", "Ticket ID", "Category", "Priority", "Team",
    "Response SLA", "Resolution SLA", "Client Name", "Client Email",
    "Client Phone", "Issue Description", "Status", "Is Escalation", "Chat Summary",
    "Additional Notes"
]


def _ensure_tickets_sheet_exists(service) -> None:
    """Creates the SupportTickets tab (with header row) if it doesn't exist yet."""
    metadata = service.get(spreadsheetId=SPREADSHEET_ID).execute()
    existing_titles = [s["properties"]["title"] for s in metadata.get("sheets", [])]
    if TICKETS_SHEET_NAME in existing_titles:
        return

    service.batchUpdate(
        spreadsheetId=SPREADSHEET_ID,
        body={"requests": [{"addSheet": {"properties": {"title": TICKETS_SHEET_NAME}}}]}
    ).execute()

    service.values().append(
        spreadsheetId=SPREADSHEET_ID,
        range=f"{TICKETS_SHEET_NAME}!A:N",
        valueInputOption="USER_ENTERED",
        insertDataOption="INSERT_ROWS",
        body={"values": [TICKETS_HEADER_ROW]}
    ).execute()


def log_ticket_to_sheets(ticket: dict) -> bool:
    """Appends a new support ticket row to the SupportTickets tab."""
    try:
        creds = get_google_credentials()
        service = build("sheets", "v4", credentials=creds).spreadsheets()
        _ensure_tickets_sheet_exists(service)

        row_values = [
            ticket.get("timestamp", "N/A"),
            ticket.get("ticket_id", "N/A"),
            ticket.get("category", "N/A"),
            ticket.get("priority", "N/A"),
            ticket.get("team", "N/A"),
            ticket.get("response_sla", "N/A"),
            ticket.get("resolution_sla", "N/A"),
            ticket.get("client_name", "N/A"),
            ticket.get("client_email", "N/A"),
            ticket.get("client_phone", "N/A"),
            ticket.get("issue_description", "N/A"),
            ticket.get("status", "OPEN"),
            "YES" if ticket.get("is_escalation") else "NO",
            ticket.get("chat_summary", "N/A"),
            "",  # Additional Notes — starts empty, appended to later via append_ticket_note()
        ]

        service.values().append(
            spreadsheetId=SPREADSHEET_ID,
            range=f"{TICKETS_SHEET_NAME}!A:O",
            valueInputOption="USER_ENTERED",
            insertDataOption="INSERT_ROWS",
            body={"values": [row_values]}
        ).execute()
        print(f"Ticket {ticket.get('ticket_id')} logged to Google Sheets successfully.")
        return True
    except Exception as e:
        print(f"Ticket Sheets logging failure: {e}")
        return False


def get_ticket_details_by_id(ticket_id: str) -> Optional[dict]:
    """Searches the SupportTickets tab for a specific Ticket ID and returns its
    current status/details, for the 'check status of my request' feature."""
    try:
        creds = get_google_credentials()
        service = build("sheets", "v4", credentials=creds).spreadsheets()
        _ensure_tickets_sheet_exists(service)

        result = service.values().get(
            spreadsheetId=SPREADSHEET_ID,
            range=f"{TICKETS_SHEET_NAME}!A:O"
        ).execute()

        rows = result.get("values", [])
        for row in rows:
            if len(row) >= 2 and row[1].strip().upper() == ticket_id.strip().upper():
                return {
                    "timestamp": row[0] if len(row) > 0 else "N/A",
                    "ticket_id": row[1] if len(row) > 1 else "N/A",
                    "category": row[2] if len(row) > 2 else "N/A",
                    "priority": row[3] if len(row) > 3 else "N/A",
                    "team": row[4] if len(row) > 4 else "N/A",
                    "response_sla": row[5] if len(row) > 5 else "N/A",
                    "resolution_sla": row[6] if len(row) > 6 else "N/A",
                    "client_name": row[7] if len(row) > 7 else "N/A",
                    "status": row[11] if len(row) > 11 else "N/A",
                }
        return None
    except Exception as e:
        print(f"Failed to fetch ticket details: {e}")
        return None


def update_ticket_status(ticket_id: str, new_status: str) -> bool:
    """Updates a ticket's Status column (e.g. OPEN -> RESOLVED)."""
    try:
        creds = get_google_credentials()
        service = build("sheets", "v4", credentials=creds).spreadsheets()
        _ensure_tickets_sheet_exists(service)

        result = service.values().get(
            spreadsheetId=SPREADSHEET_ID,
            range=f"{TICKETS_SHEET_NAME}!A:O"
        ).execute()

        rows = result.get("values", [])
        for idx, row in enumerate(rows):
            if len(row) > 1 and row[1].strip().upper() == ticket_id.strip().upper():
                row_number = idx + 1
                service.values().update(
                    spreadsheetId=SPREADSHEET_ID,
                    range=f"{TICKETS_SHEET_NAME}!L{row_number}",
                    valueInputOption="USER_ENTERED",
                    body={"values": [[new_status]]}
                ).execute()
                return True
        return False
    except Exception as e:
        print(f"Failed to update ticket status: {e}")
        return False


def append_ticket_note(ticket_id: str, note_text: str) -> bool:
    """Appends additional client-provided information to a ticket's
    'Additional Notes' column (O), after it's already been logged — for
    when a client sends more detail about their complaint after the ticket
    was created. Preserves any existing notes rather than overwriting them,
    each new note timestamped and stacked underneath the previous ones."""
    try:
        creds = get_google_credentials()
        service = build("sheets", "v4", credentials=creds).spreadsheets()
        _ensure_tickets_sheet_exists(service)

        result = service.values().get(
            spreadsheetId=SPREADSHEET_ID,
            range=f"{TICKETS_SHEET_NAME}!A:O"
        ).execute()

        rows = result.get("values", [])
        for idx, row in enumerate(rows):
            if len(row) > 1 and row[1].strip().upper() == ticket_id.strip().upper():
                row_number = idx + 1
                existing_note = row[14] if len(row) > 14 else ""
                timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
                new_note_line = f"[{timestamp}] {note_text}"
                combined_note = f"{existing_note}\n{new_note_line}" if existing_note else new_note_line

                service.values().update(
                    spreadsheetId=SPREADSHEET_ID,
                    range=f"{TICKETS_SHEET_NAME}!O{row_number}",
                    valueInputOption="USER_ENTERED",
                    body={"values": [[combined_note]]}
                ).execute()
                return True
        print(f"Ticket {ticket_id} not found for note append.")
        return False
    except Exception as e:
        print(f"Failed to append ticket note: {e}")
        return False


# ==========================================
# 📅 GOOGLE CALENDAR INTERFACE
# ==========================================

def is_time_slot_available(target_date: str, target_time: str) -> bool:
    # \"\"\"Quickly checks if a specific date and time is available.\"\"\"
    try:
        creds = get_google_credentials()
        service = build("calendar", "v3", credentials=creds)
        
        start_time_str = f"{target_date.strip()} {target_time.strip()}"
        start_dt = datetime.datetime.strptime(start_time_str, "%Y-%m-%d %H:%M")
        end_dt = start_dt + datetime.timedelta(minutes=30)
        
        time_min = start_dt.isoformat() + TIMEZONE_OFFSET
        time_max = end_dt.isoformat() + TIMEZONE_OFFSET
        
        events_result = service.events().list(
            calendarId=CALENDAR_ID,
            timeMin=time_min,
            timeMax=time_max,
            singleEvents=True
        ).execute()
        
        return len(events_result.get("items", [])) == 0
    except Exception as e:
        print(f"Error checking slot availability: {e}")
        return False


def verify_and_book_calendar_event(booking_data: dict, tracking_id: str):
    # \"\"\"Registers the event in Google Calendar. Verification, email, and Sheets entry are deferred to background tasks to avoid duplication.\"\"\"
    try:
        creds = get_google_credentials()
        service = build("calendar", "v3", credentials=creds)
        
        clean_name = str(booking_data.get('name', '')).strip()
        clean_email = str(booking_data.get('email', '')).strip().lower()
        clean_phone = str(booking_data.get('phone', '')).strip()
        clean_event_type = str(booking_data.get('event_type', '')).strip()
        clean_date = str(booking_data.get('event_date', '')).strip()
        clean_time = str(booking_data.get('event_time', '')).strip()
        
        start_time_str = f"{clean_date} {clean_time}"
        start_dt = datetime.datetime.strptime(start_time_str, "%Y-%m-%d %H:%M")
        end_dt = start_dt + datetime.timedelta(minutes=30)
        
        if start_dt < datetime.datetime.now():
            return {"status": "error", "message": "Cannot schedule an appointment in the past. Select a future time block."}
            
        if has_active_booking(clean_email, clean_phone):
            return {
                "status": "error", 
                "message": "You already have an active, confirmed consultation scheduled with us. Please cancel or reschedule your existing booking first."
            }
            
        time_min = start_dt.isoformat() + TIMEZONE_OFFSET
        time_max = end_dt.isoformat() + TIMEZONE_OFFSET
        
        events_result = service.events().list(
            calendarId=CALENDAR_ID,
            timeMin=time_min,
            timeMax=time_max,
            singleEvents=True
        ).execute()
        
        if len(events_result.get("items", [])) > 0:
            return {"status": "error", "message": "This specific time slot is already occupied. Please request a different timeframe."}
            
        event_body = {
            'summary': f"Platinum Consult - {clean_name} ({tracking_id})",
            'description': f"Tracking ID: {tracking_id}\nEmail: {clean_email}\nPhone: {clean_phone}\nEvent Type: {clean_event_type}",
            'start': {'dateTime': start_dt.isoformat(), 'timeZone': TARGET_TIMEZONE},
            'end': {'dateTime': end_dt.isoformat(), 'timeZone': TARGET_TIMEZONE},
            'guestsCanInviteOthers': False,
            'guestsCanSeeOtherGuests': False
        }
        
        created_event = service.events().insert(
            calendarId=CALENDAR_ID, 
            body=event_body,
            sendUpdates="all"
        ).execute()
        
        # DEFERRAL NOTE: Confirmation sheets writing and email delivery are handled 100% 
        # by the background task in main.py to prevent double entries.
        
        return {"status": "success", "event_id": created_event.get("id")}
    except Exception as e:
        return {"status": "error", "message": f"Calendar scheduling failed: {str(e)}"}


def cancel_calendar_event(tracking_id: str):
    # \"\"\"Searches for an event containing the Tracking ID, extracts client details for email, and deletes it.
    # NOTE: per explicit instruction, this no longer requires a second-factor identity check
    # (email/phone) — the Tracking ID alone is treated as sufficient authorization to cancel.\"\"\"
    try:
        creds = get_google_credentials()
        service = build("calendar", "v3", credentials=creds)
        
        events_result = service.events().list(
            calendarId=CALENDAR_ID,
            q=tracking_id,
            singleEvents=True
        ).execute()
        
        events = events_result.get("items", [])
        print(f"🔎 Calendar search for '{tracking_id}' returned {len(events)} event(s).")
        if not events:
            return {"status": "error", "message": "No reservation found matching that Tracking ID."}
            
        target_event = events[0]
        description = target_event.get("description", "")
        summary = target_event.get("summary", "")

        client_name = summary.replace("Platinum Consult - ", "")
        # Strip the "(TRACKING-ID)" suffix now included in the summary.
        client_name = re.sub(r"\s*\([^)]*\)\s*$", "", client_name).strip()
        
        client_email = ""
        # BUGFIX: this previously split on the literal two-character string
        # "\\n" (backslash + n) instead of an actual newline, because the
        # description was itself being built with the same literal-backslash
        # bug. Both are now fixed to use real newlines consistently.
        for line in description.split("\n"):
            if "email:" in line.lower():
                client_email = line.split(":", 1)[1].strip()
                
        start_time_info = target_event.get("start", {}).get("dateTime", "")
        try:
            dt_obj = datetime.datetime.fromisoformat(start_time_info)
            event_date = dt_obj.strftime("%Y-%m-%d")
            event_time = dt_obj.strftime("%H:%M")
        except Exception:
            event_date = "N/A"
            event_time = "N/A"
                
        service.events().delete(calendarId=CALENDAR_ID, eventId=target_event['id']).execute()
        update_sheet_status_to_cancelled(tracking_id)
        
        if client_email:
            try:
                send_cancellation_email(
                    recipient_email=client_email,
                    name=client_name,
                    date=event_date,
                    time=event_time,
                    tracking_id=tracking_id
                )
            except Exception as mail_err:
                print(f"Warning: Cancellation email failed: {mail_err}")
        
        return {"status": "success", "message": f"Successfully deleted booking {tracking_id}."}
    except Exception as e:
        return {"status": "error", "message": f"Cancellation error execution: {str(e)}"}


# ==========================================
# ✉️ DESIGNER SMTP EMAIL SERVICE
# ==========================================

def send_confirmation_email(recipient_email: str, name: str, date: str, time: str, tracking_id: str, extra_notes: str = ""):
    # \"\"\"Sends a professional, responsive corporate HTML booking confirmation email including specifications.\"\"\"
    sender_email = "manahilkhan74425@gmail.com"
    sender_password = "lwpq rilo qrfa pmrk"
    
    subject = "Booking Confirmed - Platinum Event Management"
    
    # Format the specs nicely if provided
    formatted_notes = ""
    if extra_notes:
        formatted_notes = f"<div class='details-box' style='border-left: 4px solid #1a1a1a; background-color: #f7fafc; margin-top: 20px;'>"
        formatted_notes += "<strong>YOUR DESIGN SPECIFICATIONS:</strong><br><br>"
        for line in extra_notes.strip().split("\n"):
            if line.strip():
                formatted_notes += f"{line.strip()}<br>"
        formatted_notes += "</div>"

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <style>
            body {{ font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif; background-color: #f4f6f8; margin: 0; padding: 20px; }}
            .email-card {{ max-width: 600px; background-color: #ffffff; margin: 0 auto; border-radius: 8px; border: 1px solid #e1e4e8; overflow: hidden; box-shadow: 0 4px 12px rgba(0,0,0,0.05); }}
            .brand-header {{ background-color: #1a1a1a; padding: 30px; text-align: center; border-bottom: 3px solid #c5a059; }}
            .brand-logo {{ font-size: 24px; color: #c5a059; letter-spacing: 2px; font-weight: bold; text-transform: uppercase; }}
            .content-body {{ padding: 40px 30px; color: #2d3748; line-height: 1.6; }}
            .main-title {{ font-size: 20px; font-weight: bold; color: #1a1a1a; margin-bottom: 20px; }}
            .details-box {{ background-color: #f7fafc; border-left: 4px solid #c5a059; padding: 20px; margin: 25px 0; border-radius: 0 4px 4px 0; }}
            .detail-row {{ display: flex; margin-bottom: 10px; font-size: 15px; }}
            .detail-label {{ width: 120px; font-weight: bold; color: #718096; }}
            .detail-value {{ color: #1a1a1a; }}
            .signature-block {{ margin-top: 40px; padding-top: 25px; border-top: 1px solid #e2e8f0; font-size: 14px; color: #718096; }}
            .footer {{ background-color: #f7fafc; padding: 20px; text-align: center; font-size: 12px; color: #a0aec0; border-top: 1px solid #e2e8f0; }}
        </style>
    </head>
    <body>
        <div class="email-card">
            <div class="brand-header">
                <div class="brand-logo">Platinum Event Management</div>
            </div>
            <div class="content-body">
                <div class="main-title">Your Consultation is Confirmed</div>
                <p>Dear {name},</p>
                <p>Thank you for coordinating with us. Your exclusive consultation has been successfully scheduled on our calendar. Our coordinator will review your criteria and contact you at your chosen slot.</p>
                
                <div class="details-box">
                    <div class="detail-row">
                        <div class="detail-label">Date:</div>
                        <div class="detail-value">{date}</div>
                    </div>
                    <div class="detail-row">
                        <div class="detail-label">Time:</div>
                        <div class="detail-value">{time} (PKT)</div>
                    </div>
                    <div class="detail-row">
                        <div class="detail-label">Tracking ID:</div>
                        <div class="detail-value"><strong>{tracking_id}</strong></div>
                    </div>
                </div>

                {formatted_notes}
                
                <p style="margin-top:20px;">Please keep your Tracking ID secure. You can use it directly on our portal if you need to adjust or cancel your appointment in the future.</p>
                
                <div class="signature-block">
                    Warm regards,<br>
                    <strong>Samantha Vance</strong><br>
                    Lead Consultant | Platinum Event Management Group
                </div>
            </div>
            <div class="footer">
                &copy; 2026 Platinum Event Management. All rights reserved.
            </div>
        </div>
    </body>
    </html>
    """

    msg = MIMEText(html_content, "html")
    msg["Subject"] = subject
    msg["From"] = sender_email
    msg["To"] = recipient_email

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(sender_email, sender_password)
            server.sendmail(sender_email, recipient_email, msg.as_string())
        print("Confirmation email with specifications dispatched successfully.")
    except Exception as e:
        print(f"Failed to send confirmation email: {e}")


def send_cancellation_email(recipient_email: str, name: str, date: str, time: str, tracking_id: str):
    # \"\"\"Sends a professional, responsive corporate HTML booking cancellation email.\"\"\"
    sender_email = "manahilkhan74425@gmail.com"
    sender_password = "lwpq rilo qrfa pmrk"
    
    subject = "Booking Cancelled - Platinum Event Management"
    
    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <style>
            body {{ font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif; background-color: #f4f6f8; margin: 0; padding: 20px; }}
            .email-card {{ max-width: 600px; background-color: #ffffff; margin: 0 auto; border-radius: 8px; border: 1px solid #e1e4e8; overflow: hidden; box-shadow: 0 4px 12px rgba(0,0,0,0.05); }}
            .brand-header {{ background-color: #1a1a1a; padding: 30px; text-align: center; border-bottom: 3px solid #e53e3e; }}
            .brand-logo {{ font-size: 24px; color: #ffffff; letter-spacing: 2px; font-weight: bold; text-transform: uppercase; }}
            .content-body {{ padding: 40px 30px; color: #2d3748; line-height: 1.6; }}
            .main-title {{ font-size: 20px; font-weight: bold; color: #e53e3e; margin-bottom: 20px; }}
            .details-box {{ background-color: #fff5f5; border-left: 4px solid #e53e3e; padding: 20px; margin: 25px 0; border-radius: 0 4px 4px 0; }}
            .detail-row {{ display: flex; margin-bottom: 10px; font-size: 15px; }}
            .detail-label {{ width: 120px; font-weight: bold; color: #e53e3e; }}
            .detail-value {{ color: #1a1a1a; }}
            .signature-block {{ margin-top: 40px; padding-top: 25px; border-top: 1px solid #e2e8f0; font-size: 14px; color: #718096; }}
            .footer {{ background-color: #f7fafc; padding: 20px; text-align: center; font-size: 12px; color: #a0aec0; border-top: 1px solid #e2e8f0; }}
        </style>
    </head>
    <body>
        <div class="email-card">
            <div class="brand-header">
                <div class="brand-logo">Platinum Event Management</div>
            </div>
            <div class="content-body">
                <div class="main-title">Consultation Successfully Cancelled</div>
                <p>Dear {name},</p>
                <p>As requested, your appointment has been cancelled. The time slot has been released back to our availability pool.</p>
                
                <div class="details-box">
                    <div class="detail-row">
                        <div class="detail-label">Tracking ID:</div>
                        <div class="detail-value"><strong>{tracking_id}</strong></div>
                    </div>
                    <div class="detail-row">
                        <div class="detail-label">Slot Released:</div>
                        <div class="detail-value">{date} at {time} (PKT)</div>
                    </div>
                </div>
                
                <p>If you cancelled by mistake or wish to reschedule your consultation, please visit our online portal to select a new date and time at your convenience.</p>
                
                <div class="signature-block">
                    Warm regards,<br>
                    <strong>Samantha Vance</strong><br>
                    Lead Consultant | Platinum Event Management Group
                </div>
            </div>
            <div class="footer">
                &copy; 2026 Platinum Event Management. All rights reserved.
            </div>
        </div>
    </body>
    </html>
    """

    msg = MIMEText(html_content, "html")
    msg["Subject"] = subject
    msg["From"] = sender_email
    msg["To"] = recipient_email

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(sender_email, sender_password)
            server.sendmail(sender_email, recipient_email, msg.as_string())
        print("Cancellation email dispatched successfully.")
    except Exception as e:
        print(f"Failed to send cancellation email: {e}")


# ==========================================
# 🎫 SUPPORT TICKET EMAIL NOTIFICATIONS
# ==========================================
# Two emails are sent per ticket, per instruction: one to the client
# (simple confirmation + SLA expectation) and one to the internal admin
# inbox (fuller detail, including chat summary, so the assigned team can
# act without needing to log into the sheet first).

def _send_email(recipient_email: str, subject: str, html_content: str) -> bool:
    sender_email = "manahilkhan74425@gmail.com"
    sender_password = "lwpq rilo qrfa pmrk"

    msg = MIMEText(html_content, "html")
    msg["Subject"] = subject
    msg["From"] = sender_email
    msg["To"] = recipient_email

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465) as server:
            server.login(sender_email, sender_password)
            server.sendmail(sender_email, recipient_email, msg.as_string())
        print(f"Email '{subject}' dispatched to {recipient_email} successfully.")
        return True
    except Exception as e:
        print(f"Failed to send email '{subject}' to {recipient_email}: {e}")
        return False


def send_ticket_confirmation_to_client(recipient_email: str, ticket: dict) -> bool:
    """Sends the client a confirmation that their support ticket was created,
    with their Ticket ID and the SLA they can expect — deliberately does NOT
    include internal routing/team details, which are for admin eyes only."""
    if not recipient_email or recipient_email == "N/A":
        print("No client email on file — skipping client ticket confirmation email.")
        return False

    subject = f"Support Ticket Received - {ticket['ticket_id']}"
    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <style>
            body {{ font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif; background-color: #f4f6f8; margin: 0; padding: 20px; }}
            .email-card {{ max-width: 600px; background-color: #ffffff; margin: 0 auto; border-radius: 8px; border: 1px solid #e1e4e8; overflow: hidden; box-shadow: 0 4px 12px rgba(0,0,0,0.05); }}
            .brand-header {{ background-color: #1a1a1a; padding: 30px; text-align: center; border-bottom: 3px solid #c5a059; }}
            .brand-logo {{ font-size: 24px; color: #c5a059; letter-spacing: 2px; font-weight: bold; text-transform: uppercase; }}
            .content-body {{ padding: 40px 30px; color: #2d3748; line-height: 1.6; }}
            .main-title {{ font-size: 20px; font-weight: bold; color: #1a1a1a; margin-bottom: 20px; }}
            .details-box {{ background-color: #f7fafc; border-left: 4px solid #c5a059; padding: 20px; margin: 25px 0; border-radius: 0 4px 4px 0; }}
            .detail-row {{ display: flex; margin-bottom: 10px; font-size: 15px; }}
            .detail-label {{ width: 140px; font-weight: bold; color: #718096; }}
            .detail-value {{ color: #1a1a1a; }}
            .signature-block {{ margin-top: 40px; padding-top: 25px; border-top: 1px solid #e2e8f0; font-size: 14px; color: #718096; }}
            .footer {{ background-color: #f7fafc; padding: 20px; text-align: center; font-size: 12px; color: #a0aec0; border-top: 1px solid #e2e8f0; }}
        </style>
    </head>
    <body>
        <div class="email-card">
            <div class="brand-header">
                <div class="brand-logo">Platinum Event Management</div>
            </div>
            <div class="content-body">
                <div class="main-title">We've Received Your Request</div>
                <p>Dear {ticket.get('client_name', 'Valued Client')},</p>
                <p>Thank you for reaching out. Your support request has been logged and a member of our team will be in touch within the SLA window below.</p>

                <div class="details-box">
                    <div class="detail-row"><div class="detail-label">Ticket ID:</div><div class="detail-value"><strong>{ticket['ticket_id']}</strong></div></div>
                    <div class="detail-row"><div class="detail-label">Category:</div><div class="detail-value">{ticket['category']}</div></div>
                    <div class="detail-row"><div class="detail-label">Priority:</div><div class="detail-value">{ticket['priority']}</div></div>
                    <div class="detail-row"><div class="detail-label">Expected Response:</div><div class="detail-value">{ticket['response_sla']}</div></div>
                </div>

                <p>Please keep your Ticket ID handy — you can share it with us anytime to check on the status of your request.</p>

                <div class="signature-block">
                    Warm regards,<br>
                    <strong>Samantha Vance</strong><br>
                    Lead Consultant | Platinum Event Management Group
                </div>
            </div>
            <div class="footer">
                &copy; 2026 Platinum Event Management. All rights reserved.
            </div>
        </div>
    </body>
    </html>
    """
    return _send_email(recipient_email, subject, html_content)


def send_ticket_alert_to_admin(ticket: dict) -> bool:
    """Sends the internal admin/ops inbox a fuller ticket notification,
    including routing team, full issue description, and the chat summary,
    so whoever picks it up has full context immediately."""
    from tickets import ADMIN_NOTIFICATION_EMAIL
    urgency_tag = "🔴 URGENT" if ticket["priority"] == "URGENT" else ("🟠 HIGH" if ticket["priority"] == "HIGH" else "🟡")
    subject = f"{urgency_tag} New Support Ticket [{ticket['priority']}] - {ticket['ticket_id']}"

    escalation_banner = ""
    if ticket.get("is_escalation"):
        escalation_banner = """
        <div style="background-color:#e53e3e; color:#ffffff; padding:14px 20px; font-weight:bold; text-align:center;">
            ⚠️ HUMAN ESCALATION REQUESTED — Immediate manager attention required
        </div>
        """

    contact = ticket.get("assigned_contact", {})
    chat_summary_html = ticket.get("chat_summary", "N/A").replace("\n", "<br>")

    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head>
        <meta charset="utf-8">
        <style>
            body {{ font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif; background-color: #f4f6f8; margin: 0; padding: 20px; }}
            .email-card {{ max-width: 650px; background-color: #ffffff; margin: 0 auto; border-radius: 8px; border: 1px solid #e1e4e8; overflow: hidden; box-shadow: 0 4px 12px rgba(0,0,0,0.05); }}
            .brand-header {{ background-color: #1a1a1a; padding: 24px; text-align: center; }}
            .brand-logo {{ font-size: 20px; color: #c5a059; letter-spacing: 2px; font-weight: bold; text-transform: uppercase; }}
            .content-body {{ padding: 30px; color: #2d3748; line-height: 1.6; }}
            .details-box {{ background-color: #f7fafc; border-left: 4px solid #c5a059; padding: 20px; margin: 20px 0; border-radius: 0 4px 4px 0; }}
            .detail-row {{ display: flex; margin-bottom: 8px; font-size: 14px; }}
            .detail-label {{ width: 160px; font-weight: bold; color: #718096; }}
            .detail-value {{ color: #1a1a1a; }}
            .summary-box {{ background-color: #edf2f7; padding: 16px; border-radius: 4px; font-size: 13px; color: #4a5568; margin-top: 15px; max-height: 300px; overflow-y: auto; }}
        </style>
    </head>
    <body>
        <div class="email-card">
            {escalation_banner}
            <div class="brand-header"><div class="brand-logo">Platinum Event Management — Internal Alert</div></div>
            <div class="content-body">
                <div class="details-box">
                    <div class="detail-row"><div class="detail-label">Ticket ID:</div><div class="detail-value"><strong>{ticket['ticket_id']}</strong></div></div>
                    <div class="detail-row"><div class="detail-label">Category:</div><div class="detail-value">{ticket['category']}</div></div>
                    <div class="detail-row"><div class="detail-label">Priority:</div><div class="detail-value"><strong>{ticket['priority']}</strong></div></div>
                    <div class="detail-row"><div class="detail-label">Assigned Team:</div><div class="detail-value">{ticket['team']}</div></div>
                    <div class="detail-row"><div class="detail-label">Response SLA:</div><div class="detail-value">{ticket['response_sla']}</div></div>
                    <div class="detail-row"><div class="detail-label">Resolution SLA:</div><div class="detail-value">{ticket['resolution_sla']}</div></div>
                    <div class="detail-row"><div class="detail-label">Suggested Contact:</div><div class="detail-value">{contact.get('name', 'N/A')} ({contact.get('title', '')}) — Ext {contact.get('ext', 'N/A')}, {contact.get('email', 'N/A')}</div></div>
                </div>
                <div class="details-box">
                    <div class="detail-row"><div class="detail-label">Client Name:</div><div class="detail-value">{ticket['client_name']}</div></div>
                    <div class="detail-row"><div class="detail-label">Client Email:</div><div class="detail-value">{ticket['client_email']}</div></div>
                    <div class="detail-row"><div class="detail-label">Client Phone:</div><div class="detail-value">{ticket['client_phone']}</div></div>
                </div>
                <p><strong>Issue Description:</strong><br>{ticket['issue_description']}</p>
                <p><strong>Chat Summary:</strong></p>
                <div class="summary-box">{chat_summary_html}</div>
            </div>
        </div>
    </body>
    </html>
    """
    return _send_email(ADMIN_NOTIFICATION_EMAIL, subject, html_content)


def send_booking_change_alert_to_admin(booking: dict, change_summary: str, extra_charge: float) -> bool:
    """Notifies the admin inbox whenever the bot commits a self-service
    change (e.g. menu selection) to an existing booking, so staff/the
    assigned event manager are aware without needing to check the sheet."""
    from tickets import ADMIN_NOTIFICATION_EMAIL as admin_email
    subject = f"📝 Booking Change Applied - {booking.get('tracking_id', 'N/A')}"
    html_content = f"""
    <!DOCTYPE html>
    <html>
    <head><meta charset="utf-8"></head>
    <body style="font-family: 'Helvetica Neue', Helvetica, Arial, sans-serif; background-color: #f4f6f8; padding: 20px;">
        <div style="max-width:600px;margin:0 auto;background:#fff;border-radius:8px;border:1px solid #e1e4e8;padding:30px;">
            <h2 style="color:#1a1a1a;border-bottom:3px solid #c5a059;padding-bottom:10px;">Booking Change Notification</h2>
            <p><strong>Tracking ID:</strong> {booking.get('tracking_id', 'N/A')}</p>
            <p><strong>Client:</strong> {booking.get('name', 'N/A')} ({booking.get('email', 'N/A')}, {booking.get('phone', 'N/A')})</p>
            <p><strong>Assigned Event Manager:</strong> {booking.get('event_manager', 'Unassigned')}</p>
            <p><strong>Change Applied:</strong> {change_summary}</p>
            <p><strong>Additional Charge:</strong> ${extra_charge:.2f}</p>
            <p style="color:#718096;font-size:13px;">This change was applied automatically by Samantha after the client explicitly confirmed both the change and the associated charge.</p>
        </div>
    </body>
    </html>
    """
    return _send_email(admin_email, subject, html_content)

