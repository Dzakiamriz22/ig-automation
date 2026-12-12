# MARJIN (`@marjin.baca`) — Instagram Auto-Posting & Analytics System

Automated publishing and performance evaluation pipeline for **MARJIN (`@marjin.baca`)** powered by Python, Meta Graph API (`v22.0`), Google Drive API, Google Sheets API, and GitHub Actions.

---

## Arsitektur Sistem

1. **Control Plane & Analytics Hub (Google Sheets)**
   - Spreadsheet: `MARJIN Content Queue & Calendar` (ID dikonfigurasi lewat environment/secret `SPREADSHEET_ID`)
   - Tab `ig_marjin_queue` (`A:M` + kolom otomatis `N:O` untuk `fb_post_id` & `fb_error_log`): antrean konten yang dibaca dan diupdate oleh `scripts/ig_autopost.py`.
   - Tab `ig_marjin_analytics` (`A:Q`): dibuat otomatis oleh `scripts/ig_analytics.py`, berisi performa & klasifikasi evaluasi per `ig_media_id`.
   - Tab `fb_marjin_analytics` (`A:M`): dibuat otomatis oleh `scripts/ig_analytics.py`, berisi performa post Facebook Page per `fb_post_id` (`reach`, `views`, `reactions`, `comments`, `shares`, `er_by_reach_pct`).
   - Tab `ig_account_daily` (`A:G`): dibuat otomatis oleh `scripts/ig_analytics.py`, berisi snapshot harian `followers_count`, `follower_delta`, `media_count`, `daily_reach`, dan `daily_views`.
   - Tab `weekly_insights_summary` (`A:N`): dibuat otomatis oleh `scripts/ig_analytics.py`, berisi agregasi mingguan (per `OVERALL`, `BOOK`, dan `FORMAT`) plus kolom `ai_recommendation` untuk bahan evaluasi AI producer.
   - Tab `Config` dan `Book_Research_Backlog` tidak pernah dimodifikasi oleh skrip.

2. **Integritas Grid 3-Kolom (Terang – Espresso Gelap – Terang)**
   - Feed diproses **secara kronologis** berdasarkan `publish_at`.
   - Hanya baris dengan `status == "READY"`, `ig_media_id` kosong, dan `publish_at <= waktu sekarang` yang dipublish.
   - Jika suatu post Feed (`CAROUSEL`, `REELS`, `IMAGE`) berstatus `ERROR` atau gagal di tengah eksekusi, **seluruh post Feed berikutnya otomatis dihentikan** agar posisi Reels espresso di kolom tengah tidak bergeser.
   - `STORY` tetap diproses normal karena tidak memengaruhi grid Feed.

3. **Staging & Konversi Media**
   - Semua PNG (Feed, Cover Reels 4:5, Story) diunduh dari Google Drive lalu dikonversi ke **RGB JPEG (`quality=92`)** menggunakan Pillow.
   - File `.mp4` Reels divalidasi langsung tanpa re-encode.
   - Aset di-stage sementara ke branch `cdn-temp` untuk mendapatkan URL HTTPS publik (`raw.githubusercontent.com`), lalu **selalu dihapus di blok `finally`**.
   - Pengaman tambahan: setiap awal run live, `ig_autopost.py` otomatis menyapu file orphan di folder `staging/` pada branch `cdn-temp` yang usianya `> 2 jam` (`--orphan-max-age-hours`).

4. **Auto-Crosspost ke Facebook Page (`Marjin`)**
   - Setelah publish ke Instagram sukses dan sebelum file sementara di `cdn-temp` dihapus, `scripts/ig_autopost.py` mengambil **Page Access Token** secara dinamis melalui `/me/accounts` dan melakukan cross-post ke Facebook Page (`IMAGE`, `CAROUSEL` album multi-foto, `REELS` via `/video_reels` dengan fallback `/videos`, dan `STORY` via `/photo_stories`).
   - Proses Facebook terisolasi penuh: jika cross-post Facebook gagal, status Instagram tetap `PUBLISHED` (tidak mengganggu proteksi grid 3-kolom) dan pesan error hanya dicatat ke kolom `fb_error_log`.
   - Anti double-post: baris yang sudah memiliki `fb_post_id` otomatis dilewati.

---

## Struktur Direktori

```text
ig-automation/
├── .github/workflows/
│   ├── ig_autopost.yml          # Jalan otomatis setiap 30 menit
│   └── ig_analytics.yml         # Jalan otomatis setiap 6 jam
├── scripts/
│   ├── common/
│   │   ├── config.py            # Konfigurasi, konstanta folder/tab, helper waktu WIB/UTC
│   │   ├── google_client.py     # Google Sheets v4 & Drive v3 client
│   │   ├── media_staging.py     # Konversi PNG->JPEG & GitHub cdn-temp stager
│   │   └── meta_client.py       # Meta Graph API v22.0 client + backoff + polling
│   ├── ig_autopost.py           # Pipeline auto-publisher + grid guard + --dry-run
│   ├── ig_analytics.py          # Penarik Insights & evaluator otomatis + --dry-run
│   └── verify_setup.py          # Diagnostik akses Google, Meta, & GitHub staging
├── tests/
│   ├── test_autopost.py
│   └── test_analytics.py
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

---

## Checklist GitHub Repository Secrets

Tambahkan secrets berikut di **Settings → Secrets and variables → Actions → Repository secrets**:

- [ ] `IG_USER_ID` — Instagram Business Account ID untuk `@marjin.baca`.
- [ ] `META_ACCESS_TOKEN` — System User Access Token permanen dengan scope:
  - `instagram_basic`
  - `instagram_content_publish`
  - `instagram_manage_insights`
  - `pages_show_list`
  - `pages_read_engagement`
  - `pages_manage_posts` *(wajib untuk auto-crosspost ke Facebook Page)*
- [ ] `GDRIVE_SERVICE_ACCOUNT_JSON` — Credentials JSON Service Account Google Cloud yang memiliki akses **Editor** ke folder Google Drive & Spreadsheet MARJIN (bisa diisi raw JSON atau base64-nya).
- [ ] `SPREADSHEET_ID` — ID Google Spreadsheet `MARJIN Content Queue & Calendar`.
- [ ] `FB_PAGE_ID` *(opsional)* — ID Facebook Page tujuan cross-post (jika kosong, otomatis memilih Page bernama `Marjin` dari `/me/accounts`).

### Variable Opsional Workflow (`Settings → Secrets and variables → Actions → Variables`)
- `ENABLE_FB_CROSSPOST` — `true` (default) atau `false` untuk mematikan cross-post Facebook sementara.
- `FB_CROSSPOST_STORIES` — `true` (default) atau `false` jika Story tidak ingin di-crosspost ke Facebook Page.

### Catatan Penting Tentang Repo Privat & `cdn-temp`
Workflow `ig_autopost.yml` memakai `GITHUB_TOKEN` bawaan GitHub Actions (`permissions: contents: write`) untuk menulis file sementara ke branch `cdn-temp`.
- **Jika repo GitHub bersifat Public**: URL `https://raw.githubusercontent.com/<owner>/<repo>/cdn-temp/...` dapat diakses langsung oleh server Meta tanpa token.
- **Jika repo GitHub bersifat Private**: URL raw file memerlukan token sementara dan bisa gagal diambil Meta. Gunakan repository staging publik terpisah dengan mengisi dua secret opsional berikut:
  - `STAGING_GITHUB_REPOSITORY` (mis. `marjin-org/marjin-cdn-temp`)
  - `STAGING_GITHUB_TOKEN` (PAT dengan izin `contents: write` ke repo staging tersebut)

---

## Panduan Setup & Tes Lokal

### 1. Buat Virtual Environment & Install Dependensi

**Windows PowerShell:**
```powershell
py -3.10 -m venv .venv
.venv\Scripts\pip.exe install -r requirements.txt
```

**macOS / Linux:**
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 2. Konfigurasi `.env`
Salin `.env.example` menjadi `.env` dan isi nilainya (untuk `GDRIVE_SERVICE_ACCOUNT_JSON`, kamu bisa mengisi path file `.json` lokal, raw JSON satu baris, atau base64 JSON):

```powershell
Copy-Item .env.example .env
```

### 3. Verifikasi Akses Google, Meta & GitHub
```powershell
.venv\Scripts\python.exe -m scripts.verify_setup
```

### 4. Jalankan Dry-Run (Aman Tanpa Publish / Tanpa Mengubah Sheet)
```powershell
.venv\Scripts\python.exe -m scripts.ig_autopost --dry-run --verbose
.venv\Scripts\python.exe -m scripts.ig_autopost --dry-run --ignore-schedule --verbose
.venv\Scripts\python.exe -m scripts.ig_analytics --dry-run --verbose
```

### 5. Jalankan Unit Tests
```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## Kriteria Evaluasi Otomatis (`ig_marjin_analytics`)

| Status `evaluation_note` | Aturan Klasifikasi |
| :--- | :--- |
| `LOW_VIEWS_WAITING` | Story `< 24 jam` namun Meta mengembalikan error `#10` (`< 5 views`). |
| `COLLECTING_DATA` | Umur konten `< 24 jam` atau `reach < 100` (atau kosong). |
| `TOP_PERFORMER` | `save_rate_pct >= 5%` atau `share_rate_pct >= 2%`. |
| `SOLID` | `er_by_reach_pct >= 4%`. |
| `NEEDS_HOOK_IMPROVEMENT` | `reach > 100` dan `er_by_reach_pct < 2%`. |
| `AVERAGE` | Konten di luar kategori di atas dengan data memadai. |
| `STORY_EXPIRED` | Story sudah `>= 24 jam` sebelum sempat tercatat snapshot pertama. |
