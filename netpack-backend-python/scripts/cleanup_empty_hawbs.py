"""
Removes the empty, duplicate HAWB shipment records that the old "set Pending -> edit ->
push again -> split again" flow left behind (the cause of labels like "Part 3 of 4").

A shipment is removed ONLY if ALL of these are true:
  - its enquiry has another shipment (the first/main one is never removed)
  - it has no boxes
  - it is not on a MAWB, has no forwarding (carrier) number and no customs manifest hub
  - it has no tracking events and no transit points
Anything else is only listed as "needs a look", never changed.

It also lists boxes of pushed enquiries that lost their HAWB (shipment). Those are fixed
by simply pushing the enquiry to shipment again from the admin panel (the new push only
attaches loose boxes and keeps split HAWBs as they are).

DRY RUN BY DEFAULT: prints the plan and writes it to a CSV. Nothing changes unless you
add --apply. The CSV holds every removed row's values (the undo record).

Run on the server, from the netpack-backend-python folder, with the backend's Python:
    python scripts/cleanup_empty_hawbs.py              # dry run (read-only)
    python scripts/cleanup_empty_hawbs.py --apply      # remove the empty duplicates
"""
import csv
import os
import sys
from collections import defaultdict
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from sqlalchemy import func  # noqa: E402

from database import SessionLocal  # noqa: E402
from models.enquiry import Box, Enquiry  # noqa: E402
from models.shipment import Shipment, ShipmentPickUpLocation, TrackingEvent, TransitPoint  # noqa: E402

COLUMNS = ("id", "enquiryId", "hawbno", "trackingNumber", "status", "forwardingNumber", "mawbId",
           "customManifestHub", "weight", "chargeableWeight", "createdAt")


def main():
    apply = "--apply" in sys.argv
    db = SessionLocal()
    try:
        # Enquiries with more than one shipment
        multi = [r[0] for r in db.query(Shipment.enquiryId).filter(Shipment.enquiryId.isnot(None))
                 .group_by(Shipment.enquiryId).having(func.count(Shipment.id) > 1).all()]
        remove, look = [], []
        for eid in multi:
            ships = db.query(Shipment).filter(Shipment.enquiryId == eid).order_by(Shipment.id).all()
            for sh in ships[1:]:
                boxes = db.query(Box).filter(Box.shipmentId == sh.id).count()
                events = db.query(TrackingEvent).filter(TrackingEvent.shipmentId == sh.id).count()
                transit = db.query(TransitPoint).filter(TransitPoint.shipmentId == sh.id).count()
                reasons = []
                if boxes: reasons.append(f"{boxes} box(es)")
                if sh.mawbId: reasons.append("on a MAWB")
                if (sh.forwardingNumber or "").strip(): reasons.append("has forwarding no.")
                if (sh.customManifestHub or "").strip(): reasons.append("has manifest hub")
                if events: reasons.append(f"{events} tracking event(s)")
                if transit: reasons.append(f"{transit} transit point(s)")
                if not reasons:
                    remove.append(sh)
                elif not boxes:
                    look.append((sh, ", ".join(reasons)))

        # Duplicate HAWB numbers inside one enquiry that both still have boxes
        dup = defaultdict(list)
        for sh in db.query(Shipment).filter(Shipment.enquiryId.in_(multi), Shipment.hawbno.isnot(None)).all():
            dup[(sh.enquiryId, sh.hawbno.strip())].append(sh.id)
        removing = {s.id for s in remove}
        dups = {k: v for k, v in dup.items() if len([i for i in v if i not in removing]) > 1}

        pushed = db.query(Shipment.enquiryId).filter(Shipment.enquiryId.isnot(None)).distinct()
        loose = (db.query(Box.enquiryId, func.count(Box.id))
                 .filter(Box.shipmentId.is_(None), Box.enquiryId.in_(pushed))
                 .group_by(Box.enquiryId).all())

        print(f"Enquiries with more than one shipment: {len(multi)}")
        print(f"Empty duplicate shipments to remove:   {len(remove)}")
        for sh in remove:
            e = db.query(Enquiry).filter(Enquiry.id == sh.enquiryId).first()
            print(f"  - shipment {sh.id}  HAWB {sh.hawbno or '-'}  enquiry {sh.enquiryId} ({(e.senderName if e else '') or ''})")
        if look:
            print(f"Empty but has other data (NOT changed, please check by hand): {len(look)}")
            for sh, why in look:
                print(f"  - shipment {sh.id}  HAWB {sh.hawbno or '-'}  enquiry {sh.enquiryId}: {why}")
        if dups:
            print(f"Same HAWB used twice in one enquiry, both with boxes (NOT changed): {len(dups)}")
            for (eid, hn), ids in dups.items():
                print(f"  - enquiry {eid}  HAWB {hn}: shipments {ids}")
        if loose:
            print(f"Pushed enquiries with boxes that lost their HAWB: {len(loose)}  (fix: push the enquiry again)")
            for eid, n in loose:
                print(f"  - enquiry {eid}: {n} box(es)")

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out = os.path.join(HERE, f"cleanup_empty_hawbs_{stamp}{'_APPLIED' if apply else '_dryrun'}.csv")
        with open(out, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(COLUMNS)
            for sh in remove:
                w.writerow([getattr(sh, c, "") for c in COLUMNS])
        print(f"\nPlan written to {out}")

        if not apply:
            print("DRY RUN: nothing was changed. Add --apply to remove the shipments listed above.")
            return
        for sh in remove:
            db.query(ShipmentPickUpLocation).filter(ShipmentPickUpLocation.shipmentId == sh.id).delete(synchronize_session=False)
            db.delete(sh)
        db.commit()
        print(f"APPLIED: removed {len(remove)} empty duplicate shipment(s).")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
