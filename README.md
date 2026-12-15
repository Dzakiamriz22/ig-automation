# Instagram, Facebook Page & Threads Auto-Posting + Analytics System

Automated publishing, cross-posting, and performance evaluation pipeline powered by Python, Meta Graph API (`v22.0`), Official Threads API (`v1.0`), Google Drive API, Google Sheets API, and GitHub Actions.

---

## Arsitektur Sistem

1. **Control Plane & Analytics Hub (Google Sheets)**
   - Spreadsheet ID dikonfigurasi melalui environment variable / repository secret `SPREADSHEET_ID`.
   - **Queue Tab (`A:O`)**: antrean konten yang dibaca dan diupdate oleh `scripts/ig_autopost.py` (kolom inti `A:M` untuk Instagram dan kolom otomatis `N:O` untuk `fb_post_id` & `fb_error_log`).
   - **Instagram Analytics Tab (`A:Q`)**: dibuat otomatis oleh `scripts/ig_analytics.py`, berisi metrik performa & klasifikasi evaluasi per `ig_media_id`.
   - **Facebook Analytics Tab (`A:M`)**: dibuat otomatis oleh `scripts/ig_analytics.py`, berisi metrik performa per `fb_post_id` (`reach`, `views`, `reactions`, `comments`, `shares`, `er_by_reach_pct`).
   - **Account Daily Tab (`A:G`)**: dibuat otomatis oleh `scripts/ig_analytics.py`, berisi snapshot harian `followers_count`, `follower_delta`, `media_count`, `daily_reach`, dan `daily_views`.
   - **Weekly Summary Tab (`A:N`)**: dibuat otomatis oleh `scripts/ig_analytics.py`, berisi agregasi mingguan (per `OVERALL`, `BOOK`, dan `FORMAT`) beserta rekomendasi evaluasi otomatis.
   - **Threads Queue Tab (`A:M`)**: antrean publikasi Threads (`TEXT`, `IMAGE`, `CAROUSEL`, plus `self_reply_text` & `topic_tag`) yang dikelola oleh `scripts/threads_autopost.py`.
   - **Threads Analytics Tab (`A:N`)**: dibuat otomatis oleh `scripts/threads_analytics.py`, berisi metrik `views`, `likes`, `replies`, `reposts`, `quotes`, dan `engagement_rate_pct`.

2. **Integritas Grid 3-Kolom**
   - Feed diproses **secara kronologis** berdasarkan `publish_at`.
   - Hanya baris dengan `status == "READY"`, `ig_media_id` kosong, dan `publish_at <= waktu sekarang` yang dipublish.
   - Jika suatu post Feed (`CAROUSEL`, `REELS`, `IMAGE`) berstatus `ERROR` atau gagal di tengah eksekusi, **seluruh post Feed berikutnya otomatis dihentikan** agar pola grid tetap terjaga.
   - `STORY` tetap diproses normal karena tidak memengaruhi grid Feed.

3. **Staging & Konversi Media**
   - Semua aset gambar (`.png`) diunduh dari Google Drive lalu dikonversi ke **RGB JPEG (`quality=92`)** menggunakan Pillow.
   - File video (`.mp4`) divalidasi langsung tanpa re-encode.
   - Aset di-stage sementara ke branch `cdn-temp` untuk mendapatkan URL HTTPS publik, lalu **selalu dihapus di blok `finally`**.
   - Pengaman tambahan: setiap awal run live, `ig_autopost.py` otomatis menyapu file orphan di folder `staging/` pada branch `cdn-temp` yang usianya `> 2 jam` (`--orphan-max-age-hours`).

4. **Auto-Crosspost ke Facebook Page**
   - Setelah publish ke Instagram sukses dan sebelum file sementara di `cdn-temp` dihapus, `scripts/ig_autopost.py` mengambil Page Access Token secara dinamis melalui `/me/accounts` dan melakukan cross-post ke Facebook Page (`IMAGE`, `CAROUSEL`, `REELS`, dan `STORY`).
   - Proses Facebook terisolasi penuh: jika cross-post Facebook gagal, status Instagram tetap `PUBLISHED` (tidak mengganggu proteksi grid) dan pesan error hanya dicatat ke kolom `fb_error_log`.
   - Anti double-post: baris yang sudah memiliki `fb_post_id` otomatis dilewati.

5. **Official Threads API Pipeline & Auto Self-Reply**
   - `scripts/threads_autopost.py` memproses antrean Threads (`TEXT`, `IMAGE`, `CAROUSEL` 2–10 item) dengan validasi panjang teks (`<= 500` karakter) dan `topic_tag` (`1–50` karakter tanpa `.`), staging gambar lewat `cdn-temp`, polling container `FINISHED`, serta otomatis membalas thread (`reply_to_id`) setelah jeda 30 detik jika `self_reply_text` diisi.
   - `scripts/threads_analytics.py` menarik metrik `views`, `likes`, `replies`, `reposts`, dan `quotes`.
   - `scripts/threads_refresh_token.py` memperpanjang token 60 hari via `refresh_access_token` dan dapat mengupdate GitHub Secret `THREADS_ACCESS_TOKEN` otomatis jika `GH_SECRETS_TOKEN` tersedia.

---

## Struktur Direktori

```text
ig-automation/
├── .github/workflows/
│   ├── ig_autopost.yml             # IG & FB auto-publish setiap 30 menit
│   ├── ig_analytics.yml            # IG & FB analytics setiap 6 jam
│   ├── threads_autopost.yml        # Threads auto-publish setiap 30 menit
│   ├── threads_analytics.yml       # Threads analytics setiap 6 jam
│   └── threads_refresh_token.yml   # Refresh token Threads 60-hari bulanan
├── scripts/
│   ├── common/
│   │   ├── config.py               # Konfigurasi, skema tab, helper waktu WIB/UTC
│   │   ├── google_client.py        # Google Sheets v4 & Drive v3 client
│   │   ├── media_staging.py        # Konversi PNG->JPEG & GitHub cdn-temp stager
│   │   ├── meta_client.py          # Meta Graph API client + backoff + polling
│   │   └── threads_client.py       # Official Threads Graph API v1.0 client
│   ├── ig_autopost.py              # Pipeline auto-publisher IG + FB cross-post
│   ├── ig_analytics.py             # Penarik Insights IG/FB & evaluator otomatis
│   ├── threads_autopost.py         # Pipeline auto-publisher Threads + self-reply
│   ├── threads_analytics.py        # Penarik Insights Threads
│   ├── threads_refresh_token.py    # Refresh long-lived token Threads
│   └── verify_setup.py             # Diagnostik koneksi Google, Meta, Threads & staging
├── tests/
│   ├── test_autopost.py
│   ├── test_analytics.py
│   └── test_threads.py
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

---

## Checklist GitHub Repository Secrets

Tambahkan secrets berikut di **Settings → Secrets and variables → Actions → Repository secrets**:

- [ ] `IG_USER_ID` — ID akun Instagram Business.
- [ ] `META_ACCESS_TOKEN` — Token akses Meta API dengan permission yang dibutuhkan (`instagram_basic`, `instagram_content_publish`, `instagram_manage_insights`, `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`).
- [ ] `GDRIVE_SERVICE_ACCOUNT_JSON` — Credentials JSON Service Account Google Cloud yang memiliki akses Editor ke folder Drive & Spreadsheet terkait.
- [ ] `SPREADSHEET_ID` — ID Google Spreadsheet kontrol antrean & analytics.
- [ ] `FB_PAGE_ID` *(opsional)* — ID Facebook Page tujuan cross-post (jika kosong, otomatis memilih Page dari `/me/accounts`).
- [ ] `THREADS_USER_ID` — ID akun Official Threads API.
- [ ] `THREADS_ACCESS_TOKEN` — Long-lived token Threads dengan scope `threads_basic`, `threads_content_publish`, `threads_manage_replies`, `threads_manage_insights`.
- [ ] `GH_SECRETS_TOKEN` *(opsional)* — Fine-grained PAT dengan izin *Secrets: Read and write* jika ingin `threads_refresh_token.yml` meng-update secret `THREADS_ACCESS_TOKEN` otomatis tiap bulan.

### Variable Opsional Workflow (`Settings → Secrets and variables → Actions → Variables`)
- `ENABLE_FB_CROSSPOST` — `true` (default) atau `false` untuk mematikan cross-post Facebook sementara.
- `FB_CROSSPOST_STORIES` — `true` (default) atau `false` jika Story tidak ingin di-crosspost ke Facebook Page.

### Catatan Tentang Repo Privat & `cdn-temp`
Workflow `ig_autopost.yml` memakai `GITHUB_TOKEN` bawaan GitHub Actions (`permissions: contents: write`) untuk menulis file sementara ke branch `cdn-temp`.
- **Jika repository bersifat Public**: URL raw file di `cdn-temp` dapat diambil langsung oleh server Meta.
- **Jika repository bersifat Private**: gunakan repository staging publik terpisah dengan mengisi secret opsional `STAGING_GITHUB_REPOSITORY` (`<owner>/<staging-repo>`) dan `STAGING_GITHUB_TOKEN`.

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
Salin `.env.example` menjadi `.env` dan isi seluruh nilai konfigurasi di lokal (file `.env` dan key `.json` lokal otomatis diabaikan oleh `.gitignore`):

```powershell
Copy-Item .env.example .env
```

### 3. Verifikasi Koneksi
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

## Kriteria Evaluasi Otomatis

| Status `evaluation_note` | Aturan Klasifikasi |
| :--- | :--- |
| `LOW_VIEWS_WAITING` | Story `< 24 jam` namun API mengembalikan error `#10` (`< 5 views`). |
| `COLLECTING_DATA` | Umur konten `< 24 jam` atau `reach < 100` (atau kosong). |
| `TOP_PERFORMER` | `save_rate_pct >= 5%` atau `share_rate_pct >= 2%`. |
| `SOLID` | `er_by_reach_pct >= 4%`. |
| `NEEDS_HOOK_IMPROVEMENT` | `reach > 100` dan `er_by_reach_pct < 2%`. |
| `AVERAGE` | Konten di luar kategori di atas dengan data memadai. |
| `STORY_EXPIRED` | Story sudah `>= 24 jam` sebelum sempat tercatat snapshot pertama. |
