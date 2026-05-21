# كيف تشغل النظام على حاسبتك (Windows / macOS / Linux)

## المتطلبات (لازم تنصبها مرة وحدة)
1. **Python 3.11+** — من https://www.python.org/downloads/
2. **Node.js 20+** — من https://nodejs.org/en/download
3. محرر نصوص (اختياري) مثل VS Code

## الخطوات

### 1) فك ضغط الملف
فك ضغط `qurna-safety.zip` بأي مكان تريده، مثلاً `C:\qurna-safety` أو `~/qurna-safety`.

### 2) شغّل الباكاند (مرة وحدة فقط)
افتح Terminal / PowerShell بمجلد `qurna-safety`، ونفّذ:

```bash
cd backend
python -m venv .venv
```

تفعيل البيئة:
- على **Windows (PowerShell)**: `.venv\Scripts\Activate.ps1`
- على **Windows (CMD)**: `.venv\Scripts\activate.bat`
- على **macOS / Linux**: `source .venv/bin/activate`

بعدها نصّب الباكاج:
```bash
pip install -e .
```

### 3) شغّل الفرونتند وابني الواجهة
بنفس مجلد المشروع، افتح Terminal جديد:
```bash
cd frontend
npm install
npm run build
```

بعد ما يخلص الـ build، انسخ مجلد `dist` لداخل `backend/static`:
- على **Windows (PowerShell)**: `Copy-Item -Recurse -Force dist ..\backend\static`
- على **macOS / Linux**: `cp -r dist ../backend/static`

### 4) شغّل السيرفر
ارجع للترمنال الأول (اللي فيه البيئة مفعّلة) ونفّذ:
```bash
cd ..\backend    # أو cd ../backend على ماك/لينكس
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### 5) افتح المتصفح
ادخل على: **http://127.0.0.1:8000**

### بيانات تسجيل الدخول
- **Username**: `admin`
- **Password**: `admin123`

> أول شي بعد ما تدخل: روح صفحة Users وغيّر كلمة المرور.

## ملاحظات
- قاعدة البيانات SQLite راح تتولد تلقائياً بأول تشغيل في `backend/data/qurna_safety.db`.
- في كل تشغيل لاحق ما تحتاج تعيد خطوات 2/3 — بس فعّل البيئة وشغّل السيرفر (الخطوة 4).
- لإيقاف السيرفر: اضغط `Ctrl + C`.
- لتغيير منفذ السيرفر مثلاً 9000: استبدل `8000` بـ `9000` في أمر uvicorn.

## استيراد سائقين/مقاولين من Excel
- داخل النظام، صفحة **Contractors** أو **Drivers** → اضغط **Download Template** لتنزيل ملف Excel فارغ بالعواميد الصحيحة، عبيه، وارفعه عبر زر **Import Excel**.
