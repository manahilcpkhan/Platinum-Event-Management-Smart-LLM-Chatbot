import os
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
        
        # Log all 12 collected metrics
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
            lead_data.get("atmosphere_vibe", "N/A")
        ]
        
        body = {"values": [row_values]}
        service.values().append(
            spreadsheetId=SPREADSHEET_ID,
            range="Sheet1!A:L",  # Expanded range to support extra columns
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
            range="Sheet1!A:H"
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
            range="Sheet1!A:H"
        ).execute()
        
        rows = result.get("values", [])
        for row in rows:
            if len(row) >= 8 and row[6].strip().upper() == tracking_id.strip().upper():
                return {
                    "timestamp": row[0],
                    "name": row[1],
                    "email": row[2],
                    "phone": row[3],
                    "event_type": row[5],
                    "tracking_id": row[6],
                    "status": row[7]
                }
        return None
    except Exception as e:
        print(f"Failed to fetch booking details: {e}")
        return None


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
            'summary': f"Platinum Consult - {clean_name}",
            'description': f"Tracking ID: {tracking_id}\\nEmail: {clean_email}\\nPhone: {clean_phone}\\nEvent Type: {clean_event_type}",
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


def cancel_calendar_event(tracking_id: str, identifier: str):
    # \"\"\"Searches for an event containing the Tracking ID, extracts client details for email, and deletes it.\"\"\"
    try:
        creds = get_google_credentials()
        service = build("calendar", "v3", credentials=creds)
        
        events_result = service.events().list(
            calendarId=CALENDAR_ID,
            q=tracking_id,
            singleEvents=True
        ).execute()
        
        events = events_result.get("items", [])
        if not events:
            return {"status": "error", "message": "No reservation found matching that Tracking ID."}
            
        target_event = events[0]
        description = target_event.get("description", "")
        summary = target_event.get("summary", "")
        
        if identifier.lower() not in description.lower() and identifier.lower() not in summary.lower():
            return {"status": "error", "message": "Identity verification failed for cancellation request."}
            
        client_name = summary.replace("Platinum Consult - ", "").strip()
        
        client_email = ""
        for line in description.split("\\n"):
            if "email:" in line.lower():
                client_email = line.split(":", 1)[1].strip()
                
        if not client_email and "@" in identifier:
            client_email = identifier
            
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
        for line in extra_notes.strip().split("\\n"):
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
