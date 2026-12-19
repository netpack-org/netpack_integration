from fastapi import APIRouter, Depends, HTTPException, Query, Body, BackgroundTasks, Header
from sqlalchemy.orm import Session, selectinload
from sqlalchemy import or_, and_, func
from typing import List, Optional, Any, Dict
from pydantic import BaseModel
from datetime import datetime
from database import get_db
from models.shipment import Shipment, ShipmentPickUpLocation, TransitPoint, TrackingEvent
from models.enquiry import Enquiry, Box
from models.customer import Customer, Notification
from models.mawb import Agent, MAWB, ForwardingCompany, ForwardingService
from models.location import Country
from models.user import User
from schemas.shipment import (
    BulkShipmentsFromEnquiriesRequest,
    BulkStatusChangeRequest,
    BatchAddNoteRequest,
    ShipmentStatusUpdateRequest,
    AssignAgentRequest,
    ShipmentUpdateRequest,
    BulkAssignCustomManifestRequest,
    BulkAssignMawbRequest
)
from services.hawb_service import compute_next_hawb_for_agent
from services.email_service import (
    send_shipment_delivery_notification,
    send_shipment_out_for_delivery_notification
)
from services.tracking_service import tracking_registry
from services.trackingmore_service import trackingmore_service
from services.auth_service import get_requester_identity, RequesterIdentity, require_staff
import logging

logger = logging.getLogger("shipments")

router = APIRouter(prefix="/api/shipments", tags=["Shipments"])

def require_shipments_staff(
    authorization: Optional[str] = Header(None),
    db: Session = Depends(get_db)
) -> RequesterIdentity:
    requester = get_requester_identity(authorization, db)
    if not requester.is_authenticated:
        raise HTTPException(status_code=401, detail="Authentication required to manage shipments")
    if not requester.is_staff:
        raise HTTPException(status_code=403, detail="Staff or Admin privileges required")
    return requester

class ShipmentFormatCache:
    """Per-request memo for the lookups format_shipment_response makes.

    List endpoints build one, preload related rows for the whole page, and
    pass it to every row, so a page costs a handful of queries instead of
    ~18 per shipment. Single-shipment callers get a fresh one (same result).
    """

    def __init__(self, db: Session):
        self.db = db
        self._memo: Dict[Any, Any] = {}
        self.siblings_by_enquiry: Optional[Dict[int, List[Shipment]]] = None
        self.preloaded = False

    def _get(self, key, loader):
        if key not in self._memo:
            self._memo[key] = loader()
        return self._memo[key]

    _country_names_loaded = False
    _agents_loaded = False

    def country_by_id(self, cid):
        if self._country_names_loaded:
            return self._memo.get(("country", cid))
        return self._get(("country", cid), lambda: self.db.query(Country).filter(Country.id == cid).first())

    def country_by_name(self, name: str):
        key = ("country_name", name.strip().lower())
        if self._country_names_loaded:
            return self._memo.get(key)
        return self._get(key, lambda: self.db.query(Country).filter(Country.name.ilike(name.strip())).first())

    def user_by_id(self, uid):
        return self._get(("user", uid), lambda: self.db.query(User).filter(User.id == uid).first())

    def org_user_by_email(self, email: str):
        key = ("org_user_email", email.lower())
        return self._get(key, lambda: self.db.query(User).filter(User.email.ilike(email), User.organizationName.isnot(None)).first())

    def org_customer_by_email(self, email: str):
        key = ("org_cust_email", email.lower())
        return self._get(key, lambda: self.db.query(Customer).filter(Customer.email.ilike(email), Customer.organizationName.isnot(None)).first())

    def agent(self, code_or_name: str):
        if self._agents_loaded:
            return self._memo.get(("agent", code_or_name))
        return self._get(("agent", code_or_name), lambda: self.db.query(Agent).filter((Agent.code == code_or_name) | (Agent.name == code_or_name)).first())

    def siblings(self, enquiry_id):
        if self.siblings_by_enquiry is not None:
            return self.siblings_by_enquiry.get(enquiry_id, [])
        return self.db.query(Shipment).filter(Shipment.enquiryId == enquiry_id).order_by(Shipment.id.asc()).all()

    def preload_page(self, shipments: List[Shipment]):
        """Load sibling shipments (with boxes) for every enquiry on the page in one query."""
        enquiry_ids = {s.enquiryId for s in shipments if s.enquiryId}
        groups: Dict[int, List[Shipment]] = {}
        if enquiry_ids:
            rows = (self.db.query(Shipment)
                    .options(selectinload(Shipment.boxes))
                    .filter(Shipment.enquiryId.in_(enquiry_ids))
                    .order_by(Shipment.id.asc()).all())
            for r in rows:
                groups.setdefault(r.enquiryId, []).append(r)
        self.siblings_by_enquiry = groups

        # Countries and agents are small tables: load them whole, once.
        countries = self.db.query(Country).order_by(Country.id.asc()).all()
        for c in countries:
            self._memo.setdefault(("country", c.id), c)
            if c.name:
                self._memo.setdefault(("country_name", c.name.strip().lower()), c)
        self._country_names_loaded = True
        agents = self.db.query(Agent).order_by(Agent.id.asc()).all()
        for a in agents:
            for key in (a.code, a.name):
                if key:
                    self._memo.setdefault(("agent", key), a)
        self._agents_loaded = True

        self.preload_people([
            (s.customer or (s.enquiry.customer if s.enquiry else None), s.enquiry) for s in shipments
        ])
        self.preloaded = True

    def preload_people(self, entries):
        """entries: (customer, enquiry) pairs. Loads the users and organisation
        matches the formatters look up, in one query each."""
        user_ids = set()
        emails = set()
        for cust, enq in entries:
            if cust is not None and getattr(cust, "userId", None):
                user_ids.add(cust.userId)
            if enq is not None:
                if getattr(enq, "createdBy", None):
                    user_ids.add(enq.createdBy)
                e = (enq.senderEmail or (cust.email if cust is not None else "") or "").strip()
                if e:
                    emails.add(e.lower())
        if user_ids:
            for u in self.db.query(User).filter(User.id.in_(user_ids)).all():
                self._memo[("user", u.id)] = u
            for uid in user_ids:
                self._memo.setdefault(("user", uid), None)
        if emails:
            for u in (self.db.query(User)
                      .filter(func.lower(User.email).in_(emails), User.organizationName.isnot(None))
                      .order_by(User.id.asc()).all()):
                self._memo.setdefault(("org_user_email", (u.email or "").lower()), u)
            for c in (self.db.query(Customer)
                      .filter(func.lower(Customer.email).in_(emails), Customer.organizationName.isnot(None))
                      .order_by(Customer.id.asc()).all()):
                self._memo.setdefault(("org_cust_email", (c.email or "").lower()), c)
            for e in emails:
                self._memo.setdefault(("org_user_email", e), None)
                self._memo.setdefault(("org_cust_email", e), None)


def shipment_list_options():
    """Eager-load everything format_shipment_response reads, in a few batched queries."""
    from models.enquiry import BoxItem
    return (
        selectinload(Shipment.enquiry).selectinload(Enquiry.customer),
        selectinload(Shipment.enquiry).selectinload(Enquiry.country),
        selectinload(Shipment.enquiry).selectinload(Enquiry.items),
        selectinload(Shipment.enquiry).selectinload(Enquiry.pickupLocations),
        selectinload(Shipment.enquiry).selectinload(Enquiry.boxes).selectinload(Box.items).selectinload(BoxItem.enquiryItem),
        selectinload(Shipment.customer),
        selectinload(Shipment.country),
        selectinload(Shipment.mawb),
        selectinload(Shipment.forwardingCompany),
        selectinload(Shipment.service),
        selectinload(Shipment.pickupLocations),
        selectinload(Shipment.boxes).selectinload(Box.items).selectinload(BoxItem.enquiryItem),
        selectinload(Shipment.transitPoints),
    )


def format_shipment_response(s: Shipment, db: Session = None, cache: Optional["ShipmentFormatCache"] = None) -> Dict[str, Any]:
    if db and cache is None:
        cache = ShipmentFormatCache(db)
    # 1. Destination Country (Receiver Country)
    enq = s.enquiry
    sender_country = (enq.senderCountry if (enq and enq.senderCountry) else "Nepal").strip().lower()

    dest_country_name = ""
    country_id = s.countryId

    # Primary source of truth: Receiver country on Enquiry
    if enq and enq.receiverCountry and enq.receiverCountry.strip():
        dest_country_name = enq.receiverCountry.strip()
    # Secondary: Shipment country if assigned and NOT sender country
    elif s.country and s.country.name and s.country.name.strip().lower() != sender_country:
        dest_country_name = s.country.name.strip()
    # Tertiary: Enquiry country foreign-key target if NOT sender country
    elif enq and enq.country and enq.country.name and enq.country.name.strip().lower() != sender_country:
        dest_country_name = enq.country.name.strip()
    # Quaternary: Destination location if present
    elif enq and enq.destinationLocation and enq.destinationLocation.strip():
        dest_country_name = enq.destinationLocation.strip()
    # Fallback to foreign key country name on shipment or enquiry
    elif s.country and s.country.name:
        dest_country_name = s.country.name.strip()
    elif enq and enq.country and enq.country.name:
        dest_country_name = enq.country.name.strip()
    elif country_id and db:
        c = cache.country_by_id(country_id)
        if c:
            dest_country_name = c.name

    if not dest_country_name:
        dest_country_name = "International"

    # Synchronize country_id to destination country if possible
    if db and dest_country_name:
        cur_c = cache.country_by_id(country_id) if country_id else None
        if not cur_c or cur_c.name.strip().lower() != dest_country_name.strip().lower():
            matching_c = cache.country_by_name(dest_country_name)
            if matching_c:
                country_id = matching_c.id


    # 2. Customer / Shipper Information
    cust_name = ""
    cust_phone = ""
    cust_email = ""
    cust_org = ""
    customer_obj = s.customer or (s.enquiry.customer if s.enquiry else None)
    sender_name = (s.enquiry.senderName if (s.enquiry and s.enquiry.senderName) else "") or ""

    if customer_obj:
        cust_name = customer_obj.name or ""
        cust_phone = customer_obj.phone or ""
        cust_email = customer_obj.email or ""
        cust_org = getattr(customer_obj, 'organizationName', '') or ""
        if not cust_org and getattr(customer_obj, 'userId', None) and db:
            u = cache.user_by_id(customer_obj.userId)
            if u and u.organizationName:
                cust_org = u.organizationName
                if not cust_name:
                    cust_name = u.fullName or u.name

    if s.enquiry and db:
        if not cust_org and getattr(s.enquiry, 'createdBy', None):
            u = cache.user_by_id(s.enquiry.createdBy)
            if u and u.organizationName:
                cust_org = u.organizationName
                if not cust_name:
                    cust_name = u.fullName or u.name
        target_email = (s.enquiry.senderEmail or cust_email or "").strip()
        if target_email and not cust_org:
            u = cache.org_user_by_email(target_email)
            if u and u.organizationName:
                cust_org = u.organizationName
                if not cust_name:
                    cust_name = u.fullName or u.name
            if not cust_org:
                c = cache.org_customer_by_email(target_email)
                if c and c.organizationName:
                    cust_org = c.organizationName
                    if not cust_name:
                        cust_name = c.name

    if not sender_name:
        sender_name = cust_name

    sender_phone = (s.enquiry.senderPhone if (s.enquiry and s.enquiry.senderPhone) else cust_phone) or ""
    customer_phone = cust_phone or sender_phone or ""
    sender_org = cust_org or (getattr(s.enquiry, 'senderOrganization', '') if s.enquiry else "") or ""
    distinct_customer_name = cust_name

    # 3. Receiver Information
    receiver_name = (s.enquiry.receiverName if (s.enquiry and s.enquiry.receiverName) else "") or ""
    receiver_phone = ((getattr(s.enquiry, 'receiverTelephone', None) or getattr(s.enquiry, 'receiverPhone', None)) if s.enquiry else "") or ""

    # 4. Forwarding Company & Service
    fc_name = (s.forwardingCompany.name if s.forwardingCompany else "") or ""
    service_name = (s.service.name if s.service else "") or ""

    # 5. MAWB Information
    mawb_number = (s.mawb.mawbNumber if s.mawb else "") or ""
    dep_date = s.mawb.departureDate.isoformat() if (s.mawb and s.mawb.departureDate) else None
    airline_name = (s.mawb.airlineName if s.mawb else "") or ""
    flight_num = (s.mawb.flightNumber if s.mawb else "") or ""

    mawb_details = {
        "id": s.mawb.id,
        "mawbNumber": mawb_number,
        "airlineName": airline_name,
        "flightNumber": flight_num,
        "departureDate": dep_date
    } if s.mawb else None

    # 6. Overseas Agent Information
    agent_code = s.agent or ""
    agent_id = 0
    if s.agent and db:
        agent_obj = cache.agent(s.agent)
        if agent_obj:
            agent_id = agent_obj.id
            agent_code = agent_obj.code

    # 7. Boxes & Items
    if s.boxes and len(s.boxes) > 0:
        raw_boxes = s.boxes
    elif s.enquiry and s.enquiry.boxes and len(s.enquiry.boxes) > 0:
        raw_boxes = s.enquiry.boxes
    elif db and s.enquiryId and not cache.preloaded:
        raw_boxes = db.query(Box).filter((Box.shipmentId == s.id) | (Box.enquiryId == s.enquiryId)).all()
    else:
        raw_boxes = []
    formatted_boxes = []
    for b in raw_boxes:
        box_items = []
        if b.items:
            for bi in b.items:
                enq_item = getattr(bi, 'enquiryItem', None)
                box_items.append({
                    "id": bi.id,
                    "quantity": bi.quantity,
                    "enquiryItemId": bi.enquiryItemId,
                    "enquiryItem": {
                        "id": enq_item.id,
                        "description": enq_item.description,
                        "weight": enq_item.weight,
                        "unitPrice": enq_item.unitPrice
                    } if enq_item else None
                })
        formatted_boxes.append({
            "id": b.id,
            "trackingNumber": b.trackingNumber or (s.enquiry.trackingNumber if s.enquiry else ""),
            "weight": b.weight or 0.0,
            "dimensions": b.dimensions or "",
            "length": b.length or 0.0,
            "breadth": b.breadth or 0.0,
            "height": b.height or 0.0,
            "quantity": b.quantity or 1,
            "value": b.value or 0.0,
            "multiplier": b.multiplier or 1.0,
            "items": box_items
        })

    # 8. Pickup Locations
    pickup_locs = []
    if s.pickupLocations and len(s.pickupLocations) > 0:
        for pl in s.pickupLocations:
            pickup_locs.append({"id": pl.id, "location": pl.location, "phoneNumber": getattr(pl, 'phoneNumber', '') or ""})
    elif s.enquiry and s.enquiry.pickupLocations and len(s.enquiry.pickupLocations) > 0:
        for pl in s.enquiry.pickupLocations:
            pickup_locs.append({"id": pl.id, "location": pl.location, "phoneNumber": getattr(pl, 'phoneNumber', '') or ""})

    # 9. Enquiry Details
    enquiry_details = None
    if s.enquiry:
        enquiry_items = []
        if s.enquiry.items:
            for item in s.enquiry.items:
                enquiry_items.append({
                    "id": item.id,
                    "description": item.description or "",
                    "weight": item.weight or 0.0,
                    "value": item.value or 0.0,
                    "quantity": item.quantity or 1,
                    "unitPrice": item.unitPrice or 0.0,
                    "hsCode": item.hsCode or "",
                    "totalValue": item.totalValue or 0.0
                })
        enquiry_details = {
            "id": s.enquiry.id,
            "trackingNumber": s.enquiry.trackingNumber or "",
            "senderName": sender_name,
            "senderPhone": sender_phone,
            "receiverName": receiver_name,
            "receiverTelephone": receiver_phone,
            "destinationLocation": s.enquiry.destinationLocation or dest_country_name,
            "status": s.enquiry.status,
            "items": enquiry_items,
            "boxes": formatted_boxes,
            "customer": {
                "id": s.enquiry.customer.id,
                "name": s.enquiry.customer.name,
                "organizationName": cust_org
            } if s.enquiry.customer else None
        }

    # Sibling shipments (if enquiry was broken into multiple HAWBs)
    sibling_shipments = []
    enquiry_box_target = s.enquiry.noOfBox if (s.enquiry and s.enquiry.noOfBox) else len(formatted_boxes)
    total_enquiry_boxes = max(len(formatted_boxes), enquiry_box_target or 1, 1)
    part_badge = ""
    part_index = 1
    total_parts = 1
    if s.enquiryId and db:
        siblings = cache.siblings(s.enquiryId)
        total_parts = len(siblings)
        if total_parts > 1:
            total_enquiry_boxes = 0
            for idx, sib in enumerate(siblings, 1):
                if sib.id == s.id:
                    part_index = idx
                sib_box_count = len(sib.boxes) if sib.boxes else 0
                total_enquiry_boxes += sib_box_count
                sibling_shipments.append({
                    "id": sib.id,
                    "hawbno": sib.hawbno or f"Shipment #{sib.id}",
                    "forwardingNumber": sib.forwardingNumber or "",
                    "boxCount": sib_box_count,
                    "totalWeight": round(sum((b.weight or 0.0) for b in (sib.boxes or [])), 2),
                    "status": sib.status
                })
            part_badge = f"Part {part_index} of {total_parts}"

    return {
        "id": s.id,
        "status": s.status,
        "enquiryId": s.enquiryId,
        "customerId": s.customerId,
        "mawbId": s.mawbId,
        "forwardingCompanyId": s.forwardingCompanyId,
        "serviceId": s.serviceId,
        "countryId": country_id,
        "agent": s.agent or "",
        "agentCode": agent_code,
        "agentId": agent_id,
        "forwardingNumber": s.forwardingNumber or "",
        "agentShipmentNumber": s.agentShipmentNumber,
        "hawbno": s.hawbno or "",
        "hawbNumber": s.hawbno or "",
        "note": s.note or "",
        "trackingMode": getattr(s, "trackingMode", "MANUAL") or "MANUAL",
        "customManifestHub": getattr(s, "customManifestHub", None) or "",
        "createdAt": s.createdAt.isoformat() if s.createdAt else None,
        "updatedAt": s.updatedAt.isoformat() if s.updatedAt else None,

        # Multi-HAWB partition details:
        "siblingShipments": sibling_shipments,
        "totalEnquiryBoxes": total_enquiry_boxes,
        "noOfBox": len(formatted_boxes) or total_enquiry_boxes,
        "boxCount": len(formatted_boxes) or total_enquiry_boxes,
        "weight": round(sum((b.get("weight", 0.0) or 0.0) for b in formatted_boxes), 2) or (s.enquiry.weight if s.enquiry else 0.0),
        "partBadge": part_badge,
        "partIndex": part_index,
        "totalParts": total_parts,
        "isSplitHawb": total_parts > 1,

        # Top-level flattened properties for table & details drawer:
        "customerName": distinct_customer_name or cust_name,
        "customerPhone": customer_phone,
        "customerEmail": cust_email,
        "senderName": sender_name,
        "senderPhone": sender_phone,
        "senderOrganization": sender_org,
        "receiverName": receiver_name,
        "reciverName": receiver_name,
        "receiverCountry": dest_country_name,
        "destinationCountryName": dest_country_name,
        "forwardingCompanyName": fc_name,
        "serviceName": service_name,
        "mawbNumber": mawb_number,

        # Nested models & alias keys:
        "customer": {
            "id": s.customer.id if s.customer else (s.enquiry.customer.id if (s.enquiry and s.enquiry.customer) else None),
            "name": cust_name,
            "phone": customer_phone,
            "email": cust_email,
            "organizationName": cust_org
        } if (s.customer or (s.enquiry and s.enquiry.customer)) else None,
        "country": {
            "id": country_id,
            "name": dest_country_name
        } if country_id else None,
        "mawb": mawb_details,
        "mawbDetails": mawb_details,
        "forwardingCompany": {
            "id": s.forwardingCompany.id,
            "name": fc_name
        } if s.forwardingCompany else None,
        "service": {
            "id": s.service.id,
            "name": service_name
        } if s.service else None,
        "enquiry": enquiry_details,
        "enquiryDetails": enquiry_details,
        "boxes": formatted_boxes,
        "boxDetails": formatted_boxes,
        "pickupLocations": pickup_locs,
        "transitPoints": [
            {
                "id": tp.id,
                "location": tp.location,
                "country": tp.country.name if tp.country else None,
                "timestamp": tp.timestamp.isoformat() if tp.timestamp else None
            } for tp in (s.transitPoints or [])
        ]
    }

def parse_multi_search_terms(search: Optional[str]) -> List[str]:
    if not search:
        return []
    cleaned = search.strip()
    raw_tokens = [t.strip().strip("()[]\"'") for t in cleaned.split(",")]
    return [t for t in raw_tokens if t]

def build_shipment_token_filters(token: str):
    s = f"%{token}%"
    filters = [
        Shipment.hawbno.ilike(s),
        Shipment.forwardingNumber.ilike(s),
        Shipment.status.ilike(s),
        Shipment.agent.ilike(s),
        Shipment.note.ilike(s),
        Shipment.customManifestHub.ilike(s),
        Enquiry.trackingNumber.ilike(s),
        Enquiry.senderName.ilike(s),
        Enquiry.receiverName.ilike(s),
        Enquiry.receiverCountry.ilike(s),
        Enquiry.destinationLocation.ilike(s),
        Enquiry.senderPhone.ilike(s),
        Enquiry.receiverTelephone.ilike(s),
        Customer.name.ilike(s),
        Customer.organizationName.ilike(s),
        Customer.phone.ilike(s),
        Customer.email.ilike(s),
        MAWB.mawbNumber.ilike(s),
        ForwardingCompany.name.ilike(s)
    ]
    if token.isdigit():
        try:
            val_int = int(token)
            filters.append(Shipment.id == val_int)
            filters.append(Shipment.agentShipmentNumber == val_int)
        except ValueError:
            pass
    return filters

@router.get("")
@router.get("/")
def get_all_shipments(
    page: int = Query(1, ge=1),
    limit: int = Query(10, ge=1),
    status: Optional[str] = None,
    search: Optional[str] = None,
    customManifestHub: Optional[str] = None,
    _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)
):
    query = db.query(Shipment)

    if status:
        status_list = [st.strip().upper() for st in status.split(",") if st.strip()]
        if len(status_list) == 1:
            query = query.filter(func.upper(Shipment.status) == status_list[0])
        elif len(status_list) > 1:
            query = query.filter(func.upper(Shipment.status).in_(status_list))

    if customManifestHub and customManifestHub.strip():
        chub = customManifestHub.strip().upper()
        if chub == "UNASSIGNED":
            query = query.filter((Shipment.customManifestHub == None) | (Shipment.customManifestHub == ""))
        else:
            query = query.filter(func.upper(Shipment.customManifestHub) == chub)

    if search:
        tokens = parse_multi_search_terms(search)
        if tokens:
            query = query.outerjoin(Shipment.enquiry).outerjoin(Shipment.customer).outerjoin(Shipment.mawb).outerjoin(Shipment.forwardingCompany)
            if len(tokens) == 1:
                token_filters = build_shipment_token_filters(tokens[0])
                query = query.filter(or_(*token_filters)).distinct()
            else:
                and_conds = [or_(*build_shipment_token_filters(t)) for t in tokens]
                or_conds = [or_(*build_shipment_token_filters(t)) for t in tokens]

                # Check if a single record satisfies ALL tokens (same row match e.g. sendername, tracking)
                has_and_match = query.filter(and_(*and_conds)).first() is not None
                if has_and_match:
                    query = query.filter(and_(*and_conds)).distinct()
                else:
                    query = query.filter(or_(*or_conds)).distinct()

    total_records = query.count()
    total_pages = (total_records + limit - 1) // limit if limit > 0 else 1
    shipments = (query.options(*shipment_list_options())
                 .order_by(Shipment.createdAt.desc(), Shipment.id.desc())
                 .offset((page - 1) * limit).limit(limit).all())
    cache = ShipmentFormatCache(db)
    cache.preload_page(shipments)

    return {
        "pagination": {
            "page": page,
            "limit": limit,
            "totalItems": total_records,
            "totalRecords": total_records,
            "totalPages": total_pages,
            "hasNextPage": page < total_pages,
            "hasNext": page < total_pages,
            "hasPreviousPage": page > 1,
            "hasPrev": page > 1
        },
        "data": [format_shipment_response(s, db, cache) for s in shipments]
    }

def resolve_valid_customer_id(db: Session, enquiry: Enquiry) -> int:
    """
    Safely resolves a customer ID that is guaranteed to exist in the database.
    Prevents ForeignKeyViolation on shipments.customerId.
    """
    # 1. Check if enquiry.customerId points to an existing Customer
    if enquiry.customerId:
        c = db.query(Customer).filter(Customer.id == enquiry.customerId).first()
        if c:
            return c.id

    # 2. Check if senderPhone or senderEmail matches an existing Customer
    p = (enquiry.senderPhone or "").strip()
    e = (enquiry.senderEmail or "").strip()
    if p or e:
        conds = []
        if p:
            conds.append(Customer.phone == p)
        if e and "@" in e:
            conds.append(Customer.email == e)
        if conds:
            c = db.query(Customer).filter(or_(*conds)).first()
            if c:
                return c.id

    # 2.5. Check if senderName matches an existing Customer (e.g. CSD created enquiry for app customer)
    name = (enquiry.senderName or "").strip()
    if name:
        c = db.query(Customer).filter(Customer.name.ilike(name)).first()
        if c:
            return c.id

    # 3. Check customer with id=1
    c1 = db.query(Customer).filter(Customer.id == 1).first()
    if c1:
        return c1.id

    # 4. Check first available customer in database
    c_first = db.query(Customer).order_by(Customer.id.asc()).first()
    if c_first:
        return c_first.id

    # 5. Create default fallback customer on the fly
    try:
        first_country = db.query(Country).first()
        c_id = first_country.id if first_country else 184
        fallback_cust = Customer(
            id=1,
            name=enquiry.senderName or "NetPack Walk-in / Direct Shipper",
            phone=enquiry.senderPhone or "+977 15339942",
            email=enquiry.senderEmail or "walkin@netpacklogistic.com",
            countryId=c_id,
            address1=enquiry.senderAddressLine1 or "Kathmandu HQ"
        )
        db.add(fallback_cust)
        db.commit()
        db.refresh(fallback_cust)
        return fallback_cust.id
    except Exception:
        db.rollback()
        c_any = db.query(Customer).first()
        if c_any:
            return c_any.id
        return 1


def resolve_valid_country_id(db: Session, enquiry: Enquiry) -> Optional[int]:
    """Safely resolves countryId to the receiver/destination country to avoid foreign key errors."""
    sender_c = (enquiry.senderCountry or "Nepal").strip().lower()
    # 1. Match Country record by receiverCountry name
    if enquiry.receiverCountry and enquiry.receiverCountry.strip():
        c = db.query(Country).filter(Country.name.ilike(enquiry.receiverCountry.strip())).first()
        if c:
            return c.id
    # 2. Match Country record by destinationLocation if not sender country
    if enquiry.destinationLocation and enquiry.destinationLocation.strip():
        c = db.query(Country).filter(Country.name.ilike(enquiry.destinationLocation.strip())).first()
        if c and c.name.strip().lower() != sender_c:
            return c.id
    # 3. Use destinationCountry foreign key only if it does not point to sender country
    if enquiry.destinationCountry:
        c = db.query(Country).filter(Country.id == enquiry.destinationCountry).first()
        if c and c.name.strip().lower() != sender_c:
            return c.id
    # 4. Check enquiry.country relation if not sender country
    if enquiry.country and enquiry.country.name and enquiry.country.name.strip().lower() != sender_c:
        return enquiry.country.id
    # 5. Partial match on receiverCountry
    if enquiry.receiverCountry and enquiry.receiverCountry.strip():
        c = db.query(Country).filter(Country.name.ilike(f"%{enquiry.receiverCountry.strip()}%")).first()
        if c:
            return c.id
    # 6. Fallback
    if enquiry.destinationCountry:
        c = db.query(Country).filter(Country.id == enquiry.destinationCountry).first()
        if c:
            return c.id
    return None


_PRE_SHIPMENT = ("ENQUIRY_GENERATED", "PENDING", "ASSIGNED_FOR_PICKUP", "PICKED_UP", "PACKED", "WT_DIMENSION_VERIFIED", None, "")


def _repush_existing(db: Session, enquiry: Enquiry) -> Shipment:
    """
    Push again an enquiry that already has shipment(s), e.g. after an edit:
    - boxes already on a HAWB stay where they are (a split stays split)
    - only boxes with no HAWB are put on the main (first) shipment
    - shipments that were moved back to an earlier status return to SHIPMENT_CREATED
    Nothing new is created, so pushing twice can't duplicate anything.
    """
    shipments = sorted(enquiry.shipments, key=lambda sh: sh.id)
    main = shipments[0]
    loose = db.query(Box).filter(Box.enquiryId == enquiry.id, Box.shipmentId.is_(None)).order_by(Box.id).all()
    if loose:
        on_main = db.query(Box).filter(Box.shipmentId == main.id).count()
        for i, b in enumerate(loose, 1):
            b.shipmentId = main.id
            if main.hawbno:
                b.trackingNumber = f"{main.hawbno}-{on_main + i}"
    for sh in shipments:
        if (sh.status or "").upper() in _PRE_SHIPMENT:
            sh.status = "SHIPMENT_CREATED"
    if (enquiry.status or "").upper() in _PRE_SHIPMENT:
        enquiry.status = "SHIPMENT_CREATED"
    db.commit()
    db.refresh(main)
    return main


@router.post("/from-enquiry/{enquiryId}")
def create_shipment_from_enquiry(
    enquiryId: int,
    staff: RequesterIdentity = Depends(require_shipments_staff),
    db: Session = Depends(get_db)
):
    enquiry = db.query(Enquiry).filter(Enquiry.id == enquiryId).first()
    if not enquiry:
        raise HTTPException(status_code=404, detail="Enquiry not found")

    existing = db.query(Shipment).filter(Shipment.enquiryId == enquiry.id).first()
    if existing:
        main = _repush_existing(db, enquiry)
        return {"message": "Shipment already exists for this enquiry; boxes and status brought up to date",
                "shipment": format_shipment_response(main, db)}

    cust_id = resolve_valid_customer_id(db, enquiry)
    cntry_id = resolve_valid_country_id(db, enquiry)

    if not enquiry.customerId and cust_id:
        enquiry.customerId = cust_id

    try:
        shipment = Shipment(
            enquiryId=enquiry.id,
            customerId=cust_id,
            countryId=cntry_id,
            status="SHIPMENT_CREATED",
            agent=None,
            hawbno=None,
            agentShipmentNumber=None
        )
        db.add(shipment)
        db.commit()
        db.refresh(shipment)
    except Exception as e:
        db.rollback()
        print(f"[Error] Failed to create shipment from enquiry {enquiryId}: {e}")
        raise HTTPException(status_code=500, detail=f"Failed to create shipment: {str(e)}")

    # Associate enquiry boxes to shipment (or generate if missing)
    if not enquiry.boxes or len(enquiry.boxes) == 0:
        box_count = enquiry.noOfBox or 1
        per_box_wt = round((enquiry.weight or 1.0) / box_count, 2)
        for idx in range(1, box_count + 1):
            box = Box(
                enquiryId=enquiry.id,
                shipmentId=shipment.id,
                trackingNumber=f"{enquiry.trackingNumber or 'NP'}-{idx}",
                weight=per_box_wt,
                dimensions="30x20x20",
                length=30.0,
                breadth=20.0,
                height=20.0,
                multiplier=1.0,
                quantity=1
            )
            db.add(box)
        try:
            db.commit()
        except Exception:
            db.rollback()
    else:
        for b in enquiry.boxes:
            b.shipmentId = shipment.id
        try:
            db.commit()
        except Exception:
            db.rollback()

    # Copy pickup locations if any
    if enquiry.pickupLocations:
        for pl in enquiry.pickupLocations:
            loc_str = pl.location or enquiry.senderAddressLine1 or "NetPack Central Warehouse"
            if loc_str:
                db.add(ShipmentPickUpLocation(shipmentId=shipment.id, location=loc_str))
        try:
            db.commit()
        except Exception:
            db.rollback()

    enquiry.status = "SHIPMENT_CREATED"
    try:
        db.commit()
    except Exception:
        db.rollback()

    return {"message": "Shipment created successfully", "shipment": format_shipment_response(shipment, db)}


@router.post("/from-enquiries")
def create_multiple_shipments_from_enquiries(
    payload: Any = Body(...),
    staff: RequesterIdentity = Depends(require_shipments_staff),
    db: Session = Depends(get_db)
):
    # Safely extract IDs from dict, object, or raw list
    raw_ids = []
    if isinstance(payload, dict):
        raw_ids = payload.get("enquiryIds") or payload.get("ids") or []
    elif isinstance(payload, list):
        raw_ids = payload
    elif hasattr(payload, "enquiryIds"):
        raw_ids = getattr(payload, "enquiryIds") or getattr(payload, "ids") or []

    created = []
    errors = []
    
    for raw_id in raw_ids:
        try:
            eid = int(raw_id)
        except (ValueError, TypeError):
            continue

        enquiry = db.query(Enquiry).filter(Enquiry.id == eid).first()
        if not enquiry:
            continue

        try:
            if enquiry.shipments:
                _repush_existing(db, enquiry)
                continue
            s = db.query(Shipment).filter(Shipment.enquiryId == enquiry.id).first()
            if not s:
                cust_id = resolve_valid_customer_id(db, enquiry)
                cntry_id = resolve_valid_country_id(db, enquiry)

                s = Shipment(
                    enquiryId=enquiry.id,
                    customerId=cust_id,
                    countryId=cntry_id,
                    status="SHIPMENT_CREATED",
                    agent=None,
                    hawbno=None,
                    agentShipmentNumber=None
                )
                db.add(s)
                db.commit()
                db.refresh(s)

            # Associate all enquiry boxes with shipment (or generate if missing)
            if not enquiry.boxes or len(enquiry.boxes) == 0:
                box_count = enquiry.noOfBox or 1
                per_box_wt = round((enquiry.weight or 1.0) / box_count, 2)
                for idx in range(1, box_count + 1):
                    box = Box(
                        enquiryId=enquiry.id,
                        shipmentId=s.id,
                        trackingNumber=f"{enquiry.trackingNumber or 'NP'}-{idx}",
                        weight=per_box_wt,
                        dimensions="30x20x20",
                        length=30.0,
                        breadth=20.0,
                        height=20.0,
                        multiplier=1.0,
                        quantity=1
                    )
                    db.add(box)
                db.commit()
            else:
                for b in enquiry.boxes:
                    b.shipmentId = s.id
                db.commit()

            # Copy pickup locations safely if none exist
            if enquiry.pickupLocations and (not s.pickupLocations or len(s.pickupLocations) == 0):
                for pl in enquiry.pickupLocations:
                    loc_str = pl.location or enquiry.senderAddressLine1 or "NetPack Central Warehouse"
                    if loc_str:
                        db.add(ShipmentPickUpLocation(shipmentId=s.id, location=loc_str))
                db.commit()

            enquiry.status = "SHIPMENT_CREATED"
            db.commit()
            created.append(s)
        except Exception as e:
            db.rollback()
            print(f"[Error] Failed to push enquiry {eid} to shipment: {e}")
            errors.append(f"Enquiry {eid}: {str(e)}")

    if not created and errors:
        raise HTTPException(status_code=500, detail=f"Failed to push enquiries to shipments: {', '.join(errors)}")

    return {
        "message": f"{len(created)} shipments created successfully",
        "createdCount": len(created),
        "errors": errors
    }

@router.get("/getagentshipmentHAWBNO")
def get_agent_shipment_hawbno(
    agentId: Optional[str] = Query(None),
    agentCode: Optional[str] = Query(None),
    count: Optional[int] = Query(1),
    _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)
):
    code = agentCode
    if not code and agentId:
        try:
            aid = int(agentId)
            agent = db.query(Agent).filter(Agent.id == aid).first()
            if agent:
                code = agent.code
        except (ValueError, TypeError):
            pass
    if not code:
        code = "NET"

    res = compute_next_hawb_for_agent(db, code, count=count or 1)
    return res

@router.get("/location-history")
def get_location_history(shipmentId: Optional[int] = None, _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)):
    if shipmentId:
        return db.query(TransitPoint).filter(TransitPoint.shipmentId == shipmentId).order_by(TransitPoint.timestamp.desc()).all()
    return db.query(TransitPoint).order_by(TransitPoint.timestamp.desc()).limit(100).all()

@router.get("/{id}")
@router.get("/getById/{id}")
def get_shipment_by_id(id: int, _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)):
    s = db.query(Shipment).filter(Shipment.id == id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Shipment not found")
    return format_shipment_response(s, db)

@router.put("/{id}")
def update_shipment(
    id: int,
    payload: ShipmentUpdateRequest,
    staff: RequesterIdentity = Depends(require_shipments_staff),
    db: Session = Depends(get_db)
):
    s = db.query(Shipment).filter(Shipment.id == id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Shipment not found")

    old_fc_name = s.forwardingCompany.name if s.forwardingCompany else None
    old_fwd_no = s.forwardingNumber

    if payload.status is not None:
        s.status = payload.status
        if s.enquiry:
            s.enquiry.status = payload.status

    if payload.forwardingCompanyId is not None:
        try:
            s.forwardingCompanyId = int(payload.forwardingCompanyId) if payload.forwardingCompanyId else None
        except (ValueError, TypeError):
            pass

    if payload.serviceId is not None:
        try:
            s.serviceId = int(payload.serviceId) if payload.serviceId else None
        except (ValueError, TypeError):
            pass

    if payload.mawbId is not None:
        try:
            mid = int(payload.mawbId) if payload.mawbId else None
            s.mawbId = mid
            if s.enquiry:
                s.enquiry.mawbId = mid
        except (ValueError, TypeError):
            pass

    if payload.forwardingNumber is not None:
        clean_fwd = payload.forwardingNumber.strip()
        s.forwardingNumber = clean_fwd if clean_fwd else None

    if payload.note is not None:
        clean_note = payload.note.strip()
        s.note = clean_note
        if clean_note:
            # Memorize/store as milestone checkpoint if not duplicate
            last_te = db.query(TrackingEvent).filter(
                TrackingEvent.shipmentId == s.id,
                TrackingEvent.source == "MANUAL_NOTE"
            ).order_by(TrackingEvent.id.desc()).first()

            if not last_te or last_te.activity != clean_note:
                dest_country = (s.enquiry.receiverCountry if (s.enquiry and s.enquiry.receiverCountry) else (s.country.name if s.country else "Destination Hub"))
                tr_no = s.hawbno or (s.enquiry.trackingNumber if s.enquiry else None) or s.forwardingNumber or f"NET-{s.id}"

                # Anchor manual note to the exact milestone status
                note_status = s.status or "IN_TRANSIT"
                lower_note = clean_note.lower()
                if any(kw in lower_note for kw in ("customs", "booking", "airline", "flight", "awating", "awaiting", "confirm", "route", "in transit")):
                    note_status = "IN_TRANSIT"
                elif any(kw in lower_note for kw in ("hub", "port", "terminal", "landed", "cleared through", "arrived at hub")):
                    note_status = "ARRIVED_AT_HUB"
                elif any(kw in lower_note for kw in ("warehouse", "pickup", "picked up", "weigh", "dimension")):
                    note_status = "PICKED_UP"

                loc = "" if note_status == "IN_TRANSIT" else ("Kathmandu, Nepal" if note_status in ("ENQUIRY_GENERATED", "PICKED_UP", "SHIPMENT_CREATED") else f"{dest_country} Hub / Transit")
                te = TrackingEvent(
                    shipmentId=s.id,
                    trackingNumber=tr_no,
                    status=note_status,
                    activity=clean_note,
                    location=loc,
                    checkpointTime=datetime.utcnow(),
                    source="MANUAL_NOTE"
                )
                db.add(te)

    # Agent update & HAWB generation
    if payload.agentId is not None:
        try:
            aid = int(payload.agentId)
            agent_obj = db.query(Agent).filter(Agent.id == aid).first()
            if agent_obj:
                s.agent = agent_obj.code
        except (ValueError, TypeError):
            pass
    elif payload.agent is not None:
        s.agent = payload.agent

    # HAWB assignment
    hawb = payload.hawbNumber or payload.hawbno
    if hawb:
        s.hawbno = hawb
    elif s.agent and not s.hawbno:
        hawb_res = compute_next_hawb_for_agent(db, s.agent)
        s.hawbno = hawb_res["hawbno"]
        s.agentShipmentNumber = hawb_res["nextSequence"]

    if payload.reciverName and s.enquiry:
        s.enquiry.receiverName = payload.reciverName

    if payload.customManifestHub is not None:
        raw_hub = payload.customManifestHub.strip().upper()
        s.customManifestHub = raw_hub if (raw_hub and raw_hub != "NONE") else None

    # Auto tracking mode: API if valid MAWB or forwarding number is provided, else MANUAL
    has_valid_mawb = bool(
        s.mawb and s.mawb.mawbNumber and
        "custom" not in (s.mawb.mawbNumber or "").lower() and
        "manifest" not in (s.mawb.mawbNumber or "").lower()
    )
    has_fwd = bool(s.forwardingNumber and str(s.forwardingNumber).strip())
    auto_mode = "API" if (has_valid_mawb or has_fwd) else "MANUAL"
    s.trackingMode = auto_mode
    if s.enquiry:
        s.enquiry.trackingMode = auto_mode

    db.commit()
    db.refresh(s)

    # Immediately register with TrackingMore & sync live events so tracking is active instantly
    if s.forwardingNumber and str(s.forwardingNumber).strip() and trackingmore_service.is_configured:
        try:
            fwd_clean = str(s.forwardingNumber).strip()
            c_name = s.forwardingCompany.name if s.forwardingCompany else None
            cust_name = s.customer.name if s.customer else (s.enquiry.senderName if s.enquiry else None)

            # If carrier company changed or was specified, update in TrackingMore
            if c_name:
                new_slug = trackingmore_service.normalize_courier_code(c_name)
                old_slug = trackingmore_service.normalize_courier_code(old_fc_name) if old_fc_name else None
                if new_slug and new_slug != old_slug:
                    trackingmore_service.modify_courier(
                        tracking_number=fwd_clean,
                        new_courier_code=new_slug,
                        current_courier_code=old_slug
                    )

            from services.trackingmore_service import forget_refusal
            forget_refusal(fwd_clean)  # staff edited it: try again even if refused before
            trackingmore_service.create_tracking(
                tracking_number=fwd_clean,
                courier_code=c_name,
                customer_name=cust_name,
                title=f"NetPack {s.hawbno or fwd_clean}",
                **trackingmore_service.extras_for_shipment(s),
            )
            tracking_registry.sync_tracking_live(db, s)
            db.refresh(s)
        except Exception as tm_err:
            logger.warning(f"Failed auto-registering TrackingMore for {s.forwardingNumber}: {tm_err}")

    return {"message": "Shipment updated successfully", "shipment": format_shipment_response(s, db)}

@router.patch("/{id}/status")
def update_shipment_status(
    id: int,
    payload: ShipmentStatusUpdateRequest,
    background_tasks: BackgroundTasks = None,
    staff: RequesterIdentity = Depends(require_shipments_staff),
    db: Session = Depends(get_db)
):
    s = db.query(Shipment).filter(Shipment.id == id).first()
    if not s:
        # Fallback: check if id is an enquiryId
        e = db.query(Enquiry).filter(Enquiry.id == id).first()
        if e:
            if e.shipments:
                s = e.shipments[0]
            else:
                e.status = payload.status
                if payload.note and payload.note.strip():
                    e.note = payload.note.strip()
                if e.customerId:
                    if payload.status == "OUT_FOR_DELIVERY":
                        notif_title = "Out for Delivery 🚚"
                        notif_body = f"Your parcel ({e.trackingNumber}) is out for delivery with our courier driver and will arrive today."
                    elif payload.status == "DELIVERED":
                        notif_title = "Shipment Delivered 🎉"
                        notif_body = f"Your parcel ({e.trackingNumber}) has been successfully delivered."
                    else:
                        notif_title = f"Shipment Status: {payload.status.replace('_', ' ').title()}"
                        notif_body = f"Your package {e.trackingNumber} is now {payload.status.replace('_', ' ').title()}."

                    db.add(Notification(
                        title=notif_title,
                        body=notif_body,
                        customerId=e.customerId,
                        scope="SPECIFIC_CUSTOMER",
                        isRead=False
                    ))
                if payload.status == "OUT_FOR_DELIVERY":
                    try:
                        send_shipment_out_for_delivery_notification(e, background_tasks)
                    except Exception as mail_err:
                        print(f"[Out For Delivery Email Error] {mail_err}")
                elif payload.status == "DELIVERED":
                    try:
                        send_shipment_delivery_notification(e, background_tasks)
                    except Exception as mail_err:
                        print(f"[Delivery Email Error] {mail_err}")
                db.commit()
                return {"message": "Enquiry status updated successfully", "status": e.status, "note": getattr(e, "note", None)}
    if not s:
        raise HTTPException(status_code=404, detail="Shipment not found")
    s.status = payload.status
    if s.enquiry:
        s.enquiry.status = payload.status

    cust_id = s.customerId or (s.enquiry.customerId if s.enquiry else None)
    tr_no = s.hawbno or (s.enquiry.trackingNumber if s.enquiry else None) or s.forwardingNumber or f"NET-{s.id}"

    if cust_id:
        if payload.status == "OUT_FOR_DELIVERY":
            notif_title = "Out for Delivery 🚚"
            notif_body = f"Your parcel ({tr_no}) is out for delivery with our courier driver and will arrive today."
        elif payload.status == "DELIVERED":
            notif_title = "Shipment Delivered 🎉"
            notif_body = f"Your parcel ({tr_no}) has been successfully delivered."
        else:
            notif_title = f"Shipment Status: {payload.status.replace('_', ' ').title()}"
            notif_body = f"Your consignment {tr_no} is now {payload.status.replace('_', ' ').title()}."

        try:
            db.add(Notification(
                title=notif_title,
                body=notif_body,
                customerId=cust_id,
                scope="SPECIFIC_CUSTOMER",
                isRead=False
            ))
        except Exception as notif_err:
            print(f"[Notification Error] {notif_err}")

    if payload.status == "OUT_FOR_DELIVERY":
        try:
            send_shipment_out_for_delivery_notification(s, background_tasks)
        except Exception as mail_err:
            print(f"[Out For Delivery Email Error] {mail_err}")
    elif payload.status == "DELIVERED":
        try:
            send_shipment_delivery_notification(s, background_tasks)
        except Exception as mail_err:
            print(f"[Delivery Email Error] {mail_err}")

    if payload.note and payload.note.strip():
        clean_note = payload.note.strip()
        s.note = clean_note
        dest_country = (s.enquiry.receiverCountry if (s.enquiry and s.enquiry.receiverCountry) else (s.country.name if s.country else "Destination Hub"))
        loc = payload.location or ("Kathmandu, Nepal" if payload.status in ("ENQUIRY_GENERATED", "PICKED_UP", "SHIPMENT_CREATED") else f"{dest_country} Hub / Transit")
        te = TrackingEvent(
            shipmentId=s.id,
            trackingNumber=tr_no,
            status=payload.status,
            activity=clean_note,
            location=loc,
            checkpointTime=datetime.utcnow(),
            source="MANUAL_NOTE"
        )
        db.add(te)

    db.commit()

    # Automatically query and sync carrier API scans if forwarding number exists and status is progressed
    if s.forwardingNumber and str(s.forwardingNumber).strip() and trackingmore_service.is_configured:
        try:
            tracking_registry.sync_tracking_live(db, s)
            db.refresh(s)
        except Exception as sync_err:
            logger.warning(f"Status update carrier sync warning for shipment {s.id}: {sync_err}")

    return {"message": "Status updated successfully", "status": s.status, "note": getattr(s, "note", None)}

@router.post("/bulk-status-change")
def bulk_update_status(
    payload: BulkStatusChangeRequest,
    background_tasks: BackgroundTasks = None,
    staff: RequesterIdentity = Depends(require_shipments_staff),
    db: Session = Depends(get_db)
):
    raw_ids = payload.shipmentIds or payload.id or payload.ids or getattr(payload, "shipment_ids", None) or []
    updated_count = 0
    for raw_id in raw_ids:
        try:
            sid = int(raw_id)
        except (ValueError, TypeError):
            continue
        s = db.query(Shipment).filter(Shipment.id == sid).first()
        if s:
            s.status = payload.status
            if s.enquiry:
                s.enquiry.status = payload.status
            cust_id = s.customerId or (s.enquiry.customerId if s.enquiry else None)
            tr_no = s.hawbno or (s.enquiry.trackingNumber if s.enquiry else None) or s.forwardingNumber or f"NET-{s.id}"
            if cust_id:
                if payload.status == "OUT_FOR_DELIVERY":
                    b_title = "Out for Delivery 🚚"
                    b_body = f"Your parcel ({tr_no}) is out for delivery with our courier driver and will arrive today."
                elif payload.status == "DELIVERED":
                    b_title = "Shipment Delivered 🎉"
                    b_body = f"Your parcel ({tr_no}) has been successfully delivered."
                else:
                    b_title = f"Shipment Status: {payload.status.replace('_', ' ').title()}"
                    b_body = f"Your consignment {tr_no} is now {payload.status.replace('_', ' ').title()}."

                try:
                    db.add(Notification(
                        title=b_title,
                        body=b_body,
                        customerId=cust_id,
                        scope="SPECIFIC_CUSTOMER",
                        isRead=False
                    ))
                except Exception as notif_err:
                    print(f"[Bulk Notification Error] {notif_err}")

            if payload.status == "OUT_FOR_DELIVERY":
                try:
                    send_shipment_out_for_delivery_notification(s, background_tasks)
                except Exception as mail_err:
                    print(f"[Bulk Out For Delivery Email Error] {mail_err}")
            elif payload.status == "DELIVERED":
                try:
                    send_shipment_delivery_notification(s, background_tasks)
                except Exception as mail_err:
                    print(f"[Bulk Delivery Email Error] {mail_err}")
            updated_count += 1
    db.commit()
    return {"message": f"{updated_count} shipments status updated successfully"}

@router.post("/bulk-assign-custom-manifest")
def bulk_assign_custom_manifest(
    payload: BulkAssignCustomManifestRequest,
    staff: RequesterIdentity = Depends(require_shipments_staff),
    db: Session = Depends(get_db)
):
    raw_ids = payload.shipmentIds or payload.id or payload.ids or []
    hub_code = payload.customManifestHub.strip().upper() if payload.customManifestHub else ""
    updated_count = 0
    for raw_id in raw_ids:
        try:
            sid = int(raw_id)
        except (ValueError, TypeError):
            continue
        s = db.query(Shipment).filter(Shipment.id == sid).first()
        if s:
            s.customManifestHub = hub_code if (hub_code and hub_code != "NONE") else None
            updated_count += 1
    db.commit()
    target_str = hub_code if (hub_code and hub_code != "NONE") else "Unassigned"
    return {"message": f"{updated_count} shipments assigned to Custom Manifest Hub '{target_str}' successfully", "updatedCount": updated_count}

@router.post("/bulk-assign-mawb")
def bulk_assign_mawb(
    payload: BulkAssignMawbRequest,
    staff: RequesterIdentity = Depends(require_shipments_staff),
    db: Session = Depends(get_db)
):
    raw_ids = payload.shipmentIds or payload.id or payload.ids or []
    mawb = None
    if payload.mawbId:
        try:
            mid = int(payload.mawbId)
            mawb = db.query(MAWB).filter(MAWB.id == mid).first()
        except (ValueError, TypeError):
            pass
    if not mawb and payload.mawbNumber and payload.mawbNumber.strip():
        clean_no = payload.mawbNumber.strip()
        mawb = db.query(MAWB).filter(MAWB.mawbNumber.ilike(clean_no)).first()
        if not mawb:
            mawb = MAWB(mawbNumber=clean_no, destination="International", departureDate=datetime.utcnow())
            db.add(mawb)
            db.flush()

    if not mawb and (payload.mawbId or payload.mawbNumber):
        raise HTTPException(status_code=404, detail="Specified MAWB not found")

    target_mawb_id = mawb.id if mawb else None
    updated_count = 0
    for raw_id in raw_ids:
        try:
            sid = int(raw_id)
        except (ValueError, TypeError):
            continue
        s = db.query(Shipment).filter(Shipment.id == sid).first()
        if s:
            s.mawbId = target_mawb_id
            if s.enquiry:
                s.enquiry.mawbId = target_mawb_id
            if mawb and "custom" not in (mawb.mawbNumber or "").lower() and "manifest" not in (mawb.mawbNumber or "").lower():
                s.trackingMode = "API"
                if s.enquiry:
                    s.enquiry.trackingMode = "API"
            updated_count += 1
    db.commit()
    target_str = mawb.mawbNumber if mawb else "None"
    return {"message": f"{updated_count} shipments linked to Airline MAWB '{target_str}' successfully", "updatedCount": updated_count}

@router.post("/batch-add-note")
def batch_add_note(payload: BatchAddNoteRequest, _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)):
    raw_ids = payload.shipmentIds or payload.id or payload.ids or getattr(payload, "shipment_ids", None) or []
    updated_count = 0
    for raw_id in raw_ids:
        try:
            sid = int(raw_id)
        except (ValueError, TypeError):
            continue
        s = db.query(Shipment).filter(Shipment.id == sid).first()
        if s:
            clean_note = (payload.note or "").strip()
            s.note = clean_note
            if clean_note:
                dest_country = (s.enquiry.receiverCountry if (s.enquiry and s.enquiry.receiverCountry) else (s.country.name if s.country else "Destination Hub"))
                tr_no = s.hawbno or (s.enquiry.trackingNumber if s.enquiry else None) or s.forwardingNumber or f"NET-{s.id}"

                # Context-aware milestone anchor
                note_status = s.status or "IN_TRANSIT"
                lower_note = clean_note.lower()
                if any(kw in lower_note for kw in ("customs", "booking", "airline", "flight", "awating", "awaiting", "confirm", "route", "in transit")):
                    note_status = "IN_TRANSIT"
                elif any(kw in lower_note for kw in ("hub", "port", "terminal", "landed", "cleared through", "arrived at hub")):
                    note_status = "ARRIVED_AT_HUB"
                elif any(kw in lower_note for kw in ("warehouse", "pickup", "picked up", "weigh", "dimension")):
                    note_status = "PICKED_UP"

                loc = "" if note_status == "IN_TRANSIT" else (f"{dest_country} Hub / Transit" if note_status in ("ARRIVED_AT_HUB", "CARRIER_SCANNED", "DELIVERED") else "Kathmandu Central Operations")

                te = TrackingEvent(
                    shipmentId=s.id,
                    trackingNumber=tr_no,
                    status=note_status,
                    activity=clean_note,
                    location=loc,
                    checkpointTime=datetime.utcnow(),
                    source="MANUAL_NOTE"
                )
                db.add(te)
            updated_count += 1
    db.commit()
    return {"message": f"Note added to {updated_count} shipments successfully"}

@router.get("/summary/{id}")
def get_shipment_summary(id: int, _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)):
    s = db.query(Shipment).filter(Shipment.id == id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Shipment not found")
    return format_shipment_response(s, db)

@router.get("/customer/{customerId}")
def get_shipments_by_customer(customerId: int, _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)):
    shipments = db.query(Shipment).options(*shipment_list_options()).filter(Shipment.customerId == customerId).all()
    cache = ShipmentFormatCache(db)
    cache.preload_page(shipments)
    return [format_shipment_response(s, db, cache) for s in shipments]


@router.post("/{id}/assign-agent")
def assign_agent_to_shipment(
    id: int,
    payload: AssignAgentRequest,
    staff: RequesterIdentity = Depends(require_shipments_staff),
    db: Session = Depends(get_db)
):
    s = db.query(Shipment).filter(Shipment.id == id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Shipment not found")

    code = payload.agentCode
    if not code and payload.agentId:
        agent = db.query(Agent).filter(Agent.id == payload.agentId).first()
        if agent:
            code = agent.code

    if not code:
        code = "NET"

    hawb_res = compute_next_hawb_for_agent(db, code)
    s.agent = code
    s.agentShipmentNumber = hawb_res["nextSequence"]
    s.hawbno = payload.hawbno or hawb_res["hawbno"]

    db.commit()
    db.refresh(s)

    return {
        "message": "Agent assigned and HAWB generated successfully",
        "shipmentId": s.id,
        "hawbno": s.hawbno,
        "agentCode": code
    }


@router.delete("/{shipmentId}")
def delete_shipment(
    shipmentId: int,
    staff: RequesterIdentity = Depends(require_shipments_staff),
    db: Session = Depends(get_db)
):
    s = db.query(Shipment).filter(Shipment.id == shipmentId).first()
    if not s:
        raise HTTPException(status_code=404, detail="Shipment not found")

    # Disallow deletion once shipment has departed or reached in-transit milestones
    st_upper = (s.status or "").strip().upper()
    locked_statuses = {
        "IN_TRANSIT", "ARRIVED_AT_HUB", "CARRIER_SCANNED", 
        "CUSTOMS_HOLD", "OUT_FOR_DELIVERY", "DELIVERED"
    }
    if st_upper in locked_statuses:
        raise HTTPException(
            status_code=400,
            detail=f"Shipment cannot be deleted: status '{s.status}' is currently in transit or completed."
        )

    enquiry_id = s.enquiryId
    enquiry = s.enquiry or (db.query(Enquiry).filter(Enquiry.id == enquiry_id).first() if enquiry_id else None)

    # Disassociate boxes linked to this shipment before deletion
    db.query(Box).filter(Box.shipmentId == shipmentId).update({"shipmentId": None}, synchronize_session=False)

    db.delete(s)
    db.flush()

    if enquiry:
        remaining_shipments = db.query(Shipment).filter(Shipment.enquiryId == enquiry.id).count()
        if remaining_shipments == 0:
            enquiry.status = "PENDING"
            enquiry.hawb = None
            enquiry.isForwarded = False

    db.commit()
    return {"message": "Shipment deleted successfully and enquiry status reset to PENDING"}



class TrackingModeUpdateRequest(BaseModel):
    trackingMode: str  # 'MANUAL' or 'API'


@router.patch("/{id}/tracking-mode")
def update_shipment_tracking_mode(
    id: int,
    payload: TrackingModeUpdateRequest,
    staff: RequesterIdentity = Depends(require_shipments_staff),
    db: Session = Depends(get_db)
):
    mode = payload.trackingMode.strip().upper()
    if mode not in ("MANUAL", "API"):
        raise HTTPException(status_code=400, detail="trackingMode must be 'MANUAL' or 'API'")

    s = db.query(Shipment).filter(Shipment.id == id).first()
    if not s:
        raise HTTPException(status_code=404, detail="Shipment not found")

    s.trackingMode = mode
    if s.enquiry:
        s.enquiry.trackingMode = mode

    db.commit()
    db.refresh(s)
    return {
        "message": f"Tracking mode updated to {mode}",
        "shipmentId": s.id,
        "trackingMode": s.trackingMode
    }


class HawbBreakGroup(BaseModel):
    isOriginal: bool = False
    hawbNumber: Optional[str] = None
    forwardingNumber: Optional[str] = None
    boxIds: List[int]


class BreakHawbRequest(BaseModel):
    agent: Optional[str] = None
    hawbGroups: List[HawbBreakGroup]


@router.post("/{id}/break-hawb")
def break_hawb_shipment(
    id: int,
    payload: BreakHawbRequest,
    staff: RequesterIdentity = Depends(require_shipments_staff),
    db: Session = Depends(get_db)
):
    """
    Partitions boxes of a shipment across multiple HAWBs.
    - Updates original shipment with its chosen boxes, hawbNumber, carrier forwardingNumber, and agent.
    - Creates new Shipment records for new HAWB groups with auto-computed or custom HAWB numbers,
      cloning metadata from the parent shipment.
    - Synchronizes box tracking numbers (e.g. {hawbno}-{pieceIndex}).
    - Avoids adding cluttering internal HAWB split milestone events to tracking timeline.
    """
    shipment = db.query(Shipment).filter(Shipment.id == id).first()
    if not shipment:
        raise HTTPException(status_code=404, detail="Shipment not found")

    if not payload.hawbGroups or len(payload.hawbGroups) < 2:
        raise HTTPException(status_code=400, detail="At least two HAWB groups are required to break a shipment")

    # Fetch all boxes belonging to this shipment or enquiry
    all_boxes = db.query(Box).filter(
        (Box.shipmentId == shipment.id) |
        ((Box.enquiryId == shipment.enquiryId) & (Box.shipmentId.is_(None))) |
        (Box.enquiryId == shipment.enquiryId)
    ).all()

    if not all_boxes:
        all_boxes = db.query(Box).filter(Box.enquiryId == shipment.enquiryId).all()

    box_dict = {b.id: b for b in all_boxes}

    # Validate that every boxId in payload exists and no duplicates
    assigned_box_ids = set()
    for group_idx, grp in enumerate(payload.hawbGroups):
        if not grp.boxIds:
            raise HTTPException(status_code=400, detail=f"HAWB group {group_idx + 1} has no boxes selected")
        for bid in grp.boxIds:
            if bid not in box_dict:
                raise HTTPException(status_code=400, detail=f"Box ID {bid} does not belong to this consignment")
            if bid in assigned_box_ids:
                raise HTTPException(status_code=400, detail=f"Box ID {bid} is assigned to more than one HAWB group")
            assigned_box_ids.add(bid)

    # Update agent if selected in wizard
    if payload.agent and payload.agent.strip():
        shipment.agent = payload.agent.strip()

    # Find the original group
    original_groups = [g for g in payload.hawbGroups if g.isOriginal]
    new_groups = [g for g in payload.hawbGroups if not g.isOriginal]

    if not original_groups:
        original_group = payload.hawbGroups[0]
        new_groups = payload.hawbGroups[1:]
    else:
        original_group = original_groups[0]

    # 1. Update the original shipment
    if original_group.hawbNumber and original_group.hawbNumber.strip():
        shipment.hawbno = original_group.hawbNumber.strip()

    if original_group.forwardingNumber is not None:
        shipment.forwardingNumber = original_group.forwardingNumber.strip() if original_group.forwardingNumber.strip() else None

    # After HAWB break/assignment, shipment status must be SHIPMENT_CREATED (or maintained if already in transit/delivered)
    if shipment.status in ("PENDING", "PICKED_UP", None):
        shipment.status = "SHIPMENT_CREATED"

    # Assign boxes to original shipment and update box tracking numbers
    for idx, bid in enumerate(original_group.boxIds, 1):
        b = box_dict[bid]
        b.shipmentId = shipment.id
        b.trackingNumber = f"{shipment.hawbno}-{idx}" if shipment.hawbno else f"NP-{shipment.id}-B{idx}"

    # A HAWB number may not belong to another consignment
    for grp in payload.hawbGroups:
        hn = (grp.hawbNumber or "").strip()
        if hn:
            other = db.query(Shipment).filter(Shipment.hawbno == hn, Shipment.enquiryId != shipment.enquiryId).first()
            if other:
                raise HTTPException(status_code=400, detail=f"HAWB {hn} already belongs to another consignment.")

    # The enquiry's other HAWB records (from an earlier split) are reused, so splitting
    # again never leaves an empty duplicate behind
    siblings = (db.query(Shipment)
                .filter(Shipment.enquiryId == shipment.enquiryId, Shipment.id != shipment.id)
                .order_by(Shipment.id).all())
    used_sibling_ids = set()

    def _reusable_sibling(hawb_number: Optional[str]):
        hn = (hawb_number or "").strip()
        if hn:
            same = next((sb for sb in siblings if sb.id not in used_sibling_ids and (sb.hawbno or "").strip() == hn), None)
            if same:
                return same
        moving = {bid for g in payload.hawbGroups for bid in g.boxIds}
        return next((sb for sb in siblings if sb.id not in used_sibling_ids
                     and not [b for b in (sb.boxes or []) if b.id not in moving]
                     and (not hn or not sb.hawbno or sb.hawbno == hn)), None)

    # 2. Create new shipment for each new group
    created_shipments = [shipment]
    for n_idx, grp in enumerate(new_groups, 1):
        reuse = _reusable_sibling(grp.hawbNumber)
        if reuse is not None:
            used_sibling_ids.add(reuse.id)
            if grp.hawbNumber and grp.hawbNumber.strip():
                reuse.hawbno = grp.hawbNumber.strip()
            if grp.forwardingNumber is not None:
                reuse.forwardingNumber = grp.forwardingNumber.strip() or None
            if reuse.status in ("PENDING", "PICKED_UP", "ENQUIRY_GENERATED", None):
                reuse.status = "SHIPMENT_CREATED"
            for b_idx, bid in enumerate(grp.boxIds, 1):
                b = box_dict[bid]
                b.shipmentId = reuse.id
                b.trackingNumber = f"{reuse.hawbno}-{b_idx}" if reuse.hawbno else f"NP-{reuse.id}-B{b_idx}"
            created_shipments.append(reuse)
            continue
        target_hawb = None
        seq_num = None
        target_agent = payload.agent.strip() if (payload.agent and payload.agent.strip()) else shipment.agent

        if grp.hawbNumber and grp.hawbNumber.strip():
            target_hawb = grp.hawbNumber.strip()
        elif target_agent:
            hawb_res = compute_next_hawb_for_agent(db, target_agent)
            target_hawb = hawb_res["hawbno"]
            seq_num = hawb_res["nextSequence"]
        else:
            target_hawb = f"{shipment.hawbno or 'NP'}-P{n_idx + 1}"

        target_status = "SHIPMENT_CREATED" if shipment.status in ("PENDING", "PICKED_UP", "SHIPMENT_CREATED", None) else shipment.status

        new_shipment = Shipment(
            enquiryId=shipment.enquiryId,
            customerId=shipment.customerId,
            countryId=shipment.countryId,
            forwardingCompanyId=shipment.forwardingCompanyId,
            serviceId=shipment.serviceId,
            mawbId=shipment.mawbId,
            agent=target_agent,
            status=target_status,
            trackingMode=shipment.trackingMode or "MANUAL",
            hawbno=target_hawb,
            forwardingNumber=grp.forwardingNumber.strip() if (grp.forwardingNumber and grp.forwardingNumber.strip()) else None,
            agentShipmentNumber=seq_num,
            note=f"Split from HAWB {shipment.hawbno or shipment.id}"
        )
        db.add(new_shipment)
        db.flush()

        # Assign boxes to new shipment and update box tracking numbers
        for b_idx, bid in enumerate(grp.boxIds, 1):
            b = box_dict[bid]
            b.shipmentId = new_shipment.id
            b.trackingNumber = f"{new_shipment.hawbno}-{b_idx}"

        # Copy pickup locations
        for pl in shipment.pickupLocations:
            db.add(ShipmentPickUpLocation(shipmentId=new_shipment.id, location=pl.location))

        created_shipments.append(new_shipment)

    db.commit()

    for s in created_shipments:
        db.refresh(s)
        if s.forwardingNumber and str(s.forwardingNumber).strip() and trackingmore_service.is_configured:
            try:
                fwd_clean = str(s.forwardingNumber).strip()
                c_name = s.forwardingCompany.name if s.forwardingCompany else None
                cust_name = s.customer.name if s.customer else (s.enquiry.senderName if s.enquiry else None)
                trackingmore_service.create_tracking(
                    tracking_number=fwd_clean,
                    courier_code=c_name,
                    customer_name=cust_name,
                    title=f"NetPack {s.hawbno or fwd_clean}",
                    **trackingmore_service.extras_for_shipment(s),
                )
                tracking_registry.sync_tracking_live(db, s)
            except Exception as tm_err:
                logger.warning(f"Failed auto-registering TrackingMore for partition {s.hawbno}: {tm_err}")

    return {
        "success": True,
        "message": f"Successfully broke shipment into {len(created_shipments)} HAWBs",
        "shipments": [format_shipment_response(s, db) for s in created_shipments]
    }

@router.post("/{id}/override-carrier")
def override_shipment_carrier_endpoint(
    id: int,
    payload: Dict[str, Any] = Body(...),
    _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)
):
    from routers.tracking import override_tracking_carrier
    return override_tracking_carrier(identifier=str(id), payload=payload, db=db, _auth=_auth)



