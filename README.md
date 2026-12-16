# 3-Platform Editorial Publishing & Analytics Engine

Automated 3-platform editorial publishing, cross-posting, and performance evaluation engine for **Instagram**, **Facebook Page**, and the **Official Threads API**, powered by Python, Meta Graph API (`v22.0`), Official Threads Graph API (`v1.0`), Google Drive API, Google Sheets API, GitHub Actions, and an optional Google Apps Script monitoring dashboard.

---

## Arsitektur Alur Sistem

```mermaid
flowchart LR
    Drive["Google Drive\n(PNG / MP4 Assets)"] --> Actions["GitHub Actions\n(Scheduled & Dispatched)"]
    Sheets["Google Sheets\n(2 Queues + Config + Backlog)"] <--> Actions

    Actions --> CDN["GitHub cdn-temp Branch\n(Public HTTPS Staging + >2h Orphan Sweep)"]
    CDN --> IG["Instagram Graph API v22.0\n(Carousel, Reels+Cover, Image, Story)"]
    CDN --> FB["Facebook Page Graph API v22.0\n(Auto Cross-Post + Dynamic Page Token)"]
    CDN --> TH["Official Threads API v1.0\n(Max 1/Run + Jitter + Auto Self-Reply)"]

    IG --> Analytics["Analytics & Evaluation Pipelines\n(ig_analytics + threads_analytics)"]
    FB --> Analytics
    TH --> Analytics
    Analytics --> Sheets

    Refresh["Monthly Token Refresh\n(threads_refresh_token.yml)"] --> TH
    Sheets --> Dashboard["Apps Script Dashboard\n(Triggers + 3-Platform KPIs & Charts)"]
```

### Fitur Inti per Platform

1. **Instagram Auto-Publisher & Integritas Grid 3-Kolom (`scripts/ig_autopost.py`)**
   - Memproses antrean secara kronologis berdasarkan `publish_at` untuk baris `status == "READY"` dengan `ig_media_id` kosong dan `publish_at <= waktu sekarang`.
   - Jika satu post Feed (`CAROUSEL`, `REELS`, `IMAGE`) gagal (`ERROR`), publikasi post Feed berikutnya **otomatis dihentikan** agar pola grid 3-kolom tidak bergeser (`STORY` tetap berjalan independen).
   - Mengonversi seluruh aset `.png` dari Google Drive ke **RGB JPEG (`quality=92`)** dengan Pillow sebelum di-stage ke branch `cdn-temp`, lalu selalu membersihkan file staging di blok `finally` serta menyapu file orphan berusia `> 2 jam`.
2. **Facebook Page Auto-Crosspost (`scripts/ig_autopost.py`)**
   - Mengambil **Page Access Token** secara dinamis via `/me/accounts` dan melakukan cross-post `IMAGE`, `CAROUSEL`, `REELS` (dengan fallback `/videos`), dan `STORY` sebelum aset staging dibersihkan.
   - Error Facebook terisolasi penuh (status Instagram tetap `PUBLISHED`; error dicatat hanya ke `fb_error_log`) dan idempotent terhadap `fb_post_id`.
3. **Official Threads API + Anti-Anomaly & Auto Self-Reply (`scripts/threads_autopost.py`)**
   - Mendukung `TEXT`, `IMAGE`, dan `CAROUSEL` (2–10 gambar) dengan validasi panjang UTF-8 (`<= 500` karakter) dan `topic_tag` (`1–50` karakter tanpa `.`).
   - **Anti-Anomaly Protection**:
     - Maksimal **1 post Threads per run** (memilih jadwal `READY` tertua yang jatuh tempo; sisanya diproses pada run berikutnya).
     - **Pre-publish random jitter `10–45` detik** sebelum membuat/mem-publish container.
     - **Auto self-reply random jitter `45–110` detik** sebelum membalas thread (`reply_to_id`) agar pola timestamp terlihat natural.
   - **Auto-Refresh Token 60 Hari (`scripts/threads_refresh_token.py`)**: memperpanjang long-lived token bulanan dan dapat memperbarui GitHub Secret `THREADS_ACCESS_TOKEN` otomatis bila `GH_SECRETS_TOKEN` tersedia.
4. **Evaluasi & Agregasi Lintas 3 Platform (`scripts/ig_analytics.py`, `scripts/threads_analytics.py`, `scripts/common/cross_platform.py`)**
   - Menarik metrik resmi tanpa metrik usang (`views`, bukan `impressions`/`plays`), menjaga data Story kedaluwarsa (`>= 24 jam`), serta menangani error `#10` (`LOW_VIEWS_WAITING`) secara graceful.
   - Membangun agregasi mingguan (`weekly_insights_summary`) dan evaluasi lintas 3 platform (`cross_platform_summary`: `WEEKLY_PLATFORM` per minggu & `EPISODE_COMPARISON` per episode lengkap dengan `winning_platform` berdasarkan ER% tertinggi).

---

## Struktur Direktori (Clean Architecture / SOLID OOP)

Arsitektur dipisah ke 4 lapisan jelas di bawah `src/` (**Core**, **Domain**, **Infrastructure**, **Application**) sementara `scripts/` dipertahankan sebagai **thin CLI entrypoints** yang 100% kompatibel dengan seluruh GitHub Actions workflow dan skrip yang sudah berjalan:

```text
meta-editorial-engine/
├── .github/workflows/
│   ├── ig_autopost.yml                     # IG & FB auto-publish (tiap 30 menit)
│   ├── ig_analytics.yml                    # IG & FB analytics + cross-platform summary (tiap 6 jam)
│   ├── threads_autopost.yml                # Threads auto-publish max 1/run + jitter (tiap 30 menit)
│   ├── threads_analytics.yml               # Threads analytics + cross-platform summary (tiap 6 jam)
│   └── threads_refresh_token.yml           # Refresh token Threads 60-hari (bulanan)
├── apps_script/
│   ├── Code.gs                             # Backend Google Apps Script (4 time triggers + data API)
│   └── Dashboard.html                      # Monitoring Dashboard UI (KPI, Grid, Threads, Cross-Platform)
├── src/
│   ├── core/                               # Konfigurasi, skema tab, waktu WIB/UTC, rumus metrik
│   │   ├── settings.py                     # Settings dataclass & env/.env loader
│   │   ├── schemas.py                      # Nama tab, header Google Sheets, daftar metrik & izin
│   │   ├── time_utils.py                   # Timezone WIB (UTC+7), ISO-8601 parser & ISO week
│   │   ├── logging_setup.py                # Konfigurasi logging konsisten
│   │   └── metrics.py                      # Perhitungan Save/Share/ER%, delta follower, klasifikasi
│   ├── domain/                             # Entities, Protocols (DIP/ISP), Exceptions & Validators
│   │   ├── models.py                       # QueueItem, ThreadsQueueItem, StagedAsset, Summaries
│   │   ├── protocols.py                    # Typing Protocols untuk Dependency Injection & testing
│   │   ├── exceptions.py                   # GraphAPIError -> MetaAPIError / ThreadsAPIError
│   │   └── validators.py                   # QueueItemValidator, ThreadsItemValidator, GridIntegrityGuard
│   ├── infrastructure/                     # Adapter API eksternal & I/O
│   │   ├── http/graph_http.py              # Base GraphHttpClient (1 engine retry/backoff bersama)
│   │   ├── google/                         # credentials.py, sheets_client.py, drive_client.py, workspace.py
│   │   ├── meta/                           # instagram_client.py, facebook_base.py, facebook_publisher.py, facebook_analytics.py
│   │   ├── threads/threads_client.py       # Official Threads Graph API v1.0 client
│   │   ├── media/processor.py              # Konversi PNG->RGB JPEG (quality=92) & validasi video
│   │   └── github/                         # cdn_stager.py (cdn-temp + orphan sweep), secret_updater.py
│   └── application/                        # Use-case orchestrator services
│       ├── publishing/                     # ig_asset_preparer.py, ig_autopost_service.py, threads_autopost_service.py
│       ├── analytics/                      # ig_analytics_service.py, threads_analytics_service.py, weekly_aggregator.py, cross_platform_aggregator.py
│       ├── tokens/threads_token_service.py # Refresh token Threads + update GitHub Secret / .env
│       └── diagnostics/setup_verifier.py   # Health check modular per subsistem
├── scripts/                                # Thin CLI entrypoints (kompatibel 100% dengan CI/CD)
│   ├── ig_autopost.py
│   ├── ig_analytics.py
│   ├── threads_autopost.py
│   ├── threads_analytics.py
│   ├── threads_refresh_token.py
│   ├── verify_setup.py
│   └── common/                             # Backward-compatible re-export shims ke `src/`
├── tests/
│   ├── test_autopost.py
│   ├── test_analytics.py
│   ├── test_threads.py
│   └── test_architecture_solid.py
├── .env.example
├── .gitignore
├── requirements.txt
└── README.md
```

---

## Ringkasan Skema Tab Google Sheets

Semua tab berada di satu Spreadsheet kontrol (dikonfigurasi lewat secret `SPREADSHEET_ID`). Tab analitik dibuat otomatis pada eksekusi live pertama.

| Kategori | Tab / Fungsi | Range | Key / Kolom Utama | Pengelola |
| :--- | :--- | :--- | :--- | :--- |
| **Queue (IG & FB)** | Tab Antrean IG & Cross-Post FB | `A:O` | `episode_id`, `grid_col`, `media_type`, `book_title`, `drive_folder_id`, `files`, `cover_file`, `caption`, `publish_at`, `status`, `ig_media_id`, `error_log`, `notes`, `fb_post_id`, `fb_error_log` | `ig_autopost.py` |
| **Queue (Threads)** | Tab Antrean Official Threads | `A:M` | `post_id`, `episode_ref`, `media_type`, `drive_file_ids`, `text`, `topic_tag`, `self_reply_text`, `publish_at`, `status`, `threads_post_id`, `threads_reply_id`, `published_at`, `error_log` | `threads_autopost.py` |
| **Analytics (IG)** | Metrik Per Konten Instagram | `A:Q` | `ig_media_id` (upsert key), `views`, `reach`, `likes`, `comments`, `saved`, `shares`, `save_rate_pct`, `share_rate_pct`, `er_by_reach_pct`, `evaluation_note`, `last_synced_at` | `ig_analytics.py` |
| **Analytics (FB)** | Metrik Cross-Post Facebook Page | `A:M` | `fb_post_id` (upsert key), `episode_id`, `media_type`, `reach`, `views`, `reactions`, `comments`, `shares`, `er_by_reach_pct`, `last_synced_at` | `ig_analytics.py` |
| **Analytics (Threads)** | Metrik Per Konten Threads | `A:N` | `threads_post_id` (upsert key), `post_id`, `episode_ref`, `media_type`, `topic_tag`, `views`, `likes`, `replies`, `reposts`, `quotes`, `engagement_rate_pct`, `last_synced_at` | `threads_analytics.py` |
| **Daily Snapshot** | `ig_account_daily` | `A:G` | `date_wib` (upsert key), `followers_count`, `follower_delta`, `media_count`, `daily_reach`, `daily_views`, `last_synced_at` | `ig_analytics.py` |
| **Weekly Summary** | `weekly_insights_summary` | `A:N` | `summary_key` (`week\|dimension\|label`), `OVERALL`/`BOOK`/`FORMAT`, `avg_ig_reach`, `avg_save_rate_pct`, `avg_share_rate_pct`, `avg_er_by_reach_pct`, `fb_total_reach`, `ai_recommendation` | `ig_analytics.py` |
| **Cross-Platform** | `cross_platform_summary` | `A:M` | `summary_key`, `record_type` (`WEEKLY_PLATFORM` / `EPISODE_COMPARISON`), `period_or_episode`, `platform`, `posts_count`, `total_views_or_reach`, `total_interactions`, `avg_er_pct`, `ig_er_pct`, `fb_er_pct`, `threads_er_pct`, `winning_platform_or_top_post`, `last_synced_at` | `ig_analytics.py` & `threads_analytics.py` |
| **Config & Backlog** | `Config` & `Book_Research_Backlog` | — | Konfigurasi editorial, jadwal, dan antrean riset buku (read-only bagi skrip publisher/analytics) | Editorial / Producer |

---

## Daftar GitHub Secrets & Variables

Konfigurasikan pada **Settings → Secrets and variables → Actions**.

### Repository Secrets

| Nama Secret | Wajib? | Fungsi & Scope |
| :--- | :--- | :--- |
| `IG_USER_ID` | Ya | ID akun Instagram Business tujuan publikasi & insights. |
| `META_ACCESS_TOKEN` | Ya | System User Access Token Meta (`instagram_basic`, `instagram_content_publish`, `instagram_manage_insights`, `pages_show_list`, `pages_read_engagement`, `pages_manage_posts`). |
| `GDRIVE_SERVICE_ACCOUNT_JSON` | Ya | JSON penuh (atau base64) Service Account Google Cloud dengan akses Editor ke Spreadsheet & folder Drive terkait. |
| `SPREADSHEET_ID` | Ya | ID Google Spreadsheet kontrol antrean & analytics. |
| `FB_PAGE_ID` | Opsional | ID Facebook Page target cross-post (jika kosong, otomatis memilih Page dari `/me/accounts`). |
| `THREADS_USER_ID` | Ya (Threads) | ID pengguna Official Threads API. |
| `THREADS_ACCESS_TOKEN` | Ya (Threads) | Long-lived token Threads (`threads_basic`, `threads_content_publish`, `threads_manage_replies`, `threads_manage_insights`). |
| `GH_SECRETS_TOKEN` | Opsional | Fine-grained PAT dengan izin *Secrets: Read and write* agar `threads_refresh_token.yml` memperbarui `THREADS_ACCESS_TOKEN` otomatis setiap bulan. |
| `STAGING_GITHUB_REPOSITORY` | Opsional | Repo publik terpisah (`<owner>/<repo>`) untuk staging `cdn-temp` jika repo utama bersifat Private. |
| `STAGING_GITHUB_TOKEN` | Opsional | PAT dengan *Contents: Read and write* ke repo staging publik (pasangan `STAGING_GITHUB_REPOSITORY`). |

### Repository Variables

| Nama Variable | Default | Fungsi |
| :--- | :--- | :--- |
| `ENABLE_FB_CROSSPOST` | `true` | Mengaktifkan atau mematikan auto-crosspost ke Facebook Page. |
| `FB_CROSSPOST_STORIES` | `true` | Mengaktifkan atau mematikan cross-post Story ke Facebook Page. |
| `THREADS_API_BASE` | `https://graph.threads.net/v1.0` | Base URL Official Threads Graph API (dapat diarahkan ke `https://graph.threads.com/v1.0` bila diperlukan). |

> **Catatan `cdn-temp`:** Workflow auto-publish menggunakan `GITHUB_TOKEN` bawaan (`permissions: contents: write`) untuk mengunggah aset sementara ke branch `cdn-temp`. Pada repo **Public**, URL `raw.githubusercontent.com` dapat diakses langsung oleh server Meta/Threads tanpa token tambahan.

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
Salin `.env.example` menjadi `.env` dan isi seluruh nilai konfigurasi di lokal (`.env` dan key `.json` otomatis diabaikan oleh `.gitignore`):
```powershell
Copy-Item .env.example .env
```

### 3. Verifikasi Koneksi & Izin API
```powershell
.venv\Scripts\python.exe -m scripts.verify_setup
```

### 4. Jalankan Dry-Run (Aman Tanpa Publish / Tanpa Mengubah Sheet)
```powershell
# Instagram + Facebook Page
.venv\Scripts\python.exe -m scripts.ig_autopost --dry-run --verbose
.venv\Scripts\python.exe -m scripts.ig_autopost --dry-run --ignore-schedule --verbose
.venv\Scripts\python.exe -m scripts.ig_analytics --dry-run --verbose

# Official Threads API
.venv\Scripts\python.exe -m scripts.threads_autopost --dry-run --verbose
.venv\Scripts\python.exe -m scripts.threads_autopost --dry-run --ignore-schedule --verbose
.venv\Scripts\python.exe -m scripts.threads_analytics --dry-run --verbose
.venv\Scripts\python.exe -m scripts.threads_refresh_token --dry-run
```

### 5. Jalankan Unit Tests
```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

---

## Apps Script Trigger & Monitoring Dashboard (Opsional)

Folder `apps_script/` menyediakan backend `Code.gs` dan UI `Dashboard.html` untuk dipasang pada **Extensions → Apps Script** di Google Spreadsheet kontrol:
- Memasang **4 Time-Driven Triggers** reliabel ke GitHub Actions (`ig_autopost.yml` & `threads_autopost.yml` tiap 30 menit, `ig_analytics.yml` & `threads_analytics.yml` tiap 6 jam).
- Menyediakan dashboard interaktif berisi KPI 3 platform, grafik tren harian/format/lintas-platform, preview pola grid 3-kolom, status antrean IG/FB/Threads, perbandingan `winning_platform` per episode, serta ringkasan evaluasi mingguan.
- Konfigurasi cukup disimpan di **Project Settings → Script Properties** (`GITHUB_PAT`, `GITHUB_OWNER`, `GITHUB_REPO`, dan opsional `GITHUB_BRANCH`).

---

## Kriteria Evaluasi Otomatis (Instagram)

| Status `evaluation_note` | Aturan Klasifikasi |
| :--- | :--- |
| `LOW_VIEWS_WAITING` | Story `< 24 jam` namun API mengembalikan error `#10` (`< 5 views`). |
| `COLLECTING_DATA` | Umur konten `< 24 jam` atau `reach < 100` (atau kosong). |
| `TOP_PERFORMER` | `save_rate_pct >= 5%` atau `share_rate_pct >= 2%`. |
| `SOLID` | `er_by_reach_pct >= 4%`. |
| `NEEDS_HOOK_IMPROVEMENT` | `reach > 100` dan `er_by_reach_pct < 2%`. |
| `AVERAGE` | Konten di luar kategori di atas dengan data memadai. |
| `STORY_EXPIRED` | Story sudah `>= 24 jam` sebelum sempat tercatat snapshot pertama. |
