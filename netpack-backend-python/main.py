from fastapi import FastAPI, HTTPException, Depends, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
import config
from database import engine, Base, run_auto_migrations
import models # Ensure all models are registered
from services.push_service import install_enquiry_hooks

# Web Push: alert rider devices whenever a new pickup enquiry is committed
install_enquiry_hooks()

import time
import re

def init_db_with_retry(max_retries=10, delay=2):
    """Retries connecting to database on container boot (handles cloud Postgres startup delay)."""
    for attempt in range(1, max_retries + 1):
        try:
            print(f"[Database] Synchronizing schema (attempt {attempt}/{max_retries})...")
            Base.metadata.create_all(bind=engine)
            run_auto_migrations(engine)
            print("[Database] Schema synchronized successfully.")
            
            # Automatically seed baseline roles, default admin, rider, and shipping zones if absent
            try:
                from seed import seed_database
                seed_database()
            except Exception as _seed_err:
                print(f"[Startup Warning] Automatic database seed check: {_seed_err}")

            # Auto-restore data from persistent snapshot only if explicitly requested
            if os.getenv("AUTO_RESTORE_ON_EMPTY", "false").lower() == "true":
                try:
                    from backup_restore_service import restore_database_backup_if_empty
                    restore_database_backup_if_empty()
                except Exception as _restore_err:
                    print(f"[Startup Warning] Automatic database restore check: {_restore_err}")
                
            return True
        except Exception as e:
            print(f"[Database Warning] Connection attempt {attempt} failed: {e}")
            if attempt == max_retries:
                print("[Database Error] Could not connect to database after max retries. Starting FastAPI anyway to allow diagnostics.")
                return False
            time.sleep(delay)
    return False

import os

def ensure_essential_schema(target_engine):
    """
    Sub-second idempotent check ensuring critical tables and columns exist
    across both PostgreSQL (production) and SQLite (dev) on cold starts.
    """
    try:
        from sqlalchemy import text
        with target_engine.connect() as conn:
            is_pg = "postgresql" in str(target_engine.url) or "postgres" in str(target_engine.url)
            if is_pg:
                conn.execute(text('ALTER TABLE shipments ADD COLUMN IF NOT EXISTS "customManifestHub" VARCHAR(50);'))
                conn.execute(text('ALTER TABLE shipments ADD COLUMN IF NOT EXISTS "trackingMode" VARCHAR(20) DEFAULT \'MANUAL\';'))
                conn.execute(text('''
                    CREATE TABLE IF NOT EXISTS custom_manifest_hubs (
                        id SERIAL PRIMARY KEY,
                        code VARCHAR(50) UNIQUE NOT NULL,
                        name VARCHAR(100),
                        "isActive" BOOLEAN DEFAULT TRUE,
                        "createdAt" TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        "updatedAt" TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                '''))
                conn.execute(text('''
                    INSERT INTO custom_manifest_hubs (code, name)
                    VALUES 
                        ('AUS', 'Australia Gateway'),
                        ('LHR', 'London Heathrow Hub'),
                        ('DXB', 'Dubai Hub')
                    ON CONFLICT (code) DO NOTHING;
                '''))
                conn.execute(text('''
                    CREATE TABLE IF NOT EXISTS password_reset_codes (
                        id SERIAL PRIMARY KEY,
                        email VARCHAR(255) NOT NULL,
                        code VARCHAR(10) NOT NULL,
                        "expiresAt" TIMESTAMP NOT NULL,
                        "createdAt" TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                '''))
                conn.execute(text('CREATE INDEX IF NOT EXISTS idx_password_reset_codes_email ON password_reset_codes (email);'))
                conn.execute(text('''
                    CREATE TABLE IF NOT EXISTS website_contents (
                        id SERIAL PRIMARY KEY,
                        "heroTitle" VARCHAR(255) DEFAULT 'Fast & Reliable Courier Services in Teku, Kathmandu',
                        "heroSubtitle" TEXT DEFAULT 'Your trusted partner for secure package delivery across Nepal and worldwide. Track your shipment in real-time.',
                        "heroBadge" VARCHAR(100) DEFAULT 'Teku, Kathmandu Headquarters',
                        "contactPhone" VARCHAR(50) DEFAULT '015339942',
                        "contactEmail" VARCHAR(100) DEFAULT 'admin@netpacklogistic.com',
                        "contactAddress" VARCHAR(255) DEFAULT 'Teku Road, Ward No. 15, Kathmandu, Nepal',
                        "businessHours" VARCHAR(100) DEFAULT '10:00 am - 5:00 pm (Sun - Fri)',
                        "googleMapsUrl" TEXT,
                        "mapCoordinates" VARCHAR(100) DEFAULT '27.6975, 85.3090',
                        "tickerItems" TEXT DEFAULT '["Reliable International Air Cargo", "Express Express Courier to 220+ Countries", "Daily Kathmandu Pickup & Delivery", "Live Real-Time Package Tracking"]',
                        "festiveTheme" VARCHAR(50) DEFAULT 'auto',
                        "festiveGreeting" VARCHAR(255),
                        "appFreightMarkupPercent" FLOAT DEFAULT 10.0,
                        "updatedAt" TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    );
                '''))
                conn.execute(text('INSERT INTO website_contents (id, "heroTitle") VALUES (1, \'Fast & Reliable Courier Services in Teku, Kathmandu\') ON CONFLICT (id) DO NOTHING;'))
                conn.commit()
                try:
                    Base.metadata.create_all(bind=target_engine)
                except Exception as _ca_err:
                    print(f"[Metadata create_all note] {_ca_err}")
            else:
                Base.metadata.create_all(bind=target_engine)
                run_auto_migrations(target_engine)
    except Exception as e:
        print(f"[Schema Check Warning] {e}")

# Indexes for the columns the admin lists join, filter and sort on. Postgres
# does not index foreign keys by itself, so without these every
# "boxes of this shipment" lookup reads the whole table. IF NOT EXISTS makes
# this a no-op after the first start; each index is tried on its own so one
# failure never blocks startup.
PERFORMANCE_INDEXES = [
    ("idx_shipments_enquiry_id", "shipments", '"enquiryId"'),
    ("idx_shipments_mawb_id", "shipments", '"mawbId"'),
    ("idx_shipments_customer_id", "shipments", '"customerId"'),
    ("idx_shipments_created_at", "shipments", '"createdAt"'),
    ("idx_enquiries_created_at", "enquiries", '"createdAt"'),
    ("idx_enquiries_customer_id", "enquiries", '"customerId"'),
    ("idx_enquiries_mawb_id", "enquiries", '"mawbId"'),
    ("idx_enquiries_created_by", "enquiries", '"createdBy"'),
    ("idx_boxes_shipment_id", "boxes", '"shipmentId"'),
    ("idx_boxes_enquiry_id", "boxes", '"enquiryId"'),
    ("idx_box_items_box_id", "box_items", '"boxId"'),
    ("idx_enquiry_items_enquiry_id", "enquiry_items", '"enquiryId"'),
    ("idx_pickup_locations_enquiry_enquiry_id", "pickup_locations_enquiry", '"enquiryId"'),
    ("idx_shipment_pickup_locations_shipment_id", "shipment_pickup_locations", '"shipmentId"'),
    ("idx_transit_points_shipment_id", "transit_points", '"shipmentId"'),
    ("idx_mawbs_created_at", "mawbs", '"createdAt"'),
    ("idx_notifications_customer_id", "notifications", '"customerId"'),
    ("idx_notifications_user_id", "notifications", '"userId"'),
    ("idx_users_email_lower", "users", "lower(email)"),
    ("idx_customers_email_lower", "customers", "lower(email)"),
]


def ensure_performance_indexes(target_engine):
    from sqlalchemy import text
    created = 0
    for name, table, cols in PERFORMANCE_INDEXES:
        try:
            with target_engine.begin() as conn:
                conn.execute(text(f'CREATE INDEX IF NOT EXISTS {name} ON {table} ({cols})'))
            created += 1
        except Exception as e:
            print(f"[Index note] {name}: {e}")
    print(f"[Database] Performance indexes checked ({created}/{len(PERFORMANCE_INDEXES)}).")


if os.getenv("RUN_DB_INIT") == "1":
    init_db_with_retry()
else:
    ensure_essential_schema(engine)
    print("[Database] Schema ready. Instant cold start enabled.")
ensure_performance_indexes(engine)


def widen_proof_photo_column(target_engine):
    """weightProofImageUrl was VARCHAR(500): it held only 8 photo links, so the 9th
    photo made the rider's save fail. TEXT has no limit. Postgres only (SQLite has no
    length limit); a no-op once the column is already TEXT."""
    if "postgres" not in str(target_engine.url):
        return
    try:
        from sqlalchemy import text
        with target_engine.begin() as conn:
            conn.execute(text('ALTER TABLE enquiries ALTER COLUMN "weightProofImageUrl" TYPE TEXT'))
        print("[Database] Pickup proof photo column ready (TEXT).")
    except Exception as e:
        print(f"[Database Warning] Could not widen weightProofImageUrl: {e}")


widen_proof_photo_column(engine)

# Delete pickup proof photos 180 days after delivery (PROOF_PHOTO_RETENTION_DAYS)
from services.photo_cleanup import start_daily_cleanup
start_daily_cleanup()


app = FastAPI(
    title="NetPack Logistic API (Python)",
    description="Enterprise Logistics & Airway Bill Integration API built with FastAPI and SQLite",
    version="1.0.0"
)

# ─── Strict CORS Configuration ────────────────────────────────────────────────
# Restrict origins strictly to production domains, Vercel deployments, and local dev
ALLOWED_ORIGINS = [
    "https://netpackintegration.vercel.app",
    "https://netpacklogistic.com",
    "https://www.netpacklogistic.com",
    "http://localhost:5173",
    "http://localhost:3000",
    "http://localhost:8000",
    "http://127.0.0.1:5173",
    "http://127.0.0.1:8000",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_origin_regex=r"^https://([a-zA-Z0-9_-]+\.)?netpacklogistic\.com$|^https://[a-zA-Z0-9_-]+\.vercel\.app$",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
)

# ─── Enterprise HTTP Security Headers Middleware ─────────────────────────────
@app.middleware("http")
async def add_security_headers(request, call_next):
    try:
        response = await call_next(request)
    except Exception as exc:
        print(f"[Unhandled Server Error] {request.method} {request.url.path}: {exc}")
        error_response = Response(
            content='{"detail": "Internal server error"}',
            status_code=500,
            media_type="application/json"
        )
        # This reply is built outside the CORS layer, so add the CORS headers here.
        # Without them the browser hides the reply and the app only says "Failed to fetch".
        origin = request.headers.get("origin")
        if origin and (origin in ALLOWED_ORIGINS or re.match(
            r"^https://([a-zA-Z0-9_-]+\.)?netpacklogistic\.com$|^https://[a-zA-Z0-9_-]+\.vercel\.app$", origin
        )):
            error_response.headers["Access-Control-Allow-Origin"] = origin
            error_response.headers["Access-Control-Allow-Credentials"] = "true"
            error_response.headers["Vary"] = "Origin"
        return error_response

    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-XSS-Protection"] = "1; mode=block"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(self), geolocation=(self), microphone=()"
    if not request.url.is_secure and not request.headers.get("x-forwarded-proto") == "https":
        pass  # Local HTTP dev
    else:
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains; preload"
    return response

@app.get("/api/health", tags=["Health"])
def health_check():
    import sys
    from config import DATABASE_URL
    db_masked = DATABASE_URL.split("@")[-1] if "@" in DATABASE_URL else ("sqlite" if "sqlite" in DATABASE_URL else "configured")
    db_status = "ok"
    try:
        from database import SessionLocal
        from sqlalchemy import text
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
    except Exception as e:
        db_status = f"error: {str(e)}"
    return {
        "status": "healthy" if db_status == "ok" else "degraded",
        "python_version": sys.version.split(" ")[0],
        "database": db_masked,
        "database_status": db_status,
        "serverless": bool(os.getenv("VERCEL"))
    }

# Serve uploaded files persistently: first from local disk cache, then fallback to PostgreSQL database
@app.get("/uploads/{file_path:path}", tags=["Uploads"])
def get_uploaded_file(file_path: str):
    import mimetypes
    from sqlalchemy import or_
    from database import SessionLocal
    from models.uploaded_file import UploadedFile

    clean_path = file_path.strip().lstrip("/").replace("\\", "/")
    # Security: never serve anything outside the uploads folder. "../" (or an
    # encoded %2f / %5c form) used to reach .env and the source code.
    if not clean_path or any(part in ("..", "") for part in clean_path.split("/")) or ":" in clean_path:
        raise HTTPException(status_code=404, detail="Uploaded file not found")
    uploads_root = config.UPLOADS_DIR.resolve()
    local_file = (uploads_root / clean_path).resolve()
    if not local_file.is_relative_to(uploads_root):
        raise HTTPException(status_code=404, detail="Uploaded file not found")
    # 1. Check local disk
    if local_file.exists() and local_file.is_file():
        m_type, _ = mimetypes.guess_type(str(local_file))
        return FileResponse(str(local_file), media_type=m_type or "image/jpeg")

    # 2. Check persistent DB
    db_paths = [
        clean_path,
        f"/uploads/{clean_path}",
        clean_path.split("/")[-1]
    ]
    try:
        with SessionLocal() as db:
            record = db.query(UploadedFile).filter(
                or_(*[UploadedFile.file_path.ilike(f"%{p}%") for p in db_paths])
            ).first()
            if record and record.content:
                return Response(
                    content=bytes(record.content),
                    media_type=record.mime_type or "image/jpeg",
                    headers={
                        "Cache-Control": "public, max-age=31536000, immutable",
                        "Content-Disposition": f"inline; filename=\"{clean_path.split('/')[-1]}\""
                    }
                )
    except Exception as db_err:
        print(f"[Warning] Failed retrieving upload from DB: {db_err}")

    raise HTTPException(status_code=404, detail="Uploaded file not found")

# Import and register routers
from routers import (
    admin,
    user_roles,
    enquiry,
    shipments,
    mawbs,
    manifest,
    rate,
    location,
    customer,
    agents,
    forwarding,
    analytics,
    policies,
    notifications,
    email_sender,
    tracking,
    custom_manifest,
    pickup,
    customer_portal,
    website_content,
    surcharges,
    forex
)

app.include_router(admin.router)
app.include_router(admin.user_router)
app.include_router(user_roles.router)
app.include_router(enquiry.router)
app.include_router(pickup.router)
app.include_router(shipments.router)
app.include_router(mawbs.router)
app.include_router(manifest.router)
app.include_router(rate.router)
app.include_router(location.router)
app.include_router(customer.router)
app.include_router(customer_portal.router)
app.include_router(agents.router)
app.include_router(forwarding.router)
app.include_router(analytics.router)
app.include_router(policies.router)
app.include_router(notifications.router)
app.include_router(email_sender.router)
app.include_router(tracking.router)
app.include_router(custom_manifest.router)
app.include_router(website_content.router)
app.include_router(surcharges.router)
app.include_router(forex.router)

if not os.getenv("VERCEL"):
    @app.on_event("shutdown")
    def on_shutdown_backup():
        try:
            from backup_restore_service import create_database_backup
            create_database_backup()
        except Exception as e:
            print(f"[Shutdown Warning] Failed writing backup snapshot: {e}")

# Database snapshot export endpoint - strictly protected for staff/administrators
from services.auth_service import get_current_admin
from models.user import User

@app.get("/api/admin/backup-database", tags=["Admin"])
def export_database_snapshot(admin: User = Depends(get_current_admin)):
    try:
        from backup_restore_service import create_database_backup, LATEST_BACKUP_PATH
        path_str = create_database_backup()
        return {"status": "success", "message": "Database snapshotted successfully", "file": path_str}
    except Exception as e:
        return {"status": "error", "message": str(e)}

# App Version check endpoint for in-app updates
@app.get("/api/app/version", tags=["App"])
@app.get("/api/version", tags=["App"])
def get_app_version():
    return {
        "version": "1.0.2",
        "versionCode": 13,
        "releaseDate": "2026-11-04",
        "minRequiredVersionCode": 12,
        "customerApkUrl": "/download/customer.apk",
        "riderApkUrl": "/download/rider.apk",
        "releaseNotes": "Production release v1.0.2 (Build 13): resolved customer app launch 500 error, improved in-app error boundaries, and native app optimizations."
    }

# Custom hook router for future Python project integrations
@app.get("/api/integrations/status", tags=["Integrations"])
def integration_status():
    return {
        "status": "ready",
        "message": "Python integration layer ready. Add your custom Python models, pipelines, or ML modules here.",
        "backend": "FastAPI (Python 3.14)"
    }

# ─── Legacy & PWA Root Aliases ───────────────────────────────────────────────
from fastapi import BackgroundTasks, Depends, Request
from sqlalchemy.orm import Session
from database import get_db

@app.post("/api/auth/login", tags=["Auth Aliases"])
def root_alias_auth_login(payload: admin.LoginRequest, request: Request, db: Session = Depends(get_db)):
    return admin.login(payload, request, db)

@app.post("/api/auth/customer-login", tags=["Customer Portal Aliases"])
def root_alias_customer_login(payload: customer_portal.CustomerLoginRequest, request: Request, db: Session = Depends(get_db)):
    return customer_portal.customer_login(payload, request, db)

@app.post("/api/bookings", tags=["Customer Portal Aliases"])
def root_alias_create_booking(
    payload: customer_portal.CustomerEnquiryCreateRequest,
    background_tasks: BackgroundTasks,
    current_customer: models.Customer = Depends(customer_portal.get_current_customer),
    db: Session = Depends(get_db)
):
    return customer_portal.create_customer_enquiry(payload, background_tasks, current_customer, db)

@app.get("/api/bookings/my", tags=["Customer Portal Aliases"])
def root_alias_my_bookings(
    current_customer: models.Customer = Depends(customer_portal.get_current_customer),
    db: Session = Depends(get_db)
):
    return customer_portal.get_customer_shipments(current_customer, db)

@app.post("/api/auth/reset-password", tags=["Auth Aliases"])
def root_alias_reset_password(payload: admin.ResetPasswordRequest, request: Request, db: Session = Depends(get_db)):
    return admin.reset_password(payload, request, db)

@app.post("/api/auth/forgot-password", tags=["Auth Aliases"])
def root_alias_forgot_password(payload: admin.ForgotPasswordRequest, request: Request, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    return admin.forgot_password(payload, request, background_tasks, db)

# ─── Mobile APK Distribution Endpoints ──────────────────────────────────────────
BUILD_APK_DIR = config.BASE_DIR.parent / "build-apk"

@app.get("/download/customer.apk", tags=["Mobile Apps"])
def download_customer_apk():
    apk_file = BUILD_APK_DIR / "Netpack-Customer.apk"
    if apk_file.exists():
        return FileResponse(
            str(apk_file),
            media_type="application/vnd.android.package-archive",
            filename="Netpack-Customer.apk"
        )
    raise HTTPException(status_code=404, detail="Customer APK not found. Please build it first.")

@app.get("/download/rider.apk", tags=["Mobile Apps"])
def download_rider_apk():
    apk_file = BUILD_APK_DIR / "Netpack-Rider.apk"
    if apk_file.exists():
        return FileResponse(
            str(apk_file),
            media_type="application/vnd.android.package-archive",
            filename="Netpack-Rider.apk"
        )
    raise HTTPException(status_code=404, detail="Rider APK not found. Please build it first.")

@app.get("/download", response_class=HTMLResponse, tags=["Mobile Apps"])
def download_portal():
    customer_apk = BUILD_APK_DIR / "Netpack-Customer.apk"
    rider_apk = BUILD_APK_DIR / "Netpack-Rider.apk"
    cust_size = f"{customer_apk.stat().st_size / 1024:.1f} KB" if customer_apk.exists() else "Ready"
    rider_size = f"{rider_apk.stat().st_size / 1024:.1f} KB" if rider_apk.exists() else "Ready"

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>NetPack Logistic - Mobile Apps Download</title>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }}
        body {{ background: #0D1B2A; color: #FFFFFF; min-height: 100vh; display: flex; flex-direction: column; align-items: center; justify-content: center; padding: 24px; }}
        .card {{ background: rgba(255,255,255,0.06); border: 1px solid rgba(255,255,255,0.12); backdrop-filter: blur(16px); border-radius: 20px; max-width: 480px; width: 100%; padding: 32px 24px; text-align: center; box-shadow: 0 20px 40px rgba(0,0,0,0.4); }}
        h1 {{ font-size: 24px; font-weight: 800; margin-bottom: 8px; color: #FFFFFF; }}
        p.subtitle {{ font-size: 14px; color: #94A3B8; margin-bottom: 28px; line-height: 1.5; }}
        .btn-group {{ display: flex; flex-direction: column; gap: 14px; }}
        .btn {{ display: flex; align-items: center; justify-content: space-between; padding: 16px 20px; border-radius: 14px; text-decoration: none; font-weight: 600; font-size: 15px; transition: all 0.2s; }}
        .btn-customer {{ background: #F59E0B; color: #0D1B2A; }}
        .btn-customer:hover {{ background: #D97706; }}
        .btn-rider {{ background: #1E293B; color: #FFFFFF; border: 1px solid rgba(255,255,255,0.2); }}
        .btn-rider:hover {{ background: #334155; }}
        .badge {{ font-size: 11px; padding: 4px 8px; border-radius: 8px; font-weight: 700; background: rgba(0,0,0,0.15); }}
        .btn-rider .badge {{ background: rgba(255,255,255,0.15); }}
        .info-box {{ margin-top: 24px; padding: 16px; background: rgba(245,158,11,0.08); border: 1px dashed rgba(245,158,11,0.3); border-radius: 12px; text-align: left; font-size: 13px; color: #FCD34D; line-height: 1.6; }}
        .info-box strong {{ color: #F59E0B; }}
    </style>
</head>
<body>
    <div class="card">
        <h1>NetPack Logistic</h1>
        <p class="subtitle">Official Android Testing Apps with background push alerts and verified warehouse weighing.</p>
        <div class="btn-group">
            <a href="/download/customer.apk" class="btn btn-customer">
                <span>📦 Download Customer App</span>
                <span class="badge">{cust_size}</span>
            </a>
            <a href="/download/rider.apk" class="btn btn-rider">
                <span>🚴 Download Rider Dispatch</span>
                <span class="badge">{rider_size}</span>
            </a>
        </div>
        <div class="info-box">
            <strong>🔔 Background Notifications Active:</strong> Both apps automatically check for shipment updates and new pickup dispatch orders even when closed or in the background. Grant <em>Notifications</em> permission on first launch!
        </div>
    </div>
</body>
</html>"""
    return HTMLResponse(content=html)

# ─── Production Frontend SPA & Static File Serving (Single Platform) ─────────
FRONTEND_DIST = None
possible_dist_dirs = [
    config.BASE_DIR / "static",
    config.BASE_DIR / "dist",
    config.BASE_DIR.parent / "react-netpack-admin-main" / "react-netpack-admin-main" / "dist",
]
for p in possible_dist_dirs:
    if p.exists() and (p / "index.html").exists():
        FRONTEND_DIST = p
        break

if FRONTEND_DIST:
    # Mount hashed assets directory
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    # SPA catch-all route for all pages and direct asset requests
    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_spa_frontend(full_path: str):
        # Prevent intercepting API, uploads, and docs routes
        if full_path.startswith("api/") or full_path.startswith("uploads/") or full_path in ("docs", "redoc", "openapi.json"):
            return FileResponse(FRONTEND_DIST / "index.html")

        # Serve exact file if it exists, safely validating path containment to prevent directory traversal
        try:
            target_file = (FRONTEND_DIST / full_path).resolve()
            if not target_file.is_relative_to(FRONTEND_DIST.resolve()):
                raise HTTPException(status_code=403, detail="Access denied")
            if full_path and target_file.is_file():
                return FileResponse(target_file)
        except HTTPException:
            raise
        except Exception:
            pass

        # Fallback to index.html for client-side routing (/pickup-pwa, /tracking/NP..., /shipment, etc.)
        if full_path.startswith("pickup-pwa"):
            index_path = FRONTEND_DIST / "index.html"
            try:
                html_content = index_path.read_text(encoding="utf-8")
                html_content = html_content.replace('/manifest.webmanifest', '/manifest-pickup.webmanifest')
                html_content = html_content.replace('<title>Netpack Admin</title>', '<title>Netpack Rider Dispatch</title>')
                html_content = html_content.replace('content="Netpack"', 'content="Netpack Rider"')
                return HTMLResponse(content=html_content)
            except Exception:
                return FileResponse(index_path)

        return FileResponse(FRONTEND_DIST / "index.html")
else:
    @app.get("/", tags=["Health"])
    def root():
        return {
            "message": "NetPack Logistic Python API is running",
            "docs": "/docs",
            "redoc": "/redoc",
            "version": "1.0.0"
        }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=config.HOST, port=config.PORT, reload=True)
