/**
 * Record Sniper - private web app backed by this Google Sheet.
 * Setup steps: see SETUP.md. Run setup() once, then Deploy > New deployment > Web app.
 */
var WANT_COLS = ['artist', 'title', 'tier', 'status', 'max_price', 'best_price', 'vg_value', 'best_url', 'checked_at',
                 'min_condition', 'discogs_id', 'fair_value', 'must_include', 'exclude', 'notes'];
var DEAL_COLS = ['found_at', 'kind', 'tier', 'artist', 'title', 'total', 'source', 'url', 'local', 'why'];

function setup() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  [['Wantlist', WANT_COLS], ['Deals', DEAL_COLS]].forEach(function (t) {
    var sh = ss.getSheetByName(t[0]) || ss.insertSheet(t[0]);
    if (sh.getLastRow() === 0) sh.appendRow(t[1]);
    sh.setFrozenRows(1);
  });
  // Keep names as text, so "4:44" or "2" are not turned into times or numbers.
  ss.getSheetByName('Wantlist').getRange('A:B').setNumberFormat('@');
  ss.getSheetByName('Deals').getRange('D:E').setNumberFormat('@');
  var props = PropertiesService.getScriptProperties();
  if (!props.getProperty('KEY')) props.setProperty('KEY', Utilities.getUuid().replace(/-/g, ''));
  showLink();
}

/** Run this to see your private link again (View > Logs / Execution log). */
function showLink() {
  var url = ScriptApp.getService().getUrl();
  var key = PropertiesService.getScriptProperties().getProperty('KEY');
  Logger.log('Your key: ' + key);
  Logger.log(url ? 'Your private link: ' + url + '?key=' + key
                 : 'Now deploy it: Deploy > New deployment > Web app. Then run showLink.');
}

function checkKey_(key) {
  var real = PropertiesService.getScriptProperties().getProperty('KEY');
  if (!real || key !== real) throw new Error('Not authorized');
}

function json_(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}

function doGet(e) {
  var p = (e && e.parameter) || {};
  try { checkKey_(p.key); } catch (err) { return ContentService.createTextOutput('Not authorized'); }
  if (p.api === 'wantlist') {
    var wants = readRows_('Wantlist', WANT_COLS).filter(function (w) { return w.artist && w.status !== 'owned'; });
    return json_({ ok: true, wants: wants });
  }
  var t = HtmlService.createTemplateFromFile('Index');
  t.key = p.key;
  return t.evaluate().setTitle('Record Sniper').addMetaTag('viewport', 'width=device-width, initial-scale=1');
}

/** The scan job posts prices and deals here. */
function doPost(e) {
  try {
    checkKey_(e.parameter.key);
    var body = JSON.parse(e.postData.contents);
    withLock_(function () {
      savePrices_(body.prices || []);
      addDeals_(body.deals || []);
    });
    return json_({ ok: true });
  } catch (err) {
    return json_({ ok: false, error: String(err.message || err) });
  }
}

// ---- called from the page ------------------------------------------------

function getData(key) {
  checkKey_(key);
  return { wants: readRows_('Wantlist', WANT_COLS), deals: readRows_('Deals', DEAL_COLS).reverse().slice(0, 200) };
}

/** Add an album, or change tier / max price / status of an existing one. Only the fields sent are changed. */
function saveWant(key, want) {
  checkKey_(key);
  var artist = String(want.artist || '').trim(), title = String(want.title || '').trim();
  if (!artist || !title) throw new Error('Artist and album are both needed');
  withLock_(function () {
    var sh = sheet_('Wantlist'), index = rowIndex_(sh), id = id_(artist, title);
    var row = index.rows[id];
    if (!row) {
      row = sh.getLastRow() + 1;
      sh.getRange(row, 1, 1, 2).setNumberFormat('@').setValues([[safe_(artist), safe_(title)]]);
      set_(sh, index.cols, row, 'status', 'want');
    }
    ['tier', 'status', 'max_price', 'notes'].forEach(function (f) {
      if (want[f] !== undefined) set_(sh, index.cols, row, f, want[f]);
    });
  });
  return true;
}

/** Paste the wantlist CSV (artist,title,...,notes). Existing albums are left as they are. */
function importCsv(key, text) {
  checkKey_(key);
  var data = Utilities.parseCsv(String(text).replace(/^\uFEFF/, ''));
  var head = data.shift().map(function (h) { return h.trim().toLowerCase(); });
  if (head.indexOf('artist') < 0 || head.indexOf('title') < 0) throw new Error('The first line must include artist,title');
  var added = 0;
  withLock_(function () {
    var sh = sheet_('Wantlist'), index = rowIndex_(sh), out = [];
    data.forEach(function (line) {
      var w = {};
      head.forEach(function (h, i) { w[h] = (line[i] || '').trim(); });
      if (!w.artist || !w.title || index.rows[id_(w.artist, w.title)]) return;
      index.rows[id_(w.artist, w.title)] = true;
      var tier = w.tier || ((w.notes || '').match(/Tier (\d)/) || [])[1] || '';
      w.tier = tier; w.status = w.status || 'want';
      out.push(index.header.map(function (c) { return safe_(w[c] === undefined ? '' : w[c]); }));
    });
    if (out.length) {
      var first = sh.getLastRow() + 1;
      sh.getRange(first, 1, out.length, 2).setNumberFormat('@');
      sh.getRange(first, 1, out.length, index.header.length).setValues(out);
    }
    added = out.length;
  });
  return added;
}

// ---- helpers -------------------------------------------------------------

function sheet_(name) {
  var sh = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(name);
  if (!sh) throw new Error('Run setup() first');
  return sh;
}

function withLock_(fn) {
  var lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try { return fn(); } finally { lock.releaseLock(); }
}

function id_(artist, title) {
  return String(artist).trim().toLowerCase() + '|' + String(title).trim().toLowerCase();
}

/** Stop a value being run as a spreadsheet formula. */
function safe_(v) {
  return (typeof v === 'string' && /^[=+@]/.test(v)) ? "'" + v : v;
}

function readRows_(name, cols) {
  var values = sheet_(name).getDataRange().getValues();
  var head = values.shift();
  return values.map(function (r) {
    var o = {};
    cols.forEach(function (c) {
      var v = r[head.indexOf(c)];
      o[c] = (v === undefined || v === null) ? '' : (v instanceof Date ? v.toISOString() : String(v));
    });
    return o;
  });
}

function rowIndex_(sh) {
  var values = sh.getDataRange().getValues();
  var header = values.shift();
  var cols = {}, rows = {};
  header.forEach(function (h, i) { cols[h] = i + 1; });
  values.forEach(function (r, i) {
    if (r[cols.artist - 1] !== '') rows[id_(r[cols.artist - 1], r[cols.title - 1])] = i + 2;
  });
  return { header: header, cols: cols, rows: rows };
}

function set_(sh, cols, row, field, value) {
  if (cols[field]) sh.getRange(row, cols[field]).setValue(safe_(value));
}

function savePrices_(prices) {
  var sh = sheet_('Wantlist'), index = rowIndex_(sh);
  prices.forEach(function (p) {
    var row = index.rows[id_(p.artist, p.title)];
    if (!row) return;
    ['best_price', 'vg_value', 'best_url', 'checked_at'].forEach(function (f) {
      set_(sh, index.cols, row, f, p[f] === null || p[f] === undefined ? '' : p[f]);
    });
  });
}

function addDeals_(deals) {
  if (!deals.length) return;
  var sh = sheet_('Deals');
  var rows = deals.map(function (d) {
    return DEAL_COLS.map(function (c) { return safe_(d[c] === null || d[c] === undefined ? '' : d[c]); });
  });
  sh.getRange(sh.getLastRow() + 1, 1, rows.length, DEAL_COLS.length).setValues(rows);
}
