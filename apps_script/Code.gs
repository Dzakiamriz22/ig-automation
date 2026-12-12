/**
 * Automation Trigger & Monitoring Dashboard Backend (Google Apps Script)
 *
 * Script Properties required (Project Settings -> Script Properties):
 * - GITHUB_PAT   : Fine-grained GitHub PAT with Actions (Read & Write)
 * - GITHUB_OWNER : GitHub username / organization owning the repo
 * - GITHUB_REPO  : Repository name (e.g. ig-automation)
 * - GITHUB_BRANCH: Optional branch name (defaults to 'main')
 */

const DEFAULT_BRANCH = 'main';
const TIMEZONE_WIB = 'Asia/Jakarta';

const TAB_NAMES = {
  QUEUE: 'ig_marjin_queue',
  IG_ANALYTICS: 'ig_marjin_analytics',
  FB_ANALYTICS: 'fb_marjin_analytics',
  ACCOUNT_DAILY: 'ig_account_daily',
  WEEKLY_SUMMARY: 'weekly_insights_summary',
};

function getGitHubConfig_() {
  const props = PropertiesService.getScriptProperties();
  const token = (props.getProperty('GITHUB_PAT') || '').trim();
  const owner = (props.getProperty('GITHUB_OWNER') || '').trim();
  const repo = (props.getProperty('GITHUB_REPO') || '').trim();
  const branch = (props.getProperty('GITHUB_BRANCH') || DEFAULT_BRANCH).trim() || DEFAULT_BRANCH;

  if (!token || !owner || !repo) {
    throw new Error(
      'Lengkapi Script Properties: GITHUB_PAT, GITHUB_OWNER, dan GITHUB_REPO di Project Settings.'
    );
  }
  return { token, owner, repo, branch };
}

function dispatchWorkflow_(workflowFile, dryRun) {
  const cfg = getGitHubConfig_();
  const url = `https://api.github.com/repos/${cfg.owner}/${cfg.repo}/actions/workflows/${workflowFile}/dispatches`;
  const resp = UrlFetchApp.fetch(url, {
    method: 'post',
    contentType: 'application/json',
    headers: {
      Authorization: `Bearer ${cfg.token}`,
      Accept: 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
    },
    payload: JSON.stringify({
      ref: cfg.branch,
      inputs: { dry_run: dryRun ? 'true' : 'false' },
    }),
    muteHttpExceptions: true,
  });

  const code = resp.getResponseCode();
  if (code !== 204) {
    throw new Error(`Gagal trigger ${workflowFile}: HTTP ${code} - ${resp.getContentText()}`);
  }
  Logger.log(`OK: ${workflowFile} triggered (dry_run=${dryRun}, HTTP ${code})`);
}

function triggerAutopost() {
  dispatchWorkflow_('ig_autopost.yml', false);
}

function triggerAnalytics() {
  dispatchWorkflow_('ig_analytics.yml', false);
}

function testDryRun() {
  dispatchWorkflow_('ig_autopost.yml', true);
  dispatchWorkflow_('ig_analytics.yml', true);
}

function setupTriggers() {
  ScriptApp.getProjectTriggers().forEach((t) => {
    const fn = t.getHandlerFunction();
    if (fn === 'triggerAutopost' || fn === 'triggerAnalytics') {
      ScriptApp.deleteTrigger(t);
    }
  });

  ScriptApp.newTrigger('triggerAutopost').timeBased().everyMinutes(30).create();
  ScriptApp.newTrigger('triggerAnalytics').timeBased().everyHours(6).create();
  Logger.log('Triggers terpasang: triggerAutopost (30m) & triggerAnalytics (6h).');
}

function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('⚡ Automation')
    .addItem('📊 Buka Monitoring Dashboard', 'openDashboardModal')
    .addSeparator()
    .addItem('🧪 Tes Dry-Run (Aman)', 'runDryRunFromMenu_')
    .addItem('🚀 Publish Sekarang (Live)', 'runAutopostFromMenu_')
    .addItem('📈 Tarik Analytics Sekarang', 'runAnalyticsFromMenu_')
    .addSeparator()
    .addItem('⏰ Pasang / Reset Trigger Otomatis', 'runSetupTriggersFromMenu_')
    .addToUi();
}

function openDashboardModal() {
  const html = HtmlService.createHtmlOutputFromFile('Dashboard')
    .setWidth(1240)
    .setHeight(780);
  SpreadsheetApp.getUi().showModalDialog(html, 'Monitoring & Analytics Dashboard');
}

function doGet() {
  return HtmlService.createHtmlOutputFromFile('Dashboard')
    .setTitle('Monitoring & Analytics Dashboard')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1')
    .setXFrameOptionsMode(HtmlService.XFrameOptionsMode.ALLOWALL);
}

function runDryRunFromMenu_() {
  testDryRun();
  SpreadsheetApp.getUi().alert('Dry-run Autopost & Analytics sudah dikirim ke GitHub Actions.');
}

function runAutopostFromMenu_() {
  triggerAutopost();
  SpreadsheetApp.getUi().alert('Autopost LIVE sudah dikirim ke GitHub Actions.');
}

function runAnalyticsFromMenu_() {
  triggerAnalytics();
  SpreadsheetApp.getUi().alert('Sync Analytics sudah dikirim ke GitHub Actions.');
}

function runSetupTriggersFromMenu_() {
  setupTriggers();
  SpreadsheetApp.getUi().alert('Trigger otomatis 30 menit & 6 jam berhasil dipasang.');
}

function serializeCell_(value) {
  if (value === null || value === undefined) {
    return '';
  }
  if (Object.prototype.toString.call(value) === '[object Date]') {
    return Utilities.formatDate(value, TIMEZONE_WIB, "yyyy-MM-dd'T'HH:mm:ss'+07:00'");
  }
  return value;
}

function toNumOrNull_(value) {
  if (value === '' || value === null || value === undefined || typeof value === 'boolean') {
    return null;
  }
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function readSheetObjects_(ss, sheetName) {
  const sheet = ss.getSheetByName(sheetName);
  if (!sheet) {
    return [];
  }
  const lastRow = sheet.getLastRow();
  const lastCol = sheet.getLastColumn();
  if (lastRow < 2 || lastCol < 1) {
    return [];
  }
  const values = sheet.getRange(1, 1, lastRow, lastCol).getValues();
  const headers = values[0].map((h) => String(h || '').trim());
  const rows = [];

  for (let r = 1; r < values.length; r++) {
    const rawRow = values[r];
    const hasContent = rawRow.some((cell) => cell !== '' && cell !== null && cell !== undefined);
    if (!hasContent) {
      continue;
    }
    const obj = { _rowNumber: r + 1 };
    for (let c = 0; c < headers.length; c++) {
      if (headers[c]) {
        obj[headers[c]] = serializeCell_(rawRow[c]);
      }
    }
    rows.push(obj);
  }
  return rows;
}

function meanOf_(rows, field) {
  const nums = rows.map((r) => toNumOrNull_(r[field])).filter((n) => n !== null);
  if (!nums.length) {
    return null;
  }
  const sum = nums.reduce((acc, v) => acc + v, 0);
  return Math.round((sum / nums.length) * 100) / 100;
}

function getDashboardData() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const queueRows = readSheetObjects_(ss, TAB_NAMES.QUEUE);
  const igAnalytics = readSheetObjects_(ss, TAB_NAMES.IG_ANALYTICS);
  const fbAnalytics = readSheetObjects_(ss, TAB_NAMES.FB_ANALYTICS);
  const accountDaily = readSheetObjects_(ss, TAB_NAMES.ACCOUNT_DAILY);
  const weeklySummary = readSheetObjects_(ss, TAB_NAMES.WEEKLY_SUMMARY);

  // Sort queue chronologically by publish_at
  queueRows.sort((a, b) => String(a.publish_at || '').localeCompare(String(b.publish_at || '')));

  const queueCounts = { total: queueRows.length, READY: 0, PUBLISHED: 0, ERROR: 0, PLANNED: 0 };
  let gridBlocked = false;
  let gridErrorEpisode = '';
  const feedTypes = { CAROUSEL: true, REELS: true, IMAGE: true };

  queueRows.forEach((row) => {
    const st = String(row.status || '').toUpperCase();
    if (Object.prototype.hasOwnProperty.call(queueCounts, st)) {
      queueCounts[st] += 1;
    }
    const mt = String(row.media_type || '').toUpperCase();
    if (st === 'ERROR' && feedTypes[mt] && !gridBlocked) {
      gridBlocked = true;
      gridErrorEpisode = String(row.episode_id || `Row ${row._rowNumber}`);
    }
  });

  // Sort accountDaily ascending by date_wib
  accountDaily.sort((a, b) => String(a.date_wib || '').localeCompare(String(b.date_wib || '')));
  const latestDaily = accountDaily.length ? accountDaily[accountDaily.length - 1] : null;

  // Compute FB total reach
  let fbTotalReach = 0;
  let fbHasReach = false;
  fbAnalytics.forEach((r) => {
    const reach = toNumOrNull_(r.reach);
    if (reach !== null) {
      fbTotalReach += reach;
      fbHasReach = true;
    }
  });

  // Active triggers summary
  const activeTriggers = ScriptApp.getProjectTriggers().map((t) => ({
    handler: t.getHandlerFunction(),
    eventType: String(t.getEventType()),
  }));

  // Format breakdown for Chart.js
  const formatStats = {};
  ['CAROUSEL', 'REELS', 'IMAGE', 'STORY'].forEach((fmt) => {
    const subset = igAnalytics.filter((r) => String(r.media_type || '').toUpperCase() === fmt);
    formatStats[fmt] = {
      count: subset.length,
      avgReach: meanOf_(subset, 'reach') || 0,
      avgSaveRate: meanOf_(subset, 'save_rate_pct') || 0,
      avgShareRate: meanOf_(subset, 'share_rate_pct') || 0,
      avgEr: meanOf_(subset, 'er_by_reach_pct') || 0,
    };
  });

  // Newest-first sorting for analytics tables
  igAnalytics.sort((a, b) => String(b.published_at || '').localeCompare(String(a.published_at || '')));
  fbAnalytics.sort((a, b) => String(b.published_at || '').localeCompare(String(a.published_at || '')));
  weeklySummary.sort((a, b) => String(b.week_wib || '').localeCompare(String(a.week_wib || '')));

  return {
    generatedAtWib: Utilities.formatDate(new Date(), TIMEZONE_WIB, 'yyyy-MM-dd HH:mm:ss') + ' WIB',
    kpis: {
      followers: latestDaily ? toNumOrNull_(latestDaily.followers_count) : null,
      followerDelta: latestDaily ? toNumOrNull_(latestDaily.follower_delta) : null,
      mediaCount: latestDaily ? toNumOrNull_(latestDaily.media_count) : null,
      queueCounts,
      gridBlocked,
      gridErrorEpisode,
      avgSaveRate: meanOf_(igAnalytics, 'save_rate_pct'),
      avgShareRate: meanOf_(igAnalytics, 'share_rate_pct'),
      avgEr: meanOf_(igAnalytics, 'er_by_reach_pct'),
      igSyncedCount: igAnalytics.length,
      fbTotalReach: fbHasReach ? Math.round(fbTotalReach) : null,
      fbSyncedCount: fbAnalytics.length,
    },
    activeTriggers,
    formatStats,
    accountDaily,
    queueRows,
    igAnalytics,
    fbAnalytics,
    weeklySummary,
  };
}

function runDashboardAction(action) {
  if (action === 'dry_run') {
    testDryRun();
    return { ok: true, message: 'Dry-run Autopost & Analytics berhasil dikirim ke GitHub Actions.' };
  }
  if (action === 'autopost_live') {
    triggerAutopost();
    return { ok: true, message: 'Trigger Autopost LIVE berhasil dikirim ke GitHub Actions.' };
  }
  if (action === 'analytics_live') {
    triggerAnalytics();
    return { ok: true, message: 'Trigger Sync Analytics berhasil dikirim ke GitHub Actions.' };
  }
  if (action === 'setup_triggers') {
    setupTriggers();
    return { ok: true, message: 'Trigger otomatis (30 menit & 6 jam) berhasil dipasang ulang.' };
  }
  throw new Error(`Aksi tidak dikenal: ${action}`);
}
