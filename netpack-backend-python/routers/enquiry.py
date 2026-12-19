from fastapi import APIRouter, Depends, HTTPException, Query, BackgroundTasks, Header, Body
from sqlalchemy.orm import Session, object_session, selectinload
from sqlalchemy import or_, and_, func, select
from typing import List, Optional, Any, Dict
import math
from datetime import datetime
from database import get_db
from models.enquiry import Enquiry, EnquiryItem, Box, BoxItem, PickupLocationEnquiry
from models.shipment import Shipment
from models.customer import Customer, Notification
from models.location import Country, AreaSurcharge, SurchargeRule
from models.user import User
from schemas.enquiry import (
    EnquiryCreateRequest, EnquiryStatusUpdateRequest, AddBoxItemRequest
)
from services.hawb_service import generate_tracking_number
from services.auth_service import (
    get_current_user_any,
    get_requester_identity,
    get_user_enquiry_filter,
    RequesterIdentity,
    require_portal_login,
    require_staff,
)


def _ensure_enquiry_access(db: Session, requester: RequesterIdentity, enquiry_id: int) -> None:
    """Staff may open any enquiry; business/customer accounts only their own.
    Others get 404 so they can't tell which ids exist."""
    if requester.is_staff:
        return
    visible = (db.query(Enquiry.id)
               .filter(Enquiry.id == enquiry_id, get_user_enquiry_filter(requester))
               .first())
    if not visible:
        raise HTTPException(status_code=404, detail="Enquiry not found")
from services.email_service import (
    send_enquiry_booking_notification,
    send_shipment_delivery_notification,
    send_shipment_out_for_delivery_notification
)

router = APIRouter(prefix="/api/enquiry", tags=["Enquiry"])

def enquiry_list_options():
    """Eager-load what format_enquiry_response reads, in a few batched queries."""
    return (
        selectinload(Enquiry.shipments).selectinload(Shipment.forwardingCompany),
        selectinload(Enquiry.shipments).selectinload(Shipment.service),
        selectinload(Enquiry.customer),
        selectinload(Enquiry.country),
        selectinload(Enquiry.creator),
        selectinload(Enquiry.pickupStaff),
        selectinload(Enquiry.items),
        selectinload(Enquiry.boxes).selectinload(Box.items),
        selectinload(Enquiry.pickupLocations),
    )


def format_enquiry_response(e: Enquiry, cache=None) -> Dict[str, Any]:
    # Look up linked shipment (if enquiry has been pushed to shipment)
    shipment = e.shipments[0] if e.shipments else None
    fwd_company_name = shipment.forwardingCompany.name if (shipment and shipment.forwardingCompany) else None
    fwd_service_name = shipment.service.name if (shipment and shipment.service) else None
    fwd_number = shipment.forwardingNumber if shipment else None
    hawb_no = shipment.hawbno if shipment else None
    agent = shipment.agent if shipment else None
    shipment_id = shipment.id if shipment else None
    shipment_status = shipment.status if shipment else None

    # Resolve corporate organization and account user comprehensively
    db = object_session(e)
    if db and cache is None:
        from routers.shipments import ShipmentFormatCache
        cache = ShipmentFormatCache(db)
    org_name = getattr(e.customer, "organizationName", None) if e.customer else None
    account_name = getattr(e.customer, "name", None) if e.customer else None

    if db:
        if not org_name and e.customer and getattr(e.customer, "userId", None):
            u = cache.user_by_id(e.customer.userId)
            if u:
                if u.organizationName:
                    org_name = u.organizationName
                if not account_name:
                    account_name = u.fullName or u.name
        if not org_name and getattr(e, "createdBy", None):
            u = cache.user_by_id(e.createdBy)
            if u:
                if u.organizationName:
                    org_name = u.organizationName
                if not account_name:
                    account_name = u.fullName or u.name
        target_email = (e.senderEmail or (e.customer.email if e.customer else None) or "").strip()
        if target_email:
            if not org_name:
                u = cache.org_user_by_email(target_email)
                if u and u.organizationName:
                    org_name = u.organizationName
                    if not account_name:
                        account_name = u.fullName or u.name
            if not org_name:
                c = cache.org_customer_by_email(target_email)
                if c and c.organizationName:
                    org_name = c.organizationName
                    if not account_name:
                        account_name = c.name

    return {
        "id": e.id,
        "trackingNumber": e.trackingNumber,
        "customerId": e.customerId,
        "destinationLocation": e.destinationLocation,
        "pinCode": e.pinCode,
        "destinationCountry": e.destinationCountry,
        "noOfBox": e.noOfBox,
        "weight": e.weight,
        "status": shipment_status or e.status,
        "estimatedRate": e.estimatedRate,
        "finalRate": e.finalRate,
        "currency": e.currency,
        "createdAt": e.createdAt,
        "updatedAt": e.updatedAt,
        "senderName": e.senderName or (e.customer.name if e.customer else None),
        "senderAddressLine1": e.senderAddressLine1,
        "senderAddressLine2": e.senderAddressLine2,
        "senderPostcodeCity": e.senderPostcodeCity or f"{e.senderPostcode or getattr(e.customer, 'postcode', '') or ''} {e.senderCity or ''}".strip() or getattr(e.customer, "postcode", None) or "",
        "senderLocation": e.senderLocation,
        "senderCountry": e.senderCountry or "Nepal",
        "senderPhone": e.senderPhone or (e.customer.phone if e.customer else None),
        "senderEmail": e.senderEmail or (e.customer.email if e.customer else None),
        "senderCity": e.senderCity or getattr(e.customer, "city", None) or "Kathmandu",
        "senderPostcode": e.senderPostcode or getattr(e.customer, "postcode", None) or "",
        "receiverName": e.receiverName,
        "receiverAddressLine1": e.receiverAddressLine1,
        "receiverAddressLine2": e.receiverAddressLine2,
        "receiverPostcodeCity": e.receiverPostcodeCity,
        "receiverLocation": e.receiverLocation or e.receiverCity,
        "receiverCountry": e.receiverCountry or (e.country.name if e.country else None),
        "receivercompanyName": e.receivercompanyName,
        "receiverTelephone": e.receiverTelephone,
        "receiverEmail": e.receiverEmail,
        "receiverState": e.receiverState,
        "receiverCity": e.receiverCity,
        "receiverPostcode": e.receiverPostcode,
        "mawbId": e.mawbId or next((sh.mawbId for sh in (e.shipments or []) if sh.mawbId), None),
        "createdBy": e.createdBy,
        "forwardingCompanyName": fwd_company_name,
        "forwardingServiceName": fwd_service_name,
        "forwardingNumber": fwd_number,
        "forwardingDetails": f"{fwd_company_name}: {fwd_number}" if (fwd_company_name and fwd_number) else (fwd_company_name or fwd_number or "-"),
        "hawbNumber": hawb_no,
        "hawbno": hawb_no,
        "agent": agent,
        "shipmentId": shipment_id,
        "shipmentStatus": shipment_status,
        "weightProofImageUrl": e.weightProofImageUrl,
        "weightProofImages": [u.strip() for u in (e.weightProofImageUrl or "").split(",") if u.strip()],
        "weightProofImageCount": len([u.strip() for u in (e.weightProofImageUrl or "").split(",") if u.strip()]),
        "pickedUpAt": e.pickedUpAt.isoformat() if e.pickedUpAt else None,
        "pickedUpBy": e.pickedUpBy,
        "pickupNotes": e.pickupNotes,
        "volumetricWeight": e.volumetricWeight,
        "chargeableWeight": e.chargeableWeight,
        "trackingMode": getattr(e, "trackingMode", "MANUAL") or "MANUAL",
        "isFromCustomer": bool(getattr(e, "isFromCustomer", False)),
        "isPacked": bool(getattr(e, "isPacked", False)),
        "packedAt": e.packedAt.isoformat() if getattr(e, "packedAt", None) else None,
        "pickupRequired": bool(getattr(e, "pickupRequired", True)),
        "pickupStaffName": e.pickupStaff.fullName if e.pickupStaff else (e.pickupStaff.email if e.pickupStaff else None),
        "country": {"id": e.country.id, "name": e.country.name} if e.country else None,
        "customer": {
            "id": e.customer.id,
            "name": e.customer.name,
            "phone": e.customer.phone,
            "email": e.customer.email,
            "isOrganization": bool(org_name or getattr(e.customer, "isOrganization", False)),
            "organizationName": org_name or getattr(e.customer, "organizationName", None)
        } if e.customer else None,
        "isOrganization": bool(org_name or getattr(e.customer, "isOrganization", False) or (getattr(e.creator, "isOrganization", False) if e.creator else False)),
        "organizationName": org_name or getattr(e.customer, "organizationName", None) or (getattr(e.creator, "organizationName", None) if e.creator else None),
        "senderOrganization": org_name,
        "customerName": account_name or (e.customer.name if e.customer else (e.creator.fullName if e.creator else None)),
        "items": [
            {
                "id": i.id,
                "description": i.description,
                "weight": i.weight,
                "value": i.value,
                "quantity": i.quantity,
                "unitPrice": i.unitPrice,
                "hsCode": i.hsCode,
                "totalValue": i.totalValue
            } for i in e.items
        ],
        "boxes": [
            {
                "id": b.id,
                "trackingNumber": b.trackingNumber,
                "weight": b.weight,
                "dimensions": b.dimensions,
                "length": b.length,
                "breadth": b.breadth,
                "height": b.height,
                "multiplier": b.multiplier,
                "quantity": b.quantity,
                "value": b.value,
                "items": [
                    {
                        "id": bi.id,
                        "enquiryItemId": bi.enquiryItemId,
                        "quantity": bi.quantity,
                        "enquiryItem": {
                            "id": bi.enquiryItem.id if bi.enquiryItem else None,
                            "description": bi.enquiryItem.description if bi.enquiryItem else None,
                            "weight": bi.enquiryItem.weight if bi.enquiryItem else None,
                            "value": bi.enquiryItem.value if bi.enquiryItem else None,
                            "quantity": bi.enquiryItem.quantity if bi.enquiryItem else None,
                            "unitPrice": bi.enquiryItem.unitPrice if bi.enquiryItem else None,
                            "hsCode": bi.enquiryItem.hsCode if bi.enquiryItem else None,
                            "totalValue": bi.enquiryItem.totalValue if bi.enquiryItem else None
                        }
                    } for bi in b.items
                ]
            } for b in e.boxes
        ],
        "pickupLocations": [
            {
                "id": pl.id,
                "location": pl.location,
                "phoneNumber": pl.phoneNumber,
                "note": pl.note,
                "isPickedUp": bool(getattr(pl, "isPickedUp", False)),
                "pickedUpAt": pl.pickedUpAt.isoformat() if getattr(pl, "pickedUpAt", None) else None
            } for pl in e.pickupLocations
        ]
    }

def parse_multi_search_terms(search: Optional[str]) -> List[str]:
    if not search:
        return []
    cleaned = search.strip()
    raw_tokens = [t.strip().strip("()[]\"'") for t in cleaned.split(",")]
    return [t for t in raw_tokens if t]

def build_enquiry_token_filters(token: str):
    s = f"%{token}%"
    filters = [
        Enquiry.trackingNumber.ilike(s),
        Enquiry.senderName.ilike(s),
        Enquiry.receiverName.ilike(s),
        Enquiry.receiverTelephone.ilike(s),
        Enquiry.senderPhone.ilike(s),
        Enquiry.receiverCountry.ilike(s),
        Enquiry.destinationLocation.ilike(s),
        Enquiry.status.ilike(s),
        Customer.name.ilike(s),
        Customer.organizationName.ilike(s),
        Shipment.hawbno.ilike(s),
        Shipment.forwardingNumber.ilike(s),
        Shipment.status.ilike(s),
    ]
    # MAWB number (on the enquiry or its shipments); spaces and dashes ignored,
    # so "217-10517334", "217 1051 7334" and "21710517334" all match
    mawb_key = token.replace(" ", "").replace("-", "")
    if len(mawb_key) >= 3:
        from models.mawb import MAWB
        mawb_ids = select(MAWB.id).where(
            func.replace(func.replace(MAWB.mawbNumber, " ", ""), "-", "").ilike(f"%{mawb_key}%")
        )
        filters.append(Enquiry.mawbId.in_(mawb_ids))
        filters.append(Shipment.mawbId.in_(mawb_ids))
    if token.isdigit():
        try:
            val_int = int(token)
            filters.append(Enquiry.id == val_int)
            filters.append(Enquiry.noOfBox == val_int)
        except ValueError:
            pass
    try:
        val_float = float(token)
        filters.append(Enquiry.weight == val_float)
        filters.append(Enquiry.chargeableWeight == val_float)
    except ValueError:
        pass
    return filters

@router.get("")
@router.get("/")
def get_all_enquiries(
    page: int = Query(1, ge=1),
    limit: int = Query(10, ge=1),
    search: Optional[str] = None,
    status: Optional[str] = None,
    destinationCountry: Optional[int] = None,
    authorization: Optional[str] = Header(None),
    _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)
):
    requester = get_requester_identity(authorization, db)
    query = db.query(Enquiry)

    if requester.is_user_or_customer:
        query = query.filter(get_user_enquiry_filter(requester))

    if status:
        status_list = [st.strip().upper() for st in status.split(",") if st.strip()]
        if len(status_list) == 1:
            query = query.filter(func.upper(Enquiry.status) == status_list[0])
        elif len(status_list) > 1:
            query = query.filter(func.upper(Enquiry.status).in_(status_list))
    if destinationCountry:
        query = query.filter(Enquiry.destinationCountry == destinationCountry)
    if search:
        tokens = parse_multi_search_terms(search)
        if tokens:
            query = query.outerjoin(Enquiry.shipments).outerjoin(Enquiry.customer)
            if len(tokens) == 1:
                token_filters = build_enquiry_token_filters(tokens[0])
                query = query.filter(or_(*token_filters)).distinct()
            else:
                and_conds = [or_(*build_enquiry_token_filters(t)) for t in tokens]
                or_conds = [or_(*build_enquiry_token_filters(t)) for t in tokens]
                
                # Check if a single record satisfies ALL tokens (same row match e.g. sendername, tracking)
                has_and_match = query.filter(and_(*and_conds)).first() is not None
                if has_and_match:
                    query = query.filter(and_(*and_conds)).distinct()
                else:
                    query = query.filter(or_(*or_conds)).distinct()

    total_records = query.count()
    total_pages = (total_records + limit - 1) // limit
    enquiries = (query.options(*enquiry_list_options())
                 .order_by(Enquiry.createdAt.desc(), Enquiry.id.desc())
                 .offset((page - 1) * limit).limit(limit).all())
    from routers.shipments import ShipmentFormatCache
    cache = ShipmentFormatCache(db)
    cache.preload_people([(x.customer, x) for x in enquiries])

    return {
        "pagination": {
            "page": page,
            "limit": limit,
            "totalRecords": total_records,
            "totalItems": total_records,
            "totalPages": total_pages,
            "hasNext": page < total_pages,
            "hasPrev": page > 1,
            "hasNextPage": page < total_pages,
            "hasPreviousPage": page > 1
        },
        "data": [format_enquiry_response(e, cache) for e in enquiries]
    }

def _to_float(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default

def _to_int(val: Any, default: int = 1) -> int:
    if val is None or val == "":
        return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default

@router.post("")
@router.post("/webenquirycreate")
def create_enquiry(
    payload: EnquiryCreateRequest,
    background_tasks: BackgroundTasks,
    authorization: Optional[str] = Header(None),
    _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)
):
    tracking_no = generate_tracking_number()
    requester = get_requester_identity(authorization, db)

    # Extract sender fields (supporting nested sender dict)
    sender = payload.sender or {}
    sender_name = payload.senderName or sender.get("name") or "Shipper"
    sender_address1 = payload.senderAddressLine1 or sender.get("addressLine1") or ""
    sender_address2 = payload.senderAddressLine2 or sender.get("addressLine2") or ""
    sender_city = payload.senderCity or sender.get("city") or sender.get("location") or ""
    sender_country = payload.senderCountry or sender.get("country") or "Nepal"
    sender_phone = payload.senderPhone or sender.get("telephoneEmail") or payload.phoneNumber or ""
    sender_postcode = payload.senderPostcode or sender.get("postcode") or sender.get("postcodeCity") or ""
    sender_email = payload.senderEmail or sender.get("email") or ""
    # The login's own email is the sender's only when a customer/business books for itself;
    # a staff member's email must never become the sender's email.
    books_for_itself = requester.is_user_or_customer
    if not sender_email:
        if books_for_itself and requester.user and requester.user.email:
            sender_email = requester.user.email
        elif books_for_itself and requester.customer and getattr(requester.customer, "email", None):
            sender_email = requester.customer.email
        elif _to_int(payload.customerId, default=0):
            c_rec = db.query(Customer).filter(Customer.id == _to_int(payload.customerId, default=0)).first()
            if c_rec and c_rec.email:
                sender_email = c_rec.email

    # Extract receiver fields (supporting nested receiver dict)
    receiver = payload.receiver or {}
    receiver_name = payload.receiverName or receiver.get("name") or "Consignee"
    receiver_address1 = payload.receiverAddressLine1 or receiver.get("addressLine1") or ""
    receiver_address2 = payload.receiverAddressLine2 or receiver.get("addressLine2") or ""
    receiver_city = payload.receiverCity or receiver.get("city") or receiver.get("location") or ""
    receiver_country = payload.receiverCountry or receiver.get("country") or ""
    receiver_phone = payload.receiverTelephone or receiver.get("telephone") or ""
    receiver_email = payload.receiverEmail or receiver.get("email") or ""
    receiver_postcode = payload.receiverPostcode or receiver.get("postcode") or receiver.get("postcodeCity") or ""
    receiver_company = payload.receivercompanyName or receiver.get("companyName") or ""
    receiver_state = payload.receiverState or receiver.get("state") or ""

    # Destination country lookup
    dest_country_id = payload.destinationCountry or payload.receiverCountryId
    if not dest_country_id:
        if receiver_country:
            c = db.query(Country).filter(Country.name.ilike(receiver_country.strip())).first()
            if c:
                dest_country_id = c.id
        if not dest_country_id:
            c = db.query(Country).first()
            dest_country_id = c.id if c else 1

    # Customer lookup or auto-creation
    customer_id = _to_int(payload.customerId, default=0) or None
    created_by_user_id = requester.user.id if requester.user else None

    # A customer or business (USER) login books for its own account.
    # Staff (Admin/Operations/CSD/Accounts) and riders book for OTHER customers: their
    # own login must never decide the account (that attached every staff-created
    # enquiry to one customer, e.g. DANFE LOGISTICS). For staff, the customer chosen
    # in the form is used, else one matched by the sender's phone/email below.
    if requester.customer and requester.is_user_or_customer:
        customer_id = requester.customer.id
    elif requester.user and requester.is_user_or_customer:
        cust = db.query(Customer).filter(Customer.userId == requester.user.id).first()
        if not cust and requester.user.email:
            cust = db.query(Customer).filter(Customer.email.ilike(requester.user.email.strip())).first()
        if not cust and requester.user.phoneNumber:
            cust = db.query(Customer).filter(Customer.phone == requester.user.phoneNumber.strip()).first()
        if cust:
            customer_id = cust.id

    clean_sender_email = sender_email.strip() if sender_email and sender_email.strip() else None
    if not customer_id and sender_phone:
        cust = db.query(Customer).filter(Customer.phone == sender_phone).first()
        if not cust and clean_sender_email:
            cust = db.query(Customer).filter(Customer.email.ilike(clean_sender_email)).first()
        if not cust:
            cust = Customer(
                name=sender_name,
                phone=sender_phone,
                email=clean_sender_email,
                address1=sender_address1,
                city=sender_city,
                countryId=dest_country_id,
                # Owned by the booking account only for business/customer logins;
                # a customer created by staff belongs to no staff member
                userId=created_by_user_id if requester.is_user_or_customer else None
            )
            db.add(cust)
            db.commit()
            db.refresh(cust)
        customer_id = cust.id
    elif not customer_id and sender_name and sender_name.strip():
        cust = db.query(Customer).filter(Customer.name.ilike(sender_name.strip())).first()
        if cust:
            customer_id = cust.id

    # Compute total weight & box count from items/boxes if not provided
    items_list = payload.items or []
    boxes_list = payload.boxes or []

    computed_weight = _to_float(payload.weight, default=0.0)
    if computed_weight <= 0.0 and items_list:
        computed_weight = sum([_to_float(i.weight) for i in items_list])
    if computed_weight <= 0.0 and boxes_list:
        computed_weight = sum([_to_float(b.weight) for b in boxes_list])
    if computed_weight <= 0.0:
        computed_weight = 1.0

    num_boxes = _to_int(payload.noOfBox, default=0)
    if num_boxes <= 0:
        num_boxes = len(boxes_list) if boxes_list else 1

    is_cust_booking = bool(requester.is_user_or_customer and (requester.customer or (requester.user and getattr(requester.user, "role", None) in ["CUSTOMER", "CLIENT"])))

    enq = Enquiry(
        trackingNumber=tracking_no,
        customerId=customer_id,
        createdBy=created_by_user_id,
        isFromCustomer=is_cust_booking,
        destinationCountry=dest_country_id,
        destinationLocation=payload.destinationLocation or receiver_city or receiver_country,
        pinCode=_to_int(payload.pinCode, default=None),
        noOfBox=num_boxes,
        weight=computed_weight,
        status=payload.status or "ENQUIRY_GENERATED",
        estimatedRate=_to_float(payload.estimatedRate, default=None),
        finalRate=_to_float(payload.finalRate, default=None),
        currency=payload.currency or "NPR",
        senderName=sender_name,
        senderAddressLine1=sender_address1,
        senderAddressLine2=sender_address2,
        senderPostcodeCity=sender_postcode,
        senderLocation=sender_city,
        senderCountry=sender_country,
        senderPhone=sender_phone,
        senderEmail=sender_email,
        senderCity=sender_city,
        senderPostcode=sender_postcode,
        receiverName=receiver_name,
        receiverAddressLine1=receiver_address1,
        receiverAddressLine2=receiver_address2,
        receiverPostcodeCity=receiver_postcode,
        receiverLocation=receiver_city,
        receiverCountry=receiver_country,
        receivercompanyName=receiver_company,
        receiverTelephone=receiver_phone,
        receiverEmail=receiver_email,
        receiverState=receiver_state,
        receiverCity=receiver_city,
        receiverPostcode=receiver_postcode
    )
    db.add(enq)
    db.commit()
    db.refresh(enq)

    # Add Items
    created_items = []
    if items_list:
        for itm in items_list:
            unit_price = _to_float(itm.unitPrice)
            qty = _to_int(itm.quantity, default=1)
            total_val = _to_float(itm.totalValue) or (unit_price * qty) or _to_float(itm.value)
            ei = EnquiryItem(
                enquiryId=enq.id,
                description=itm.description or "General Goods",
                weight=_to_float(itm.weight),
                value=_to_float(itm.value) or total_val,
                quantity=qty,
                unitPrice=unit_price,
                hsCode=itm.hsCode,
                totalValue=total_val
            )
            db.add(ei)
            created_items.append(ei)
        db.commit()

    # Add Boxes
    if boxes_list:
        for idx, b in enumerate(boxes_list, 1):
            box = Box(
                enquiryId=enq.id,
                trackingNumber=b.trackingNumber or f"{tracking_no}-{idx}",
                weight=_to_float(b.weight) or (computed_weight / len(boxes_list)),
                dimensions=b.dimensions or "30x20x20",
                length=_to_float(b.length, 30.0),
                breadth=_to_float(b.breadth, 20.0),
                height=_to_float(b.height, 20.0),
                multiplier=_to_float(b.multiplier, 1.0),
                quantity=_to_int(b.quantity, 1),
                value=_to_float(b.value)
            )
            db.add(box)
            db.flush()

            # Attach items to box
            raw_items = (getattr(b, "items", None) if not isinstance(b, dict) else b.get("items")) or []
            raw_selections = (getattr(b, "itemSelections", None) if not isinstance(b, dict) else b.get("itemSelections")) or []

            has_box_items = False
            if raw_selections:
                for sel in raw_selections:
                    sel_item_id = sel.get("itemId") if isinstance(sel, dict) else getattr(sel, "itemId", None)
                    sel_qty = _to_int(sel.get("quantity") if isinstance(sel, dict) else getattr(sel, "quantity", 1), 1)
                    target_ei_id = None
                    try:
                        idx_val = int(sel_item_id)
                        if 0 <= idx_val < len(created_items):
                            target_ei_id = created_items[idx_val].id
                    except (ValueError, TypeError):
                        pass
                    if not target_ei_id:
                        try:
                            act_id = int(sel_item_id)
                            target_ei_id = act_id
                        except (ValueError, TypeError):
                            pass
                    if target_ei_id:
                        db.add(BoxItem(boxId=box.id, enquiryItemId=target_ei_id, quantity=sel_qty))
                        has_box_items = True
            elif raw_items:
                for bi in raw_items:
                    bi_item_id = bi.get("enquiryItemId") if isinstance(bi, dict) else getattr(bi, "enquiryItemId", None)
                    bi_qty = _to_int(bi.get("quantity") if isinstance(bi, dict) else getattr(bi, "quantity", 1), 1)
                    if bi_item_id:
                        db.add(BoxItem(boxId=box.id, enquiryItemId=int(bi_item_id), quantity=bi_qty))
                        has_box_items = True

            # If only 1 box exists and no items explicitly selected, auto-link all created_items
            if len(boxes_list) == 1 and not has_box_items:
                for ci in created_items:
                    db.add(BoxItem(boxId=box.id, enquiryItemId=ci.id, quantity=ci.quantity or 1))
    else:
        # Default create num_boxes boxes
        per_box_wt = round(computed_weight / max(num_boxes, 1), 2)
        total_items_val = sum([ci.totalValue or 0 for ci in created_items]) or None
        for idx in range(1, max(num_boxes, 1) + 1):
            box = Box(
                enquiryId=enq.id,
                trackingNumber=f"{tracking_no}-{idx}",
                weight=per_box_wt,
                dimensions="30x20x20",
                length=30.0,
                breadth=20.0,
                height=20.0,
                multiplier=1.0,
                quantity=1,
                value=round(total_items_val / max(num_boxes, 1), 2) if total_items_val else None
            )
            db.add(box)
            db.flush()
            if num_boxes == 1:
                for ci in created_items:
                    db.add(BoxItem(boxId=box.id, enquiryItemId=ci.id, quantity=ci.quantity or 1))

    # Add Pickup Locations
    if payload.pickupLocations:
        for pl in payload.pickupLocations:
            pickup = PickupLocationEnquiry(
                enquiryId=enq.id,
                location=pl.location,
                phoneNumber=pl.phoneNumber,
                note=pl.note
            )
            db.add(pickup)

    if enq.customerId:
        db.add(Notification(
            title="Booking Confirmed",
            body=f"Your consignment enquiry #{enq.trackingNumber} has been successfully generated.",
            customerId=enq.customerId,
            scope="SPECIFIC_CUSTOMER",
            isRead=False
        ))

    db.commit()
    db.refresh(enq)

    # Dispatch confirmation to sender and copy to receiver (if receiverEmail is provided)
    try:
        send_enquiry_booking_notification(enq, background_tasks)
    except Exception as em_err:
        print(f"[Email Notification Warning] {em_err}")

    return {"message": "Enquiry created successfully", "enquiry": format_enquiry_response(enq)}

@router.get("/get/{id}")
def get_enquiry_by_id(
    id: int,
    authorization: Optional[str] = Header(None),
    _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)
):
    requester = get_requester_identity(authorization, db)
    query = db.query(Enquiry).filter(Enquiry.id == id)
    if requester.is_user_or_customer:
        query = query.filter(get_user_enquiry_filter(requester))
    e = query.first()
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry not found")
    return format_enquiry_response(e)

@router.get("/track/{trackingNumber}")
def track_by_tracking_number(trackingNumber: str, _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)):
    query = db.query(Enquiry).filter(Enquiry.trackingNumber == trackingNumber)
    if not _auth.is_staff:
        query = query.filter(get_user_enquiry_filter(_auth))
    e = query.first()
    if not e:
        raise HTTPException(status_code=404, detail="Tracking number not found")
    return format_enquiry_response(e)

@router.get("/items/{id}")
def get_enquiry_items(id: int, _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)):
    _ensure_enquiry_access(db, _auth, id)
    items = db.query(EnquiryItem).filter(EnquiryItem.enquiryId == id).all()
    return items

@router.get("/customer/{id}")
def get_enquiries_by_customer_id(id: int, _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)):
    enquiries = db.query(Enquiry).filter(Enquiry.customerId == id).all()
    return [format_enquiry_response(e) for e in enquiries]

@router.put("/webenquiryupdate/{id}")
@router.put("/update/{id}")
def update_enquiry(
    id: int,
    payload: EnquiryCreateRequest,
    authorization: Optional[str] = Header(None),
    _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)
):
    _ensure_enquiry_access(db, _auth, id)
    requester = get_requester_identity(authorization, db)
    return _update_enquiry(db, requester, id, payload, amend=False)


@router.put("/amend/{id}")
def amend_shipment(
    id: int,
    payload: EnquiryCreateRequest,
    authorization: Optional[str] = Header(None),
    _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)
):
    """
    Staff-only "Amend Shipment": change address, weight or boxes of an enquiry that was
    already pushed to shipment, without setting it back to Pending. Boxes keep their HAWB
    and box numbers, the status is not changed, and every change is saved in the history.
    Allowed until the shipment is put on a MAWB.
    """
    requester = get_requester_identity(authorization, db)
    return _update_enquiry(db, requester, id, payload, amend=True)


@router.get("/{id}/amendments")
def get_shipment_amendments(id: int, _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)):
    """Change history of Amend Shipment for one enquiry, newest first."""
    import json as _json
    from models.amendment import ShipmentAmendment
    rows = (db.query(ShipmentAmendment).filter(ShipmentAmendment.enquiryId == id)
            .order_by(ShipmentAmendment.createdAt.desc()).all())
    out = []
    for r in rows:
        try:
            changes = _json.loads(r.changes or "[]")
        except Exception:
            changes = []
        out.append({"id": r.id, "userName": r.userName, "createdAt": r.createdAt.isoformat() + "Z" if r.createdAt else None,
                    "changes": changes})
    return {"amendments": out}


_PRE_SHIPMENT_STATUSES = ("ENQUIRY_GENERATED", "PENDING", "ASSIGNED_FOR_PICKUP", "PICKED_UP", "PACKED", "WT_DIMENSION_VERIFIED")


def _amend_snapshot(e: Enquiry, db: Session) -> Dict[str, Any]:
    """Fields shown in the amendment history (old -> new)."""
    labels = {
        "senderName": "Sender name", "senderPhone": "Sender phone", "senderAddressLine1": "Sender address 1",
        "senderAddressLine2": "Sender address 2", "senderCity": "Sender city", "senderPostcode": "Sender postcode",
        "receiverName": "Receiver name", "receivercompanyName": "Receiver company", "receiverTelephone": "Receiver phone",
        "receiverEmail": "Receiver email", "receiverAddressLine1": "Receiver address 1", "receiverAddressLine2": "Receiver address 2",
        "receiverCity": "Receiver city", "receiverState": "Receiver state", "receiverPostcode": "Receiver postcode",
        "receiverCountry": "Receiver country", "noOfBox": "No. of boxes", "weight": "Weight (kg)",
        "chargeableWeight": "Chargeable weight (kg)", "estimatedRate": "Estimated rate", "finalRate": "Final rate",
    }
    snap = {}
    for f, label in labels.items():
        v = getattr(e, f, None)
        snap[label] = "" if v is None else str(v)
    for b in db.query(Box).filter(Box.enquiryId == e.id).order_by(Box.id).all():
        snap[f"Box {b.trackingNumber or b.id}"] = f"{b.weight or 0} kg, {b.length or 0}x{b.breadth or 0}x{b.height or 0} cm"
    return snap


def _update_enquiry(db: Session, requester: RequesterIdentity, id: int, payload: EnquiryCreateRequest, amend: bool):
    query = db.query(Enquiry).filter(Enquiry.id == id)
    is_company_staff = requester.is_staff or requester.is_admin or any(
        r in (requester.role or "") for r in ("ADMIN", "OPERAT", "CSD", "STAFF", "SUPER")
    )
    if not is_company_staff and requester.is_user_or_customer:
        query = query.filter(get_user_enquiry_filter(requester))
    e = query.first()
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry not found or access denied")

    # Enforce role-based edit permission rules:
    # 1. Company roles (Admin/CSD/Operation): can update until status reaches SHIPMENT_CREATED
    # 2. Customer: can modify shipment until it is PACKED
    curr_status = (e.status or "").upper().strip()
    if amend:
        if not is_company_staff:
            raise HTTPException(status_code=403, detail="Only staff can amend a shipment.")
        if not e.shipments:
            raise HTTPException(status_code=400, detail="This enquiry has not been pushed to shipment yet. Use Edit instead.")
        on_mawb = e.mawb or next((s.mawb for s in e.shipments if s.mawb), None)
        if e.mawbId or any(s.mawbId for s in e.shipments):
            num = on_mawb.mawbNumber if on_mawb else ""
            raise HTTPException(status_code=400, detail=f"This shipment is already on MAWB {num}. It can no longer be amended.".replace("  ", " "))
        if curr_status in ("DELIVERED", "CANCELLED") or any((s.status or "").upper() in ("DELIVERED", "CANCELLED") for s in e.shipments):
            raise HTTPException(status_code=400, detail="A delivered or cancelled shipment can't be amended.")
        before_snapshot = _amend_snapshot(e, db)
    elif is_company_staff:
        staff_blocked = [
            "SHIPMENT_CREATED", "IN_TRANSIT", "ARRIVED_AT_HUB", 
            "CARRIER_SCANNED", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
        ]
        if curr_status in staff_blocked:
            raise HTTPException(
                status_code=400,
                detail=f"Company staff can only modify enquiry before shipment is created. Current status is {curr_status}."
            )
    else:
        customer_blocked = [
            "PACKED", "WT_DIMENSION_VERIFIED", "SHIPMENT_CREATED", 
            "IN_TRANSIT", "ARRIVED_AT_HUB", "CARRIER_SCANNED", 
            "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
        ]
        if curr_status in customer_blocked:
            raise HTTPException(
                status_code=400,
                detail=f"Customer can only modify enquiry before it is packed. Current status is {curr_status}."
            )

    sender = payload.sender or {}
    receiver = payload.receiver or {}

    # Update sender
    sender_name = payload.senderName or sender.get("name")
    if sender_name is not None: e.senderName = sender_name
    sender_phone = payload.senderPhone or payload.phoneNumber or sender.get("telephone")
    if sender_phone is not None: e.senderPhone = sender_phone
    sender_email = payload.senderEmail or sender.get("email")
    if sender_email is not None: e.senderEmail = sender_email
    sender_addr1 = payload.senderAddressLine1 or sender.get("addressLine1")
    if sender_addr1 is not None: e.senderAddressLine1 = sender_addr1
    sender_addr2 = payload.senderAddressLine2 or sender.get("addressLine2")
    if sender_addr2 is not None: e.senderAddressLine2 = sender_addr2
    sender_city = payload.senderCity or sender.get("city")
    if sender_city is not None:
        e.senderCity = sender_city
        e.senderLocation = sender_city
    sender_postcode = payload.senderPostcode or sender.get("postcode")
    if sender_postcode is not None:
        e.senderPostcode = sender_postcode
        e.senderPostcodeCity = sender_postcode
    sender_country = payload.senderCountry or sender.get("country")
    if sender_country is not None: e.senderCountry = sender_country

    # Update receiver
    rec_name = payload.receiverName or receiver.get("name")
    if rec_name is not None: e.receiverName = rec_name
    rec_phone = payload.receiverTelephone or receiver.get("telephone")
    if rec_phone is not None: e.receiverTelephone = rec_phone
    rec_email = payload.receiverEmail or receiver.get("email")
    if rec_email is not None: e.receiverEmail = rec_email
    rec_addr1 = payload.receiverAddressLine1 or receiver.get("addressLine1")
    if rec_addr1 is not None: e.receiverAddressLine1 = rec_addr1
    rec_addr2 = payload.receiverAddressLine2 or receiver.get("addressLine2")
    if rec_addr2 is not None: e.receiverAddressLine2 = rec_addr2
    rec_city = payload.receiverCity or receiver.get("city")
    if rec_city is not None:
        e.receiverCity = rec_city
        e.receiverLocation = rec_city
    rec_state = payload.receiverState or receiver.get("state")
    if rec_state is not None: e.receiverState = rec_state
    rec_postcode = payload.receiverPostcode or receiver.get("postcode")
    if rec_postcode is not None:
        e.receiverPostcode = rec_postcode
        e.receiverPostcodeCity = rec_postcode
    rec_country = payload.receiverCountry or receiver.get("country")
    if rec_country is not None: e.receiverCountry = rec_country
    rec_comp = payload.receivercompanyName or receiver.get("companyName")
    if rec_comp is not None: e.receivercompanyName = rec_comp

    # Update destination country & location
    dest_country_id = getattr(payload, "destinationCountry", None) or getattr(payload, "destinationCountryId", None) or getattr(payload, "receiverCountryId", None)
    if dest_country_id:
        try:
            e.destinationCountry = int(dest_country_id)
        except (ValueError, TypeError):
            pass
    elif rec_country:
        c = db.query(Country).filter(Country.name.ilike(rec_country.strip())).first()
        if c:
            e.destinationCountry = c.id

    if payload.destinationLocation:
        e.destinationLocation = payload.destinationLocation
    elif rec_city or rec_country:
        e.destinationLocation = rec_city or rec_country

    if payload.currency: e.currency = payload.currency
    if payload.estimatedRate is not None: e.estimatedRate = _to_float(payload.estimatedRate)
    if payload.finalRate is not None: e.finalRate = _to_float(payload.finalRate)
    if payload.status is not None and not amend:
        new_status = (payload.status or "").upper().strip()
        going_back = bool(e.shipments) and new_status in _PRE_SHIPMENT_STATUSES
        if going_back and new_status != curr_status:
            raise HTTPException(
                status_code=400,
                detail="This enquiry is already pushed to shipment. Use Amend Shipment to change it instead of moving it back.",
            )
        e.status = payload.status
        if not going_back:
            for s in e.shipments:
                s.status = payload.status

    # Foreign Key-Safe Cascade: Clean up existing box items first to satisfy constraints
    existing_box_ids = [b.id for b in db.query(Box.id).filter(Box.enquiryId == e.id).all()]
    if existing_box_ids:
        db.query(BoxItem).filter(BoxItem.boxId.in_(existing_box_ids)).delete(synchronize_session=False)
        db.flush()

    # 1. Update Items if provided
    created_items = []
    if payload.items is not None and len(payload.items) > 0:
        db.query(EnquiryItem).filter(EnquiryItem.enquiryId == e.id).delete(synchronize_session=False)
        db.flush()

        for itm in payload.items:
            unit_price = _to_float(itm.unitPrice)
            qty = _to_int(itm.quantity, default=1)
            total_val = _to_float(itm.totalValue) or (unit_price * qty) or _to_float(itm.value)
            ei = EnquiryItem(
                enquiryId=e.id,
                description=itm.description or "General Goods",
                weight=_to_float(itm.weight),
                value=_to_float(itm.value) or total_val,
                quantity=qty,
                unitPrice=unit_price,
                hsCode=itm.hsCode,
                totalValue=total_val
            )
            db.add(ei)
            created_items.append(ei)
        db.flush()
    else:
        created_items = e.items

    # 2. Update Boxes if provided
    if payload.boxes is not None and len(payload.boxes) > 0:
        # Edit boxes IN PLACE: a changed box keeps its id, its HAWB (shipmentId) and its
        # box number. Boxes are matched by id when the form sends ids, else by position.
        # (Deleting and re-creating them used to drop every box off its HAWB.)
        _get = lambda b, k: (b.get(k) if isinstance(b, dict) else getattr(b, k, None))
        saved_boxes = db.query(Box).filter(Box.enquiryId == e.id).order_by(Box.id).all()
        saved_by_id = {sb.id: sb for sb in saved_boxes}
        form_ids = [_to_int(_get(b, "id"), 0) for b in payload.boxes]
        if any(form_ids):
            seen_ids = set()
            pairs = []
            for fid in form_ids:  # an id sent twice only matches once; the copy is a new box
                pairs.append(saved_by_id.get(fid) if fid and fid not in seen_ids else None)
                seen_ids.add(fid)
        else:
            pairs = [saved_boxes[i] if i < len(saved_boxes) else None for i in range(len(payload.boxes))]
        kept_ids = {pb.id for pb in pairs if pb is not None}
        removed_boxes = [sb for sb in saved_boxes if sb.id not in kept_ids]

        # Never leave a split HAWB with no boxes
        sorted_shipments = sorted(e.shipments, key=lambda sh: sh.id)
        if len(sorted_shipments) > 1 and removed_boxes:
            for sh in sorted_shipments:
                had = [sb for sb in saved_boxes if sb.shipmentId == sh.id]
                left = [sb for sb in had if sb.id in kept_ids]
                if had and not left:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Removing these boxes would leave HAWB {sh.hawbno or sh.id} with no boxes. Move the boxes with Break HAWB first.",
                    )
        main_shipment = sorted_shipments[0] if sorted_shipments else None

        for rb in removed_boxes:
            db.delete(rb)
        db.flush()

        total_actual_wt = 0.0
        total_vol_wt = 0.0
        total_cw = 0.0

        for idx, b in enumerate(payload.boxes, 1):
            b_weight = _to_float(getattr(b, "weight", None) if not isinstance(b, dict) else b.get("weight"), 0.0)
            b_len = _to_float(getattr(b, "length", None) if not isinstance(b, dict) else b.get("length"), 30.0)
            b_brd = _to_float(getattr(b, "breadth", None) if not isinstance(b, dict) else b.get("breadth"), 20.0)
            b_hgt = _to_float(getattr(b, "height", None) if not isinstance(b, dict) else b.get("height"), 20.0)
            b_mult = _to_float(getattr(b, "multiplier", None) if not isinstance(b, dict) else b.get("multiplier"), 1.0)
            b_qty = _to_int(getattr(b, "quantity", None) if not isinstance(b, dict) else b.get("quantity"), 1)
            b_val = _to_float(getattr(b, "value", None) if not isinstance(b, dict) else b.get("value"), 0.0)
            b_dim = getattr(b, "dimensions", None) if not isinstance(b, dict) else b.get("dimensions")
            if not b_dim and b_len and b_brd and b_hgt:
                b_dim = f"{b_len}x{b_brd}x{b_hgt}"

            box_act = b_weight * b_qty
            box_vol = ((b_len * b_brd * b_hgt) / 5000.0) * b_qty * b_mult
            total_actual_wt += box_act
            total_vol_wt += box_vol

            raw_cw = max(box_act, box_vol)
            if raw_cw <= 0:
                box_cw = 0.0
            elif raw_cw < 10:
                box_cw = math.ceil(raw_cw * 2) / 2
            else:
                box_cw = math.ceil(raw_cw)
            total_cw += box_cw

            box = pairs[idx - 1]
            if box is None:
                # A new box: it joins the main HAWB (if pushed) with the next box number
                box = Box(enquiryId=e.id)
                if main_shipment is not None:
                    box.shipmentId = main_shipment.id
                    on_main = db.query(Box).filter(Box.shipmentId == main_shipment.id).count()
                    box.trackingNumber = _get(b, "trackingNumber") or (
                        f"{main_shipment.hawbno}-{on_main + 1}" if main_shipment.hawbno else f"{e.trackingNumber or 'NP'}-{idx}"
                    )
                else:
                    box.trackingNumber = _get(b, "trackingNumber") or f"{e.trackingNumber or 'NP'}-{idx}"
                db.add(box)
            elif not box.trackingNumber:
                box.trackingNumber = f"{e.trackingNumber or 'NP'}-{idx}"
            box.weight = b_weight
            box.dimensions = b_dim or "30x20x20"
            box.length = b_len
            box.breadth = b_brd
            box.height = b_hgt
            box.multiplier = b_mult
            box.quantity = b_qty
            box.value = b_val
            db.flush()

            # Attach items to box
            raw_items = (getattr(b, "items", None) if not isinstance(b, dict) else b.get("items")) or []
            raw_selections = (getattr(b, "itemSelections", None) if not isinstance(b, dict) else b.get("itemSelections")) or []

            if raw_selections:
                for sel in raw_selections:
                    sel_item_id = sel.get("itemId") if isinstance(sel, dict) else getattr(sel, "itemId", None)
                    sel_qty = _to_int(sel.get("quantity") if isinstance(sel, dict) else getattr(sel, "quantity", 1), 1)
                    target_ei_id = None
                    try:
                        idx_val = int(sel_item_id)
                        if 0 <= idx_val < len(created_items):
                            target_ei_id = created_items[idx_val].id
                    except (ValueError, TypeError):
                        pass
                    if not target_ei_id:
                        try:
                            act_id = int(sel_item_id)
                            target_ei_id = act_id
                        except (ValueError, TypeError):
                            pass
                    if target_ei_id:
                        db.add(BoxItem(boxId=box.id, enquiryItemId=target_ei_id, quantity=sel_qty))
            elif raw_items:
                for bi in raw_items:
                    bi_item_id = bi.get("enquiryItemId") if isinstance(bi, dict) else getattr(bi, "enquiryItemId", None)
                    bi_qty = _to_int(bi.get("quantity") if isinstance(bi, dict) else getattr(bi, "quantity", 1), 1)
                    if bi_item_id:
                        db.add(BoxItem(boxId=box.id, enquiryItemId=int(bi_item_id), quantity=bi_qty))

            # If only 1 box exists and no items explicitly selected/attached, auto-link all created_items
            if len(payload.boxes) == 1 and not raw_selections and not raw_items:
                for ci in created_items:
                    db.add(BoxItem(boxId=box.id, enquiryItemId=ci.id, quantity=ci.quantity or 1))

        e.noOfBox = len(payload.boxes)
        e.weight = round(total_actual_wt, 2) if total_actual_wt > 0 else (e.weight or 1.0)
        e.volumetricWeight = round(total_vol_wt, 2)
        e.chargeableWeight = round(total_cw, 2)
        e.isPacked = True
        e.packedAt = datetime.utcnow()
    else:
        if payload.weight is not None:
            e.weight = _to_float(payload.weight)
        if payload.noOfBox is not None:
            e.noOfBox = _to_int(payload.noOfBox)

    # 3. Update Pickup Locations
    if payload.pickupLocations is not None:
        db.query(PickupLocationEnquiry).filter(PickupLocationEnquiry.enquiryId == e.id).delete()
        for pl in payload.pickupLocations:
            loc_val = getattr(pl, "location", None) if not isinstance(pl, dict) else pl.get("location")
            phone_val = getattr(pl, "phoneNumber", None) if not isinstance(pl, dict) else pl.get("phoneNumber")
            note_val = getattr(pl, "note", None) if not isinstance(pl, dict) else pl.get("note")
            if loc_val:
                db.add(PickupLocationEnquiry(
                    enquiryId=e.id,
                    location=loc_val,
                    phoneNumber=phone_val,
                    note=note_val
                ))

    # Synchronize linked shipments if any
    for s in e.shipments:
        if e.weight: s.weight = e.weight
        if e.volumetricWeight: s.volumetricWeight = e.volumetricWeight
        if e.chargeableWeight: s.chargeableWeight = e.chargeableWeight

    if amend:
        # Save who changed what (old -> new) in the amendment history
        import json as _json
        from models.amendment import ShipmentAmendment
        db.flush()
        db.expire_all()
        e = db.query(Enquiry).filter(Enquiry.id == id).first()
        after_snapshot = _amend_snapshot(e, db)
        changes = [
            {"field": k, "old": before_snapshot.get(k, ""), "new": after_snapshot.get(k, "")}
            for k in list(dict.fromkeys(list(before_snapshot) + list(after_snapshot)))
            if before_snapshot.get(k, "") != after_snapshot.get(k, "")
        ]
        if changes:
            u = requester.user
            db.add(ShipmentAmendment(
                enquiryId=e.id,
                userId=u.id if u else None,
                userName=(getattr(u, "fullName", None) or getattr(u, "name", None) or getattr(u, "email", None)) if u else None,
                changes=_json.dumps(changes, ensure_ascii=False),
            ))

    db.commit()
    db.refresh(e)
    return {"message": "Shipment amended successfully" if amend else "Enquiry updated successfully",
            "enquiry": format_enquiry_response(e)}

@router.post("/update-pickup-locations/{id}")
@router.put("/update-pickup-locations/{id}")
def update_pickup_locations(id: int, payload: Dict[str, Any], _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)):
    _ensure_enquiry_access(db, _auth, id)
    e = db.query(Enquiry).filter(Enquiry.id == id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry not found")
    pls = payload.get("pickupLocations", [])
    db.query(PickupLocationEnquiry).filter(PickupLocationEnquiry.enquiryId == e.id).delete()
    for pl in pls:
        loc_str = pl.get("location")
        if loc_str:
            db.add(PickupLocationEnquiry(
                enquiryId=e.id,
                location=loc_str,
                phoneNumber=pl.get("phoneNumber"),
                note=pl.get("note")
            ))
    db.commit()
    return {"message": "Pickup locations updated successfully"}

@router.patch("/update-status/{id}")
def update_enquiry_status(
    id: int,
    payload: EnquiryStatusUpdateRequest,
    background_tasks: BackgroundTasks = None,
    _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)
):
    _ensure_enquiry_access(db, _auth, id)
    e = db.query(Enquiry).filter(Enquiry.id == id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry not found")
    new_status = (payload.status or "").upper().strip()
    if e.shipments and new_status in _PRE_SHIPMENT_STATUSES and new_status != (e.status or "").upper().strip():
        raise HTTPException(
            status_code=400,
            detail="This enquiry is already pushed to shipment. Use Amend Shipment to change it instead of moving it back.",
        )
    e.status = payload.status
    for s in e.shipments:
        s.status = payload.status

    tr_no = e.trackingNumber or f"ENQ-{e.id}"
    if e.customerId:
        if payload.status == "OUT_FOR_DELIVERY":
            title = "Out for Delivery 🚚"
            body = f"Your parcel ({tr_no}) is out for delivery with our courier driver and will arrive today."
        elif payload.status == "DELIVERED":
            title = "Shipment Delivered 🎉"
            body = f"Your parcel ({tr_no}) has been successfully delivered."
        else:
            title = f"Shipment Status: {payload.status.replace('_', ' ').title()}"
            body = f"Your consignment {tr_no} is now {payload.status.replace('_', ' ').title()}."

        try:
            db.add(Notification(
                title=title,
                body=body,
                customerId=e.customerId,
                scope="SPECIFIC_CUSTOMER",
                isRead=False
            ))
        except Exception as notif_err:
            print(f"[Enquiry Status Notification Warning] {notif_err}")

    if payload.status == "OUT_FOR_DELIVERY":
        try:
            send_shipment_out_for_delivery_notification(e, background_tasks)
        except Exception as mail_err:
            print(f"[Out for Delivery Email Error] {mail_err}")
    elif payload.status == "DELIVERED":
        try:
            send_shipment_delivery_notification(e, background_tasks)
        except Exception as mail_err:
            print(f"[Delivery Email Error] {mail_err}")

    db.commit()
    return {"message": "Enquiry status updated successfully", "status": e.status}

@router.delete("/delete/{id}")
def delete_enquiry(id: int, _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)):
    _ensure_enquiry_access(db, _auth, id)
    e = db.query(Enquiry).filter(Enquiry.id == id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry not found")

    # Clean up associated shipments if any remain
    if e.shipments:
        for s in e.shipments:
            db.delete(s)
        db.flush()

    # Clean up box_items before deleting boxes
    box_ids = [b.id for b in db.query(Box.id).filter(Box.enquiryId == e.id).all()]
    if box_ids:
        db.query(BoxItem).filter(BoxItem.boxId.in_(box_ids)).delete(synchronize_session=False)

    db.delete(e)
    db.commit()
    return {"message": "Enquiry deleted successfully"}

@router.post("/item/addBoxItem")
def add_box_item(payload: Dict[str, Any] = Body(...), _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)):
    enquiry_id = payload.get("enquiryId")
    boxes_data = payload.get("boxes")

    # If payload is batch boxes assignment for an enquiry from EnquiryMutateDrawer:
    if enquiry_id and boxes_data is not None:
        try:
            e_id = int(enquiry_id)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail="Invalid enquiryId")
        e = db.query(Enquiry).filter(Enquiry.id == e_id).first()
        if not e:
            raise HTTPException(status_code=404, detail="Enquiry not found")

        # Clear existing box items and boxes for this enquiry
        existing_box_ids = [b.id for b in db.query(Box.id).filter(Box.enquiryId == e.id).all()]
        if existing_box_ids:
            db.query(BoxItem).filter(BoxItem.boxId.in_(existing_box_ids)).delete(synchronize_session=False)
        db.query(Box).filter(Box.enquiryId == e.id).delete(synchronize_session=False)
        db.flush()

        total_weight = 0.0
        total_vol = 0.0
        total_cw = 0.0
        for idx, b_info in enumerate(boxes_data, 1):
            w = _to_float(b_info.get("weight"), 0.0)
            total_weight += w
            val = _to_float(b_info.get("value"), 0.0)
            qty = _to_int(b_info.get("quantity"), 1)
            b_len = _to_float(b_info.get("length"), 30.0)
            b_brd = _to_float(b_info.get("breadth"), 20.0)
            b_hgt = _to_float(b_info.get("height"), 20.0)
            dims = b_info.get("dimensions") or f"{b_len}x{b_brd}x{b_hgt}"
            b_vol = ((b_len * b_brd * b_hgt) / 5000.0) * qty
            total_vol += b_vol

            raw_cw = max(w, b_vol)
            if raw_cw <= 0:
                box_cw = 0.0
            elif raw_cw < 10:
                box_cw = math.ceil(raw_cw * 2) / 2
            else:
                box_cw = math.ceil(raw_cw)
            total_cw += box_cw

            new_box = Box(
                enquiryId=e.id,
                trackingNumber=f"{e.trackingNumber or 'NP'}-{idx}",
                weight=w,
                dimensions=dims,
                length=b_len,
                breadth=b_brd,
                height=b_hgt,
                multiplier=1.0,
                quantity=qty,
                value=val
            )
            db.add(new_box)
            db.flush()

            # Attach items (deduplicating to avoid uix_box_enquiry_item constraint error)
            item_ids = b_info.get("itemIds") or []
            seen_items = set()
            for item_id_str in item_ids:
                try:
                    ei_id = int(item_id_str)
                    if ei_id not in seen_items:
                        seen_items.add(ei_id)
                        db.add(BoxItem(boxId=new_box.id, enquiryItemId=ei_id, quantity=qty))
                except (ValueError, TypeError):
                    pass

        if total_weight > 0:
            e.weight = round(total_weight, 2)
        e.noOfBox = len(boxes_data)
        e.volumetricWeight = round(total_vol, 2)
        e.chargeableWeight = round(total_cw, 2)
        e.isPacked = True
        e.packedAt = datetime.utcnow()

        for s in e.shipments:
            s.weight = e.weight
            s.volumetricWeight = e.volumetricWeight
            s.chargeableWeight = e.chargeableWeight

        db.commit()
        db.refresh(e)
        return {"message": "Boxes and items assigned successfully", "boxesCount": len(boxes_data)}

    # Fallback to single BoxItem link:
    box_id = payload.get("boxId")
    enquiry_item_id = payload.get("enquiryItemId")
    quantity = payload.get("quantity", 1)
    if box_id and enquiry_item_id:
        existing = db.query(BoxItem).filter(
            BoxItem.boxId == int(box_id),
            BoxItem.enquiryItemId == int(enquiry_item_id)
        ).first()
        if existing:
            existing.quantity = int(quantity)
        else:
            bi = BoxItem(boxId=int(box_id), enquiryItemId=int(enquiry_item_id), quantity=int(quantity))
            db.add(bi)
        db.commit()
        return {"message": "Box item linked successfully"}

    raise HTTPException(status_code=400, detail="Invalid payload: enquiryId+boxes or boxId+enquiryItemId required")

@router.post("/surchargecheck")
def check_area_surcharge(payload: Dict[str, Any], _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)):
    postal_code = payload.get("postalCode") or payload.get("pinCode")
    city = payload.get("city") or payload.get("locationName") or payload.get("destinationLocation")
    country = payload.get("country") or payload.get("countryName") or payload.get("countryCode") or payload.get("destinationCountry")
    address_line = payload.get("addressLine1") or payload.get("address")
    state = payload.get("state")
    service = payload.get("service")

    from routers.surcharges import perform_smart_surcharge_check
    return perform_smart_surcharge_check(
        db=db,
        postal_code=postal_code,
        city=city,
        country=country,
        address_line=address_line,
        state=state,
        service=service
    )


@router.get("/check-edit-permission/{id}")
def check_edit_permission(id: int, _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)):
    _ensure_enquiry_access(db, _auth, id)
    e = db.query(Enquiry).filter(Enquiry.id == id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry not found")
    # Editable if not yet delivered
    is_editable = e.status not in ["DELIVERED"]
    return {"canEdit": is_editable, "status": e.status}

@router.get("/{id}")
def get_enquiry_by_id_direct(id: int, _auth: RequesterIdentity = Depends(require_portal_login), db: Session = Depends(get_db)):
    _ensure_enquiry_access(db, _auth, id)
    e = db.query(Enquiry).filter(Enquiry.id == id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry not found")
    return format_enquiry_response(e)


@router.patch("/{id}/tracking-mode")
def update_enquiry_tracking_mode(id: int, payload: Dict[str, Any], _auth: RequesterIdentity = Depends(require_staff), db: Session = Depends(get_db)):
    mode = (payload.get("trackingMode") or "").strip().upper()
    if mode not in ("MANUAL", "API"):
        raise HTTPException(status_code=400, detail="trackingMode must be 'MANUAL' or 'API'")

    e = db.query(Enquiry).filter(Enquiry.id == id).first()
    if not e:
        raise HTTPException(status_code=404, detail="Enquiry not found")

    e.trackingMode = mode
    if e.shipments:
        for s in e.shipments:
            s.trackingMode = mode

    db.commit()
    db.refresh(e)
    return {
        "message": f"Tracking mode updated to {mode}",
        "enquiryId": e.id,
        "trackingMode": e.trackingMode
    }

