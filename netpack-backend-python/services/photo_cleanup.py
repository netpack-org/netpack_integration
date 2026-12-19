"""
Deletes rider pickup proof photos 180 days after the shipment was delivered.

- Only photos under /uploads/pickup_proofs/ are removed (never other uploads).
- The delivered date is the shipment's latest DELIVERED tracking event; if there is
  none, the shipment's last update time is used (that can only delay deletion).
- An enquiry with several shipments is cleaned only when ALL of them are delivered
  and the latest delivery is older than the retention period.
- Runs once a day in a background thread. Safe to run in several workers at once.

Change the period with PROOF_PHOTO_RETENTION_DAYS (default 180). Set it to 0 to turn
the cleanup off.
"""
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Dict

PROOF_PREFIX = "/uploads/pickup_proofs/"
_started = False


def retention_days() -> int:
    try:
        return int(os.getenv("PROOF_PHOTO_RETENTION_DAYS", "180"))
    except ValueError:
        return 180


def cleanup_delivered_proof_photos(db, days: int = None, now: datetime = None) -> Dict[str, int]:
    from sqlalchemy import func, or_
    import config
    from models.enquiry import Enquiry
    from models.shipment import Shipment, TrackingEvent
    from models.uploaded_file import UploadedFile

    days = retention_days() if days is None else days
    result = {"pickups": 0, "photos": 0}
    if days <= 0:
        return result
    cutoff = (now or datetime.utcnow()) - timedelta(days=days)

    enquiries = (
        db.query(Enquiry)
        .filter(Enquiry.weightProofImageUrl.isnot(None), Enquiry.weightProofImageUrl != "")
        .filter(Enquiry.shipments.any())
        .filter(~Enquiry.shipments.any(or_(Shipment.status.is_(None), func.upper(Shipment.status) != "DELIVERED")))
        .all()
    )

    for e in enquiries:
        delivered_at = None
        for s in e.shipments:
            last_event = (
                db.query(func.max(func.coalesce(TrackingEvent.checkpointTime, TrackingEvent.createdAt)))
                .filter(TrackingEvent.shipmentId == s.id, func.upper(TrackingEvent.status) == "DELIVERED")
                .scalar()
            )
            when = last_event or s.updatedAt
            if when is None:
                delivered_at = None
                break
            delivered_at = when if delivered_at is None or when > delivered_at else delivered_at
        if delivered_at is None or delivered_at > cutoff:
            continue

        urls = [u.strip() for u in (e.weightProofImageUrl or "").split(",") if u.strip()]
        proof_urls = [u for u in urls if u.startswith(PROOF_PREFIX) and ".." not in u]
        keep = [u for u in urls if u not in proof_urls]
        if not proof_urls:
            continue

        deleted = db.query(UploadedFile).filter(UploadedFile.file_path.in_(proof_urls)).delete(synchronize_session=False)
        for u in proof_urls:
            try:
                path = (config.UPLOADS_DIR / "pickup_proofs" / os.path.basename(u))
                if path.is_file():
                    path.unlink()
            except Exception as disk_err:
                print(f"[Photo cleanup] could not delete file {u}: {disk_err}")
        e.weightProofImageUrl = ",".join(keep) if keep else None
        db.commit()
        result["pickups"] += 1
        result["photos"] += max(deleted, len(proof_urls))

    return result


def _run_once() -> None:
    from database import SessionLocal

    db = SessionLocal()
    try:
        result = cleanup_delivered_proof_photos(db)
        if result["pickups"]:
            print(f"[Photo cleanup] Removed {result['photos']} proof photos from {result['pickups']} delivered pickups "
                  f"(older than {retention_days()} days after delivery)")
    except Exception as err:
        db.rollback()
        print(f"[Photo cleanup] failed: {err}")
    finally:
        db.close()


def start_daily_cleanup() -> None:
    """Starts the daily cleanup thread (first run 10 minutes after start-up)."""
    global _started
    if _started or os.getenv("VERCEL") or retention_days() <= 0:
        return
    _started = True

    def loop():
        time.sleep(10 * 60)
        while True:
            _run_once()
            time.sleep(24 * 60 * 60)

    threading.Thread(target=loop, name="netpack-photo-cleanup", daemon=True).start()
