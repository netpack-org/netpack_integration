# Deploy notes: December 2026 update

This folder is the full project with all changes applied. Deploy it as usual, with the extra steps below.

## What changed

1. **Rider app is now a web app (PWA).** `/pickup-pwa` can be installed on a phone from the browser ("Add to Home Screen") and replaces the rider APK. Riders get push alerts for new pickups even when the app is closed.
2. **Pickup API security fix.** The `/api/pickups/...` endpoints now require a login. Customer and courier accounts can only see their own pickups.
3. **Customer web app removed.** `/pwa` now redirects to the home page, because customers use the App Store and Play Store apps.
4. **New home page.** The landing page has a new design, with the same logo and colours. It includes a price check with a breakdown, WhatsApp and "Get our app" buttons, an interactive shipment journey, tracking, and a contact form with a map. It uses the existing backend endpoints, with no backend changes.
5. **Customer sign-up now verifies the email.** See "Customer email verification" below.
6. **Admin lists load much faster.** Shipments, MAWB and Enquiries no longer time out. See "Speed fix" below.
7. **Shipments, MAWB and Enquiry APIs now require a login.** See "Login now required" below.
8. **Security fixes from the audit.** See "Security fixes" below. Some steps on the server are **urgent**.
9. **Rider app: "Failed to fetch" with many photos fixed, and the weigh screen reworked for many boxes.** See "Rider photo uploads" below.

## Required steps

### 1. Install the new Python package

`pywebpush` has been added to `requirements.txt` in both the root folder and `netpack-backend-python/`. Install it, or let the host install it from `requirements.txt` on deploy:

```bash
pip install -r requirements.txt
```

### 2. Create the push keys (one time only)

From `netpack-backend-python/`:

```bash
python scripts/generate_vapid_keys.py
```

The script prints two lines: `VAPID_PUBLIC_KEY=...` and `VAPID_PRIVATE_KEY=...`.

**Keep this pair forever.** Generating a new pair later means every rider has to turn alerts on again. Never commit the private key to git.

### 3. Add the environment variables on the live server

| Variable | Value |
|---|---|
| `VAPID_PUBLIC_KEY` | from step 2 |
| `VAPID_PRIVATE_KEY` | from step 2 |
| `VAPID_SUBJECT` | `mailto:info@netpacklogistic.com` |

Then restart or redeploy the backend.

Without these variables the site still works, but riders only get pickup alerts while the app is open on screen.

### 4. Database

Nothing to do by hand. On startup the backend creates the new `push_subscriptions` and `pending_customer_signups` tables, like the other tables.

### 5. Email sending must work

Customer sign-up now depends on the verification email arriving, so check that the SMTP settings (`SMTP_*` in `.env.example`) are correct on the live server **before** releasing this.

## Customer email verification (backend + customer Flutter app)

Customers who sign up in the app no longer get an account straight away:

1. `POST /api/customer/auth/signup` checks the details, stores them in `pending_customer_signups` (password hashed) and emails a 6-digit code. The response is `{ verificationRequired: true, email, resendAfterSeconds }` with **no token**.
2. `POST /api/customer/auth/signup/verify` `{ email, code }` creates the customer account and returns `{ token, customer }`, as sign-up used to.
3. `POST /api/customer/auth/signup/resend` `{ email }` sends a new code, at most once every 60 seconds.

Rules:
- A code lasts 15 minutes.
- After 5 wrong codes the customer has to ask for a new one.
- Password login before verification returns 403 "Please verify your email first".
- The welcome email no longer includes the customer's password.
- Google and Apple sign-in are unchanged, because those emails are already verified.

**Older app versions** already on customers' phones still work. They show the "we sent a code" message after sign-up, and the customer finishes with "Sign in with code" using the same email (`/auth/verify-code` now completes a pending sign-up).

Backend files:
- `netpack-backend-python/models/pending_signup.py` (new)
- `netpack-backend-python/models/__init__.py`
- `netpack-backend-python/routers/customer_portal.py`

**Customer app** (`netpackappflutter-2`):
- `lib/customer/account_screens.dart`: after "Create Account" a **Verify your email** screen appears. It has a 6-digit code box, "Verify & Create Account", a resend link with a 60-second countdown, and "Change Email". The same code works on Android and iOS.
- `lib/core/endpoints.dart`: the two new routes.
- `lib/core/config.dart`: the server address can be overridden for local testing with `--dart-define=NETPACK_SERVER_URL=http://localhost:8000`. Without it, the app uses `https://api.netpacklogistic.com` as before.

Release order: **deploy the backend first**, then publish the new app builds for Android and iOS. Bump `version:` in `pubspec.yaml` before building; it is currently `2.0.00+16`.

## Speed fix (Shipments, MAWB, Enquiries)

**Problem.** These tabs took up to a minute and then showed "Failed to load" (HTTP 504).
- The list code ran a separate database query for every detail of every row: 178 queries for 10 shipments and 105 for 10 enquiries.
- The MAWB list ignored `limit` and returned every MAWB, loading all of their shipments and enquiries just to count them: 622 queries for "5" MAWBs.
- The live database (Neon, `us-east-2`, USA) is far from the API server, so each query costs roughly 0.15–0.25 s. Hundreds of queries added up to more than the 60 s limit.
- No indexes existed on the link columns (shipment→enquiry, box→shipment and so on), so each lookup scanned the whole table.

**Fix** (measured on a test copy with 5,000 enquiries, 4,000 shipments and 300 MAWBs; the JSON output is byte-for-byte identical to before):

| List | Queries before | Queries after |
|---|---|---|
| Shipments, 10 per page | 178 | 25 (stays the same for any page size) |
| Enquiries, 10 per page | 105 | 13 |
| MAWB `?limit=5` | 622 (returned all 300) | 4 (returns 5) |

Files:
- `netpack-backend-python/routers/shipments.py`: related rows are loaded in batches. A per-request lookup cache (`ShipmentFormatCache`) replaces the per-row queries.
- `netpack-backend-python/routers/enquiry.py`: same approach.
- `netpack-backend-python/routers/mawbs.py`: `limit`/`page` now work. With no `limit` it still returns every MAWB, because the dropdowns rely on that. Counts come from two grouped queries.
- `netpack-backend-python/main.py`: `ensure_performance_indexes()` creates 20 indexes at startup with `CREATE INDEX IF NOT EXISTS`. On the first start this may take a few seconds; after that it does nothing.

**Admin site:** before every request the admin asked the server "is my login still valid?". Pages fired 4–8 of these checks, each a full round trip.
- `src/lib/auth.ts`: a successful check is reused for 60 seconds, and checks that start together share one request. Safe, because every protected API route checks the login itself, and a 401/403 answer still logs the user out.
- `src/features/tasks/components/enquiry-create-modal.tsx`: a check that ran after **every re-render** of the Enquiries page now runs only when the create form opens.
- Result: the Enquiries page went from 8 checks to 1, and Shipments to 1.

**Hosting: check which database the live API actually uses.** The live `/api/health` reports the database as `ep-withered-bar-…us-east-2.aws.neon.tech`, Neon's cloud Postgres in Ohio, USA, **not** a database on the VPS. If a Postgres database was set up on the VPS, the backend's `DATABASE_URL` (in the server's `.env` or service settings) still points to Neon. To use the VPS database:
1. Copy the data from Neon to the VPS database (`pg_dump` from Neon, `pg_restore` on the VPS). Do this during a quiet period so no new data is lost.
2. Set `DATABASE_URL=postgresql://USER:PASSWORD@localhost:5432/DBNAME` on the server.
3. Restart the backend and check that `https://api.netpacklogistic.com/api/health` shows `localhost` as the database.

Each query then becomes almost instant (no internet round trip).

## Login now required (Shipments, MAWB, Enquiry APIs)

Before this change, anyone who knew the address could read every shipment and enquiry (customer names, phones, addresses) **and create, edit or delete MAWBs, delete enquiries or change their status**, without logging in. Now:

| API | Who can use it |
|---|---|
| `/api/shipments/...` (all routes) | Staff only: ADMIN, OPERATION(S), CSD, ACCOUNTS |
| `/api/mawbs/...` (all routes) | Staff only |
| `/api/enquiry/...` | Anyone logged into the admin site. Business/customer accounts see and change **only their own** enquiries; other ids answer "not found". `/enquiry/customer/{id}` and `/{id}/tracking-mode` are staff only. Pickup riders are refused, because their app uses `/api/pickups`. |

Not affected:
- Public tracking (`/api/tracking/...`), the home page and the price check.
- The customer app (`/api/customer/...`) and the rider PWA (`/api/pickups/...`).

Files:
- `netpack-backend-python/services/auth_service.py`: new `require_staff` and `require_portal_login`.
- `netpack-backend-python/routers/shipments.py`, `mawbs.py`, `enquiry.py`: the checks are added to the 30 routes that lacked them.
- Admin site: `features/tasks/components/data-table-row-actions.tsx` and `receiver-section.tsx` used plain `fetch` without the login token; they now send it.

Tested locally: no login → 401 everywhere; admin → works; rider → 403; business account → only its own enquiries, and 403 on shipments/MAWB.

**Deploy the backend and the admin site together**, otherwise the invoice preview and the surcharge check in the old admin build will fail.

## Security fixes (from SECURITY-AUDIT.md)

All 6 critical and 8 high findings are fixed in the code, except two server settings (steps 4 and 6 below) that only the server admin can do. Details of each finding are in `SECURITY-AUDIT.md` (next to this file).

### Do these on the server (in this order)

1. **Deploy the new backend and admin site together.** The admin's Customers, Agents, Rates, Surcharges, Policies, Website content, Notifications, Email, MAWB manifest download and tracking screens now send the login, which the backend requires.
2. **Change every secret in the backend `.env` straight after deploying.** Until this fix, anyone could download `.env` through `/uploads/..%2f.env`. Assume these were copied:
   - Database password (Neon or the VPS Postgres), then update `DATABASE_URL`.
   - `JWT_SECRET` and `JWT_ADMIN_SECRET`: new long random values. Everyone has to log in again.
   - Email/SMTP/Brevo password or key.
   - VAPID keys (riders then turn alerts on again).
   - TrackingMore API key and webhook secret.
   - Any other key in that file.
3. **Look for past abuse.** Search the nginx access logs for `/uploads/` requests containing `..` or `%2f`, and for `/api/customer/auth/google`.
4. **Check `JWT_SECRET`, `JWT_ADMIN_SECRET` and `NODE_ENV=production` are set** in the live environment. Without them, the code falls back to a built-in key that anyone could use to make an admin login. Make sure the seed test accounts listed in `seed.py` don't exist in the live database, or give them new passwords.
5. **nginx must pass the visitor's real IP**, so the login and code limits work. In the API `location` block, set:
   ```
   proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
   proxy_set_header X-Real-IP $remote_addr;
   ```
6. **Tracking webhook token.**
   - Set `TRACKING_WEBHOOK_TOKEN=<long random value>` in `.env`.
   - In the TrackingMore dashboard, change the webhook URL to `https://api.netpacklogistic.com/api/tracking/webhook/trackingmore?token=<same value>`.
   - Until this is done, TrackingMore updates keep working but are not checked. The generic `/api/tracking/webhook/{carrier}` stays closed until the token is set; nothing uses it today.
7. **Admin site libraries changed** (`package-lock.json`). Run `npm ci` before `npm run build`.

### What was changed in the code

| Finding | Fix |
|---|---|
| C1 file download (`.env`, source code) | `/uploads/` serves only files inside the uploads folder (`main.py`) |
| C2 log in as any customer | `/api/customer/auth/google` switched off (410). The app's Google button uses the email code and still works |
| C3 email sending | `/api/sendEmail/*`: staff only |
| C4 customer records | List, view, edit, history: staff, or a business account for its own customers only. Create and delete: staff only |
| C5 prices | All rate changes, markup and Excel import: staff only. Price check and rate lists stay public |
| C6 website text | Saving website content: staff only. Reading stays public |
| H1 rate-limit bypass | Uses the IP added by nginx (last `X-Forwarded-For` entry), not the one the visitor sends |
| H2 code guessing | Admin password reset and customer login code: after 5 wrong codes the code is deleted and a new one is needed. Codes use a secure random generator |
| H3 push notifications | Sending: staff only |
| H4 fake tracking | Webhook token (see step 6). Sync needs a login; carrier override is staff only |
| H5 manifests | Manifest/datasheet download: staff only. The admin passes the login on the download link |
| H6 admin data | Agents, forwarding companies/services, countries/cities/zones, surcharges, policies: changes are staff only. Reading stays public |
| H8 libraries | `axios`, `dompurify`, `form-data`, `lodash`, `vite`, `jspdf` and others updated to fixed versions within their current major versions |

Tested locally with every role:
- No login → 401 on all of these routes.
- Admin → works.
- Rider → 403.
- Business account → only its own customers.
- `/uploads/..%2f.env` and similar paths → 404, while real uploads still open.
- Fake Google login → 410.
- 5 wrong codes → code deleted, then 429.
- Public price check, tracking, countries, website text and policies → still work.
- Customer app calls (profile, shipments, enquiries, notifications, bookings) → 200.
- Admin pages (Customers, Agents, Forwarding, Rates, Surcharges, Policies, Website content, MAWB, Enquiries, Dashboard) → load with no errors.
- `npm run build` passes.

### Not fixed yet (planned for later)

- 4 library problems need major-version upgrades and testing: `jspdf` (Node-side file issue; the admin uses it in the browser), `xlsx` (no fixed version on npm), `zod`, and the `tiptap` editor.
- The medium and low items in `SECURITY-AUDIT.md`:
  - `/docs` is public.
  - `/api/health` shows the database host.
  - Open admin sign-up.
  - Upload file types aren't checked.
  - The app's hidden server-settings dialog.
  - Website security headers.
  - Unpinned Python packages.
- Apple sign-in in the app: the backend route doesn't exist yet.

## Rider photo uploads ("Failed to fetch")

**Cause:** the live nginx accepts at most 1 MB per request (its default). The rider app sent all box photos in one request, so with several photos nginx refused it with error 413. That reply has no CORS header, so the browser only says "Failed to fetch".

**Fix in the code:**
- Each photo is shrunk to a JPEG under 900 KB on the phone, then sent on its own to the new endpoint `POST /api/pickups/{id}/proof-photo`. The final "Complete Pickup & Weigh" request carries only the photo links, so it is about 1 KB.
- If the connection drops, tapping again keeps the photos already sent and doesn't upload them twice. The button shows "Uploading photo 2 of 5...".
- If the website is updated before the backend, the app falls back to the old way (photos sent with the final request).
- Weigh screen: photos in a grid with larger delete buttons, a progress bar while photos are prepared, full-size box cards with no small inner scroll area, "Add Box" copies the last box's size and scrolls to it, 16 px inputs so iPhones don't zoom in, and Cancel/Save stay pinned at the bottom.
- Boxes left without a weight now share what's left of the scale weight, rounded to 0.01 kg (before, they showed values like 2.0833333333333335 kg).
- Fixed: removing a new photo could remove the wrong preview.
- **Box No field** on every box card. Riders type the number written on the carton, so boxes can be weighed in any order. On save the boxes are stored in Box No order (box 1 first), which keeps invoices, packing lists and labels correct. Repeated or missing numbers are flagged in red and block the save. "Sort by Box No" puts the list in order. Tested with 40 boxes.
- Deleting all saved photos now really removes them.

**Only 8 photos could be saved (fixed).** The photo links are stored in `enquiries.weightProofImageUrl`, which was `VARCHAR(500)`: about 8 links. With a 9th photo, Postgres refused the save, and the app showed "Connection dropped". The backend now changes this column to `TEXT` (no limit) by itself when it starts. You'll see `[Database] Pickup proof photo column ready (TEXT).` in the log. No manual step is needed.

**Proof photos are deleted 180 days after delivery.** Once a day the backend deletes the rider's pickup proof photos (only files under `/uploads/pickup_proofs/`) for pickups whose shipments are all `DELIVERED`, counted from the last "Delivered" tracking event. Shipment records, weights, boxes and other documents are kept. The log shows `[Photo cleanup] Removed N proof photos from M delivered pickups`. To change the period, set `PROOF_PHOTO_RETENTION_DAYS` in `.env` (for example `365`); `0` turns the cleanup off.

**Also do this on the server (recommended).** In the nginx `server` block for `api.netpacklogistic.com`, add:

```
client_max_body_size 20M;
```

Then run `sudo nginx -t && sudo systemctl reload nginx`. This also helps other uploads (Excel rate import, documents).

## TrackingMore fixes (from the live log)

- **Numbers are cleaned before sending.** Spaces, dashes and words typed after the number are dropped. For example `1234 5678 9012 box 2` is sent as `123456789012`. Better still, staff should enter only the number in the field.
- **Only forwarding numbers go to TrackingMore.** Airline MAWBs are never sent (that's where `217 1051 7334 sau 64` came from). A MAWB's timeline on the tracking page comes from its flight details in NetPack, as before. A shipment with a MAWB but no forwarding number isn't tracked in TrackingMore.
- **DPD and similar couriers get the extra details they require** (code 4122): the receiver's postcode, the destination country (as a 2-letter code), the origin country `NP` and the ship date. The receiver's postcode must be filled in on the enquiry.
- **Refused numbers aren't retried on every page view.** Any number TrackingMore refuses for a bad number, bad courier or missing details is skipped for 6 hours. Editing the shipment tries it again at once.
- Search the log with: `journalctl -u <service> --since "1 hour ago" | grep TrackingMore`

## Server errors no longer show as "Failed to fetch"

- When the backend hits an unexpected error, its reply now carries the CORS headers for NetPack's own sites. The apps then show a real error instead of "Failed to fetch". The full reason is in the log: `journalctl -u <service> | grep "Unhandled Server Error"`.
- The rider app's **Send test** (App & Alerts) now reports why a push failed. For example: pywebpush isn't installed in the Python the backend runs with (the message names that Python and the install command), or the push service refused the alert (with its reason). Push results are in the log under `[Push]`.

## Enquiries made by staff were attached to the wrong customer

- **Cause:** when Admin/Operations/CSD created an enquiry, the backend attached it to the customer record "belonging" to the staff login (owned by it, or with the same email/phone), not to the sender. One customer (e.g. DANFE LOGISTICS) collected other people's enquiries and shipments, and could see them in its own app/portal. Staff email was also saved as the sender email when that field was left empty.
- **Fix (routers/enquiry.py):** only customer/business logins book for their own account. For staff, the customer picked in the form is used, else one matched by the sender's phone/email, else a new one, which is no longer owned by the staff member.
- **Repair existing data:** after deploying, on the server, from `netpack-backend-python` with the backend's Python:
  1. `python scripts/repair_staff_customer_links.py`. This is a **dry run** that changes nothing. It prints and saves a CSV plan (enquiry → current customer → correct customer). Check it.
  2. `python scripts/repair_staff_customer_links.py --apply`. This makes the changes and saves an undo CSV (old and new customer per enquiry). Keep that file; it's git-ignored because it holds customer names.
  - Back up the Neon database first (Neon: create a branch, or restore point).

## TrackingMore events in English

- **Cause:** NetPack never told TrackingMore which language to use, so events came in each courier's own language (Greek, Norwegian, ...).
- **Fix:**
  - New trackings are created with `language: en` and translation switched on.
  - Every refresh asks for English.
  - Trackings that already exist are switched to English once, automatically, the next time they're refreshed. This is free; TrackingMore uses the courier's own English where it has one.
  - Saved TrackingMore events are replaced by the latest list, so a shipment won't show each scan twice (old language and English). Events NetPack adds itself are never touched.
- **Cost:** translating the event text costs TrackingMore **1 extra credit per tracking number** (place and city names are free). To turn off the paid part, add `TRACKINGMORE_TRANSLATE_DETAIL=0` to the backend `.env`. `TRACKINGMORE_LANGUAGE` (default `en`) sets the language.
- **Limit:** TrackingMore can't switch translation on for trackings that already exist. For those, a courier that has no English version stays in its own language. Only newly registered numbers are fully translated.

## "Track with Carrier" button

- **Before:** the button opened a guessed link (often UPS) even for other couriers, or a broken one.
- **Now:**
  - The courier is taken from TrackingMore's own courier code for that number, or else from the forwarding company name (whole-word match, so "Groups Cargo" is no longer read as UPS).
  - Known couriers (DHL, FedEx, UPS, Aramex, DPD UK/DE, USPS, StarTrack) open the page for that exact parcel. Other couriers open their own tracking site, taken from TrackingMore's courier list (fetched once a day, free).
  - When there is no real link, the button is hidden instead of opening a wrong page.
- A link set on the forwarding service in the admin panel still comes first.

## Rider pickups: one rider per route

Brief the riders before deploying. What they will see in the rider app:

- **Start Route** now claims the pickup. If two riders press it at the same time, only one gets it; the other sees "This pickup is already in route with <name>."
- **In Route** shows only the pickups *you* started.
- **Pending** shows pickups nobody has started yet.
- **Completed** shows the pickups *you* collected, with the time.
- **All** shows every rider's collected pickups ("by you" / "by <name>").
- A rider can't weigh, photograph or release a pickup that another rider has in route. Riders can no longer use the bulk status change.
- **Staff** (admin panel) can still release a pickup (set it back to Pending) or reassign it to another rider.

## Amend Shipment (changing a pushed enquiry)

Brief Admin, Operations and CSD staff:

- **Old way, now blocked:** set the enquiry back to Pending, edit it, push it again. That dropped the boxes off their split HAWBs, blanked box numbers, and created duplicate HAWBs ("Part 3 of 4"). Moving a pushed enquiry back to Pending/Packed etc. is now refused with a message pointing to Amend Shipment.
- **New way:** Enquiries list, row menu (...), **Amend Shipment**.
  - It opens the normal form. Change address, weight, dimensions, or add a box, then **Save Amendment**.
  - Boxes keep their HAWB and box number. A new box joins the main HAWB with the next number.
  - The status is not changed.
  - Removing every box of a split HAWB is refused (move them with Break HAWB first).
  - Allowed until the shipment is put on a MAWB; after that the menu item is greyed out.
  - Every amendment is saved: who, when, and each field old -> new. It shows under **Amendment History** in "Get Information".
- Customers can't amend; their edit still locks once the shipment is packed.
- **Push to Shipment again** is now safe: it only attaches boxes that have no HAWB and restores the status. It never creates a second shipment.
- **Break HAWB again** reuses the enquiry's existing HAWB records (same number, or an empty one) instead of creating duplicates. A HAWB number that belongs to another consignment is refused.
- **Database:** a new table `shipment_amendments` is created automatically when the backend starts. Nothing to run by hand.

### Clean up the duplicates already in the database (optional, recommended)

The old flow already left empty duplicate HAWB records on some shipments. On the server, in the `netpack-backend-python` folder, with the backend's Python:

1. Back up the Neon database first (create a branch or restore point).
2. `python scripts/cleanup_empty_hawbs.py` is a dry run. It changes nothing. It lists:
   - the empty duplicate shipments it would remove;
   - empty ones that still have data (it won't touch those);
   - enquiries whose boxes lost their HAWB. Fix those by pushing the enquiry to shipment again in the admin panel.
3. `python scripts/cleanup_empty_hawbs.py --apply` removes only shipments that have no boxes, no MAWB, no forwarding number, no manifest hub, no tracking events and no transit points, and are not the enquiry's main shipment. It writes an undo CSV of the removed rows (git-ignored).

## Enquiry search by MAWB

- The Enquiries search box also finds enquiries by MAWB number. Spaces and dashes are ignored, so `21712345678`, `217-12345678` and `217 1234 5678` all match. Type at least 3 characters.

## App Store / Google Play badges in the footer

- The landing page footer shows the two store badges once links are filled in `APP_LINKS` in `react-netpack-admin-main/react-netpack-admin-main/src/features/landing/content.ts`. While a link is empty, its badge stays hidden.

## Check after deploying

- `https://<your-site>/` shows the new home page. Try "Get price" with a destination and weight that have a rate.
- `https://<your-site>/pwa` redirects to the home page.
- Open `https://<your-site>/pickup-pwa` on a rider's phone, log in, and tap the bell icon, then **Turn on alerts** and **Send test**. A notification should arrive.
  - iPhone: open the site in Safari, tap Share → **Add to Home Screen**, open the app from the home screen, then turn on alerts. iOS 16.4 or newer is required.
- Opening `/api/pickups/stats` without logging in should return `401`.

## Content to update later

All in `react-netpack-admin-main/react-netpack-admin-main/src/features/landing/content.ts`:

- `APP_LINKS`: the App Store and Play Store links. Until these are set, "Get our app" opens a Play Store search, and the app section on the home page stays hidden.
- `FACTS`: "2,500+ parcels" and "45+ countries" were copied from the old page. Replace them with verified numbers.
- `JOURNEY[].when`: the typical timings ("Day 1", "Day 1–2", …).

The WhatsApp number (`9779869233939`) and the contact details are in `src/features/landing/config.ts`. The phone, email, address and map can also be changed from the admin Website Content page.

## Known issue (not changed)

`POST /api/website-content/contact-message` in `netpack-backend-python/routers/website_content.py` always replies "success", even when the email fails to send. It also inserts visitor input into the staff email HTML without escaping it. Both are worth fixing.

## Don't upload

`node_modules/`, `.venv/`, `dist/`, `.env` files and `netpack.db` are local only. `.env` contains local test settings, not production ones.
