"""
Web Push for the rider PWA.

Replaces the APK's native background service (which polled /live-alerts every
15 s even when the app was closed): the server now pushes a notification to
every subscribed rider device the moment a new pickup enquiry is committed.

- Keys: VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY (see scripts/generate_vapid_keys.py).
  Without them push is disabled and everything else keeps working.
- Trigger: a SQLAlchemy after_commit hook, so every code path that creates an
  Enquiry (admin panel, customer portal, website) is covered.
"""
import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

import config

log = logging.getLogger("netpack.push")
_last_errors: List[str] = []  # reasons from the latest send, shown by the test button

RIDER_ROLES = ("PICKUP", "ADMIN", "OPERATION")
ALERT_STATUSES = ("ENQUIRY_GENERATED", "PENDING", "ASSIGNED_FOR_PICKUP")
RIDER_APP_URL = "/pickup-pwa"
_SESSION_KEY = "_netpack_new_enquiry_ids"
# More new enquiries than this in one commit (bulk import) => one summary push
_MAX_INDIVIDUAL_ALERTS = 5


def is_enabled() -> bool:
    return bool(config.VAPID_PUBLIC_KEY and config.VAPID_PRIVATE_KEY)


def setup_problem() -> Optional[str]:
    """Plain-language reason push can't be sent from this server, or None if it can."""
    if not is_enabled():
        return "Push keys (VAPID_PUBLIC_KEY / VAPID_PRIVATE_KEY) are not set on the server."
    try:
        import pywebpush  # noqa: F401
    except Exception as e:
        import sys
        return (f"pywebpush is not installed in the Python the backend runs with ({sys.executable}). "
                f"Install it with that Python's pip ('{sys.executable} -m pip install pywebpush') "
                f"and restart the backend. ({type(e).__name__}: {e})")
    return None


def _is_serverless() -> bool:
    return bool(os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"))


# ─── Sending ─────────────────────────────────────────────────────────────────

def _send_one(sub: Dict[str, str], payload_json: str) -> Optional[int]:
    """Returns the push service's HTTP status (201 = delivered), or None on network error."""
    try:
        from pywebpush import webpush, WebPushException
    except Exception as e:
        log.warning("Web push unavailable: %s", e)
        print(f"[Push] cannot send: pywebpush failed to load: {e}")
        return None

    try:
        resp = webpush(
            subscription_info={"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}},
            data=payload_json,
            vapid_private_key=config.VAPID_PRIVATE_KEY,
            vapid_claims={"sub": config.VAPID_SUBJECT},
            ttl=60 * 60,
            headers={"Urgency": "high"},
            timeout=10,
        )
        return getattr(resp, "status_code", 201)
    except WebPushException as e:
        status = e.response.status_code if e.response is not None else None
        body = ""
        try:
            body = (e.response.text or "")[:200] if e.response is not None else ""
        except Exception:
            pass
        log.warning("Web push failed (%s) for %s...: %s", status, sub["endpoint"][:60], e)
        reason = f"HTTP {status} {body}".strip() if status else f"{e}"[:200]
        print(f"[Push] refused by push service: {reason} (device {sub['endpoint'][:40]}...)")
        _last_errors.append(reason)
        return status
    except Exception as e:  # network errors, bad keys
        log.warning("Web push error for %s...: %s", sub["endpoint"][:60], e)
        print(f"[Push] error: {type(e).__name__}: {e}")
        _last_errors.append(f"{type(e).__name__}: {e}")
        return None


def send_to_subscriptions(db, subscriptions: List[Any], payload: Dict[str, Any]) -> Dict[str, int]:
    """Sends one payload to the given PushSubscription rows. Removes expired ones."""
    from models.push_subscription import PushSubscription

    result = {"sent": 0, "failed": 0, "removed": 0}
    if not subscriptions or not is_enabled():
        return result

    payload_json = json.dumps(payload)
    subs = [{"id": s.id, "endpoint": s.endpoint, "p256dh": s.p256dh, "auth": s.auth} for s in subscriptions]
    with ThreadPoolExecutor(max_workers=min(8, len(subs))) as pool:
        statuses = list(pool.map(lambda s: _send_one(s, payload_json), subs))

    now = datetime.utcnow()
    for sub, status in zip(subs, statuses):
        if status is not None and 200 <= status < 300:
            result["sent"] += 1
            db.query(PushSubscription).filter(PushSubscription.id == sub["id"]).update({"lastSuccessAt": now})
        elif status in (404, 410):
            # Subscription expired or the rider revoked permission
            result["removed"] += 1
            db.query(PushSubscription).filter(PushSubscription.id == sub["id"]).delete()
        else:
            result["failed"] += 1
    db.commit()
    return result


def send_to_riders(db, payload: Dict[str, Any], user_ids: Optional[Iterable[int]] = None) -> Dict[str, int]:
    """Sends a payload to every active rider-capable user's devices (or only to user_ids)."""
    from models.push_subscription import PushSubscription
    from models.user import User, Role

    q = (
        db.query(PushSubscription)
        .join(User, PushSubscription.userId == User.id)
        .join(Role, User.roleId == Role.id)
        .filter(User.isActive == True, Role.name.in_(RIDER_ROLES))  # noqa: E712
    )
    if user_ids is not None:
        q = q.filter(PushSubscription.userId.in_(list(user_ids)))
    return send_to_subscriptions(db, q.all(), payload)


# ─── Payloads ────────────────────────────────────────────────────────────────

def build_pickup_payload(pickup: Dict[str, Any], is_test: bool = False) -> Dict[str, Any]:
    address = pickup.get("pickupAddress") or pickup.get("senderAddress") or "Kathmandu"
    commodity = pickup.get("commodity") or "Consignment"
    sender = pickup.get("senderName") or "Customer"
    title = "🚨 New Pickup (Test)" if is_test else f"🚨 New Pickup: {sender}"
    return {
        "type": "new-pickup",
        "title": title,
        "body": f"{address} • {commodity}",
        "tag": f"pickup-{pickup.get('id')}",
        "url": RIDER_APP_URL,
        "pickupId": pickup.get("id"),
        "trackingNumber": pickup.get("trackingNumber"),
        "isTest": is_test,
    }


def notify_new_enquiries(enquiry_ids: List[int]) -> None:
    """Loads freshly created enquiries and pushes an alert for each one to all riders."""
    if not enquiry_ids or not is_enabled():
        return

    from database import SessionLocal
    from models.enquiry import Enquiry
    from routers.pickup import format_pickup_item

    db = SessionLocal()
    try:
        recent = datetime.utcnow() - timedelta(days=1)
        enquiries = (
            db.query(Enquiry)
            .filter(
                Enquiry.id.in_(enquiry_ids),
                Enquiry.status.in_(ALERT_STATUSES),
                ~Enquiry.shipments.any(),
                (Enquiry.createdAt == None) | (Enquiry.createdAt >= recent),  # noqa: E711 - skip old/imported rows
            )
            .order_by(Enquiry.id.asc())
            .all()
        )
        if not enquiries:
            return

        if len(enquiries) > _MAX_INDIVIDUAL_ALERTS:
            payloads = [{
                "type": "new-pickup",
                "title": f"🚨 {len(enquiries)} New Pickups",
                "body": "Open NetPack Rider to see the new pickup requests.",
                "tag": "pickup-batch",
                "url": RIDER_APP_URL,
            }]
        else:
            payloads = [build_pickup_payload(format_pickup_item(e)) for e in enquiries]

        for payload in payloads:
            result = send_to_riders(db, payload)
            log.info("Pickup push %s: %s", payload.get("tag"), result)
            print(f"[Push] {payload.get('tag')}: {result}")
    except Exception as e:
        log.exception("notify_new_enquiries failed: %s", e)
        print(f"[Push] notify_new_enquiries failed: {e}")
    finally:
        db.close()


def _dispatch(enquiry_ids: List[int]) -> None:
    if _is_serverless():
        # Serverless functions freeze once the response is sent: send before returning.
        notify_new_enquiries(enquiry_ids)
        return

    def run():
        # Short delay so follow-up commits (pickup stops, items) are included in the alert text
        time.sleep(2)
        notify_new_enquiries(enquiry_ids)

    threading.Thread(target=run, name="netpack-push", daemon=True).start()


# ─── SQLAlchemy hooks ────────────────────────────────────────────────────────

_hooks_installed = False


def install_enquiry_hooks() -> None:
    """Pushes a rider alert after any commit that inserted Enquiry rows."""
    global _hooks_installed
    if _hooks_installed:
        return
    _hooks_installed = True

    from sqlalchemy import event
    from sqlalchemy.orm import Session
    from models.enquiry import Enquiry

    @event.listens_for(Session, "after_flush")
    def _collect_new_enquiries(session, flush_context):
        for obj in session.new:
            if isinstance(obj, Enquiry) and obj.id is not None:
                session.info.setdefault(_SESSION_KEY, set()).add(obj.id)

    @event.listens_for(Session, "after_commit")
    def _push_new_enquiries(session):
        ids = session.info.pop(_SESSION_KEY, None)
        if ids and is_enabled():
            try:
                _dispatch(sorted(ids))
            except Exception as e:
                print(f"[Push] dispatch failed: {e}")

    @event.listens_for(Session, "after_rollback")
    def _discard_new_enquiries(session):
        session.info.pop(_SESSION_KEY, None)
