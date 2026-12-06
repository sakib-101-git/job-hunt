/**
 * The Google Sheet end of `jobhunt apply sync` (docs/RUNBOOK.md, "Applications").
 *
 * Paste into the sheet's Extensions > Apps Script, set the script property
 * TRACKER_SECRET to the same value as APPLY_TRACKER_SECRET, and deploy as a
 * web app (execute as: me; who has access: anyone). Put the web app URL in
 * APPLY_TRACKER_URL.
 *
 * Each POST carries {secret, columns, rows}. Rows are upserted into the
 * "Applications" sheet by the value in the first column (id); only the given
 * columns are written, so columns you add to the right are kept.
 */
const SHEET_NAME = 'Applications';

function doPost(e) {
  const lock = LockService.getScriptLock();
  lock.waitLock(30000);
  try {
    const body = JSON.parse(e.postData.contents);
    const secret = PropertiesService.getScriptProperties().getProperty('TRACKER_SECRET');
    if (!secret || body.secret !== secret) {
      return answer({ ok: false, error: 'bad secret' });
    }
    const columns = body.columns;
    const rows = body.rows || [];
    const book = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = book.getSheetByName(SHEET_NAME) || book.insertSheet(SHEET_NAME);
    const header = sheet.getRange(1, 1, 1, columns.length);
    header.setValues([columns]).setFontWeight('bold');
    sheet.setFrozenRows(1);
    const last = sheet.getLastRow();
    const ids = last > 1 ? sheet.getRange(2, 1, last - 1, 1).getValues().map((r) => String(r[0])) : [];
    let next = last + 1;
    rows.forEach((row) => {
      let index = ids.indexOf(String(row[0]));
      let target;
      if (index === -1) {
        target = next++;
        ids.push(String(row[0]));
      } else {
        target = index + 2;
      }
      sheet.getRange(target, 1, 1, columns.length).setValues([row.map((v) => (v === null ? '' : v))]);
    });
    return answer({ ok: true, updated: rows.length });
  } catch (err) {
    return answer({ ok: false, error: String(err) });
  } finally {
    lock.releaseLock();
  }
}

function answer(value) {
  return ContentService.createTextOutput(JSON.stringify(value)).setMimeType(
    ContentService.MimeType.JSON,
  );
}
