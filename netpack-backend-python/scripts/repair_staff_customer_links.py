"""
Repairs enquiries/shipments that were attached to the wrong customer account.

Background: until the fix in routers/enquiry.py, an enquiry created by a staff login
(Admin/Operations/CSD/Accounts) was attached to whatever customer record "belonged" to
that staff member (owned by them, or with their email/phone), instead of the sender's
own customer. One customer (e.g. DANFE LOGISTICS) then collected other people's enquiries.

What this script does:
  1. Finds customer records that belong to, or match, a staff login.
  2. Finds enquiries attached to them that were created by staff and whose typed
     sender is someone else (different name).
  3. Works out the right customer for each sender:
       - an existing customer with the SAME NAME and the same phone or email, or
       - the only existing customer with that name, otherwise
       - a NEW customer made from the sender details on the enquiry.
     (Phone alone is never trusted: office numbers are often typed for many senders.)
  4. Re-attaches the enquiry, and the shipments made from it, to that customer.
     On those enquiries it also clears a sender email that is really the staff
     member's own email, and the "booked by customer" flag wrongly set for staff.
  5. Removes staff ownership (userId) from the customer records found in step 1.

DRY RUN BY DEFAULT: it only prints the plan and writes it to a CSV. Nothing changes
unless you add --apply. The CSV (old -> new customer per enquiry) is the undo record.

Run on the server, from the netpack-backend-python folder, with the backend's Python:
    python scripts/repair_staff_customer_links.py              # dry run (read-only)
    python scripts/repair_staff_customer_links.py --apply      # make the changes
"""
import csv
import os
import sys
from collections import OrderedDict
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from sqlalchemy import func, or_  # noqa: E402

from database import SessionLocal  # noqa: E402
from models.customer import Customer  # noqa: E402
from models.enquiry import Enquiry  # noqa: E402
from models.location import Country  # noqa: E402
from models.shipment import Shipment  # noqa: E402
from models.user import Role, User  # noqa: E402

STAFF_ROLES = ("ADMIN", "OPERATION", "OPERATIONS", "CSD", "ACCOUNTS")


def norm(text):
    return " ".join(str(text or "").split()).strip().lower()


def main():
    apply = "--apply" in sys.argv
    db = SessionLocal()
    try:
        staff = (
            db.query(User).join(Role, User.roleId == Role.id)
            .filter(func.upper(Role.name).in_(STAFF_ROLES)).all()
        )
        staff_ids = {u.id for u in staff}
        staff_emails = {norm(u.email) for u in staff if u.email}
        staff_phones = {str(u.phoneNumber).strip() for u in staff if getattr(u, "phoneNumber", None)}

        conds = [Customer.userId.in_(staff_ids)] if staff_ids else []
        if staff_emails:
            conds.append(func.lower(Customer.email).in_(staff_emails))
        if staff_phones:
            conds.append(Customer.phone.in_(staff_phones))
        bad_customers = db.query(Customer).filter(or_(*conds)).all() if conds else []
        bad_ids = {c.id for c in bad_customers}

        print(f"Staff logins: {len(staff_ids)}")
        print(f"Customer records belonging to / matching a staff login: {len(bad_customers)}")
        for c in bad_customers:
            owner = next((u for u in staff if u.id == c.userId), None)
            why = f"owned by staff {owner.email}" if owner else "email/phone equals a staff login"
            print(f"  - customer #{c.id} '{c.name}' ({why})")
        if not bad_customers:
            print("Nothing to repair.")
            return

        enquiries = (
            db.query(Enquiry)
            .filter(Enquiry.customerId.in_(bad_ids), Enquiry.createdBy.in_(staff_ids))
            .order_by(Enquiry.id.asc()).all()
        )
        cust_by_id = {c.id: c for c in bad_customers}
        wrong = [e for e in enquiries if norm(e.senderName) and norm(e.senderName) != norm(cust_by_id[e.customerId].name)]
        print(f"Staff-created enquiries on those customers: {len(enquiries)}; with a different sender (to move): {len(wrong)}\n")

        # Decide the target customer per distinct sender
        plan = []
        new_customers = OrderedDict()  # key -> details for a customer to create
        for e in wrong:
            name = " ".join(str(e.senderName).split())
            phone = str(e.senderPhone or "").strip()
            email = str(e.senderEmail or "").strip() or None
            if email and norm(email) in staff_emails:
                email = None  # the staff member's own email, not the sender's
            same_name = (
                db.query(Customer)
                .filter(func.lower(func.trim(Customer.name)) == norm(name), ~Customer.id.in_(bad_ids))
                .all()
            )
            target = next((c for c in same_name if phone and str(c.phone).strip() == phone), None)
            if not target and email:
                target = next((c for c in same_name if norm(c.email) == norm(email)), None)
            if not target and len(same_name) == 1:
                target = same_name[0]
            if target:
                plan.append((e, target.id, f"existing #{target.id} '{target.name}'"))
            else:
                key = (norm(name), phone)
                first = new_customers.setdefault(key, {"name": name, "phone": phone, "email": email, "enquiry": e})
                plan.append((e, key, f"NEW customer '{first['name']}' ({phone or 'no phone'})"))

        old_name = {c.id: c.name for c in bad_customers}
        print(f"{'Enquiry':>8}  {'Tracking':<16} {'Sender typed':<32} {'Now attached to':<26} -> New customer")
        for e, _target, label in plan:
            print(f"{e.id:>8}  {str(e.trackingNumber or ''):<16} {str(e.senderName)[:31]:<32} "
                  f"{('#' + str(e.customerId) + ' ' + old_name[e.customerId])[:25]:<26} -> {label}")
        ship_count = (
            db.query(Shipment).filter(Shipment.enquiryId.in_([e.id for e, _, _ in plan])).count() if plan else 0
        )
        print(f"\nSummary: {len(plan)} enquiries and {ship_count} shipments to re-attach; "
              f"{len(new_customers)} new customers to create; staff ownership removed from "
              f"{sum(1 for c in bad_customers if c.userId in staff_ids)} customer record(s).")

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        csv_path = os.path.join(HERE, f"repair_staff_customer_links_{'applied' if apply else 'dryrun'}_{stamp}.csv")

        if not apply:
            with open(csv_path, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["enquiryId", "trackingNumber", "senderName", "oldCustomerId", "oldCustomerName", "newCustomer"])
                for e, _t, label in plan:
                    w.writerow([e.id, e.trackingNumber, e.senderName, e.customerId, old_name[e.customerId], label])
            print(f"\nDRY RUN: nothing was changed. Plan saved to {csv_path}")
            print("Review it, then run again with --apply to make the changes.")
            return

        # ── Apply ──
        created = {}
        for key, d in new_customers.items():
            e = d["enquiry"]
            email = d["email"]
            if email and db.query(Customer).filter(func.lower(Customer.email) == norm(email)).first():
                email = None  # e-mail already used by another customer (must stay unique)
            country_id = e.destinationCountry or (db.query(Country.id).order_by(Country.id).first() or [1])[0]
            c = Customer(
                name=d["name"], phone=d["phone"] or "", email=email,
                address1=e.senderAddressLine1, city=e.senderCity, postcode=e.senderPostcode,
                countryId=country_id, createdBy=e.createdBy, userId=None,
            )
            db.add(c)
            db.flush()
            created[key] = c.id

        rows = []
        for e, target, label in plan:
            new_id = created[target] if isinstance(target, tuple) else target
            old_id = e.customerId
            moved = (
                db.query(Shipment)
                .filter(Shipment.enquiryId == e.id, Shipment.customerId == old_id)
                .update({"customerId": new_id}, synchronize_session=False)
            )
            e.customerId = new_id
            email_cleared = bool(e.senderEmail and norm(e.senderEmail) in staff_emails)
            if email_cleared:
                e.senderEmail = None
            e.isFromCustomer = False
            rows.append([e.id, e.trackingNumber, e.senderName, old_id, old_name[old_id], new_id, label, moved,
                         "yes" if email_cleared else ""])

        released = 0
        for c in bad_customers:
            if c.userId in staff_ids:
                c.userId = None
                released += 1

        db.commit()
        with open(csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["enquiryId", "trackingNumber", "senderName", "oldCustomerId", "oldCustomerName",
                        "newCustomerId", "newCustomer", "shipmentsMoved", "staffEmailCleared"])
            w.writerows(rows)
        print(f"\nAPPLIED: {len(rows)} enquiries re-attached, {len(created)} customers created, "
              f"staff ownership removed from {released} customer record(s).")
        print(f"Undo record saved to {csv_path}")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
