"""
Import a MySQL backup of the old Node.js / Prisma NetPack system into this
backend's PostgreSQL database.

WARNING: in "commit" mode this DELETES the existing data in the tables listed in
MAP (plus EXTRA_WIPE) and replaces it with the backup. There is no undo.
Settings tables (website content, customs consignees/hubs/settings, surcharge
rules, uploaded files) are kept.

Usage (run from the netpack-backend-python folder, with its virtualenv):
    python scripts/import_mysql_backup.py <backup.sql> check    # compare only, changes nothing
    python scripts/import_mysql_backup.py <backup.sql> dryrun   # full import, then rolled back
    python scripts/import_mysql_backup.py <backup.sql> commit   # full import, saved

The target database is DATABASE_URL from the environment, or else from
netpack-backend-python/.env. Missing tables are created first, so it also works
on a brand-new empty database.

Everything runs in one transaction: if anything fails, nothing is changed.
"""
import os
import re
import sys
import time

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
BACKEND_DIR = os.path.dirname(SCRIPTS_DIR)
sys.path.insert(0, SCRIPTS_DIR)

import sqlalchemy as sa
from parse_mysql_dump import load

if len(sys.argv) != 3 or sys.argv[2] not in ("check", "dryrun", "commit"):
    print(__doc__)
    sys.exit(2)
DUMP, MODE = sys.argv[1], sys.argv[2]

MAP = [  # backup table -> current table, in foreign-key safe order
    ("roles", "roles"), ("zones", "zones"), ("Country", "countries"), ("City", "cities"),
    ("forwarding_companies", "forwarding_companies"), ("ForwardingService", "forwarding_services"),
    ("rates", "rates"), ("Agent", "agents"), ("users", "users"), ("customers", "customers"),
    ("fcm_tokens", "fcm_tokens"), ("mawbs", "mawbs"), ("Enquiry", "enquiries"),
    ("EnquiryItem", "enquiry_items"), ("PickupLocationEnquiry", "pickup_locations_enquiry"),
    ("Shipment", "shipments"), ("ShipmentPickUpLocation", "shipment_pickup_locations"),
    ("Box", "boxes"), ("BoxItem", "box_items"), ("Notification", "notifications"),
    ("transit_points", "transit_points"), ("area_surcharges", "area_surcharges"),
    ("terms_and_policies", "terms_and_policies"), ("CustomCharge", "custom_charges"),
    ("PackingCharge", "packing_charges"), ("TIACharge", "tia_charges"),
]
EXTRA_WIPE = ["tracking_events", "password_reset_codes"]  # rows tied to old shipments / sessions


def read_database_url() -> str:
    url = os.environ.get("DATABASE_URL")
    env_file = os.path.join(BACKEND_DIR, ".env")
    if not url and os.path.exists(env_file):
        for line in open(env_file, encoding="utf-8"):
            m = re.match(r"\s*DATABASE_URL\s*=\s*(.*)", line)
            if m:
                url = m.group(1).strip().strip('"').strip("'")
    if not url or not url.startswith(("postgres://", "postgresql")):
        sys.exit("DATABASE_URL must point to a PostgreSQL database (set it in the environment or .env)")
    url = re.sub(r"^postgres(ql)?(\+\w+)?://", "postgresql+psycopg2://", url)
    host = url.split("@")[-1].split("/")[0].split(":")[0]
    # Same rule as config.py: cloud databases need SSL; a local PostgreSQL usually has none
    if "sslmode=" not in url and host not in ("localhost", "127.0.0.1"):
        url += ("&" if "?" in url else "?") + "sslmode=require"
    return url


url = read_database_url()
print("Target database host:", url.split("@")[-1].split("/")[0])

# Current models: used to create missing tables and to fill defaults for newer
# columns the old backup does not have (trackingMode, pickupRequired, ...).
os.environ["DATABASE_URL"] = "sqlite://"  # keep the backend's own engine away from the target
os.environ.setdefault("JWT_SECRET", "import-script")
sys.path.insert(0, BACKEND_DIR)
import models  # noqa: E402,F401
from database import Base  # noqa: E402

DEFAULTS = {
    t.name: {c.name: c.default.arg for c in t.columns if c.default is not None and c.default.is_scalar}
    for t in Base.metadata.tables.values()
}

eng = sa.create_engine(url)
Base.metadata.create_all(eng)  # only creates tables that do not exist yet
meta = sa.MetaData()
meta.reflect(eng)

cols, data = load(DUMP)
wipe = [live for _, live in MAP] + EXTRA_WIPE


def convert(table, row_cols, row):
    out = {}
    for c, v in DEFAULTS.get(table.name, {}).items():
        if c not in row_cols and c in table.c:
            out[c] = v
    for c, v in zip(row_cols, row):
        if c not in table.c:
            continue
        if isinstance(table.c[c].type, sa.Boolean) and v is not None:
            v = bool(int(v))
        out[c] = v
    return out


problems = []
for b, live in MAP:
    if b not in cols:
        print(f"{b:24} not in this backup - {live} will be left empty")
        cols[b] = []
        continue
    t = meta.tables[live]
    dropped = [c for c in cols[b] if c not in t.c]
    missing_req = [c.name for c in t.columns
                   if c.name not in cols[b] and not c.nullable and c.server_default is None
                   and not c.primary_key and c.name not in DEFAULTS.get(live, {})]
    if dropped or missing_req or MODE == "check":
        print(f"{b:24}->{live:26} rows={len(data.get(b, [])):6} dropped={dropped} missing_required={missing_req}")
    if missing_req:
        problems.append((live, missing_req))
for t in meta.tables.values():
    if t.name in wipe:
        continue
    refs = {fk.column.table.name for fk in t.foreign_keys} & set(wipe)
    if refs:
        print(f"WARNING: kept table {t.name} references wiped tables {refs}")
if problems:
    sys.exit(f"Cannot import, required columns missing: {problems}")
if MODE == "check":
    sys.exit(0)

t0 = time.time()
with eng.connect() as conn:
    trans = conn.begin()
    conn.execute(sa.text("SET LOCAL lock_timeout = '10s'"))  # never queue up behind a live app for long
    conn.execute(sa.text("TRUNCATE " + ", ".join(f'"{w}"' for w in wipe) + " RESTART IDENTITY"))
    for b, live in MAP:
        t = meta.tables[live]
        rows = [convert(t, cols[b], r) for r in data.get(b, [])]
        for i in range(0, len(rows), 2000):
            conn.execute(t.insert(), rows[i:i + 2000])
        if "id" in t.c and rows:
            conn.execute(sa.text(
                f"SELECT setval(pg_get_serial_sequence('\"{live}\"','id'), (SELECT MAX(id) FROM \"{live}\"))"))
    counts = {live: conn.execute(sa.text(f'SELECT count(*) FROM "{live}"')).scalar() for _, live in MAP}
    bad = [(live, counts[live], len(data.get(b, []))) for b, live in MAP if counts[live] != len(data.get(b, []))]
    print("counts:", counts)
    print("mismatches:", bad)
    if MODE == "commit" and not bad:
        trans.commit()
        print("COMMITTED in %.1fs" % (time.time() - t0))
    else:
        trans.rollback()
        print("ROLLED BACK (no changes made) in %.1fs" % (time.time() - t0))
