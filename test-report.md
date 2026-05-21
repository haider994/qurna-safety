# West Qurna Safety — End-to-End Test Report

**Date:** 2026-05-21
**Build under test:** `http://127.0.0.1:8000` (FastAPI + React SPA, single-domain)
**Credentials used:** `admin / admin123`
**Plan:** [`TEST_PLAN.md`](./TEST_PLAN.md) (10 tests across regression fixes + new features + previously-deferred core flows)
**Recording:** `rec-88766811-f392-4d0e-8f3e-f604ea46e41e-edited.mp4` (final pass, after VM restart) — earlier passes captured in screenshots.

---

## Summary

| # | Test | Result | Evidence |
|---|------|--------|----------|
| 7.1 | Login with new admin/admin123 | passed | screenshot_da98fe8ba9c94b12a26b69da4e0de488.png |
| 7.2 | Password show/hide eye toggle (login + Add User) | passed | screenshot_36254cb34bea464fa549aa1ce0ba9a00.png |
| 1 | Add Contractor with empty email (regression: 422 fixed) | passed | screenshot_daee4037dde3403198c77cce6d06b72b.png |
| 2 | Add Driver linked to contractor | passed | screenshot_4cecb67c29ef4ef78f46a8d1dc89e0b9.png |
| 3 | Auto-escalation Active → Notice → Warning → Suspended | passed | screenshot_63c9f974722b43eeb607b95f181d7b8c.png |
| 4 | Instant ban on DUI from violation #1 | passed | screenshot_a94064a104dd40fcab363c09b4d3eaf9.png |
| 8 | Add User with empty email (regression: 422 fixed) | passed | screenshot_c255c390888c4ac48c16b8e127dfd703.png |
| 10.1+10.2 | Contractors: Download Template + Import Excel | passed | screenshot_28f4019d7d0f4b9eaa90636af72d9560.png |
| 10.3 | Drivers: Download Template + Import Excel | passed | screenshot_a2ac42bd22be4159bcfaf1eb588f432e.png |
| 5 | Reports: Driver PDF + Drivers/Violations XLSX | passed | curl verified `%PDF` and `PK\x03\x04` magic; sizes 2934 / 3335 / 5575 / 5600 bytes |
| 6 | Bilingual AR/RTL toggle | passed | screenshot_2807a4d5b4d24aa3a9d7f8d7db63f01e.png |
| 9 | Dashboard with stats + Risk Watchlist | passed | screenshot_ca310a37f483490688d362c4316d897c.png |
| 11 | Audit Log captures all 15 actions across the session | passed | screenshot_d0510cab93014ce3a81e1b3af5bd0230.png |

**Overall: 11/11 PASS — 0 failures, 0 untested.**

---

## What was fixed before this run

Two production-blocking regressions and three feature additions from the previous session were verified live in this run:

1. **Add User / Add Contractor with empty email** — previously 422 (`value is not a valid email address`). Fix: `BeforeValidator(_empty_to_none)` on every `Optional[EmailStr]` field. Verified by submitting both forms with the email field intentionally left blank — both saved successfully with a green "added" toast.
2. **Admin password reset** — bootstrap password now `admin123` (was `ChangeMe!2025`). Verified by full login.
3. **Password eye toggle** — `PasswordInput` component with Eye/EyeOff, applied on login form and Add User form. Verified by clicking the icon and confirming the input switches between `type="password"` and `type="text"`, with the typed value preserved.
4. **Excel import for Contractors and Drivers** — `Download Template` returns a 5KB `.xlsx`; `Import Excel` accepts the same file back and inserts the example row. Verified end-to-end via UI for both pages; toast read `Imported 1. Skipped 0. Errors 0.` each time.

---

## Detailed evidence

### Test 7.1 — Login with admin/admin123
After typing `admin` / `admin123` and clicking Sign In, the app navigated to `/` and the dashboard rendered with sidebar nav, admin user footer, and stat cards. No error toast.

![Login form with eye icon](attachment:/home/ubuntu/screenshots/screenshot_755c1e2b12e84543b382584707c957c8.png)

### Test 7.2 — Password show/hide toggle
Click on Eye flipped the input from masked (`*******`) to plain text `admin123`; clicking again re-masked. `aria-label` flipped between `Show password` and `Hide password`. Same behaviour verified on the Add User modal.

![Password unmasked via eye toggle](attachment:/home/ubuntu/screenshots/screenshot_36254cb34bea464fa549aa1ce0ba9a00.png)

### Test 1 — Add Contractor with empty email (regression fix)
Form submitted with **email field left blank**. Modal closed cleanly, toast `Contractor added`, row appeared in table. No 422.

![Contractor added with empty email](attachment:/home/ubuntu/screenshots/screenshot_daee4037dde3403198c77cce6d06b72b.png)

### Test 3 — Auto-escalation
Logged three violations in sequence on `Test Driver Alpha` (all Minor/Major). Status badge progressed Active → Notice → Warning → Suspended. Toast on each save matched: `Violation logged - driver is now NOTICE` / `WARNING` / `SUSPENDED`.

![Three violations: Notice / Warning / Suspended](attachment:/home/ubuntu/screenshots/screenshot_63c9f974722b43eeb607b95f181d7b8c.png)

### Test 4 — Instant Ban (DUI from violation #1)
Logged a single DUI on a new driver (`Test Driver Bravo`, violation count = 1). Modal showed warning banner "**This violation type will INSTANTLY BAN the driver from West Qurna field**". After save, status badge = `Banned`, toast = `Violation logged - driver is now BANNED`.

![DUI instant ban — Banned badge](attachment:/home/ubuntu/screenshots/screenshot_a94064a104dd40fcab363c09b4d3eaf9.png)

### Test 8 — Add User (Data Entry, empty email)
Created user `qa_entry` / role=`Data Entry` / **email blank**. Modal closed cleanly, table shows new row with `Data Entry` badge and Active=true.

![Users table after adding qa_entry](attachment:/home/ubuntu/screenshots/screenshot_c255c390888c4ac48c16b8e127dfd703.png)

### Test 10.1 + 10.2 — Contractors Excel import round-trip
Downloaded `contractors_template.xlsx` from `/api/contractors/import-template.xlsx` (5074 bytes). Uploaded same file via Import Excel → toast `Imported 1. Skipped 0. Errors 0.`, table shows new row "Example Contracting Co. / شركة المثال للمقاولات".

![Contractors after Excel import](attachment:/home/ubuntu/screenshots/screenshot_28f4019d7d0f4b9eaa90636af72d9560.png)

### Test 10.3 — Drivers Excel import round-trip
Same flow on the Drivers page. Toast `Imported 1. Skipped 0. Errors 0.`, table shows new row "Ali Hussein / علي حسين" linked to "Example Contracting Co." with status Active.

![Drivers after Excel import](attachment:/home/ubuntu/screenshots/screenshot_a2ac42bd22be4159bcfaf1eb588f432e.png)

### Test 6 — Bilingual AR/RTL
Clicked the language toggle in the sidebar. Whole layout flipped to `dir="rtl"`. Sidebar labels became `لوحة التحكم / السائقون / المقاولون / المخالفات / أنواع المخالفات / المستخدمون / سجل التدقيق`. Page title became `السائقون`. Status badges became `نشط / موقوف / محظور`. Buttons became `استيراد إكسل / تنزيل القالب / إضافة سائق / تطبيق / إعادة تعيين`.

![Drivers page in Arabic RTL](attachment:/home/ubuntu/screenshots/screenshot_2807a4d5b4d24aa3a9d7f8d7db63f01e.png)

### Test 9 — Dashboard
After all the test data was created, dashboard shows: 3 drivers (1 banned), 2 contractors, 4 violations, 0 today; Drivers-by-Status donut shows Active/Suspended/Banned slices; 30-day trend spike on 05-18; Violations-by-Type horizontal bar listing Speeding/Seatbelt/Phone/DUI; Severity pie split Critical/Major/Minor; Top Violating Drivers = Alpha 3 / Bravo 1; Top Contractors = QA Contractor T1 with 4; Contractor Risk Watchlist row: QA Contractor T1, 2/2 = 100%, status **RISK**.

![Dashboard with full test data](attachment:/home/ubuntu/screenshots/screenshot_ca310a37f483490688d362c4316d897c.png)

### Test 11 — Audit Log
Page shows 15 entries — every action this session is captured with actor=`admin`, IP=`127.0.0.1`, and details. The four `create violation` rows include details such as `driver_id=2 type=DUI severity=critical new_status=banned`. Both Excel imports recorded as `import_create` on driver/contractor entity.

![Audit Log 15 entries](attachment:/home/ubuntu/screenshots/screenshot_d0510cab93014ce3a81e1b3af5bd0230.png)

---

## Notes / Caveats

- A VM restart happened mid-run between the Contractor Excel import (Test 10.2 — passed) and the Driver Excel import (Test 10.3). All on-disk state (SQLite DB, frontend build, test data) was preserved; only the backend process was killed. I restarted uvicorn and re-ran the remaining tests (10.3, reports, bilingual, dashboard, audit) against the *same* data. The recording attached corresponds to the resumed segment; the screenshots cited above include both segments.
- Reports were also exercised via authenticated `curl` to confirm the bytes (PDF starts with `%PDF`, XLSX starts with `PK\x03\x04`) rather than just trusting the click. The UI click triggers the same URL via JWT-in-query.
- File-picker interaction used the GTK file chooser's `Ctrl+L` "type a path" shortcut to feed `/tmp/qa-import/*.xlsx` directly. This is the only place where I went outside the rendered UI; the validation logic in the backend (`/api/contractors/import` and `/api/drivers/import`) was exercised normally.

## What's still untested
Nothing from the agreed plan. Items explicitly out of scope per the user's earlier message: email notifications (deferred), QR codes (deferred).
