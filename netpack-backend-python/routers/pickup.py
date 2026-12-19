import os
import json
import uuid
import math
import mimetypes
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Optional, List, Dict, Any

from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form, Query, Header, Request
from services.rate_limiter import rate_limiter
from pydantic import BaseModel
from sqlalchemy.orm import Session
from sqlalchemy import func, or_

import config
from database import get_db
from models.enquiry import Enquiry, Box, BoxItem, PickupLocationEnquiry
from models.shipment import Shipment, TrackingEvent
from models.uploaded_file import UploadedFile
from models.user import User, Role
from models.customer import Notification
from models.push_subscription import PushSubscription
from services import push_service
from schemas.auth import RiderLoginRequest, TokenValidationRequest
from services.auth_service import (
    verify_password,
    create_access_token,
    decode_token,
    get_requester_identity,
    get_user_enquiry_filter
)


router = APIRouter(prefix="/api/pickups", tags=["Pickups"])

# Ensure uploads directory for pickup proofs exists safely
PICKUP_PROOFS_DIR = config.UPLOADS_DIR / "pickup_proofs"
try:
    PICKUP_PROOFS_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass


def format_pickup_item(e: Enquiry) -> Dict[str, Any]:
    shipment = e.shipments[0] if e.shipments else None
    staff_name = e.pickupStaff.fullName if e.pickupStaff else (e.pickupStaff.email if e.pickupStaff else None)

    # Compile sender address string with all available components
    sender_parts = [
        e.senderAddressLine1,
        e.senderAddressLine2,
        e.senderLocation,
        e.senderCity,
        getattr(e, 'senderState', None),
        e.senderCountry,
        e.senderPostcode or e.senderPostcodeCity
    ]
    cleaned_sender_parts = []
    seen = set()
    for sp in sender_parts:
        if sp and str(sp).strip() and str(sp).strip().lower() not in seen:
            seen.add(str(sp).strip().lower())
            cleaned_sender_parts.append(str(sp).strip())

    sender_address_full = ", ".join(cleaned_sender_parts)

    commodity = None
    if getattr(e, "items", None) and len(e.items) > 0:
        commodity = e.items[0].description
    elif getattr(e, "boxes", None) and len(e.boxes) > 0:
        commodity = e.boxes[0].dimensions

    pickup_address_override = None
    pickup_phone_override = None
    preferred_time = None
    if getattr(e, "pickupLocations", None) and len(e.pickupLocations) > 0:
        for pl in e.pickupLocations:
            if pl.location and pl.location.strip():
                pickup_address_override = pl.location.strip()
            if pl.phoneNumber and pl.phoneNumber.strip():
                pickup_phone_override = pl.phoneNumber.strip()
            if pl.note and pl.note.strip():
                preferred_time = pl.note.strip()
            if pickup_address_override:
                break

    # If specific pickup location not given, fallback to full combined sender address details
    resolved_pickup_address = pickup_address_override or sender_address_full or "Kathmandu, Nepal"

    proof_images = [u.strip() for u in (e.weightProofImageUrl or "").split(",") if u.strip()]

    return {
        "id": e.id,
        "trackingNumber": e.trackingNumber,
        "status": shipment.status if shipment else e.status,
        "customerId": e.customerId,
        "customerName": e.customer.name if e.customer else None,
        "customerPhone": e.customer.phone if e.customer else None,
        "senderName": e.senderName or (e.customer.name if e.customer else "Sender"),
        "senderPhone": e.senderPhone or (e.customer.phone if e.customer else None),
        "senderEmail": e.senderEmail or (e.customer.email if e.customer else None),
        "senderAddress": sender_address_full or "Kathmandu, Nepal",
        "senderAddressLine1": e.senderAddressLine1,
        "senderAddressLine2": e.senderAddressLine2,
        "senderLocation": e.senderLocation,
        "senderCity": e.senderCity or e.senderLocation,
        "senderCountry": e.senderCountry,
        "senderPostcode": e.senderPostcode or e.senderPostcodeCity,
        "pickupAddress": resolved_pickup_address,
        "pickupPhone": pickup_phone_override or e.senderPhone or (e.customer.phone if e.customer else None),
        "preferredTime": preferred_time,
        "commodity": commodity or "General Consignment",
        "pickupRequired": bool(getattr(e, "pickupRequired", True)),
        "receiverName": e.receiverName,
        "receiverPhone": e.receiverTelephone,
        "receiverCountry": e.receiverCountry or (e.country.name if e.country else None),
        "receiverCity": e.receiverCity or e.receiverLocation,
        "receiverAddressLine1": e.receiverAddressLine1,
        "receiverAddressLine2": e.receiverAddressLine2,
        "receiverPostcode": e.receiverPostcode or e.receiverPostcodeCity,
        "receiverEmail": e.receiverEmail,
        "noOfBox": e.noOfBox or (len(e.boxes) if e.boxes else 1),
        "weight": e.weight,
        "volumetricWeight": e.volumetricWeight,
        "chargeableWeight": e.chargeableWeight,
        "weightProofImageUrl": proof_images[0] if proof_images else None,
        "weightProofImages": proof_images,
        "weightProofImageCount": len(proof_images),
        "rawWeightProofImageUrl": e.weightProofImageUrl,
        "pickedUpAt": e.pickedUpAt.isoformat() if e.pickedUpAt else None,
        "pickedUpBy": e.pickedUpBy,
        "pickupStaffName": staff_name,
        "pickupStaffPhone": e.pickupStaff.phoneNumber if e.pickupStaff else None,
        "riderName": staff_name,
        "riderPhone": e.pickupStaff.phoneNumber if e.pickupStaff else None,
        "pickupNotes": e.pickupNotes,
        "createdAt": e.createdAt.isoformat() if e.createdAt else None,
        "updatedAt": e.updatedAt.isoformat() if e.updatedAt else None,
        "hawbNumber": shipment.hawbno if shipment else None,
        "shipmentId": shipment.id if shipment else None,
        "boxes": [
            {
                "id": b.id,
                "trackingNumber": b.trackingNumber,
                "weight": b.weight,
                "length": b.length,
                "breadth": b.breadth,
                "height": b.height,
                "multiplier": b.multiplier or 1.0,
                "quantity": b.quantity or 1,
                "dimensions": b.dimensions or f"{b.length or 0}x{b.breadth or 0}x{b.height or 0}"
            }
            for b in e.boxes
        ],
        "pickupLocations": [
            {
                "id": pl.id,
                "location": pl.location,
                "phoneNumber": pl.phoneNumber,
                "note": pl.note,
                "isPickedUp": bool(getattr(pl, "isPickedUp", False)),
                "pickedUpAt": pl.pickedUpAt.isoformat() if getattr(pl, "pickedUpAt", None) else None
            }
            for pl in e.pickupLocations
        ]
    }


def _require_login(authorization: Optional[str], db: Session):
    """
    Every pickup endpoint needs a valid login. Staff and riders see all pickups;
    courier (USER) and customer accounts are scoped to their own via
    get_user_enquiry_filter, applied by each endpoint.
    """
    requester = get_requester_identity(authorization, db)
    if not requester.is_authenticated:
        raise HTTPException(status_code=401, detail="Login required")
    return requester


class StopStatusUpdate(BaseModel):
    isPickedUp: bool = True
    note: Optional[str] = None


class PickupStatusUpdate(BaseModel):
    status: str
    riderName: Optional[str] = None
    riderPhone: Optional[str] = None
    riderId: Optional[int] = None
    riderNotes: Optional[str] = None


class BatchPickupStatusUpdate(BaseModel):
    ids: Optional[List[int]] = None
    pickupIds: Optional[List[int]] = None
    status: str = "PICKED_UP"
    riderNotes: Optional[str] = None


@router.post("/auth/login")
def rider_login(payload: RiderLoginRequest, request: Request, db: Session = Depends(get_db)):
    rate_limiter.check(request, category="rider_login", max_requests=5, window_seconds=60)
    ident = payload.identifier.strip()
    if not ident or not payload.password:
        raise HTTPException(status_code=400, detail="Rider ID/Email and password are required")

    # Match by email (case-insensitive), username (case-insensitive), or exact phone
    user = db.query(User).filter(
        (User.email.ilike(ident)) |
        (User.username.ilike(ident)) |
        (User.phoneNumber == ident)
    ).first()

    if not user or not verify_password(payload.password, user.password):
        raise HTTPException(status_code=401, detail="Invalid Rider ID/Email or password")

    if not user.isActive:
        raise HTTPException(status_code=403, detail="Rider account is deactivated. Please contact NetPack Logistic dispatch.")

    role_name = (user.role.name if user.role else "").upper()
    if role_name not in ["PICKUP", "ADMIN", "OPERATION"]:
        raise HTTPException(
            status_code=403,
            detail=f"Access denied: Account role ({role_name or 'NONE'}) does not have Pickup Rider privileges."
        )

    token_data = {
        "userId": user.id,
        "email": user.email,
        "fullName": user.fullName,
        "username": user.username,
        "role": role_name,
        "roleId": user.roleId,
        "type": "rider"
    }
    token = create_access_token(token_data, is_admin=True)

    return {
        "message": "Rider login successful",
        "token": token,
        "rider": {
            "id": user.id,
            "name": user.fullName or user.username or user.email.split("@")[0],
            "email": user.email,
            "username": user.username,
            "phone": user.phoneNumber,
            "role": role_name
        }
    }


@router.post("/auth/validate-token")
def validate_rider_token(payload: TokenValidationRequest, db: Session = Depends(get_db)):
    token = payload.token
    if not token:
        return {"valid": False, "message": "No token provided"}

    decoded = decode_token(token, is_admin=True)
    if not decoded:
        return {"valid": False, "message": "Session expired or invalid"}

    user_id = decoded.get("userId") or decoded.get("id")
    user = db.query(User).filter(User.id == user_id).first() if user_id else None
    if not user or not user.isActive:
        return {"valid": False, "message": "User not found or deactivated"}

    role_name = (user.role.name if user.role else "").upper()
    return {
        "valid": True,
        "rider": {
            "id": user.id,
            "name": user.fullName or user.username or user.email.split("@")[0],
            "email": user.email,
            "username": user.username,
            "phone": user.phoneNumber,
            "role": role_name
        }
    }


@router.get("/live-alerts")
def get_live_alerts(
    since_id: Optional[int] = Query(None),
    since_time: Optional[str] = Query(None),
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """
    Real-time pickup alerts polling endpoint for the Rider PWA.
    Returns newly created/pending pickups matching criteria.
    """
    requester = _require_login(authorization, db)
    query = db.query(Enquiry).filter(
        Enquiry.status.in_(["ENQUIRY_GENERATED", "PENDING", "ASSIGNED_FOR_PICKUP"]),
        ~Enquiry.shipments.any()
    )
    if requester.is_user_or_customer:
        query = query.filter(get_user_enquiry_filter(requester))

    if since_id is not None:
        query = query.filter(Enquiry.id > since_id)
    elif since_time:
        try:
            dt = datetime.fromisoformat(since_time.replace("Z", "+00:00"))
            query = query.filter(Enquiry.createdAt > dt)
        except Exception:
            pass

    new_pickups = query.order_by(Enquiry.id.desc()).limit(25).all()
    max_id = db.query(func.max(Enquiry.id)).scalar() or 0

    return {
        "latestId": max_id,
        "serverTime": datetime.utcnow().isoformat(),
        "hasNew": len(new_pickups) > 0,
        "count": len(new_pickups),
        "newPickups": [format_pickup_item(e) for e in new_pickups]
    }


@router.post("/test-alert")
def trigger_test_alert(db: Session = Depends(get_db)):
    """
    Triggers a simulated test pickup alert so riders can verify push notifications,
    vibration, and the audio chime on their device.
    """
    import random
    sample_locations = [
        ("Thamel Marg, Kathmandu", "+977 9841234567", "Pashmina & Woolen Shawls"),
        ("New Road, Kathmandu", "+977 9801987654", "Handicrafts & Wooden Carvings"),
        ("Boudha Stupa Gate, Kathmandu", "+977 9812345678", "Tibetan Incense & Himalayan Tea"),
        ("Patan Durbar Area, Lalitpur", "+977 9860112233", "Handmade Silver Jewelry & Statues"),
        ("Lakeside Ward 6, Pokhara", "+977 9856012345", "Himalayan Organic Coffee & Spices"),
    ]
    loc, ph, comm = random.choice(sample_locations)
    fake_id = 999000 + random.randint(100, 999)

    return {
        "isTest": True,
        "message": "Test pickup alert generated successfully",
        "pickup": {
            "id": fake_id,
            "trackingNumber": f"TEST-NP-{random.randint(1000, 9999)}",
            "status": "ENQUIRY_GENERATED",
            "senderName": "Simulated Test Customer",
            "senderPhone": ph,
            "senderAddress": loc,
            "pickupAddress": loc,
            "pickupPhone": ph,
            "senderCity": "Kathmandu",
            "commodity": comm,
            "weight": round(random.uniform(2.5, 18.0), 1),
            "noOfBox": random.randint(1, 4),
            "receiverName": "International Consignee",
            "receiverCountry": "United Kingdom",
            "receiverCity": "London",
            "createdAt": datetime.utcnow().isoformat(),
            "pickupNotes": "Please call 10 minutes before arrival at main gate.",
            "preferredTime": "Immediate Dispatch",
            "pickupRequired": True
        }
    }


# ─── Web Push (rider PWA background alerts) ─────────────────────────────────

class PushKeys(BaseModel):
    p256dh: str
    auth: str


class PushSubscribeRequest(BaseModel):
    endpoint: str
    keys: PushKeys
    userAgent: Optional[str] = None


class PushUnsubscribeRequest(BaseModel):
    endpoint: str


_COLLECTED_STATUSES = ("PICKED_UP", "PACKED", "WT_DIMENSION_VERIFIED", "SHIPMENT_CREATED", "IN_TRANSIT",
                       "ARRIVED_AT_HUB", "CARRIER_SCANNED", "OUT_FOR_DELIVERY", "DELIVERED")
_NOT_STARTED_STATUSES = ("ENQUIRY_GENERATED", "PENDING")


def _rider_name(db: Session, user_id: Optional[int]) -> str:
    u = db.query(User).filter(User.id == user_id).first() if user_id else None
    return (getattr(u, "fullName", None) or getattr(u, "name", None) or "another rider") if u else "another rider"


def _ensure_rider_may_work_on(db: Session, requester, e: Enquiry) -> None:
    """A rider may only work on a pickup whose route nobody else has started.
    Staff (Admin/Operations/CSD) are not limited, so they can reassign or release."""
    if not requester.is_rider or not requester.user_id:
        return
    if e.status == "ASSIGNED_FOR_PICKUP" and e.pickedUpBy and e.pickedUpBy != requester.user_id:
        raise HTTPException(status_code=409, detail=f"This pickup is already in route with {_rider_name(db, e.pickedUpBy)}.")


def _require_rider_user(authorization: Optional[str], db: Session) -> User:
    token = (authorization or "").strip()
    if token.lower().startswith("bearer "):
        token = token.split(" ", 1)[1].strip()
    decoded = decode_token(token, is_admin=True) if token else None
    if not decoded:
        raise HTTPException(status_code=401, detail="Rider login required")
    user_id = decoded.get("userId") or decoded.get("id")
    user = db.query(User).filter(User.id == user_id).first() if user_id else None
    if not user or not user.isActive:
        raise HTTPException(status_code=401, detail="Rider account not found or deactivated")
    role_name = (user.role.name if user.role else "").upper()
    if role_name not in push_service.RIDER_ROLES:
        raise HTTPException(status_code=403, detail="Account does not have Pickup Rider privileges")
    return user


@router.get("/push/config")
def get_push_config():
    """Public VAPID key the rider PWA needs to subscribe. enabled=false when keys are not configured."""
    return {
        "enabled": push_service.is_enabled(),
        "publicKey": config.VAPID_PUBLIC_KEY if push_service.is_enabled() else None,
    }


@router.post("/push/subscribe")
def subscribe_push(
    payload: PushSubscribeRequest,
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """Registers (or re-assigns) this device for background pickup alerts."""
    user = _require_rider_user(authorization, db)
    if not push_service.is_enabled():
        raise HTTPException(status_code=503, detail="Push notifications are not configured on the server")
    endpoint = payload.endpoint.strip()
    if not endpoint.startswith("https://") or len(endpoint) > 1024:
        raise HTTPException(status_code=400, detail="Invalid push subscription endpoint")

    sub = db.query(PushSubscription).filter(PushSubscription.endpoint == endpoint).first()
    if sub:
        sub.userId = user.id
        sub.p256dh = payload.keys.p256dh
        sub.auth = payload.keys.auth
        sub.userAgent = (payload.userAgent or "")[:500] or sub.userAgent
        sub.updatedAt = datetime.utcnow()
    else:
        db.add(PushSubscription(
            userId=user.id,
            endpoint=endpoint,
            p256dh=payload.keys.p256dh,
            auth=payload.keys.auth,
            userAgent=(payload.userAgent or "")[:500] or None,
        ))
    db.commit()
    return {"subscribed": True}


@router.post("/push/unsubscribe")
def unsubscribe_push(
    payload: PushUnsubscribeRequest,
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """Stops background alerts for this device (rider paused alerts or signed out)."""
    user = _require_rider_user(authorization, db)
    deleted = db.query(PushSubscription).filter(
        PushSubscription.endpoint == payload.endpoint.strip(),
        PushSubscription.userId == user.id,
    ).delete()
    db.commit()
    return {"unsubscribed": bool(deleted)}


@router.post("/push/test")
def send_test_push(
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """Sends a test pickup notification to the signed-in rider's own devices."""
    user = _require_rider_user(authorization, db)
    problem = push_service.setup_problem()
    if problem:
        raise HTTPException(status_code=503, detail=problem)
    subs = db.query(PushSubscription).filter(PushSubscription.userId == user.id).all()
    if not subs:
        raise HTTPException(status_code=404, detail="This device is not registered for alerts yet")
    payload = push_service.build_pickup_payload({
        "id": f"test-{int(datetime.utcnow().timestamp())}",
        "senderName": "Test Customer",
        "pickupAddress": "Thamel Marg, Kathmandu",
        "commodity": "Pashmina & Woolen Shawls",
    }, is_test=True)
    push_service._last_errors.clear()
    try:
        result = push_service.send_to_subscriptions(db, subs, payload)
    except Exception as e:
        print(f"[Push] test failed: {type(e).__name__}: {e}")
        raise HTTPException(status_code=500, detail=f"Sending the test failed: {type(e).__name__}: {e}")
    if not result.get("sent"):
        reason = "; ".join(push_service._last_errors[-3:]) or "no reason given"
        if result.get("removed"):
            reason = "this phone's registration expired. Turn alerts off and on again in App & Alerts"
        raise HTTPException(status_code=502, detail=f"The push service did not accept the test alert: {reason}")
    return {"devices": len(subs), **result}


@router.patch("/{id}/status")
def update_pickup_status(
    id: int,
    payload: PickupStatusUpdate,
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """
    Updates pickup status (e.g. ASSIGNED_FOR_PICKUP / IN_ROUTE / PENDING) and logs rider notes.
    """
    requester = _require_login(authorization, db)
    query = db.query(Enquiry).filter(Enquiry.id == id)
    if requester.is_user_or_customer:
        query = query.filter(get_user_enquiry_filter(requester))

    e = query.first()
    if not e:
        raise HTTPException(status_code=404, detail="Pickup task / Enquiry not found")

    is_rider = bool(requester.is_rider and requester.user_id)
    if is_rider:
        # A rider always acts as themself, whatever the app sends
        payload.riderId = requester.user_id
        _ensure_rider_may_work_on(db, requester, e)

    if payload.status == "ASSIGNED_FOR_PICKUP" and is_rider:
        if (e.shipments and len(e.shipments) > 0) or (e.status or "").upper() in _COLLECTED_STATUSES:
            raise HTTPException(status_code=409, detail="This pickup has already been collected.")
        # Claim it in ONE database step, so if two riders press Start Route at the
        # same moment only one of them gets it
        claimed = db.query(Enquiry).filter(
            Enquiry.id == e.id,
            or_(Enquiry.status != "ASSIGNED_FOR_PICKUP", Enquiry.pickedUpBy.is_(None), Enquiry.pickedUpBy == requester.user_id),
        ).update({"status": "ASSIGNED_FOR_PICKUP", "pickedUpBy": requester.user_id}, synchronize_session=False)
        db.flush()
        db.refresh(e)
        if not claimed:
            db.rollback()
            raise HTTPException(status_code=409, detail=f"This pickup is already in route with {_rider_name(db, e.pickedUpBy)}.")

    released = payload.status in _NOT_STARTED_STATUSES
    e.status = payload.status
    now = datetime.utcnow()
    if payload.status == "ASSIGNED_FOR_PICKUP":
        if e.customerId:
            r_name = payload.riderName or "Rider"
            r_id = payload.riderId or e.pickedUpBy or "4"
            db.add(Notification(
                title="Pickup Rider Assigned 🛵",
                body=f"[{r_id}]:{r_name} accepted the pickup and is heading to customer location.",
                customerId=e.customerId,
                scope="SPECIFIC_CUSTOMER",
                isRead=False
            ))

    if payload.status == "PICKED_UP":
        if not e.pickedUpAt:
            e.pickedUpAt = now
        # Also notify customer in-app
        if e.customerId:
            db.add(Notification(
                title="Cargo Picked Up",
                body=f"Your package {e.trackingNumber} has been marked as picked up.",
                customerId=e.customerId,
                scope="SPECIFIC_CUSTOMER",
                isRead=False
            ))
        # Update any linked shipment
        if e.shipments:
            for s in e.shipments:
                s.status = "PICKED_UP"
                db.add(TrackingEvent(
                    shipmentId=s.id,
                    status="PICKED_UP",
                    location="Kathmandu Hub",
                    description=f"Consignment marked as picked up by {payload.riderName or 'Staff'}",
                    timestamp=now
                ))

    actor_user_id = requester.user.id if (requester.user and requester.user.id) else None
    if released:
        e.pickedUpBy = None  # back to Pending: free for any rider
    elif payload.riderId:
        e.pickedUpBy = payload.riderId
    elif actor_user_id:
        e.pickedUpBy = actor_user_id

    # If rider phone is provided and pickedUpBy is set, ensure rider phone is updated in DB
    if payload.riderPhone and e.pickedUpBy:
        r_user = db.query(User).filter(User.id == e.pickedUpBy).first()
        if r_user and (not r_user.phoneNumber or payload.riderPhone != r_user.phoneNumber):
            r_user.phoneNumber = payload.riderPhone

    if payload.riderNotes:
        clean_msg = payload.riderNotes.strip()
        if clean_msg.startswith("["):
            tag = clean_msg
        else:
            tag = f"[{payload.riderId or 'Rider'}]:{payload.riderName or 'Staff'} {clean_msg}"
        e.pickupNotes = tag

    try:
        db.commit()
        db.refresh(e)
    except Exception as err:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to update pickup status: {str(err)}")

    return {
        "message": f"Pickup status updated to {payload.status}",
        "pickup": format_pickup_item(e)
    }


@router.patch("/{id}/stops/{stop_id}/status")
def update_stop_status(
    id: int,
    stop_id: int,
    payload: StopStatusUpdate,
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """
    Rider / Operator marks a specific pickup stop / location as collected or pending.
    If all stops are collected, marks the overall pickup enquiry as PICKED_UP automatically.
    """
    requester = _require_login(authorization, db)
    query = db.query(Enquiry).filter(Enquiry.id == id)
    if requester.is_user_or_customer:
        query = query.filter(get_user_enquiry_filter(requester))
    e = query.first()
    if not e:
        raise HTTPException(status_code=404, detail="Pickup not found")
    _ensure_rider_may_work_on(db, requester, e)

    from models.enquiry import PickupLocationEnquiry
    stop = db.query(PickupLocationEnquiry).filter(
        PickupLocationEnquiry.id == stop_id,
        PickupLocationEnquiry.enquiryId == id
    ).first()
    if not stop:
        raise HTTPException(status_code=404, detail="Pickup stop not found")

    stop.isPickedUp = payload.isPickedUp
    stop.pickedUpAt = datetime.utcnow() if payload.isPickedUp else None
    if payload.note:
        stop.note = payload.note

    # Check if all stops are now picked up
    all_stops = db.query(PickupLocationEnquiry).filter(PickupLocationEnquiry.enquiryId == id).all()
    if all_stops and all(s.isPickedUp for s in all_stops):
        if e.status not in ("PICKED_UP", "PACKED", "WT_DIMENSION_VERIFIED"):
            e.status = "PICKED_UP"
            e.pickedUpAt = datetime.utcnow()
            e.pickedUpBy = requester.user_id if requester else None

    db.commit()
    db.refresh(stop)
    db.refresh(e)

    return {
        "message": f"Stop #{stop_id} status updated to {'Collected' if stop.isPickedUp else 'Pending'}",
        "stop": {
            "id": stop.id,
            "location": stop.location,
            "phoneNumber": stop.phoneNumber,
            "note": stop.note,
            "isPickedUp": bool(stop.isPickedUp),
            "pickedUpAt": stop.pickedUpAt.isoformat() if stop.pickedUpAt else None
        },
        "pickup": format_pickup_item(e)
    }


@router.post("/batch-status")
def batch_update_pickup_status(
    payload: BatchPickupStatusUpdate,
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """
    Updates status for multiple selected pickups at once (e.g., mark multiple as PICKED_UP).
    Available for Admin, Operator, and CSD staff.
    """
    requester = _require_login(authorization, db)
    if requester.is_rider:
        raise HTTPException(status_code=403, detail="Riders update pickups one at a time.")
    target_ids = payload.ids or payload.pickupIds or []
    if not target_ids:
        raise HTTPException(status_code=400, detail="No pickup IDs provided")

    query = db.query(Enquiry).filter(Enquiry.id.in_(target_ids))
    if requester.is_user_or_customer:
        query = query.filter(get_user_enquiry_filter(requester))

    enquiries = query.all()
    if not enquiries:
        raise HTTPException(status_code=404, detail="No matching enquiries found")

    actor_user_id = requester.user.id if (requester.user and requester.user.id) else None
    updated_count = 0
    now = datetime.utcnow()
    for e in enquiries:
        e.status = payload.status
        if payload.status in _NOT_STARTED_STATUSES:
            e.pickedUpBy = None  # back to Pending: free for any rider
        if payload.status == "ASSIGNED_FOR_PICKUP" and payload.riderId:
            e.pickedUpBy = payload.riderId
        if payload.status == "ASSIGNED_FOR_PICKUP":
            if e.customerId:
                r_name = payload.riderName or "Rider"
                r_id = payload.riderId or e.pickedUpBy or "4"
                db.add(Notification(
                    title="Pickup Rider Assigned 🛵",
                    body=f"[{r_id}]:{r_name} accepted the pickup and is heading to customer location.",
                    customerId=e.customerId,
                    scope="SPECIFIC_CUSTOMER",
                    isRead=False
                ))

        if payload.status == "PICKED_UP":
            if not e.pickedUpAt:
                e.pickedUpAt = now
            if actor_user_id:
                e.pickedUpBy = actor_user_id

            if e.customerId:
                db.add(Notification(
                    title="Cargo Picked Up",
                    body=f"Your package {e.trackingNumber} has been marked as picked up.",
                    customerId=e.customerId,
                    scope="SPECIFIC_CUSTOMER",
                    isRead=False
                ))

        if payload.riderNotes:
            tag = f"[Staff]: {payload.riderNotes}"
            e.pickupNotes = f"{e.pickupNotes}\n{tag}".strip() if e.pickupNotes else tag

        if e.shipments:
            for s in e.shipments:
                s.status = payload.status
                db.add(TrackingEvent(
                    shipmentId=s.id,
                    status=payload.status,
                    location="Kathmandu Hub",
                    description=f"Status updated to {payload.status} by Staff",
                    timestamp=now
                ))
        updated_count += 1

    try:
        db.commit()
    except Exception as err:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Failed to batch update pickups: {str(err)}")

    return {
        "message": f"Successfully updated {updated_count} pickups to {payload.status}",
        "updatedCount": updated_count
    }


@router.get("/stats")
def get_pickup_stats(
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """
    Returns quick operational statistics for the pickup dashboard.
    Strictly scoped to the caller's own pickups if role is USER or CUSTOMER.
    """
    requester = _require_login(authorization, db)
    base_query = db.query(Enquiry)
    if requester.is_user_or_customer:
        base_query = base_query.filter(get_user_enquiry_filter(requester))

    pending_statuses = ["ENQUIRY_GENERATED", "PENDING", "ASSIGNED_FOR_PICKUP"]
    pending_count = base_query.filter(
        Enquiry.status.in_(pending_statuses),
        ~Enquiry.shipments.any()
    ).count()
    picked_up_count = base_query.filter(
        (Enquiry.status.in_(["PICKED_UP", "PACKED", "SHIPMENT_CREATED", "IN_TRANSIT", "ARRIVED_AT_HUB", "CARRIER_SCANNED", "DELIVERED"])) |
        (Enquiry.weightProofImageUrl != None) |
        (Enquiry.shipments.any())
    ).count()

    today_start = datetime.utcnow() - timedelta(hours=24)
    today_pickups = base_query.filter(
        Enquiry.pickedUpAt >= today_start
    ).all()

    total_weight_today = sum([p.weight or 0.0 for p in today_pickups])
    total_boxes_today = sum([p.noOfBox or 1 for p in today_pickups])

    return {
        "pendingCount": pending_count,
        "pickedUpCount": picked_up_count,
        "pickedUpTodayCount": len(today_pickups),
        "totalWeightToday": round(total_weight_today, 2),
        "totalBoxesToday": total_boxes_today
    }


@router.get("")
@router.get("/")
def get_pickups(
    status: Optional[str] = Query("ALL"),
    search: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(15, ge=1),
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """
    Returns list of enquiries for pickup operations with filterable status and search.
    If role is USER or CUSTOMER, strictly returns only pickups requested/updated by them.
    """
    requester = _require_login(authorization, db)
    query = db.query(Enquiry)

    if requester.is_user_or_customer:
        query = query.filter(get_user_enquiry_filter(requester))

    status_filter = (status or "ALL").upper()
    if status_filter == "PENDING":
        query = query.filter(
            Enquiry.status.in_(["ENQUIRY_GENERATED", "PENDING", "ASSIGNED_FOR_PICKUP"]),
            ~Enquiry.shipments.any()
        )
    elif status_filter == "PICKED_UP":
        query = query.filter(
            (Enquiry.status.in_(["PICKED_UP", "PACKED", "SHIPMENT_CREATED", "IN_TRANSIT", "ARRIVED_AT_HUB", "CARRIER_SCANNED", "DELIVERED"])) |
            (Enquiry.weightProofImageUrl != None) |
            (Enquiry.shipments.any())
        )
    elif status_filter not in ("ALL", ""):
        query = query.filter(Enquiry.status == status_filter)

    if search:
        s = f"%{search}%"
        query = query.filter(
            (Enquiry.trackingNumber.ilike(s)) |
            (Enquiry.senderName.ilike(s)) |
            (Enquiry.senderPhone.ilike(s)) |
            (Enquiry.senderCity.ilike(s)) |
            (Enquiry.receiverName.ilike(s))
        )

    total_records = query.count()
    total_pages = max(1, (total_records + limit - 1) // limit)
    enquiries = query.order_by(Enquiry.createdAt.desc()).offset((page - 1) * limit).limit(limit).all()

    return {
        "pickups": [format_pickup_item(e) for e in enquiries],
        "pagination": {
            "page": page,
            "limit": limit,
            "totalRecords": total_records,
            "totalPages": total_pages
        }
    }


@router.get("/{id}")
def get_pickup_by_id(
    id: int,
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """
    Returns single pickup task details with ownership check.
    """
    requester = _require_login(authorization, db)
    query = db.query(Enquiry).filter(Enquiry.id == id)
    if requester.is_user_or_customer:
        query = query.filter(get_user_enquiry_filter(requester))

    e = query.first()
    if not e:
        raise HTTPException(status_code=404, detail="Pickup task / Enquiry not found")
    return format_pickup_item(e)


_LOCKED_STATUSES = ("SHIPMENT_CREATED", "IN_TRANSIT", "ARRIVED_AT_HUB", "CARRIER_SCANNED", "DELIVERED")


@router.post("/{id}/proof-photo")
async def upload_pickup_proof_photo(
    id: int,
    photo: UploadFile = File(...),
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """
    Uploads ONE weighing/box proof photo and returns its URL. The rider app sends
    photos one at a time before calling pickup-and-weigh, so no single request
    goes over the web server's upload size limit when there are many photos.
    """
    requester = _require_login(authorization, db)

    query = db.query(Enquiry).filter(Enquiry.id == id)
    if requester.is_user_or_customer:
        query = query.filter(get_user_enquiry_filter(requester))
    e = query.first()
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry not found")
    _ensure_rider_may_work_on(db, requester, e)
    if (e.shipments and len(e.shipments) > 0) or e.status in _LOCKED_STATUSES:
        raise HTTPException(
            status_code=403,
            detail="Shipment has already been created for this consignment. Photos can no longer be changed by rider."
        )

    ext = os.path.splitext(photo.filename or "")[1].lower()
    if ext not in [".jpg", ".jpeg", ".png", ".webp", ".heic", ".bmp"]:
        ext = ".jpg"
    content = await photo.read()
    if not content:
        raise HTTPException(status_code=400, detail="Empty photo")
    if len(content) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="Photo exceeds 10MB limit.")

    unique_name = f"scale_proof_{id}_{uuid.uuid4().hex[:12]}{ext}"
    rel_url = f"/uploads/pickup_proofs/{unique_name}"
    try:
        with open(PICKUP_PROOFS_DIR / unique_name, "wb") as f:
            f.write(content)
    except Exception as disk_err:
        print(f"[Warning] Local disk save: {disk_err}")

    mime = mimetypes.guess_type(unique_name)[0] or "image/jpeg"
    db.add(UploadedFile(file_path=rel_url, content=content, mime_type=mime))
    db.commit()
    return {"url": rel_url}


@router.post("/{id}/pickup-and-weigh")
async def pickup_and_weigh(
    id: int,
    actualWeight: float = Form(...),
    boxesJson: Optional[str] = Form(None),
    pickupNotes: Optional[str] = Form(None),
    existingImagesJson: Optional[str] = Form(None),
    scaleImage: Optional[UploadFile] = File(None),
    scaleImages: Optional[List[UploadFile]] = File(None),
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
):
    """
    Marks an enquiry as PICKED_UP, records actual warehouse weight,
    updates box dimensions in place (preserving referential integrity with BoxItems),
    uploads weighing scale and box proof photos, and creates a TrackingEvent milestone.
    """
    requester = _require_login(authorization, db)

    query = db.query(Enquiry).filter(Enquiry.id == id)
    if requester.is_user_or_customer:
        query = query.filter(get_user_enquiry_filter(requester))
    e = query.first()
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry not found")
    _ensure_rider_may_work_on(db, requester, e)

    # When a consignment has been pushed to shipment (SHIPMENT_CREATED or beyond), rider cannot modify box details or notes
    if (e.shipments and len(e.shipments) > 0) or e.status in ("SHIPMENT_CREATED", "IN_TRANSIT", "ARRIVED_AT_HUB", "CARRIER_SCANNED", "DELIVERED"):
        raise HTTPException(
            status_code=403,
            detail="Shipment has already been created for this consignment. Box details and notes can no longer be modified by rider."
        )

    # 1. Handle scale & box proof image upload(s)
    saved_urls = []
    if existingImagesJson:
        try:
            parsed_existing = json.loads(existingImagesJson)
            if isinstance(parsed_existing, list):
                saved_urls.extend([str(u).strip() for u in parsed_existing if u and str(u).strip()])
        except Exception:
            pass
    elif e.weightProofImageUrl:
        saved_urls.extend([u.strip() for u in e.weightProofImageUrl.split(",") if u.strip()])

    all_upload_files: List[UploadFile] = []
    if scaleImages:
        items = scaleImages if isinstance(scaleImages, list) else [scaleImages]
        for f in items:
            if f and hasattr(f, 'filename') and f.filename and f.filename != "null":
                all_upload_files.append(f)
    if scaleImage and hasattr(scaleImage, 'filename') and scaleImage.filename and scaleImage.filename != "null":
        # Only add if not already in all_upload_files (e.g. weigh modal sends both)
        if not any(getattr(f, 'filename', '') == scaleImage.filename for f in all_upload_files):
            all_upload_files.append(scaleImage)

    for idx, img_file in enumerate(all_upload_files):
        ext = os.path.splitext(img_file.filename)[1].lower()
        if not ext or ext not in [".jpg", ".jpeg", ".png", ".webp", ".heic", ".bmp"]:
            ext = ".jpg"
        unique_name = f"scale_proof_{id}_{uuid.uuid4().hex[:8]}_{idx}{ext}"
        target_path = PICKUP_PROOFS_DIR / unique_name
        rel_url = f"/uploads/pickup_proofs/{unique_name}"

        try:
            content = await img_file.read()
            if len(content) > 10 * 1024 * 1024:
                raise HTTPException(status_code=400, detail=f"Weighing scale photo '{img_file.filename}' exceeds 10MB limit.")
            # Try saving to local disk cache
            try:
                with open(target_path, "wb") as f:
                    f.write(content)
            except Exception as disk_err:
                print(f"[Warning] Local disk save: {disk_err}")

            # Persist in Neon PostgreSQL database
            mime = mimetypes.guess_type(img_file.filename)[0] or "image/jpeg"
            existing_upload = db.query(UploadedFile).filter(UploadedFile.file_path == rel_url).first()
            if existing_upload:
                existing_upload.content = content
                existing_upload.mime_type = mime
            else:
                db_upload = UploadedFile(
                    file_path=rel_url,
                    content=content,
                    mime_type=mime
                )
                db.add(db_upload)
            saved_urls.append(rel_url)
        except Exception as err:
            print(f"[Warning] Error persisting weighing scale image #{idx}: {err}")
            # Ensure URL is still recorded so verification doesn't fail
            if rel_url not in saved_urls:
                saved_urls.append(rel_url)

    # Deduplicate while preserving order
    deduped_urls = []
    for u in saved_urls:
        if u not in deduped_urls:
            deduped_urls.append(u)

    scale_image_urls_str = ",".join(deduped_urls) if deduped_urls else None

    # 2. Parse & Update Boxes in-place and compute Volumetric Weight & Chargeable Weight
    total_volumetric_weight = 0.0
    parsed_boxes = []
    if boxesJson:
        try:
            parsed_boxes = json.loads(boxesJson)
        except Exception:
            parsed_boxes = []

    existing_boxes = db.query(Box).filter(Box.enquiryId == e.id).order_by(Box.id).all()

    if parsed_boxes:
        for idx, b_data in enumerate(parsed_boxes):
            length = float(b_data.get("length") or 0.0)
            breadth = float(b_data.get("breadth") or b_data.get("width") or 0.0)
            height = float(b_data.get("height") or 0.0)
            box_weight = float(b_data.get("weight") or (actualWeight / len(parsed_boxes)))
            multiplier = float(b_data.get("multiplier") or 1.0)
            qty = int(b_data.get("quantity") or 1)

            # Volumetric formula: (L x W x H in cm) / 5000 * qty
            vol_wt = ((length * breadth * height) / 5000.0) * qty * multiplier
            total_volumetric_weight += vol_wt

            box_trk = b_data.get("trackingNumber") or f"{e.trackingNumber or 'BOX'}-{idx + 1}"

            if idx < len(existing_boxes):
                # Update existing box in-place so BoxItem foreign keys are NEVER broken
                box_rec = existing_boxes[idx]
                box_rec.trackingNumber = box_trk
                box_rec.weight = box_weight
                box_rec.dimensions = f"{length}x{breadth}x{height}"
                box_rec.length = length
                box_rec.breadth = breadth
                box_rec.height = height
                box_rec.multiplier = multiplier
                box_rec.quantity = qty
            else:
                # Add new additional box
                box_rec = Box(
                    enquiryId=e.id,
                    trackingNumber=box_trk,
                    weight=box_weight,
                    dimensions=f"{length}x{breadth}x{height}",
                    length=length,
                    breadth=breadth,
                    height=height,
                    multiplier=multiplier,
                    quantity=qty
                )
                db.add(box_rec)

        # If box count decreased, reassign any box_items to existing_boxes[0] before removing extra boxes
        if len(parsed_boxes) < len(existing_boxes) and len(existing_boxes) > 0:
            primary_box_id = existing_boxes[0].id
            for extra_box in existing_boxes[len(parsed_boxes):]:
                db.query(BoxItem).filter(BoxItem.boxId == extra_box.id).update({"boxId": primary_box_id})
                db.delete(extra_box)

        e.noOfBox = len(parsed_boxes)
    else:
        # Use existing boxes or default 1 box
        if existing_boxes:
            for b in existing_boxes:
                vol_wt = (((b.length or 0) * (b.breadth or 0) * (b.height or 0)) / 5000.0) * (b.quantity or 1)
                total_volumetric_weight += vol_wt
        else:
            total_volumetric_weight = (30.0 * 20.0 * 20.0 / 5000.0)

    # Calculate Total Chargeable Weight as the SUM of each box's rounded-up chargeable weight
    total_chargeable_weight = 0.0
    boxes_to_weigh = parsed_boxes if parsed_boxes else existing_boxes
    if boxes_to_weigh:
        for b_item in boxes_to_weigh:
            l = float(b_item.get("length") or 0.0) if isinstance(b_item, dict) else float(b_item.length or 0.0)
            br = float(b_item.get("breadth") or b_item.get("width") or 0.0) if isinstance(b_item, dict) else float(b_item.breadth or 0.0)
            h = float(b_item.get("height") or 0.0) if isinstance(b_item, dict) else float(b_item.height or 0.0)
            act = float(b_item.get("weight") or 0.0) if isinstance(b_item, dict) else float(b_item.weight or 0.0)
            if act <= 0.0 and actualWeight > 0 and len(boxes_to_weigh) > 0:
                act = actualWeight / len(boxes_to_weigh)
            qty = int(b_item.get("quantity") or 1) if isinstance(b_item, dict) else int(b_item.quantity or 1)
            mult = float(b_item.get("multiplier") or 1.0) if isinstance(b_item, dict) else float(b_item.multiplier or 1.0)
            v_wt = ((l * br * h) / 5000.0) * qty * mult
            raw_cw = max(act, v_wt)
            if raw_cw <= 0:
                b_cw = 0.0
            elif raw_cw < 10:
                b_cw = math.ceil(raw_cw * 2) / 2
            else:
                b_cw = math.ceil(raw_cw)
            total_chargeable_weight += b_cw
    else:
        raw_cw = max(actualWeight, total_volumetric_weight)
        total_chargeable_weight = math.ceil(raw_cw * 2) / 2 if raw_cw < 10 else math.ceil(raw_cw)

    # 3. Update Enquiry details
    e.status = "PICKED_UP"
    e.weight = round(actualWeight, 2)
    e.volumetricWeight = round(total_volumetric_weight, 2)
    e.chargeableWeight = round(total_chargeable_weight, 2)
    if scale_image_urls_str:
        e.weightProofImageUrl = scale_image_urls_str
    if pickupNotes is not None:
        clean_memo = pickupNotes.strip()
        e.pickupNotes = clean_memo if clean_memo else None
    e.pickedUpAt = datetime.utcnow()
    if requester.is_rider and requester.user_id:
        e.pickedUpBy = requester.user_id  # shows in this rider's Completed tab

    # 4. Only update linked Shipment status if not already created / progressed
    if e.shipments:
        for s in e.shipments:
            if s.status in ("PENDING", None):
                s.status = "PICKED_UP"

    # 5. Add a TrackingEvent milestone
    tracking_num = e.trackingNumber or f"ENQ-{e.id}"
    shipment_id = e.shipments[0].id if e.shipments else None
    
    event = TrackingEvent(
        shipmentId=shipment_id,
        trackingNumber=tracking_num,
        status="PICKED_UP",
        location="NetPack Central Warehouse, Kathmandu",
        activity=f"Cargo picked up and verified at NetPack warehouse. Verified Weight: {actualWeight} kg ({e.noOfBox} box{'es' if (e.noOfBox or 1) > 1 else ''}).",
        country="Nepal",
        checkpointTime=datetime.utcnow(),
        source="WAREHOUSE_PICKUP"
    )
    db.add(event)

    db.commit()
    db.refresh(e)

    return {
        "message": "Cargo picked up and warehouse weight verified successfully",
        "pickup": format_pickup_item(e)
    }
