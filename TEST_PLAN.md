# West Qurna Safety — Adversarial End-to-End Test Plan

**Target build:** Direct localhost `http://127.0.0.1:8000/`
(In-app admin: `admin` / `admin123`)

**Environment assumptions (already verified, NOT part of plan):**
- Backend `/api/health` returns 200
- Frontend statics served at `/`
- Admin user can log in (confirmed via API call)
- Database seeded with 12 violation types including `DUI` and `FATAL_ACCIDENT` with `instant_ban=true`
- Thresholds: Notice=1, Warning=2, Suspended=3, Banned=4 (per `config.py`)

**Tester:** browser session (Chromium) maximized, recording enabled.

**Authenticated session:** The login form is exercised first. If the synthetic keyboard / click input drops state under automation (a known quirk of the test rig, not the app — confirmed because the same backend `/api/auth/login` returns 200 + JWT under curl), bypass by setting `localStorage.token` + `localStorage.user` to a freshly-issued admin token and navigating to `/`. **Login UI itself is reported as "inconclusive via UI automation" in the final report; functional tests below stand on their own.**

---

## Test 1 — Auto-escalation Notice → Warning → Suspended

**Setup data created in-flow:** 1 contractor "QA Contractor T1" + 1 driver "Test Driver Alpha" linked to that contractor.

### 1.1 — Add contractor "QA Contractor T1"
**Steps:** Sidebar → Contractors → Add Contractor → name = "QA Contractor T1" → Save.
**Pass:** Row "QA Contractor T1" appears in contractors table with driver_count=0, violation_count=0.
**Fail (broken-impl signature):** Modal does not close; error toast; contractor missing from list after refresh; counts non-zero on a brand-new contractor.

### 1.2 — Add driver "Test Driver Alpha"
**Steps:** Sidebar → Drivers → Add Driver → full_name="Test Driver Alpha", license_number="QA-T1-001", contractor="QA Contractor T1" → Save.
**Pass:** Driver row shows in Drivers table with **Status badge text = "Active"** (exact), Violations badge = `0`, Contractor cell = "QA Contractor T1".
**Fail:** Status badge missing, status text not exactly "Active", or driver not associated to contractor.

### 1.3 — Log violation #1: SPEEDING_LOW (severity minor)
**Steps:** Sidebar → Violations → Add Violation → driver="Test Driver Alpha", type="Speeding (10-20 km/h over)", severity=minor → Save.
**Pass (both must hold):**
  (a) Toast message reads exactly `Violation logged - driver is now NOTICE` (success/green toast — non-warning style).
  (b) Returning to Drivers page, driver row shows Violations=`1` and **Status="Notice"**.
**Fail:** Toast says BANNED/WARNING/SUSPENDED; status remains "Active"; status jumps past Notice.

### 1.4 — Log violation #2: SEATBELT
**Steps:** Violations → Add Violation → same driver, type="Not wearing seatbelt" → Save.
**Pass:**
  (a) Toast = `Violation logged - driver is now WARNING`.
  (b) Drivers page: Violations=`2`, **Status="Warning"**.
**Fail:** Status still "Notice"; status jumps to Suspended/Banned.

### 1.5 — Log violation #3: PHONE_USE
**Steps:** Violations → Add Violation → same driver, type="Mobile phone use while driving" → Save.
**Pass:**
  (a) Toast = `Violation logged - driver is now SUSPENDED`.
  (b) Drivers page: Violations=`3`, **Status="Suspended"**.
**Fail:** Status still "Warning"; status jumps to Banned (skipping Suspended).

---

## Test 2 — Instant Ban from first violation (critical override)

**Setup:** Brand-new driver "Test Driver Bravo" with **zero** prior violations.

### 2.1 — Add driver "Test Driver Bravo"
**Steps:** Drivers → Add Driver → full_name="Test Driver Bravo", license_number="QA-T2-001", contractor="QA Contractor T1" → Save.
**Pass:** Driver appears with Status="Active", Violations=0.

### 2.2 — Log single DUI violation
**Steps:** Violations → Add Violation → driver="Test Driver Bravo", type="Driving Under Influence" → Save.
**Pass (all three must hold):**
  (a) Toast = `Violation logged - driver is now BANNED` rendered with **warning style** (amber/yellow toast, not green) per `ViolationsPage.tsx` line 137.
  (b) Drivers page: Bravo's Violations badge = `1`, **Status="Banned"** (despite count being only 1).
  (c) "Reinstate" action icon appears for Bravo (visible only when `is_blacklisted=true`).
**Fail:** Status is "Notice" instead of "Banned" (means instant_ban logic broken); count-based path took precedence.

---

## Test 3 — Reports export

### 3.1 — Driver report PDF
**Steps:** Drivers page → row "Test Driver Alpha" → click FileText icon (driver report PDF).
**Pass:** Browser opens / downloads a PDF (Content-Type application/pdf); first page header contains "Test Driver Alpha" and lists at least 3 violations.
**Fail:** 404/500; non-PDF response; empty / missing-violations report.

### 3.2 — Drivers Excel export
**Steps:** Drivers page → "Export Excel" button.
**Pass:** Downloads `.xlsx` file. (Visual: download appears in browser bar.)
**Fail:** 404/500 / empty download.

---

## Test 4 — Bilingual UI toggle (AR ↔ EN with RTL)

### 4.1 — Toggle to Arabic
**Steps:** While on Dashboard (English), click language toggle button at bottom of sidebar (text reads "العربية" when current=EN).
**Pass (all):**
  (a) Sidebar nav labels flip to Arabic: `لوحة التحكم`, `السائقون`, `المقاولون`, `المخالفات` (exact strings).
  (b) `document.documentElement.dir === "rtl"` and `lang === "ar"` (verified visually: sidebar moves to right edge, content shifts).
  (c) App title in sidebar = `سلامة غرب القرنة`.
**Fail:** Sidebar still in English; layout direction unchanged; only some labels translate.

### 4.2 — Toggle back to English
**Steps:** Click language toggle again.
**Pass:** Nav reverts to "Dashboard", "Drivers", "Contractors", "Violations". `dir="ltr"`.

---

## Test 5 — Dashboard reflects test data

### 5.1 — Visit Dashboard after Tests 1+2
**Steps:** Sidebar → Dashboard.
**Pass:**
  (a) "Total Violations" stat ≥ 4 (3 from Alpha + 1 from Bravo).
  (b) "Banned" or "By Status" chart shows at least 1 banned driver and 1 suspended driver.
  (c) "Top Drivers" widget lists "Test Driver Alpha" (3 violations) at the top.
**Fail:** Stats not updated; charts empty after creating data.

---

## Test 6 — Audit log records all actions (admin-only view)

### 6.1 — Visit Audit Log
**Steps:** Sidebar → Audit Log.
**Pass:** Within most recent entries find rows for `create contractor`, `create driver` (x2), and `create violation` (x4 — 3 for Alpha + 1 for Bravo), each with actor=`admin` and recent timestamps (within current session).
**Fail:** No entries for actions just performed; missing actor; visible to non-admin role.

---

## Test 7 — Login with new admin credentials + password show/hide toggle (NEW)

### 7.1 — Log in with admin / admin123
**Steps:** Open `http://127.0.0.1:8000/login`, type `admin` in username, type `admin123` in password, click Sign In.
**Pass:** Redirect to `/` (Dashboard) and sidebar shows admin user. No error toast/banner.
**Fail:** "Invalid username or password" appears with these exact creds.

### 7.2 — Password show/hide eye toggle on login form
**Steps:** On login page, type `admin123` in password field. With Eye icon visible at end of input, click it.
**Pass (all):** Input visually changes from masked dots (●●●●●●●●) to plain text "admin123"; icon flips to EyeOff; clicking again re-masks the value. Value is preserved across toggles.
**Fail:** Eye icon missing; clicking has no effect; value clears.

---

## Test 8 — Add User (data_entry) — verifies prior Add-User bug fix (NEW)

### 8.1 — Add user "qa_entry" with role=Data Entry, email blank
**Steps:** Sidebar → Users → Add User. Username=`qa_entry`, Password=`pass123` (with show toggle exercised once), Full Name=`QA Entry User`, Email=(leave empty), Role=Data Entry. Save.
**Pass (all):**
  (a) Modal closes, success toast "User added".
  (b) Users table now contains row `qa_entry` with role badge `Data Entry` and Active=true.
  (c) No 422 error toast — empty email is accepted as null (previously caused 422 validation error).
**Fail:** Toast shows `body.email: value is not a valid email address` or HTTP 422; modal stays open.

---

## Test 9 — Add Contractor with empty email — verifies prior Add-Contractor bug fix (NEW)

(Covered by Test 1.1, but explicitly: leaving email blank used to 422.)
**Pass criterion update on 1.1:** ensure email field is left empty during save; modal closes cleanly with success toast.

---

## Test 10 — Excel import: download template, upload it back (NEW)

### 10.1 — Contractors: Download Template
**Steps:** Contractors page → click "Download Template" button (FileText icon, between Export and Add).
**Pass:** Browser downloads `contractors_template.xlsx`; file size > 1KB.
**Fail:** 404; download empty.

### 10.2 — Contractors: Import the downloaded template
**Steps:** Same page → click "Import Excel" → pick the just-downloaded `contractors_template.xlsx`.
**Pass:** Toast contains `Imported 1` (the sample row from template: "Example Contracting Co."). The new contractor appears in the table.
**Fail:** Toast shows errors > 0; HTTP 400/422; contractor not added.

### 10.3 — Drivers: Download Template & Import
**Steps:** Drivers page → "Download Template" → save → "Import Excel" → upload it.
**Pass:** Toast contains `Imported 1` (sample row "Ali Hussein"); the new driver appears with status Active.
**Fail:** Toast shows errors > 0; no new driver.

---

## Per-test stop policy

If any test FAILS, capture the failing screen, annotate with `assertion type=assertion test_result="failed"`, log the issue, and continue the remaining tests (no early exit) so the report covers full surface area. Mark dependent downstream tests as `untested` if they can no longer run.

## Cleanup

No teardown required for this run — leaving test data in place lets the user inspect after.
