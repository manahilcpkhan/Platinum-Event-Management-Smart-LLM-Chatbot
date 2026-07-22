import os
from reportlab.lib.pagesizes import letter
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, HRFlowable

def create_support_kb_pdf():
    pdf_filename = "platinum_kb_docs_support_tickets_operations.pdf"
    doc = SimpleDocTemplate(
        pdf_filename,
        pagesize=letter,
        rightMargin=40,
        leftMargin=40,
        topMargin=40,
        bottomMargin=40
    )

    styles = getSampleStyleSheet()
    
    # Custom Palette
    GOLD = colors.HexColor("#D97706")
    DARK_SLATE = colors.HexColor("#0F172A")
    TEXT_COLOR = colors.HexColor("#334155")
    
    # Custom Typography Styles
    title_style = ParagraphStyle(
        'DocTitle',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=20,
        leading=24,
        textColor=GOLD,
        spaceAfter=6
    )
    
    subtitle_style = ParagraphStyle(
        'DocSubTitle',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=10,
        leading=14,
        textColor=colors.HexColor("#64748B"),
        spaceAfter=15
    )

    h1_style = ParagraphStyle(
        'SectionH1',
        parent=styles['Heading2'],
        fontName='Helvetica-Bold',
        fontSize=13,
        leading=17,
        textColor=DARK_SLATE,
        spaceBefore=12,
        spaceAfter=6
    )

    body_style = ParagraphStyle(
        'BodyDark',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=9,
        leading=13,
        textColor=TEXT_COLOR,
        spaceAfter=8
    )

    table_header_style = ParagraphStyle(
        'TableHeader',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=8,
        leading=10,
        textColor=colors.white
    )

    table_body_style = ParagraphStyle(
        'TableBody',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8,
        leading=11,
        textColor=TEXT_COLOR
    )

    elements = []

    # Title & Subtitle
    elements.append(Paragraph("PLATINUM EVENT MANAGEMENT", title_style))
    elements.append(Paragraph("Standard Operating Procedures: Customer Support, Escalation & Ticket Operations KB", subtitle_style))
    elements.append(HRFlowable(width="100%", thickness=1.5, color=GOLD, spaceAfter=15))

    # Section 1: Office Hours & Visiting Information
    elements.append(Paragraph("1. Corporate Office & Visiting Policy", h1_style))
    elements.append(Paragraph(
        "<b>Headquarters Address:</b> 720 Skyline Drive, Suite 400, Jersey City, NJ 07302<br/>"
        "<b>General & In-Person Office Hours:</b> Monday – Friday: 9:00 AM – 6:00 PM EST | Saturday: 10:00 AM – 4:00 PM EST | Sunday: Closed (Event execution only).<br/>"
        "<b>24/7 Support Desk:</b> Digital AI Assistant (Samantha) and Automated Ticket Processing operate 24/7/365.<br/>"
        "<b>Visiting Policy:</b> Walk-ins are welcomed for general inquiries. However, site visits, technical venue walkthroughs, and design consultations <b>require an advance booking</b> scheduled through Samantha or the online calendar system.",
        body_style
    ))

    # Section 2: Support Ticket Classification & Categories
    elements.append(Paragraph("2. Ticket Categories & Definitions", h1_style))
    
    categories_data = [
        [Paragraph("Category Name", table_header_style), Paragraph("Description & Scope", table_header_style), Paragraph("Default Routing Team", table_header_style)],
        [Paragraph("Booking & Scheduling Issue", table_body_style), Paragraph("Calendar synchronization errors, double bookings, rescheduling requests.", table_body_style), Paragraph("Consulting Operations Desk", table_body_style)],
        [Paragraph("Billing & Discount Inquiry", table_body_style), Paragraph("Promo code activation (EBPLATINUM10/ONYXTECH15), retainer invoice questions, payment failures.", table_body_style), Paragraph("Finance & Accounts Team", table_body_style)],
        [Paragraph("Venue & Amenities Request", table_body_style), Paragraph("Accessibility compliance, layout modifications, outdoor heater setup, sound level limits.", table_body_style), Paragraph("Venue Logistics Team", table_body_style)],
        [Paragraph("Vendor & Service Quality Complaint", table_body_style), Paragraph("Catering dietary adjustments, AV delays, decorator issues, staff conduct.", table_body_style), Paragraph("Quality Assurance & Vendor Lead", table_body_style)],
        [Paragraph("General Service Request / Feedback", table_body_style), Paragraph("Post-event feedback, bespoke requests, corporate partnership inquiries.", table_body_style), Paragraph("Customer Success Relations", table_body_style)]
    ]

    t_cat = Table(categories_data, colWidths=[130, 260, 140])
    t_cat.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), DARK_SLATE),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]))
    elements.append(t_cat)
    elements.append(Spacer(1, 10))

    # Section 3: Priority Levels & SLAs
    elements.append(Paragraph("3. Priority Matrix & SLA Resolution Guidelines", h1_style))
    
    sla_data = [
        [Paragraph("Priority Level", table_header_style), Paragraph("Criteria & Trigger Conditions", table_header_style), Paragraph("Response SLA", table_header_style), Paragraph("Resolution SLA", table_header_style)],
        [Paragraph("URGENT", table_body_style), Paragraph("Active live events, venue lockouts, severe safety hazards, human escalation requests.", table_body_style), Paragraph("15 Minutes", table_body_style), Paragraph("1 Hour", table_body_style)],
        [Paragraph("HIGH", table_body_style), Paragraph("Booking/calendar conflicts for events occurring within 48 hours, major billing disputes (>$1,000).", table_body_style), Paragraph("1 Hour", table_body_style), Paragraph("4 Hours", table_body_style)],
        [Paragraph("MEDIUM", table_body_style), Paragraph("General invoice queries, promo code issues, minor schedule changes, vendor catering updates.", table_body_style), Paragraph("4 Hours", table_body_style), Paragraph("24 Hours", table_body_style)],
        [Paragraph("LOW", table_body_style), Paragraph("Post-event feedback, general non-urgent inquiries, brochure requests.", table_body_style), Paragraph("12 Hours", table_body_style), Paragraph("48 Hours", table_body_style)]
    ]

    t_sla = Table(sla_data, colWidths=[80, 270, 90, 90])
    t_sla.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), GOLD),
        ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('TOPPADDING', (0, 0), (-1, -1), 5),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 5),
    ]))
    elements.append(t_sla)
    elements.append(Spacer(1, 10))

    # Section 4: Human Escalation & CRM Roster
    elements.append(Paragraph("4. Human Escalation Protocol & Support Roster", h1_style))
    elements.append(Paragraph(
        "<b>When to Escalate:</b> If a client explicitly requests a human manager, exhibits intense frustration, or experiences an URGENT active event situation, the system triggers a direct transfer.<br/>"
        "<b>Escalation Procedure:</b> The system creates an <b>URGENT Human Escalation Ticket (TICK-HUMAN-XXXX)</b>, logs the full chat summary to Google Sheets, and alerts the active duty manager via phone/SMS.<br/><br/>"
        "<b>Key CRM & Support Contacts:</b><br/>"
        "• <b>Sarah Jenkins</b> – Director of Client Relations & High-Priority Escalations | Ext: 401 | <i>s.jenkins@platinumevents.com</i><br/>"
        "• <b>Marcus Vance</b> – Senior Corporate Event Director | Ext: 402 | <i>m.vance@platinumevents.com</i><br/>"
        "• <b>Elena Rostova</b> – Lead Wedding Coordinator & Catering Liaison | Ext: 403 | <i>e.rostova@platinumevents.com</i><br/>"
        "• <b>David Miller</b> – Operations & Technical Logistics Manager | Ext: 404 | <i>d.miller@platinumevents.com</i>",
        body_style
    ))

    # Section 5: Common Case Scenarios & Resolutions
    elements.append(Paragraph("5. Operational Case Scenarios & Standard Resolutions", h1_style))
    elements.append(Paragraph(
        "<b>Scenario A: Promo Code Rejection at Booking</b><br/>"
        "<i>Issue:</i> Client enters EBPLATINUM10 but system shows full price.<br/>"
        "<i>Resolution:</i> Log Medium Priority Ticket under Billing & Discount Inquiry. The Finance team manually applies a 10% credit to the retainer invoice within 24 hours.<br/><br/>"
        "<b>Scenario B: Live Event Power Outage / Technical Lockout</b><br/>"
        "<i>Issue:</i> Client calls/messages during an ongoing event reporting AV/Power failure at Whisper Creek Estates.<br/>"
        "<i>Resolution:</i> Immediate URGENT Human Escalation ticket generated. On-call Operations Manager (David Miller) and site technician dispatched immediately.<br/><br/>"
        "<b>Scenario C: International Service Request</b><br/>"
        "<i>Issue:</i> Client asks to host an event in London or Dubai.<br/>"
        "<i>Resolution:</i> State clearly that Platinum Event Management operates exclusively within the United States. Offer domestic alternative locations in NYC or NJ.",
        body_style
    ))

    # Build Document
    doc.build(elements)
    print(f"SUCCESS: Generated PDF at {os.path.abspath(pdf_filename)}")

create_support_kb_pdf()