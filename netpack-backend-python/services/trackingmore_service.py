import os
import json
import logging
from datetime import datetime
from typing import Dict, Any, List, Optional
import requests

import config

logger = logging.getLogger("trackingmore")


def _log_refusal(action: str, tracking_number: str, resp: Any = None, message: Optional[str] = None) -> None:
    """Writes why TrackingMore refused a request to the backend log (journalctl).
    Never logs the API key. Searchable with: journalctl -u <service> | grep TrackingMore"""
    try:
        if resp is not None:
            body = {}
            try:
                body = resp.json() if resp.text else {}
            except Exception:
                body = {}
            meta = body.get("meta", {}) if isinstance(body, dict) else {}
            code = meta.get("code") or (body.get("code") if isinstance(body, dict) else None)
            msg = meta.get("message") or (body.get("message") if isinstance(body, dict) else None) or (resp.text or "")[:300]
            logger.warning(
                f"[TrackingMore] {action} REFUSED for '{tracking_number}': HTTP {resp.status_code}, code {code}, message: {msg}"
            )
        else:
            logger.warning(f"[TrackingMore] {action} FAILED for '{tracking_number}': {message}")
    except Exception:
        pass


import re as _re
import time as _time

# Airline air waybill: 3-digit airline prefix + 8 digits, written as
# "217 1051 7334", "217-10517334" or "21710517334", sometimes followed by notes.
_AWB_RE = _re.compile(r"^\D*(\d{3})[\s\-]*(\d{4})[\s\-]*(\d{4})(?!\d)")


def clean_tracking_number(raw: Optional[str]) -> str:
    """Keeps only the tracking number itself: drops spaces, dashes and any words
    typed after it (e.g. '217 1051 7334 sau 64' -> '21710517334')."""
    if not raw:
        return ""
    text = str(raw).strip()
    m = _AWB_RE.match(text)
    if m:
        return "".join(m.groups())
    tokens = [t for t in _re.split(r"[\s,;/]+", text) if t]
    kept = []
    for tok in tokens:
        if kept and tok.isalpha() and any(ch.isdigit() for ch in "".join(kept)):
            break  # a plain word after the number is a note, not part of it
        kept.append(tok)
    return _re.sub(r"[^A-Za-z0-9]", "", "".join(kept)).upper()


def is_airline_awb(raw: Optional[str]) -> bool:
    num = clean_tracking_number(raw)
    return len(num) == 11 and num.isdigit()


# Country name -> ISO code, for couriers that need the destination country
_COUNTRY_ISO2 = {
    "united kingdom": "GB", "uk": "GB", "great britain": "GB", "england": "GB", "scotland": "GB", "wales": "GB",
    "united states": "US", "usa": "US", "united states of america": "US", "us": "US",
    "australia": "AU", "canada": "CA", "new zealand": "NZ", "ireland": "IE",
    "united arab emirates": "AE", "uae": "AE", "qatar": "QA", "saudi arabia": "SA", "kuwait": "KW",
    "bahrain": "BH", "oman": "OM", "israel": "IL", "turkey": "TR", "india": "IN", "bangladesh": "BD",
    "sri lanka": "LK", "pakistan": "PK", "maldives": "MV", "bhutan": "BT", "nepal": "NP",
    "japan": "JP", "south korea": "KR", "korea": "KR", "china": "CN", "hong kong": "HK", "taiwan": "TW",
    "singapore": "SG", "malaysia": "MY", "thailand": "TH", "vietnam": "VN", "philippines": "PH", "indonesia": "ID",
    "germany": "DE", "france": "FR", "netherlands": "NL", "belgium": "BE", "luxembourg": "LU", "austria": "AT",
    "switzerland": "CH", "italy": "IT", "spain": "ES", "portugal": "PT", "denmark": "DK", "sweden": "SE",
    "norway": "NO", "finland": "FI", "poland": "PL", "czech republic": "CZ", "czechia": "CZ", "hungary": "HU",
    "greece": "GR", "romania": "RO", "cyprus": "CY", "malta": "MT", "croatia": "HR", "estonia": "EE",
    "latvia": "LV", "lithuania": "LT", "slovakia": "SK", "slovenia": "SI", "bulgaria": "BG",
    "south africa": "ZA", "brazil": "BR", "mexico": "MX",
}


def country_iso2(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    clean = str(name).strip()
    if len(clean) == 2 and clean.isalpha():
        return clean.upper()
    return _COUNTRY_ISO2.get(clean.lower())


# TrackingMore errors that won't change by retrying (bad number, bad courier,
# missing courier fields). Such numbers are not re-sent for a few hours, so
# every tracking-page view doesn't repeat the same refused calls.
_PERMANENT_REFUSALS = {4110, 4120, 4122, 4123, 4124}
_REFUSED_TTL_SECONDS = 6 * 60 * 60
_refused: Dict[str, float] = {}
# Couriers' own tracking pages that open one parcel directly, by TrackingMore courier code
_PARCEL_LINKS = {
    "dhl": "https://www.dhl.com/en/express/tracking.html?AWB={n}",
    "fedex": "https://www.fedex.com/fedextrack/?trknbr={n}",
    "ups": "https://www.ups.com/track?tracknum={n}",
    "aramex": "https://www.aramex.com/track/results?mode=0&ShipmentNumber={n}",
    "dpd-uk": "https://track.dpd.co.uk/search?reference={n}",
    "dpd-de": "https://tracking.dpd.de/status/en_US/parcel/{n}",
    "usps": "https://tools.usps.com/go/TrackConfirmAction?tLabels={n}",
    "star-track": "https://startrack.com.au/track/details/{n}",
}
# TrackingMore courier list (code -> courier_url etc.), refreshed daily
_courier_list: Dict[str, Dict[str, Any]] = {}
_courier_list_at = 0.0

# TrackingMore ids whose language was already switched in this run
_language_set: set = set()


def _language() -> str:
    return getattr(config, "TRACKINGMORE_LANGUAGE", "en") or "en"


def _translation_fields() -> Dict[str, Any]:
    """Ask TrackingMore for events in our language (default English)."""
    return {
        "language": _language(),
        "translate_detail": 1 if getattr(config, "TRACKINGMORE_TRANSLATE_DETAIL", True) else 0,
        "translate_location": 1,  # free
        "translate_state": 1,     # free
        "translate_city": 1,      # free
    }


def _remember_refusal(number: str, code: Any) -> None:
    try:
        if int(code) in _PERMANENT_REFUSALS:
            _refused[number] = _time.time() + _REFUSED_TTL_SECONDS
    except (TypeError, ValueError):
        pass


def _recently_refused(number: str) -> bool:
    until = _refused.get(number)
    if until and until > _time.time():
        return True
    _refused.pop(number, None)
    return False



def save_trackingmore_events(db, shipment, tracking_number: str, checkpoints: List[Dict[str, Any]],
                             courier_code: Optional[str], source: str) -> int:
    """
    Makes the saved TrackingMore events of one shipment + number match TrackingMore's latest
    full list. Saved TrackingMore events that are no longer in it (e.g. the same scans in the
    courier's own language before English was switched on) are removed, so the timeline
    doesn't show every scan twice. Events NetPack added itself are never touched.
    Returns the number of events added.
    """
    from models.shipment import TrackingEvent

    if not checkpoints:
        return 0
    numbers = {str(tracking_number or "").strip(), clean_tracking_number(tracking_number)}
    fresh = {f"{cp.get('location')}_{cp.get('activity')}" for cp in checkpoints}

    for te in list(shipment.trackingEvents):
        if (te.source or "").upper().startswith("TRACKINGMORE") and str(te.trackingNumber or "").strip() in numbers \
                and f"{te.location}_{te.activity}" not in fresh:
            shipment.trackingEvents.remove(te)
            db.delete(te)

    existing = {f"{te.location}_{te.activity}" for te in shipment.trackingEvents}
    added = 0
    for cp in checkpoints:
        sig = f"{cp.get('location')}_{cp.get('activity')}"
        if sig in existing:
            continue
        existing.add(sig)
        dt_val = None
        if cp.get("timestamp"):
            try:
                dt_val = datetime.fromisoformat(cp["timestamp"])
            except Exception:
                dt_val = None
        te = TrackingEvent(
            shipmentId=shipment.id,
            trackingNumber=str(tracking_number).strip(),
            courierCode=courier_code,
            status=cp.get("status") or "CARRIER_SCANNED",
            location=cp.get("location") or "Carrier Facility",
            activity=cp.get("activity") or "Carrier Scan",
            country=cp.get("country") or "",
            checkpointTime=dt_val or datetime.utcnow(),
            rawJson=json.dumps(cp, default=str)[:3900],
            source=source,
        )
        shipment.trackingEvents.append(te)
        added += 1
    return added

def forget_refusal(number: str) -> None:
    """Called when staff change a shipment's number or courier, so it's tried again."""
    _refused.pop(clean_tracking_number(number), None)


class TrackingMoreService:
    """
    TrackingMore API v4 Client for Couriers & Air Cargo.
    Docs: https://www.trackingmore.com/v4/api-index.html
    """
    BASE_URL = "https://api.trackingmore.com/v4"

    # Canonical courier slug mapping for TrackingMore
    COURIER_MAP = {
        "fedex": "fedex",
        "dhl": "dhl",
        "dhl express": "dhl",
        "dpd": "dpd",
        "dpd uk": "dpd-uk",
        "dpd de": "dpd-de",
        "ups": "ups",
        "aramex": "aramex",
        "usps": "usps",
        "skynet": "skynetworldwide",
        "sky net": "skynetworldwide",
        "skynet worldwide": "skynetworldwide",
        "skynet-worldwide": "skynetworldwide",
        "skynetworldwide": "skynetworldwide",
        "tnt": "tnt",
        "ems": "ems",
        "royal mail": "royal-mail",
        "startrack": "star-track",
        "star track": "star-track",
        "star-track": "star-track",
        "australia post": "australia-post",
        "auspost": "australia-post",
        # Major Airline Cargo prefixes / codes supported
        "emirates": "emirates",
        "qatar": "qatar-airways",
        "qatar airways": "qatar-airways",
        "air india": "air-india",
        "klm": "klm",
        "lufthansa": "lufthansa",
        "british airways": "british-airways",
    }

    def __init__(self):
        self.api_key = config.TRACKINGMORE_API_KEY or os.getenv("TRACKINGMORE_API_KEY", "")
        self.webhook_secret = config.TRACKINGMORE_WEBHOOK_SECRET or os.getenv("TRACKINGMORE_WEBHOOK_SECRET", "")
        self._extra_fields: Dict[str, Dict[str, str]] = {}  # per number: postcode/country for couriers like DPD

    @property
    def is_configured(self) -> bool:
        active_key = self.api_key or config.TRACKINGMORE_API_KEY or os.getenv("TRACKINGMORE_API_KEY", "")
        return bool(active_key and active_key.strip())

    def get_masked_key(self) -> str:
        active_key = self.api_key or config.TRACKINGMORE_API_KEY or os.getenv("TRACKINGMORE_API_KEY", "")
        if not active_key or not active_key.strip():
            return ""
        key = active_key.strip()
        if len(key) <= 8:
            return "****"
        return f"{key[:4]}...{key[-4:]}"

    @property
    def has_secret(self) -> bool:
        sec = self.webhook_secret or config.TRACKINGMORE_WEBHOOK_SECRET or os.getenv("TRACKINGMORE_WEBHOOK_SECRET", "")
        return bool(sec and sec.strip())

    def get_masked_secret(self) -> str:
        sec = self.webhook_secret or config.TRACKINGMORE_WEBHOOK_SECRET or os.getenv("TRACKINGMORE_WEBHOOK_SECRET", "")
        if not sec or not sec.strip():
            return ""
        s = sec.strip()
        if len(s) <= 8:
            return "****"
        return f"{s[:4]}...{s[-4:]}"

    def update_credentials(self, api_key: str, webhook_secret: Optional[str] = None) -> bool:
        """
        Updates in-memory credentials and persists them to the .env file.
        """
        clean_key = (api_key or "").strip()
        clean_secret = (webhook_secret or "").strip()

        self.api_key = clean_key
        if webhook_secret is not None:
            self.webhook_secret = clean_secret

        config.TRACKINGMORE_API_KEY = self.api_key
        config.TRACKINGMORE_WEBHOOK_SECRET = self.webhook_secret
        os.environ["TRACKINGMORE_API_KEY"] = self.api_key
        os.environ["TRACKINGMORE_WEBHOOK_SECRET"] = self.webhook_secret

        # Persist to .env file
        try:
            env_file = config.ENV_FILE
            lines = []
            if env_file.exists():
                with open(env_file, "r", encoding="utf-8") as f:
                    lines = f.readlines()

            key_found = False
            secret_found = False
            new_lines = []

            for line in lines:
                stripped = line.strip()
                if stripped.startswith("TRACKINGMORE_API_KEY="):
                    new_lines.append(f"TRACKINGMORE_API_KEY={clean_key}\n")
                    key_found = True
                elif stripped.startswith("TRACKINGMORE_WEBHOOK_SECRET="):
                    new_lines.append(f"TRACKINGMORE_WEBHOOK_SECRET={clean_secret}\n")
                    secret_found = True
                else:
                    new_lines.append(line)

            if not key_found:
                new_lines.append(f"TRACKINGMORE_API_KEY={clean_key}\n")
            if not secret_found and clean_secret:
                new_lines.append(f"TRACKINGMORE_WEBHOOK_SECRET={clean_secret}\n")

            with open(env_file, "w", encoding="utf-8") as f:
                f.writelines(new_lines)
            logger.info("TrackingMore credentials persisted to .env")
            return True
        except Exception as e:
            logger.error(f"Failed to persist TrackingMore credentials to .env: {e}")
            return False

    def _get_headers(self) -> Dict[str, str]:
        active_key = (self.api_key or config.TRACKINGMORE_API_KEY or os.getenv("TRACKINGMORE_API_KEY", "")).strip()
        return {
            "Tracking-Api-Key": active_key,
            "Content-Type": "application/json",
            "Accept": "application/json"
        }

    def normalize_courier_code(self, carrier_name_or_code: Optional[str]) -> Optional[str]:
        if not carrier_name_or_code:
            return None
        clean = carrier_name_or_code.strip().lower()
        # 1. Exact match
        if clean in self.COURIER_MAP:
            return self.COURIER_MAP[clean]
        # 2. Compressed match (e.g. "sky net" -> "skynet")
        compressed = clean.replace(" ", "").replace("-", "").replace("_", "")
        if compressed in self.COURIER_MAP:
            return self.COURIER_MAP[compressed]
        # 3. Whole-word match inside a longer name (e.g. "DHL Express Nepal" -> dhl), never
        #    part of another word ("Groups Cargo" is not UPS, "Systems" is not EMS)
        import re as _re
        for key, slug in sorted(self.COURIER_MAP.items(), key=lambda kv: -len(kv[0])):
            if _re.search(r"(?<![a-z0-9])" + _re.escape(key) + r"(?![a-z0-9])", clean):
                return slug
        # 4. Name written without spaces that starts with a courier (e.g. "UPSNepal", "DHLExpress")
        for key, slug in sorted(self.COURIER_MAP.items(), key=lambda kv: -len(kv[0])):
            key_clean = key.replace(" ", "").replace("-", "").replace("_", "")
            if len(key_clean) >= 3 and compressed.startswith(key_clean):
                return slug
        return clean.replace(" ", "-")

    def detect_courier(self, tracking_number: str) -> Optional[str]:
        """Detect courier code using TrackingMore auto-detection endpoint."""
        if not self.is_configured:
            return None
        try:
            url = f"{self.BASE_URL}/carriers/detect"
            payload = {"tracking_number": clean_tracking_number(tracking_number)}
            resp = requests.post(url, json=payload, headers=self._get_headers(), timeout=10)
            if resp.status_code == 200:
                data = resp.json()
                items = data.get("data", [])
                if items and isinstance(items, list):
                    return items[0].get("courier_code")
                _log_refusal("Detect courier", tracking_number, message="no courier matched this number")
            else:
                _log_refusal("Detect courier", tracking_number, resp)
        except Exception as e:
            _log_refusal("Detect courier", tracking_number, message=f"connection error: {e}")
        return None

    @staticmethod
    def extras_for_shipment(shipment) -> Dict[str, Any]:
        """Destination postcode, country and ship date from a shipment, for couriers
        such as DPD that TrackingMore won't accept without them."""
        enq = getattr(shipment, "enquiry", None)
        postal = None
        country = None
        if enq is not None:
            postal = (getattr(enq, "receiverPostcode", None) or "").strip() or None
            if not postal:
                combo = (getattr(enq, "receiverPostcodeCity", None) or "").strip()
                postal = combo.split(",")[0].strip() if combo else None
            country = getattr(enq, "receiverCountry", None)
        return {
            "postal_code": postal,
            "destination_country": country,
            "ship_date": getattr(shipment, "createdAt", None),
        }

    def create_tracking(
        self,
        tracking_number: str,
        courier_code: Optional[str] = None,
        customer_name: Optional[str] = None,
        title: Optional[str] = None,
        note: Optional[str] = None,
        postal_code: Optional[str] = None,
        destination_country: Optional[str] = None,
        ship_date: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """
        Registers a tracking number with TrackingMore for continuous monitoring & webhook triggers.
        postal_code / destination_country / ship_date are sent for couriers that need
        them (e.g. DPD); they're remembered so later automatic registrations reuse them.
        """
        clean_num = clean_tracking_number(tracking_number)
        if not clean_num:
            return {"success": False, "message": "Empty tracking number"}
        extras = self._extra_fields.get(clean_num, {})
        if postal_code or destination_country or ship_date:
            extras = {
                "tracking_postal_code": (postal_code or "").strip() or None,
                "tracking_destination_country": country_iso2(destination_country),
                "tracking_origin_country": "NP",
                "tracking_ship_date": ship_date.strftime("%Y%m%d") if ship_date else None,
            }
            extras = {k: v for k, v in extras.items() if v}
            self._extra_fields[clean_num] = extras
        if _recently_refused(clean_num):
            return {"success": False, "skipped": True, "message": "Refused by TrackingMore recently; not retried yet"}
        slug = self.normalize_courier_code(courier_code) or self.detect_courier(clean_num)

        if not self.is_configured:
            _log_refusal("Create tracking", clean_num, message="TRACKINGMORE_API_KEY is not set on the server")
            return {
                "success": False,
                "configured": False,
                "message": "TrackingMore API key is not configured. Add TRACKINGMORE_API_KEY in .env"
            }

        if not slug:
            _log_refusal("Create tracking", clean_num, message=f"could not work out the courier from '{courier_code}'")
            return {
                "success": False,
                "configured": True,
                "message": f"Could not determine courier code for tracking number '{clean_num}'"
            }

        url = f"{self.BASE_URL}/trackings/create"
        body = {
            "tracking_number": clean_num,
            "courier_code": slug,
            "customer_name": customer_name or "",
            "title": title or f"Netpack Shipment {clean_num}",
            "note": note or "Tracked via NetPack Logistic Integration",
            **_translation_fields(),
            **extras,
        }

        try:
            resp = requests.post(url, json=body, headers=self._get_headers(), timeout=12)
            res_data = resp.json() if resp.text else {}
            code = res_data.get("meta", {}).get("code") or res_data.get("code")

            # 200/201 = success; 4016 / 40016 = tracking number already exists in account
            if resp.status_code in (200, 201) or code in (200, 201, 4016, 40016):
                return {
                    "success": True,
                    "tracking_number": clean_num,
                    "courier_code": slug,
                    "already_existed": code in (4016, 40016),
                    "data": res_data.get("data", {})
                }
            _log_refusal(
                f"Create tracking (courier '{slug}', extra fields: {', '.join(sorted(extras)) or 'none'})",
                clean_num if clean_num == tracking_number.strip() else f"{clean_num}' from '{tracking_number.strip()}",
                resp,
            )
            _remember_refusal(clean_num, code)
            return {
                "success": False,
                "message": res_data.get("meta", {}).get("message") or res_data.get("message") or resp.text
            }
        except Exception as e:
            _log_refusal(f"Create tracking (courier '{slug}')", clean_num, message=f"connection error: {e}")
            return {"success": False, "message": str(e)}

    def _ensure_language(self, raw_info: Dict[str, Any]) -> None:
        """Trackings registered before the language fix: switch them to our language
        once (free; the courier's own English is used where it has one)."""
        tid = raw_info.get("id")
        current = (raw_info.get("language") or "").strip().lower()
        if not tid or tid in _language_set or current == _language():
            return
        _language_set.add(tid)
        try:
            resp = requests.put(f"{self.BASE_URL}/trackings/update/{tid}", json={"language": _language()},
                                headers=self._get_headers(), timeout=12)
            if resp.status_code not in (200, 201):
                _log_refusal(f"Set language '{_language()}'", raw_info.get("tracking_number") or str(tid), resp)
        except Exception as e:
            _log_refusal(f"Set language '{_language()}'", raw_info.get("tracking_number") or str(tid),
                         message=f"connection error: {e}")

    def courier_info(self, courier_code: Optional[str]) -> Dict[str, Any]:
        """Courier details from TrackingMore's courier list (cached for a day; free call)."""
        global _courier_list, _courier_list_at
        import time as _time
        if not courier_code:
            return {}
        age = _time.time() - _courier_list_at
        if (not _courier_list and age > 3600) or age > 86400:
            _courier_list_at = _time.time()  # also stops retrying for an hour after a failure
            if self.is_configured:
                try:
                    resp = requests.get(f"{self.BASE_URL}/couriers/all", headers=self._get_headers(), timeout=8)
                    items = (resp.json() or {}).get("data") or [] if resp.status_code == 200 else []
                    if items:
                        _courier_list = {str(c.get("courier_code") or "").lower(): c for c in items if c.get("courier_code")}
                except Exception as e:
                    logger.warning(f"[TrackingMore] Could not load courier list: {e}")
        return _courier_list.get(courier_code.strip().lower(), {})

    def carrier_tracking_link(self, tracking_number: Optional[str], courier_code: Optional[str]) -> Optional[str]:
        """
        Link for the "Track with Carrier" button: the courier's page for this parcel if we
        know it, else the courier's own website from TrackingMore, else None (hide the button).
        """
        number = clean_tracking_number(tracking_number)
        code = (courier_code or "").strip().lower()
        if not number or not code:
            return None
        if code in _PARCEL_LINKS:
            return _PARCEL_LINKS[code].format(n=number)
        url = str(self.courier_info(code).get("courier_url") or "").strip()
        return url if url.lower().startswith(("http://", "https://")) else None

    def modify_courier(
        self,
        tracking_number: str,
        new_courier_code: str,
        current_courier_code: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Modifies / overrides the assigned courier for a tracking number in TrackingMore.
        Endpoint: POST /v4/trackings/modify-courier
        """
        clean_num = clean_tracking_number(tracking_number)
        forget_refusal(clean_num)
        new_slug = self.normalize_courier_code(new_courier_code) or new_courier_code.strip().lower()
        curr_slug = self.normalize_courier_code(current_courier_code) if current_courier_code else None

        if not self.is_configured:
            return {"success": False, "configured": False, "message": "TrackingMore API key not configured"}

        if not new_slug:
            return {"success": False, "message": "A valid target courier code is required"}

        url = f"{self.BASE_URL}/trackings/modify-courier"
        body = {
            "tracking_number": clean_num,
            "new_courier_code": new_slug
        }
        if curr_slug:
            body["courier_code"] = curr_slug

        try:
            resp = requests.post(url, json=body, headers=self._get_headers(), timeout=12)
            res_data = resp.json() if resp.text else {}
            code = res_data.get("meta", {}).get("code") or res_data.get("code")

            if resp.status_code in (200, 201) or code in (200, 201):
                return {
                    "success": True,
                    "tracking_number": clean_num,
                    "new_courier_code": new_slug,
                    "data": res_data.get("data", [])
                }
            # Fallback: if modify-courier returns error, attempt re-registration with create_tracking
            _log_refusal(f"Change courier to '{new_slug}'", clean_num, resp)
            reg = self.create_tracking(tracking_number=clean_num, courier_code=new_slug)
            return reg
        except Exception as e:
            _log_refusal(f"Change courier to '{new_slug}'", clean_num, message=f"connection error: {e}")
            return {"success": False, "message": str(e)}

    def create_awb(self, awb_number: str) -> Dict[str, Any]:
        """
        Registers an Air Waybill (MAWB) with TrackingMore AWB tracking API.
        Endpoint: POST /v4/awb/create
        """
        clean_num = clean_tracking_number(awb_number)
        if not self.is_configured:
            return {"success": False, "configured": False, "message": "TrackingMore API key not configured"}
        if _recently_refused("AWB" + clean_num):
            return {"success": False, "skipped": True, "message": "AWB refused by TrackingMore recently"}

        url = f"{self.BASE_URL}/awb/create"
        payload = {"awb_number": clean_num}

        try:
            resp = requests.post(url, json=payload, headers=self._get_headers(), timeout=12)
            res_data = resp.json() if resp.content else {}
            meta = res_data.get("meta", {})
            if resp.status_code in (200, 201) and meta.get("code") in (200, 201):
                return {"success": True, "data": res_data.get("data")}

            _log_refusal("Create AWB", clean_num, resp)
            _remember_refusal("AWB" + clean_num, meta.get("code"))
            if meta.get("code") == 4190 or "quota" in str(res_data).lower():
                _refused["AWB" + clean_num] = _time.time() + _REFUSED_TTL_SECONDS
            if meta.get("code") == 4190 or "quota" in str(res_data).lower():
                return {
                    "success": False,
                    "quota_exceeded": True,
                    "message": "TrackingMore AWB quota exceeded (0/5 credits). Please upgrade AWB plan in TrackingMore."
                }
            return {
                "success": False,
                "message": meta.get("message") or resp.text
            }
        except Exception as e:
            return {"success": False, "message": str(e)}

    def get_awb(self, awb_number: str) -> Dict[str, Any]:
        """
        Queries real-time Air Waybill (MAWB) tracking from TrackingMore AWB API.
        Endpoint: GET /v4/awb/get?awb_numbers={awb_number}
        """
        clean_num = clean_tracking_number(awb_number)
        if not self.is_configured:
            return {"found": False, "configured": False, "message": "TrackingMore API key not configured"}
        if _recently_refused("AWB" + clean_num):
            return {"found": False, "configured": True, "message": "AWB refused by TrackingMore recently"}

        url = f"{self.BASE_URL}/awb/get"
        params = {"awb_numbers": clean_num}

        try:
            resp = requests.get(url, params=params, headers=self._get_headers(), timeout=12)
            res_data = resp.json() if resp.content else {}
            meta = res_data.get("meta", {})

            if meta.get("code") == 4190 or "quota" in str(res_data).lower():
                return {
                    "found": False,
                    "configured": True,
                    "quota_exceeded": True,
                    "message": "TrackingMore AWB quota limitation reached (0/5 credits). Upgrade AWB plan in TrackingMore to enable live airline tracking."
                }

            if resp.status_code == 200 and meta.get("code") == 200:
                success_list = res_data.get("data", {}).get("success", [])
                if success_list:
                    item = success_list[0]
                    return {
                        "found": True,
                        "configured": True,
                        "awb_number": clean_num,
                        "awb_status": item.get("awb_status"),
                        "origin": item.get("origin"),
                        "destination": item.get("destination"),
                        "flight_info": item.get("flight_info"),
                        "flight_info_new": item.get("flight_info_new"),
                        "last_event": item.get("last_event"),
                        "raw_data": item
                    }
        except Exception as e:
            logger.error(f"Error querying TrackingMore AWB: {e}")

        return {"found": False, "configured": True, "message": "No live TrackingMore AWB record found"}

    def get_tracking(self, tracking_number: str, courier_code: Optional[str] = None) -> Dict[str, Any]:
        """
        Queries real-time tracking information from TrackingMore.
        """
        clean_num = clean_tracking_number(tracking_number)
        slug = self.normalize_courier_code(courier_code)

        if not self.is_configured:
            return {"found": False, "configured": False, "message": "TrackingMore API key not configured"}
        if not clean_num or _recently_refused(clean_num):
            return {"found": False, "configured": True, "message": "Tracking number was refused by TrackingMore recently"}

        url = f"{self.BASE_URL}/trackings/get"
        params = {"tracking_numbers": clean_num, "lang": _language()}
        if slug:
            params["courier_code"] = slug

        try:
            resp = requests.get(url, params=params, headers=self._get_headers(), timeout=12)
            if resp.status_code == 200:
                res_data = resp.json()
                items = res_data.get("data", [])
                if items and isinstance(items, list) and len(items) > 0:
                    raw_info = items[0]
                    self._ensure_language(raw_info)
                    checkpoints = self.extract_checkpoints_from_data(raw_info)

                    # Compute best overall status
                    del_status = raw_info.get("delivery_status")
                    latest_substatus = raw_info.get("substatus") or raw_info.get("latest_substatus") or ""
                    milestone_date = raw_info.get("milestone_date") or {}
                    estimated_delivery = (
                        raw_info.get("estimated_delivery_date")
                        or raw_info.get("expected_delivery")
                        or raw_info.get("predicted_delivery_date")
                        or (milestone_date.get("estimated_delivery") if isinstance(milestone_date, dict) else None)
                        or (milestone_date.get("delivery") if isinstance(milestone_date, dict) else None)
                    )
                    latest_event = raw_info.get("latest_event") or ""
                    c_code = raw_info.get("courier_code") or courier_code
                    mapped_overall = self.map_status(
                        tm_status=del_status,
                        substatus=latest_substatus,
                        activity=latest_event,
                        courier_code=c_code
                    )

                    # If checkpoints exist and latest checkpoint has a more advanced status, respect it
                    if checkpoints:
                        latest_cp = checkpoints[0]
                        if mapped_overall in ("IN_TRANSIT", "ARRIVED_AT_HUB") and latest_cp.get("status") in ("CARRIER_SCANNED", "OUT_FOR_DELIVERY", "DELIVERED"):
                            mapped_overall = latest_cp["status"]

                    return {
                        "found": True,
                        "configured": True,
                        "tracking_number": clean_num,
                        "courier_code": raw_info.get("courier_code") or slug,
                        "delivery_status": del_status,
                        "overall_status": mapped_overall,
                        "latest_event": latest_event,
                        "latest_checkpoint_time": raw_info.get("latest_checkpoint_time"),
                        "estimated_delivery_date": estimated_delivery,
                        "raw_info": raw_info,
                        "checkpoints": checkpoints
                    }

            # If not yet registered with TrackingMore (e.g. 4102 or empty), auto-create tracking now
            if resp.status_code != 200:
                try:
                    get_code = (resp.json() or {}).get("meta", {}).get("code")
                except Exception:
                    get_code = None
                if get_code != 4102:  # 4102 = not registered yet; registering it next is normal
                    _log_refusal("Get tracking", clean_num, resp)
                _remember_refusal(clean_num, get_code)
                if _recently_refused(clean_num):
                    return {"found": False, "configured": True, "message": "Tracking number refused by TrackingMore"}
            reg_res = self.create_tracking(tracking_number=clean_num, courier_code=slug)
            if reg_res.get("success") and reg_res.get("data"):
                raw_info = reg_res["data"]
                checkpoints = self.extract_checkpoints_from_data(raw_info)
                if checkpoints or raw_info.get("delivery_status") or raw_info.get("latest_event"):
                    del_status = raw_info.get("delivery_status")
                    latest_substatus = raw_info.get("substatus") or raw_info.get("latest_substatus") or ""
                    milestone_date = raw_info.get("milestone_date") or {}
                    estimated_delivery = (
                        raw_info.get("estimated_delivery_date")
                        or raw_info.get("expected_delivery")
                        or raw_info.get("predicted_delivery_date")
                        or (milestone_date.get("estimated_delivery") if isinstance(milestone_date, dict) else None)
                        or (milestone_date.get("delivery") if isinstance(milestone_date, dict) else None)
                    )
                    latest_event = raw_info.get("latest_event") or ""
                    c_code = raw_info.get("courier_code") or slug or courier_code
                    mapped_overall = self.map_status(
                        tm_status=del_status,
                        substatus=latest_substatus,
                        activity=latest_event,
                        courier_code=c_code
                    )
                    if checkpoints:
                        latest_cp = checkpoints[0]
                        if mapped_overall in ("IN_TRANSIT", "ARRIVED_AT_HUB") and latest_cp.get("status") in ("CARRIER_SCANNED", "OUT_FOR_DELIVERY", "DELIVERED"):
                            mapped_overall = latest_cp["status"]

                    return {
                        "found": True,
                        "configured": True,
                        "tracking_number": clean_num,
                        "courier_code": raw_info.get("courier_code") or slug,
                        "delivery_status": del_status,
                        "overall_status": mapped_overall,
                        "latest_event": latest_event,
                        "latest_checkpoint_time": raw_info.get("latest_checkpoint_time"),
                        "estimated_delivery_date": estimated_delivery,
                        "raw_info": raw_info,
                        "checkpoints": checkpoints
                    }

            # Retry GET once after registration
            if reg_res.get("success") or reg_res.get("already_existed"):
                retry_resp = requests.get(url, params=params, headers=self._get_headers(), timeout=12)
                if retry_resp.status_code == 200:
                    retry_data = retry_resp.json()
                    items = retry_data.get("data", [])
                    if items and isinstance(items, list) and len(items) > 0:
                        raw_info = items[0]
                        checkpoints = self.extract_checkpoints_from_data(raw_info)
                        del_status = raw_info.get("delivery_status")
                        latest_substatus = raw_info.get("substatus") or raw_info.get("latest_substatus") or ""
                        milestone_date = raw_info.get("milestone_date") or {}
                        estimated_delivery = (
                            raw_info.get("estimated_delivery_date")
                            or raw_info.get("expected_delivery")
                            or raw_info.get("predicted_delivery_date")
                            or (milestone_date.get("estimated_delivery") if isinstance(milestone_date, dict) else None)
                            or (milestone_date.get("delivery") if isinstance(milestone_date, dict) else None)
                        )
                        latest_event = raw_info.get("latest_event") or ""
                        c_code = raw_info.get("courier_code") or slug or courier_code
                        mapped_overall = self.map_status(
                            tm_status=del_status,
                            substatus=latest_substatus,
                            activity=latest_event,
                            courier_code=c_code
                        )
                        if checkpoints:
                            latest_cp = checkpoints[0]
                            if mapped_overall in ("IN_TRANSIT", "ARRIVED_AT_HUB") and latest_cp.get("status") in ("CARRIER_SCANNED", "OUT_FOR_DELIVERY", "DELIVERED"):
                                mapped_overall = latest_cp["status"]

                        return {
                            "found": True,
                            "configured": True,
                            "tracking_number": clean_num,
                            "courier_code": raw_info.get("courier_code") or slug,
                            "delivery_status": del_status,
                            "overall_status": mapped_overall,
                            "latest_event": latest_event,
                            "latest_checkpoint_time": raw_info.get("latest_checkpoint_time"),
                            "estimated_delivery_date": estimated_delivery,
                            "raw_info": raw_info,
                            "checkpoints": checkpoints
                        }
        except Exception as e:
            _log_refusal("Get tracking", clean_num, message=f"connection error: {e}")

        return {"found": False, "configured": True, "message": "No live TrackingMore record found"}

    AIRLINE_COURIER_CODES = {
        "emirates", "qatar", "qatar-airways", "air-india", "klm", "lufthansa", "british-airways", "airline", "airline_mawb"
    }

    def map_status(
        self,
        tm_status: Optional[str] = None,
        substatus: Optional[str] = None,
        activity: Optional[str] = None,
        courier_code: Optional[str] = None
    ) -> str:
        """
        Maps TrackingMore delivery_status, substatus, and checkpoint activity
        to Netpack standard lifecycle phases:
        - ENQUIRY_GENERATED
        - SHIPMENT_CREATED
        - IN_TRANSIT (Airline air freight phase)
        - ARRIVED_AT_HUB (Destination airport cargo terminal arrival)
        - CARRIER_SCANNED (Courier carrier like UPS/FedEx/DHL/DPD has scanned cargo)
        - OUT_FOR_DELIVERY (Courier final delivery run)
        - DELIVERED (Successfully delivered to consignee)
        """
        s = (tm_status or "").lower().strip()
        sub = (substatus or "").lower().strip()
        act = (activity or "").lower().strip()
        courier = (courier_code or "").lower().strip()
        is_airline = any(ac in courier for ac in self.AIRLINE_COURIER_CODES)

        # 1. DELIVERED
        is_future_or_scheduled = any(kw in act for kw in (
            "will be delivered", "will now be delivered", "to be delivered",
            "scheduled for delivery", "scheduled to be delivered", "estimated delivery",
            "attempted delivery", "delivery attempted"
        ))
        if not is_future_or_scheduled and (
            s == "delivered" or "delivered" in sub or "delivered to" in act or 
            "has been delivered" in act or "successfully delivered" in act or 
            act == "delivered" or act.startswith("delivered ")
        ):
            return "DELIVERED"

        # 2. OUT FOR DELIVERY
        if (
            s in ("out_for_delivery", "outfordelivery")
            or sub in ("transit003", "out_for_delivery", "outfordelivery")
            or "out for delivery" in act
            or "onboard for delivery" in act
            or "on board for delivery" in act
            or "with delivery courier" in act
            or "with courier" in act
            or "with driver" in act
            or "scheduled for delivery" in act
            or "delivery driver" in act
            or "loaded onto delivery vehicle" in act
        ):
            return "OUT_FOR_DELIVERY"

        # 3. EXCEPTIONS & TERMINAL STATES
        if s in ("undelivered", "exception", "failed_attempt") or "exception" in sub or "failed" in act:
            return "EXCEPTION"
        if s in ("expired", "cancelled") or "cancelled" in act:
            return "CANCELLED"
        if s in ("pending", "notfound"):
            return "PENDING"

        # 4. AIRLINE FREIGHT TRACKING (Airline Air Cargo phase)
        if is_airline:
            if (
                sub in ("transit005", "transit002", "transit004")
                or "arrived at hub" in act
                or "destination hub" in act
                or "arrived at facility" in act
                or "landed" in act
            ):
                return "ARRIVED_AT_HUB"
            return "IN_TRANSIT"

        # 5. COURIER CARRIER TRACKING (UPS, FedEx, DHL, DPD, Aramex, etc.)
        # In NetPack's logistics lifecycle:
        # "IN_TRANSIT" is strictly the airline flight / freight phase from Nepal.
        # Once the shipment is received and scanned by the courier carrier (UPS, etc.),
        # the status in NetPack's system is CARRIER_SCANNED.
        return "CARRIER_SCANNED"

    def extract_checkpoints_from_data(self, data: Dict[str, Any]) -> List[Dict[str, Any]]:
        """
        Parses origin_info.trackinfo and destination_info.trackinfo from TrackingMore into standard checkpoints.
        Handles TrackingMore API v4 fields (tracking_detail, checkpoint_date, checkpoint_delivery_status/substatus, location).
        """
        results: List[Dict[str, Any]] = []
        seen_keys = set()

        def add_trackinfo(tracks: List[Dict[str, Any]], carrier_slug: str):
            for t in tracks or []:
                date_str = (
                    t.get("checkpoint_date")
                    or t.get("Date")
                    or t.get("date")
                    or t.get("checkpoint_time")
                )

                # TrackingMore v4 puts the actual carrier scan description into 'tracking_detail'
                tracking_detail = (
                    t.get("tracking_detail")
                    or t.get("StatusDescription")
                    or t.get("status_description")
                    or t.get("Details")
                    or t.get("details")
                    or t.get("checkpoint_delivery_substatus")
                    or ""
                ).strip()

                loc_str = (
                    t.get("location")
                    or t.get("Location")
                    or t.get("checkpoint_location")
                )
                if not loc_str:
                    city = t.get("city") or ""
                    state = t.get("state") or ""
                    country = t.get("country_iso2") or t.get("country") or ""
                    parts = [p for p in (city, state, country) if p]
                    loc_str = " ".join(parts) if parts else "Carrier Facility"
                loc_str = loc_str.strip()

                if not date_str and not tracking_detail:
                    continue

                dedup_key = f"{date_str}_{loc_str}_{tracking_detail}"
                if dedup_key in seen_keys:
                    continue
                seen_keys.add(dedup_key)

                dt = None
                if date_str:
                    for fmt in (
                        "%Y-%m-%dT%H:%M:%S%z",
                        "%Y-%m-%dT%H:%M:%SZ",
                        "%Y-%m-%dT%H:%M:%S",
                        "%Y-%m-%d %H:%M:%S",
                        "%Y-%m-%d %H:%M",
                        "%Y-%m-%d"
                    ):
                        try:
                            dt = datetime.strptime(date_str.strip()[:19], fmt[:19])
                            break
                        except Exception:
                            pass

                status_code = t.get("checkpoint_delivery_status") or t.get("checkpoint_status") or t.get("status")
                substatus_code = t.get("checkpoint_delivery_substatus") or t.get("substatus")

                mapped_st = self.map_status(
                    tm_status=status_code,
                    substatus=substatus_code,
                    activity=tracking_detail,
                    courier_code=carrier_slug
                )

                country_code = t.get("country_iso2") or t.get("country") or ""

                results.append({
                    "timestamp": dt.isoformat() if dt else date_str,
                    "dt_object": dt or datetime.min,
                    "location": loc_str,
                    "status": mapped_st,
                    "activity": tracking_detail,
                    "country": country_code,
                    "source": f"TRACKINGMORE:{carrier_slug.upper()}" if carrier_slug else "TRACKINGMORE",
                    "courier_code": carrier_slug
                })

        # Origin trackinfo
        origin = data.get("origin_info") or {}
        add_trackinfo(origin.get("trackinfo") or [], data.get("courier_code") or origin.get("courier_code") or "courier")

        # Destination trackinfo
        dest = data.get("destination_info") or {}
        add_trackinfo(dest.get("trackinfo") or [], dest.get("courier_code") or data.get("courier_code") or "courier")

        # Reverse TrackingMore raw array (TrackingMore lists oldest-first, we standardise to newest-first)
        results.reverse()
        # Sort chronologically in DESCENDING order (newest 1st, oldest at bottom)
        results.sort(key=lambda x: x.get("dt_object", datetime.min), reverse=True)
        # Remove helper dt_object
        for r in results:
            r.pop("dt_object", None)

        return results


trackingmore_service = TrackingMoreService()
