import smtplib
import ssl
import socket
import logging
import requests
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import List, Optional, Union
from datetime import datetime
from fastapi import BackgroundTasks
import config

logger = logging.getLogger("netpack.email")

# 🌐 Force IPv4 address resolution for SMTP/Mail to prevent [Errno 101] Network is unreachable in cloud Docker containers
_orig_getaddrinfo = socket.getaddrinfo

def _ipv4_forced_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if family == 0 and isinstance(host, str) and ("smtp" in host or "mail" in host or "gmail" in host or "google" in host or "zoho" in host):
        try:
            return _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)
        except Exception:
            pass
    return _orig_getaddrinfo(host, port, family, type, proto, flags)

socket.getaddrinfo = _ipv4_forced_getaddrinfo


def is_smtp_configured() -> bool:
    """Returns True if minimum SMTP or HTTPS email parameters are set in environment."""
    if config.RESEND_API_KEY or config.BREVO_API_KEY:
        return True
    return bool(config.SMTP_HOST and config.SMTP_USER and config.SMTP_PASSWORD)


def send_email_sync(
    to_emails: Union[str, List[str]],
    subject: str,
    html_content: str,
    text_content: Optional[str] = None,
    from_name: Optional[str] = None,
    from_email: Optional[str] = None
) -> dict:
    """
    Synchronously sends an email via SMTP or HTTPS API.
    Used inside BackgroundTasks to avoid blocking FastAPI request cycles.
    """
    if isinstance(to_emails, str):
        to_emails = [to_emails]

    clean_recipients = [e.strip() for e in to_emails if e and "@" in e]
    if not clean_recipients:
        return {"success": False, "error": "No valid recipient email addresses provided"}

    sender_email = from_email or config.SMTP_FROM_EMAIL or config.SMTP_USER or "noreply@netpacklogistic.com"
    sender_name = from_name or config.SMTP_FROM_NAME or "NetPack Logistic"
    reply_to_email = getattr(config, "SMTP_REPLY_TO", "info@netpacklogistic.com") or "info@netpacklogistic.com"

    if not is_smtp_configured():
        logger.info(
            f"[EmailService SIMULATED] SMTP not configured. Skipped sending email.\n"
            f"  Subject: {subject}\n"
            f"  To: {', '.join(clean_recipients)}\n"
            f"  From: {sender_name} <{sender_email}>\n"
            f"  Reply-To: {reply_to_email}\n"
            f"  (Set SMTP_HOST, SMTP_USER, SMTP_PASSWORD in .env to enable real sending)"
        )
        return {
            "success": False,
            "simulated": True,
            "recipients": clean_recipients,
            "message": "SMTP credentials not configured in .env"
        }

    message = MIMEMultipart("alternative")
    message["Subject"] = subject
    message["From"] = f"{sender_name} <{sender_email}>"
    message["To"] = ", ".join(clean_recipients)
    if reply_to_email:
        message["Reply-To"] = f"{sender_name} <{reply_to_email}>"

    if text_content:
        part1 = MIMEText(text_content, "plain", "utf-8")
        message.attach(part1)

    part2 = MIMEText(html_content, "html", "utf-8")
    message.attach(part2)

    # 1. First priority: Brevo HTTPS API (fast, reliable HTTPS port 443, no SMTP port blocks)
    if config.BREVO_API_KEY:
        try:
            brevo_url = "https://api.brevo.com/v3/smtp/email"
            headers = {
                "api-key": config.BREVO_API_KEY.strip(),
                "Content-Type": "application/json"
            }
            brevo_sender = getattr(config, "BREVO_FROM_EMAIL", "") or config.SMTP_FROM_EMAIL or "noreply@netpacklogistic.com"
            payload = {
                "sender": {"name": sender_name, "email": brevo_sender},
                "to": [{"email": e} for e in clean_recipients],
                "subject": subject,
                "htmlContent": html_content
            }
            if reply_to_email:
                payload["replyTo"] = {"email": reply_to_email, "name": sender_name}
            if text_content:
                payload["textContent"] = text_content

            r = requests.post(brevo_url, json=payload, headers=headers, timeout=12)
            if r.status_code in (200, 201):
                logger.info(f"[EmailService Brevo HTTPS SUCCESS] Sent '{subject}' to {clean_recipients} from {brevo_sender}")
                return {"success": True, "provider": "Brevo (HTTPS Port 443)", "recipients": clean_recipients}
            else:
                logger.warning(f"[EmailService Brevo Warning] Status {r.status_code}: {r.text}. Falling back to SMTP...")
        except Exception as brevo_err:
            logger.warning(f"[EmailService Brevo Error] {brevo_err}. Falling back to SMTP...")

    # 2. Secondary fallback: Direct SMTP (Zoho Mail / Custom SMTP)
    if config.SMTP_HOST and config.SMTP_USER and config.SMTP_PASSWORD:
        primary_host = config.SMTP_HOST.strip()
        hosts_to_try = [primary_host]
        if "smtppro.zoho.com" in primary_host.lower():
            hosts_to_try.append("smtp.zoho.com")
        elif "smtp.zoho.com" in primary_host.lower():
            hosts_to_try.append("smtppro.zoho.com")

        pref_port = int(config.SMTP_PORT or 465)
        pref_ssl = bool(config.SMTP_USE_SSL) or pref_port == 465

        attempts = []
        if pref_ssl:
            attempts.append({"port": pref_port, "ssl": True})
            if pref_port != 587:
                attempts.append({"port": 587, "ssl": False})
        else:
            attempts.append({"port": pref_port, "ssl": False})
            if pref_port != 465:
                attempts.append({"port": 465, "ssl": True})

        last_smtp_err = None
        for host in hosts_to_try:
            for attempt in attempts:
                curr_port = attempt["port"]
                curr_ssl = attempt["ssl"]
                try:
                    if curr_ssl:
                        context = ssl.create_default_context()
                        with smtplib.SMTP_SSL(host, curr_port, context=context, timeout=12) as server:
                            server.login(config.SMTP_USER, config.SMTP_PASSWORD)
                            server.sendmail(sender_email, clean_recipients, message.as_string())
                    else:
                        with smtplib.SMTP(host, curr_port, timeout=12) as server:
                            server.ehlo()
                            context = ssl.create_default_context()
                            server.starttls(context=context)
                            server.ehlo()
                            server.login(config.SMTP_USER, config.SMTP_PASSWORD)
                            server.sendmail(sender_email, clean_recipients, message.as_string())

                    logger.info(f"[EmailService SMTP SUCCESS] Sent '{subject}' to {clean_recipients} via {host}:{curr_port} (SSL={curr_ssl})")
                    return {"success": True, "provider": f"SMTP ({host}:{curr_port})", "recipients": clean_recipients, "port": curr_port}
                except Exception as err:
                    last_smtp_err = err
                    logger.warning(f"[EmailService SMTP Attempt Failed] {host}:{curr_port} (SSL={curr_ssl}): {err}")

        logger.warning(f"[EmailService] All SMTP attempts failed ({last_smtp_err}). Checking HTTPS fallbacks...")

    # 3. Tertiary fallback: Resend HTTPS API (if configured)
    if config.RESEND_API_KEY:
        try:
            resend_url = "https://api.resend.com/emails"
            headers = {
                "Authorization": f"Bearer {config.RESEND_API_KEY.strip()}",
                "Content-Type": "application/json"
            }
            custom_from = getattr(config, "RESEND_FROM_EMAIL", "") or ""
            if custom_from and "@" in custom_from and "@gmail" not in custom_from.lower():
                from_field = f"{sender_name} <{custom_from}>"
            elif sender_email and "@" in sender_email and not any(p in sender_email.lower() for p in ("@gmail.", "@yahoo.", "@hotmail.", "@outlook.")):
                from_field = f"{sender_name} <{sender_email}>"
            else:
                from_field = f"{sender_name} <onboarding@resend.dev>"

            payload = {
                "from": from_field,
                "to": clean_recipients,
                "subject": subject,
                "html": html_content
            }
            if reply_to_email and "@" in reply_to_email:
                payload["reply_to"] = reply_to_email
            if text_content:
                payload["text"] = text_content

            r = requests.post(resend_url, json=payload, headers=headers, timeout=12)
            if r.status_code in (200, 201):
                logger.info(f"[EmailService Resend HTTPS SUCCESS] Sent '{subject}' to {clean_recipients}")
                return {"success": True, "provider": "Resend (HTTPS Port 443)", "recipients": clean_recipients}
            else:
                logger.warning(f"[EmailService Resend Warning] Status {r.status_code}: {r.text}")
        except Exception as resend_err:
            logger.warning(f"[EmailService Resend Error] {resend_err}")

    logger.error(f"[EmailService ERROR] Failed sending to {clean_recipients}: No operational email provider")
    return {"success": False, "error": "All email delivery methods failed", "recipients": clean_recipients}


def send_email(
    to_emails: Union[str, List[str]],
    subject: str,
    html_content: str,
    text_content: Optional[str] = None,
    background_tasks: Optional[BackgroundTasks] = None
):
    """Dispatches email asynchronously if background_tasks is supplied, else synchronously."""
    if background_tasks:
        background_tasks.add_task(send_email_sync, to_emails, subject, html_content, text_content)
    else:
        return send_email_sync(to_emails, subject, html_content, text_content)


# ─── Booking Confirmation & Receiver Copy ────────────────────────────────────

def build_booking_html(
    enquiry,
    is_receiver_copy: bool = False,
    tracking_url: str = "https://netpacklogistic.com"
) -> str:
    """Builds a responsive, modern HTML email template for NetPack Logistic."""
    tracking_no = getattr(enquiry, "trackingNumber", "NP-000000")
    sender_name = getattr(enquiry, "senderName", "Sender") or "Shipper"
    receiver_name = getattr(enquiry, "receiverName", "Consignee") or "Consignee"
    dest_loc = getattr(enquiry, "destinationLocation", "") or getattr(enquiry, "receiverCity", "") or "Destination"
    dest_country = getattr(enquiry, "receiverCountry", "") or ""
    weight = getattr(enquiry, "weight", "1.0") or "1.0"
    boxes = getattr(enquiry, "noOfBox", 1) or 1
    status = getattr(enquiry, "status", "ENQUIRY_GENERATED") or "ENQUIRY_GENERATED"
    status_label = status.replace("_", " ").title()

    if is_receiver_copy:
        badge_text = "CONSIGNMENT"
        greeting = f"Namaste / Hello {receiver_name},"
        headline = f"A Consignment Has Been Booked for You by {sender_name}"
        summary_p = f"A Consignment Has Been Booked for You by <strong>{sender_name}</strong> via NetPack Logistic."
    else:
        badge_text = "CONSIGNMENT BOOKING"
        greeting = f"Namaste / Hello {sender_name},"
        headline = "Your Consignment Booking is Confirmed"
        summary_p = f"Thank you for choosing NetPack Logistic. Your consignment (Tracking #<strong>{tracking_no}</strong>) has been registered in our system and is ready for logistic processing."

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>NetPack Logistic - AWB {tracking_no}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f4f5f7; margin: 0; padding: 0; color: #1e293b; }}
  .container {{ max-width: 600px; margin: 24px auto; background: #ffffff; border-radius: 12px; overflow: hidden; box-shadow: 0 4px 16px rgba(0,0,0,0.06); border: 1px solid #e2e8f0; }}
  .header {{ background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 100%); padding: 28px 24px; text-align: center; color: #ffffff; }}
  .header h1 {{ margin: 0; font-size: 24px; font-weight: 800; letter-spacing: -0.5px; }}
  .badge {{ display: inline-block; background: #3b82f6; color: #ffffff; font-size: 11px; font-weight: 700; padding: 4px 10px; border-radius: 20px; letter-spacing: 0.5px; margin-top: 8px; text-transform: uppercase; }}
  .content {{ padding: 28px 24px; }}
  .greeting {{ font-size: 16px; font-weight: 600; color: #0f172a; margin-bottom: 8px; }}
  .lead {{ font-size: 14px; line-height: 1.6; color: #475569; margin-bottom: 24px; }}
  .tracking-box {{ background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 8px; padding: 18px; text-align: center; margin-bottom: 24px; }}
  .tracking-label {{ font-size: 11px; font-weight: 600; text-transform: uppercase; color: #64748b; letter-spacing: 1px; }}
  .tracking-number {{ font-family: monospace, Courier, monospace; font-size: 22px; font-weight: 800; color: #1e3a8a; letter-spacing: 2px; margin: 6px 0; }}
  .status-pill {{ display: inline-block; background: #dcfce7; color: #15803d; font-size: 12px; font-weight: 700; padding: 3px 10px; border-radius: 12px; }}
  .table-box {{ width: 100%; border-collapse: collapse; margin-bottom: 24px; font-size: 13px; }}
  .table-box td {{ padding: 10px 12px; border-bottom: 1px solid #f1f5f9; }}
  .table-box td.label {{ font-weight: 600; color: #64748b; width: 35%; }}
  .table-box td.val {{ color: #0f172a; font-weight: 500; }}
  .btn-track {{ display: block; width: fit-content; margin: 24px auto 12px auto; background: #2563eb; color: #ffffff !important; text-decoration: none; padding: 12px 28px; border-radius: 8px; font-weight: 700; font-size: 14px; text-align: center; box-shadow: 0 4px 10px rgba(37, 99, 235, 0.25); }}
  .footer {{ background: #f8fafc; padding: 20px 24px; text-align: center; font-size: 12px; color: #94a3b8; border-top: 1px solid #e2e8f0; }}
  .footer p {{ margin: 4px 0; }}
  .footer a {{ color: #2563eb; text-decoration: none; }}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <h1>NETPACK LOGISTIC</h1>
    <div class="badge">{badge_text}</div>
  </div>

  <div class="content">
    <div class="greeting">{greeting}</div>
    <p class="lead">{summary_p}</p>

    <div class="tracking-box">
      <div class="tracking-label">Airway Bill / Tracking Number</div>
      <div class="tracking-number">{tracking_no}</div>
      <div class="status-pill">{status_label}</div>
    </div>

    <table class="table-box">
      <tr>
        <td class="label">Shipper (Sender)</td>
        <td class="val">{sender_name}</td>
      </tr>
      <tr>
        <td class="label">Consignee (Receiver)</td>
        <td class="val">{receiver_name}</td>
      </tr>
      <tr>
        <td class="label">Expected Destination</td>
        <td class="val">{dest_loc}{f', {dest_country}' if dest_country else ''}</td>
      </tr>
      <tr>
        <td class="label">Package Details</td>
        <td class="val">{boxes} box(es) &bull; ~{weight} kg</td>
      </tr>
    </table>

    <a href="{tracking_url}" class="btn-track" target="_blank">Track Consignment Live</a>
  </div>

  <div class="footer">
    <p><strong>NetPack Logistic</strong></p>
    <p>Cargo & Courier Services Worldwide | Kathmandu, Nepal</p>
    <p>Hotline: +977 15339942 | Email: <a href="mailto:info@netpacklogistic.com">info@netpacklogistic.com</a></p>
    <p style="margin-top: 10px; font-size: 11px; color: #94a3b8;">This is an automated dispatch from noreply@netpacklogistic.com. Inquiries are handled at info@netpacklogistic.com.</p>
  </div>
</div>
</body>
</html>
"""

def send_enquiry_booking_notification(
    enquiry,
    background_tasks: Optional[BackgroundTasks] = None
):
    """
    Sends booking confirmation email to sender AND automatically sends
    a copy to the receiver if receiverEmail is provided, plus notifies operations at info@netpacklogistic.com.
    """
    tracking_no = getattr(enquiry, "trackingNumber", "")
    sender_email = (getattr(enquiry, "senderEmail", "") or "").strip()
    if not sender_email and getattr(enquiry, "customer", None) and getattr(enquiry.customer, "email", None):
        sender_email = str(enquiry.customer.email).strip()
    receiver_email = (getattr(enquiry, "receiverEmail", "") or "").strip()

    frontend_base = getattr(config, "FRONTEND_URL", "http://localhost:8000") or "http://localhost:8000"
    tracking_url = f"{frontend_base.rstrip('/')}/#track?q={tracking_no}"

    subject = f"[NetPack Logistic] Consignment - AWB #{tracking_no}"

    # 1. Send confirmation to Sender (if email exists)
    if sender_email and "@" in sender_email:
        html = build_booking_html(enquiry, is_receiver_copy=False, tracking_url=tracking_url)
        send_email(
            to_emails=sender_email,
            subject=subject,
            html_content=html,
            background_tasks=background_tasks
        )
        logger.info(f"[EmailService] Dispatched consignment booking to sender: {sender_email}")

    # 2. Also send receiver copy if receiverEmail exists
    if receiver_email and "@" in receiver_email and receiver_email.lower() != sender_email.lower():
        receiver_html = build_booking_html(enquiry, is_receiver_copy=True, tracking_url=tracking_url)
        send_email(
            to_emails=receiver_email,
            subject=subject,
            html_content=receiver_html,
            background_tasks=background_tasks
        )
        logger.info(f"[EmailService] Dispatched consignment notification to receiver: {receiver_email}")

    # 3. Always alert NetPack Operations
    try:
        ops_email = getattr(config, "INFO_EMAIL", "info@netpacklogistic.com")
        ops_subject = f"[New Consignment Booking] AWB #{tracking_no} - {getattr(enquiry, 'senderName', 'Customer')}"
        ops_html = build_booking_html(enquiry, is_receiver_copy=False, tracking_url=tracking_url)
        send_email(
            to_emails=ops_email,
            subject=ops_subject,
            html_content=ops_html,
            background_tasks=background_tasks
        )
        logger.info(f"[EmailService] Dispatched booking notification to NetPack operations: {ops_email}")
    except Exception as ops_err:
        logger.warning(f"[EmailService] Could not send operations booking alert: {ops_err}")


def build_delivery_html(item, tracking_url: str = "") -> str:
    """Builds professional delivery confirmation email template."""
    tracking_no = getattr(item, "trackingNumber", "") or getattr(item, "hawbno", "") or "AWB"
    sender_name = getattr(item, "senderName", "Valued Shipper")
    receiver_name = getattr(item, "receiverName", "Consignee")
    dest_country = getattr(item, "receiverCountry", "") or ""
    dest_loc = getattr(item, "receiverCity", "") or getattr(item, "destinationLocation", "") or dest_country or "Destination"
    delivered_time = datetime.utcnow().strftime("%B %d, %Y at %I:%M %p UTC")

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>NetPack Logistic - Consignment Delivered</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f4f5f7; margin: 0; padding: 0; color: #1e293b; }}
  .container {{ max-width: 600px; margin: 24px auto; background: #ffffff; border-radius: 12px; overflow: hidden; box-shadow: 0 4px 16px rgba(0,0,0,0.06); border: 1px solid #e2e8f0; }}
  .header {{ background: linear-gradient(135deg, #064e3b 0%, #047857 100%); padding: 28px 24px; text-align: center; color: #ffffff; }}
  .header h1 {{ margin: 0; font-size: 24px; font-weight: 800; letter-spacing: -0.5px; }}
  .badge {{ display: inline-block; background: #10b981; color: #ffffff; font-size: 11px; font-weight: 700; padding: 4px 12px; border-radius: 20px; letter-spacing: 0.5px; margin-top: 8px; text-transform: uppercase; }}
  .content {{ padding: 28px 24px; }}
  .greeting {{ font-size: 16px; font-weight: 600; color: #0f172a; margin-bottom: 8px; }}
  .lead {{ font-size: 14px; line-height: 1.6; color: #475569; margin-bottom: 24px; }}
  .delivered-box {{ background: #ecfdf5; border: 1px solid #a7f3d0; border-radius: 8px; padding: 18px; text-align: center; margin-bottom: 24px; }}
  .delivered-label {{ font-size: 11px; font-weight: 700; text-transform: uppercase; color: #047857; letter-spacing: 1px; }}
  .tracking-number {{ font-family: monospace, Courier, monospace; font-size: 22px; font-weight: 800; color: #065f46; letter-spacing: 2px; margin: 6px 0; }}
  .table-box {{ width: 100%; border-collapse: collapse; margin-bottom: 24px; font-size: 13px; }}
  .table-box td {{ padding: 10px 12px; border-bottom: 1px solid #f1f5f9; }}
  .table-box td.label {{ font-weight: 600; color: #64748b; width: 35%; }}
  .table-box td.val {{ color: #0f172a; font-weight: 500; }}
  .btn-track {{ display: block; width: fit-content; margin: 24px auto 12px auto; background: #059669; color: #ffffff !important; text-decoration: none; padding: 12px 28px; border-radius: 8px; font-weight: 700; font-size: 14px; text-align: center; box-shadow: 0 4px 10px rgba(5, 150, 105, 0.25); }}
  .footer {{ background: #f8fafc; padding: 20px 24px; text-align: center; font-size: 12px; color: #94a3b8; border-top: 1px solid #e2e8f0; }}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <h1>NETPACK LOGISTIC</h1>
    <div class="badge">Shipment Delivered &#10004;</div>
  </div>

  <div class="content">
    <div class="greeting">Hello {sender_name},</div>
    <p class="lead">Great news! Your consignment has been safely and successfully delivered to its destination.</p>

    <div class="delivered-box">
      <div class="delivered-label">Status: Delivered</div>
      <div class="tracking-number">{tracking_no}</div>
      <div style="font-size: 12px; color: #047857; font-weight: 600;">Completed on {delivered_time}</div>
    </div>

    <table class="table-box">
      <tr>
        <td class="label">Delivered To</td>
        <td class="val"><strong>{receiver_name}</strong></td>
      </tr>
      <tr>
        <td class="label">Destination</td>
        <td class="val">{dest_loc}</td>
      </tr>
    </table>

    <a href="{tracking_url}" class="btn-track" target="_blank">View Delivery Summary</a>
  </div>

  <div class="footer">
    <p><strong>NetPack Logistic</strong></p>
    <p>Cargo & Courier Services Worldwide | Kathmandu, Nepal</p>
    <p>Hotline: +977 15339942 | Email: <a href="mailto:info@netpacklogistic.com" style="color: #059669;">info@netpacklogistic.com</a></p>
    <p style="margin-top: 10px; font-size: 11px; color: #94a3b8;">This is an automated dispatch from noreply@netpacklogistic.com. Inquiries are handled at info@netpacklogistic.com.</p>
  </div>
</div>
</body>
</html>"""


def send_shipment_delivery_notification(
    item,
    background_tasks: Optional[BackgroundTasks] = None
):
    """
    Sends shipment delivery notification email to sender and receiver when status changes to DELIVERED.
    """
    enquiry = getattr(item, "enquiry", None) or item
    tracking_no = getattr(item, "trackingNumber", "") or getattr(item, "hawbno", "") or getattr(enquiry, "trackingNumber", "")
    sender_email = (getattr(item, "senderEmail", None) or getattr(enquiry, "senderEmail", "") or "").strip()
    receiver_email = (getattr(item, "receiverEmail", None) or getattr(enquiry, "receiverEmail", "") or "").strip()

    frontend_base = getattr(config, "FRONTEND_URL", "http://localhost:8000") or "http://localhost:8000"
    tracking_url = f"{frontend_base.rstrip('/')}/#track?q={tracking_no}"

    subject = f"[NetPack Logistic] Shipment Delivered Successfully - AWB #{tracking_no}"
    html = build_delivery_html(enquiry, tracking_url=tracking_url)

    # Send delivery notification to Sender
    if sender_email and "@" in sender_email:
        send_email(
            to_emails=sender_email,
            subject=subject,
            html_content=html,
            background_tasks=background_tasks
        )
        logger.info(f"[EmailService] Dispatched delivery email to sender: {sender_email}")

    # Also send delivery notification to Receiver if different
    if receiver_email and "@" in receiver_email and receiver_email.lower() != sender_email.lower():
        send_email(
            to_emails=receiver_email,
            subject=subject,
            html_content=html,
            background_tasks=background_tasks
        )
        logger.info(f"[EmailService] Dispatched delivery email to receiver: {receiver_email}")


# ─── Out For Delivery Notification ──────────────────────────────────────────

def build_out_for_delivery_html(item, tracking_url: str = "") -> str:
    """Builds professional Out For Delivery email template."""
    enquiry = getattr(item, "enquiry", None) or item
    tracking_no = getattr(item, "trackingNumber", "") or getattr(item, "hawbno", "") or getattr(enquiry, "trackingNumber", "AWB")
    sender_name = getattr(item, "senderName", None) or getattr(enquiry, "senderName", "Valued Customer") or "Shipper"
    receiver_name = getattr(item, "receiverName", None) or getattr(enquiry, "receiverName", "Consignee") or "Consignee"
    dest_country = getattr(item, "receiverCountry", None) or getattr(enquiry, "receiverCountry", "") or ""
    dest_loc = getattr(item, "receiverCity", None) or getattr(enquiry, "receiverCity", None) or getattr(enquiry, "destinationLocation", None) or dest_country or "Destination"
    out_for_delivery_time = datetime.utcnow().strftime("%B %d, %Y at %I:%M %p UTC")

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>NetPack Logistic - Shipment Out for Delivery</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f4f5f7; margin: 0; padding: 0; color: #1e293b; }}
  .container {{ max-width: 600px; margin: 24px auto; background: #ffffff; border-radius: 12px; overflow: hidden; box-shadow: 0 4px 16px rgba(0,0,0,0.06); border: 1px solid #e2e8f0; }}
  .header {{ background: linear-gradient(135deg, #c2410c 0%, #ea580c 100%); padding: 28px 24px; text-align: center; color: #ffffff; }}
  .header h1 {{ margin: 0; font-size: 24px; font-weight: 800; letter-spacing: -0.5px; }}
  .badge {{ display: inline-block; background: #ffedd5; color: #9a3412; font-size: 11px; font-weight: 700; padding: 4px 12px; border-radius: 20px; letter-spacing: 0.5px; margin-top: 8px; text-transform: uppercase; }}
  .content {{ padding: 28px 24px; }}
  .greeting {{ font-size: 16px; font-weight: 600; color: #0f172a; margin-bottom: 8px; }}
  .lead {{ font-size: 14px; line-height: 1.6; color: #475569; margin-bottom: 24px; }}
  .ofd-box {{ background: #fff7ed; border: 1px solid #fdba74; border-radius: 8px; padding: 18px; text-align: center; margin-bottom: 24px; }}
  .ofd-label {{ font-size: 11px; font-weight: 700; text-transform: uppercase; color: #c2410c; letter-spacing: 1px; }}
  .tracking-number {{ font-family: monospace, Courier, monospace; font-size: 22px; font-weight: 800; color: #9a3412; letter-spacing: 2px; margin: 6px 0; }}
  .table-box {{ width: 100%; border-collapse: collapse; margin-bottom: 24px; font-size: 13px; }}
  .table-box td {{ padding: 10px 12px; border-bottom: 1px solid #f1f5f9; }}
  .table-box td.label {{ font-weight: 600; color: #64748b; width: 35%; }}
  .table-box td.val {{ color: #0f172a; font-weight: 500; }}
  .btn-track {{ display: block; width: fit-content; margin: 24px auto 12px auto; background: #ea580c; color: #ffffff !important; text-decoration: none; padding: 12px 28px; border-radius: 8px; font-weight: 700; font-size: 14px; text-align: center; box-shadow: 0 4px 10px rgba(234, 88, 12, 0.25); }}
  .footer {{ background: #f8fafc; padding: 20px 24px; text-align: center; font-size: 12px; color: #94a3b8; border-top: 1px solid #e2e8f0; }}
</style>
</head>
<body>
<div class="container">
  <div class="header">
    <h1>NETPACK LOGISTIC</h1>
    <div class="badge">Out for Delivery &#128666;</div>
  </div>

  <div class="content">
    <div class="greeting">Hello {sender_name},</div>
    <p class="lead">Your consignment is now out for delivery with our local courier driver and is scheduled for delivery !</p>

    <div class="ofd-box">
      <div class="ofd-label">Status: Out for Delivery</div>
      <div class="tracking-number">{tracking_no}</div>
      <div style="font-size: 12px; color: #c2410c; font-weight: 600;">Dispatched on {out_for_delivery_time}</div>
    </div>

    <table class="table-box">
      <tr>
        <td class="label">Recipient (Consignee)</td>
        <td class="val"><strong>{receiver_name}</strong></td>
      </tr>
      <tr>
        <td class="label">Destination Address</td>
        <td class="val">{dest_loc}</td>
      </tr>
      <tr>
        <td class="label">Dispatch Timestamp</td>
        <td class="val">{out_for_delivery_time}</td>
      </tr>
    </table>

    <a href="{tracking_url}" class="btn-track" target="_blank">Track Shipment</a>
  </div>

  <div class="footer">
    <p><strong>NetPack Logistic</strong></p>
    <p>Cargo & Courier Services Worldwide | Kathmandu, Nepal</p>
    <p>Hotline: +977 15339942 | Email: <a href="mailto:info@netpacklogistic.com" style="color: #ea580c;">info@netpacklogistic.com</a></p>
    <p style="margin-top: 10px; font-size: 11px; color: #94a3b8;">This is an automated dispatch from noreply@netpacklogistic.com. Inquiries are handled at info@netpacklogistic.com.</p>
  </div>
</div>
</body>
</html>"""


def send_shipment_out_for_delivery_notification(
    item,
    background_tasks: Optional[BackgroundTasks] = None
):
    """
    Sends Out For Delivery notification email to sender and receiver when status changes to OUT_FOR_DELIVERY.
    """
    enquiry = getattr(item, "enquiry", None) or item
    tracking_no = getattr(item, "trackingNumber", "") or getattr(item, "hawbno", "") or getattr(enquiry, "trackingNumber", "")
    sender_email = (getattr(item, "senderEmail", None) or getattr(enquiry, "senderEmail", "") or "").strip()
    receiver_email = (getattr(item, "receiverEmail", None) or getattr(enquiry, "receiverEmail", "") or "").strip()

    frontend_base = getattr(config, "FRONTEND_URL", "http://localhost:8000") or "http://localhost:8000"
    tracking_url = f"{frontend_base.rstrip('/')}/#track?q={tracking_no}"

    subject = f"[NetPack Logistic] Your Shipment is Out for Delivery 🚚 - AWB #{tracking_no}"
    html = build_out_for_delivery_html(item, tracking_url=tracking_url)

    # 1. Send Out For Delivery notification to Sender
    if sender_email and "@" in sender_email:
        send_email(
            to_emails=sender_email,
            subject=subject,
            html_content=html,
            background_tasks=background_tasks
        )
        logger.info(f"[EmailService] Dispatched Out For Delivery email to sender: {sender_email}")

    # 2. Also send Out For Delivery notification to Receiver if different
    if receiver_email and "@" in receiver_email and receiver_email.lower() != sender_email.lower():
        send_email(
            to_emails=receiver_email,
            subject=subject,
            html_content=html,
            background_tasks=background_tasks
        )
        logger.info(f"[EmailService] Dispatched Out For Delivery email to receiver: {receiver_email}")


def test_smtp_connection(target_email: str) -> dict:

    """Diagnostic tool to verify SMTP server handshake and credentials."""
    subject = "[NetPack Logistic] SMTP Integration Diagnostic Ping"
    html = f"""
    <div style="font-family: sans-serif; padding: 20px; border: 1px solid #22c55e; border-radius: 8px; max-width: 500px;">
      <h2 style="color: #16a34a; margin-top: 0;">&#10004; NetPack SMTP Test Successful</h2>
      <p>Congratulations! Your SMTP credentials configured on NetPack Logistic backend are active and operational.</p>
      <p><strong>Host:</strong> {config.SMTP_HOST}:{config.SMTP_PORT}</p>
      <p><strong>Authenticated User:</strong> {config.SMTP_USER}</p>
      <p><strong>Sender (From):</strong> {config.SMTP_FROM_EMAIL or config.SMTP_USER}</p>
      <p><strong>Reply-To:</strong> {getattr(config, 'SMTP_REPLY_TO', 'info@netpacklogistic.com')}</p>
      <p><strong>Recipient (Target):</strong> {target_email}</p>
    </div>
    """
    return send_email_sync(target_email, subject, html)


def build_user_welcome_html(
    full_name: str,
    email: str,
    role_name: str,
    password: Optional[str] = None,
    login_url: str = ""
) -> str:
    """Branded responsive email for newly created accounts and signups."""
    pw_block = ""
    if password:
        pw_block = f"""
        <div style="background-color: #f1f5f9; border-left: 4px solid #0284c7; padding: 14px 18px; margin: 20px 0; border-radius: 4px;">
          <p style="margin: 0 0 6px 0; font-size: 13px; font-weight: 600; color: #334155; text-transform: uppercase; letter-spacing: 0.5px;">Your Login Credentials</p>
          <p style="margin: 0 0 4px 0; font-size: 14px; color: #0f172a;"><strong>Email:</strong> {email}</p>
          <p style="margin: 0; font-size: 14px; color: #0f172a;"><strong>Temporary Password:</strong> <code style="background: #e2e8f0; padding: 2px 6px; border-radius: 4px; font-size: 15px; font-weight: bold; color: #0f172a;">{password}</code></p>
        </div>
        <p style="font-size: 13px; color: #64748b; margin-top: -10px;">For security, we recommend changing your password after your first login.</p>
        """

    portal_name = "Rider Mobile PWA" if role_name.upper() == "PICKUP" else "Staff & Operations Portal"

    return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="margin: 0; padding: 20px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f8fafc; color: #1e293b;">
<div style="max-width: 580px; margin: 0 auto; background: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; overflow: hidden; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05);">
  <div style="background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); padding: 24px 30px; text-align: left;">
    <h1 style="color: #ffffff; margin: 0; font-size: 20px; letter-spacing: -0.5px;">NetPack Logistic</h1>
    <p style="color: #94a3b8; margin: 4px 0 0 0; font-size: 13px;">Enterprise Freight & Logistic Management</p>
  </div>
  <div style="padding: 28px 30px;">
    <h2 style="color: #0f172a; margin-top: 0; font-size: 18px;">Welcome to NetPack, {full_name}!</h2>
    <p style="font-size: 14px; line-height: 1.6; color: #475569;">
      Your account has been successfully created. You can now access your NetPack account to manage shipments, bookings, and cargo operations.
    </p>
    {pw_block}
  </div>
  <div style="background: #f8fafc; border-top: 1px solid #e2e8f0; padding: 16px 30px; font-size: 12px; color: #64748b; text-align: center;">
    <p style="margin: 0;">NetPack Logistic Cargo Terminal, Kathmandu, Nepal</p>
    <p style="margin: 4px 0 0 0;">Need help? Email <a href="mailto:info@netpacklogistic.com" style="color: #0284c7;">info@netpacklogistic.com</a></p>
    <p style="margin: 6px 0 0 0; font-size: 11px; color: #94a3b8;">Automated account notification sent from noreply@netpacklogistic.com</p>
  </div>
</div>
</body>
</html>"""


def send_user_welcome_email(
    to_email: str,
    full_name: str,
    role_name: str = "STAFF",
    password: Optional[str] = None,
    background_tasks: Optional[BackgroundTasks] = None
):
    """Dispatches welcome & credentials email to newly registered or admin-created user."""
    frontend_base = getattr(config, "FRONTEND_URL", "http://localhost:8000") or "http://localhost:8000"
    if role_name.upper() == "PICKUP":
        login_url = f"{frontend_base.rstrip('/')}/pickup-pwa"
    elif role_name.upper() == "CUSTOMER":
        # Customer web app (/pwa) retired: customers use the App Store / Play Store apps
        login_url = f"{frontend_base.rstrip('/')}/"
    else:
        login_url = f"{frontend_base.rstrip('/')}/sign-in"

    subject = f"[NetPack Logistic] Welcome to NetPack — Your Account Details"
    html = build_user_welcome_html(
        full_name=full_name,
        email=to_email,
        role_name=role_name,
        password=password,
        login_url=login_url
    )
    send_email(
        to_emails=to_email,
        subject=subject,
        html_content=html,
        background_tasks=background_tasks
    )
    logger.info(f"[EmailService] Dispatched welcome email to: {to_email}")


def build_forgot_password_html(full_name: str, reset_code: str, reset_url: str = "") -> str:
    """Password reset instructions and verification code email."""
    return f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8"></head>
<body style="margin: 0; padding: 20px; font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif; background-color: #f8fafc; color: #1e293b;">
<div style="max-width: 540px; margin: 0 auto; background: #ffffff; border: 1px solid #e2e8f0; border-radius: 10px; overflow: hidden; box-shadow: 0 4px 6px -1px rgba(0,0,0,0.05);">
  <div style="background: linear-gradient(135deg, #0f172a 0%, #1e293b 100%); padding: 22px 28px;">
    <h1 style="color: #ffffff; margin: 0; font-size: 19px;">NetPack Logistic</h1>
    <p style="color: #94a3b8; margin: 3px 0 0 0; font-size: 12px;">Security & Account Recovery</p>
  </div>
  <div style="padding: 26px 28px;">
    <h2 style="color: #0f172a; margin-top: 0; font-size: 17px;">Password Reset Request</h2>
    <p style="font-size: 14px; line-height: 1.6; color: #475569;">
      Hello {full_name}, we received a request to reset your password for your NetPack Logistic account.
    </p>
    <div style="background: #f1f5f9; border: 1px dashed #cbd5e1; border-radius: 8px; padding: 16px; margin: 20px 0; text-align: center;">
      <p style="margin: 0 0 6px 0; font-size: 12px; font-weight: 600; color: #64748b; text-transform: uppercase;">Your Security Verification Code</p>
      <p style="margin: 0; font-size: 28px; font-weight: 800; letter-spacing: 4px; color: #0284c7;">{reset_code}</p>
    </div>
    <p style="font-size: 13px; color: #64748b; line-height: 1.5;">
      This verification code is valid for <strong>15 minutes</strong>. If you did not request this code, you can safely ignore this email — your account remains secure.
    </p>
    <div style="margin: 24px 0 16px 0; text-align: center;">
      <a href="{reset_url}" style="background-color: #0284c7; color: #ffffff; text-decoration: none; padding: 11px 24px; border-radius: 6px; font-weight: 600; font-size: 14px; display: inline-block;">Reset Password &rarr;</a>
    </div>
  </div>
  <div style="background: #f8fafc; border-top: 1px solid #e2e8f0; padding: 14px 28px; font-size: 12px; color: #64748b; text-align: center;">
    <p style="margin: 0;">NetPack Logistic Security Team &bull; info@netpacklogistic.com</p>
    <p style="margin: 4px 0 0 0; font-size: 11px; color: #94a3b8;">Automated security notification sent from noreply@netpacklogistic.com</p>
  </div>
</div>
</body>
</html>"""


def send_forgot_password_email(
    to_email: str,
    full_name: str,
    reset_code: str,
    background_tasks: Optional[BackgroundTasks] = None
):
    """Dispatches password reset verification email."""
    frontend_base = getattr(config, "FRONTEND_URL", "http://localhost:8000") or "http://localhost:8000"
    reset_url = f"{frontend_base.rstrip('/')}/otp?email={to_email}"
    subject = f"[NetPack Logistic] Password Reset Verification Code: {reset_code}"
    html = build_forgot_password_html(full_name=full_name, reset_code=reset_code, reset_url=reset_url)
    send_email(
        to_emails=to_email,
        subject=subject,
        html_content=html,
        background_tasks=background_tasks
    )
    logger.info(f"[EmailService] Dispatched password reset email to: {to_email}")

