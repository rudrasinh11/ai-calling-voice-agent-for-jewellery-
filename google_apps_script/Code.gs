/**
 * Shashvat Jewels — Google Sheets Live Pricing & Call Logs Web App Bridge
 * =========================================================================
 * Setup Instructions:
 * 1. Open your Google Sheet -> Extensions -> Apps Script.
 * 2. Delete existing code in Code.gs and paste this entire file.
 * 3. Run `setupDefaultTabsAndKey()` once from the toolbar to create
 *    `Today_Rates`, `Diamond_Inventory`, and `Call_Logs` tabs + generate API_KEY.
 *    (Check Execution Log for your generated API key, or set `API_KEY` in
 *    Project Settings -> Script Properties.)
 * 4. Click Deploy -> New deployment -> Select type: Web app
 *    - Execute as: Me
 *    - Who has access: Anyone
 * 5. Copy the Web App URL into `.env` as `GOOGLE_APPS_SCRIPT_URL` and the
 *    key as `GOOGLE_SHEETS_API_KEY`.
 */

var SHEET_RATES = "Today_Rates";
var SHEET_DIAMONDS = "Diamond_Inventory";
var SHEET_CALL_LOGS = "Call_Logs";

function getConfiguredApiKey_() {
  var props = PropertiesService.getScriptProperties();
  var key = props.getProperty("API_KEY");
  if (!key) {
    throw new Error("API_KEY Script Property is not configured. Run setupDefaultTabsAndKey() first.");
  }
  return key;
}

function isAuthorized_(providedKey) {
  if (!providedKey) return false;
  var expected = getConfiguredApiKey_();
  return String(providedKey).trim() === String(expected).trim();
}

function jsonResponse_(payload) {
  return ContentService
    .createTextOutput(JSON.stringify(payload))
    .setMimeType(ContentService.MimeType.JSON);
}

function sheetToObjects_(sheet) {
  if (!sheet) return [];
  var values = sheet.getDataRange().getValues();
  if (!values || values.length < 2) return [];

  var headers = values[0].map(function (h) {
    return String(h || "").trim().toLowerCase().replace(/\s+/g, "_");
  });

  var rows = [];
  for (var r = 1; r < values.length; r++) {
    var row = values[r];
    var isEmpty = row.every(function (cell) {
      return cell === "" || cell === null || cell === undefined;
    });
    if (isEmpty) continue;

    var obj = {};
    for (var c = 0; c < headers.length; c++) {
      var key = headers[c] || ("col_" + c);
      obj[key] = row[c];
    }
    rows.push(obj);
  }
  return rows;
}

/**
 * GET endpoint: exposes Today_Rates and Diamond_Inventory.
 * Example: GET <WEB_APP_URL>?key=<API_KEY>
 * Optional: &tab=Today_Rates or &tab=Diamond_Inventory
 */
function doGet(e) {
  try {
    var params = (e && e.parameter) ? e.parameter : {};
    if (!isAuthorized_(params.key || params.api_key)) {
      return jsonResponse_({ status: "error", code: 401, message: "Invalid or missing API key" });
    }

    var ss = SpreadsheetApp.getActiveSpreadsheet();
    var requestedTab = params.tab ? String(params.tab).trim() : "";

    var ratesSheet = ss.getSheetByName(SHEET_RATES);
    var diamondsSheet = ss.getSheetByName(SHEET_DIAMONDS);

    if (requestedTab === SHEET_RATES) {
      return jsonResponse_({
        status: "ok",
        last_updated: new Date().toISOString(),
        today_rates: sheetToObjects_(ratesSheet)
      });
    }

    if (requestedTab === SHEET_DIAMONDS) {
      return jsonResponse_({
        status: "ok",
        last_updated: new Date().toISOString(),
        diamond_inventory: sheetToObjects_(diamondsSheet)
      });
    }

    return jsonResponse_({
      status: "ok",
      last_updated: new Date().toISOString(),
      timezone: ss.getSpreadsheetTimeZone(),
      today_rates: sheetToObjects_(ratesSheet),
      diamond_inventory: sheetToObjects_(diamondsSheet)
    });
  } catch (err) {
    return jsonResponse_({ status: "error", message: String(err) });
  }
}

function getOrCreateArchiveFolder_() {
  var folderName = "Shashvat_Call_Archive";
  var it = DriveApp.getFoldersByName(folderName);
  return it.hasNext() ? it.next() : DriveApp.createFolder(folderName);
}

function saveBase64ToDrive_(filename, mimeType, b64Data) {
  if (!b64Data) return "";
  var folder = getOrCreateArchiveFolder_();
  var existing = folder.getFilesByName(filename);
  while (existing.hasNext()) {
    existing.next().setTrashed(true);
  }
  var blob = Utilities.newBlob(Utilities.base64Decode(b64Data), mimeType, filename);
  var file = folder.createFile(blob);
  return file.getUrl();
}

function findRowBySessionId_(sheet, sessionId) {
  if (!sessionId || sheet.getLastRow() < 2) return -1;
  var vals = sheet.getRange(2, 2, sheet.getLastRow() - 1, 1).getValues();
  for (var i = 0; i < vals.length; i++) {
    if (String(vals[i][0]).trim() === String(sessionId).trim()) {
      return i + 2;
    }
  }
  return -1;
}

/**
 * POST endpoint: stores full client call records (Name, Phone, Short Address, Recording, PDF Transcript, Chat Log)
 * in `Call_Logs` and uploads MP3/PDF files into Google Drive folder `Shashvat_Call_Archive`.
 */
function doPost(e) {
  try {
    var params = (e && e.parameter) ? e.parameter : {};
    var rawBody = (e && e.postData && e.postData.contents) ? e.postData.contents : "{}";
    var body = JSON.parse(rawBody);

    var providedKey = body.api_key || params.key || params.api_key;
    if (!isAuthorized_(providedKey)) {
      return jsonResponse_({ status: "error", code: 401, message: "Invalid or missing API key" });
    }

    var ss = SpreadsheetApp.getActiveSpreadsheet();
    var action = String(body.action || "save_call_record");

    if (action === "save_call_record" || action === "log_call") {
      var logSheet = ss.getSheetByName(SHEET_CALL_LOGS) || ss.insertSheet(SHEET_CALL_LOGS);
      if (logSheet.getLastRow() === 0) {
        logSheet.appendRow([
          "Timestamp_IST",
          "Session_ID",
          "Client_Name",
          "Contact_Number",
          "Short_Address",
          "Requirement",
          "Preferred_Time",
          "Language",
          "Outcome",
          "Recording_Link",
          "Transcript_PDF_Link"
        ]);
      } else if (logSheet.getLastColumn() >= 12 && String(logSheet.getRange(1, 12).getValue()).trim() === "Full_Chat_Transcript") {
        // Remove legacy text transcript column from Google Sheet when PDF link is present
        logSheet.deleteColumn(12);
      }

      var sid = String(body.session_id || body.call_id || Utilities.getUuid().slice(0, 12));
      var recDriveUrl = body.recording_base64
        ? saveBase64ToDrive_(body.recording_filename || ("call_" + sid + ".mp3"), "audio/mpeg", body.recording_base64)
        : (body.recording_url || "");
      var pdfDriveUrl = body.transcript_pdf_base64
        ? saveBase64ToDrive_(body.transcript_pdf_filename || ("transcript_" + sid + ".pdf"), "application/pdf", body.transcript_pdf_base64)
        : (body.transcript_pdf_url || body.transcript_url || "");

      var rowValues = [
        body.timestamp_ist || new Date().toISOString(),
        sid,
        body.customer_name || "",
        body.caller_phone || "",
        body.short_address || "",
        body.requirement || (typeof body.inquired_specs === "string" ? body.inquired_specs : JSON.stringify(body.inquired_specs || "")),
        body.preferred_time || "",
        body.language || "en",
        body.call_action || "completed",
        recDriveUrl,
        pdfDriveUrl
      ];

      var existingRow = findRowBySessionId_(logSheet, sid);
      if (existingRow > 0) {
        logSheet.getRange(existingRow, 1, 1, rowValues.length).setValues([rowValues]);
      } else {
        logSheet.appendRow(rowValues);
      }

      return jsonResponse_({
        status: "ok",
        action: "saved",
        sheet: SHEET_CALL_LOGS,
        session_id: sid,
        recording_drive_url: recDriveUrl,
        pdf_drive_url: pdfDriveUrl
      });
    }

    if (action === "update_rates") {
      var ratesSheet = ss.getSheetByName(SHEET_RATES) || ss.insertSheet(SHEET_RATES);
      var metalKey = String(body.metal || "").trim();
      var newRate = Number(body.rate_per_gram_inr || body.rate_per_gram || 0);
      var stamp = String(body.last_updated || new Date().toISOString());
      if (!metalKey || !newRate) {
        return jsonResponse_({ status: "error", message: "metal and rate_per_gram_inr required" });
      }
      var rVals = ratesSheet.getDataRange().getValues();
      var updatedRow = -1;
      for (var ri = 1; ri < rVals.length; ri++) {
        if (String(rVals[ri][0]).trim() === metalKey) {
          ratesSheet.getRange(ri + 1, 3).setValue(newRate);
          ratesSheet.getRange(ri + 1, 6).setValue(stamp);
          updatedRow = ri + 1;
          break;
        }
      }
      if (updatedRow === -1) {
        ratesSheet.appendRow([metalKey, body.purity || metalKey, newRate, 10, 3, stamp]);
      }
      return jsonResponse_({ status: "ok", action: "rate_updated", metal: metalKey, rate_per_gram_inr: newRate });
    }

    return jsonResponse_({ status: "error", message: "Unsupported action: " + action });
  } catch (err) {
    return jsonResponse_({ status: "error", message: String(err) });
  }
}

/**
 * Run once inside Apps Script Editor to bootstrap tabs, sample data, and API key.
 */
function setupDefaultTabsAndKey() {
  var props = PropertiesService.getScriptProperties();
  var apiKey = props.getProperty("API_KEY");
  if (!apiKey) {
    apiKey = "shashvat_" + Utilities.getUuid().replace(/-/g, "").slice(0, 24);
    props.setProperty("API_KEY", apiKey);
  }

  var ss = SpreadsheetApp.getActiveSpreadsheet();

  var ratesSheet = ss.getSheetByName(SHEET_RATES) || ss.insertSheet(SHEET_RATES);
  if (ratesSheet.getLastRow() === 0) {
    ratesSheet.appendRow(["metal", "purity", "rate_per_gram_inr", "making_charges_percent", "gst_percent", "last_updated"]);
    ratesSheet.appendRow(["gold_24k", "24K (999)", 7850, 0, 3, "Today 10:00 AM"]);
    ratesSheet.appendRow(["gold_22k", "22K (916)", 7200, 10, 3, "Today 10:00 AM"]);
    ratesSheet.appendRow(["gold_18k", "18K (750)", 5890, 12, 3, "Today 10:00 AM"]);
    ratesSheet.appendRow(["silver_999", "999 Fine Silver", 95, 8, 3, "Today 10:00 AM"]);
  }

  var diamondSheet = ss.getSheetByName(SHEET_DIAMONDS) || ss.insertSheet(SHEET_DIAMONDS);
  if (diamondSheet.getLastRow() === 0) {
    diamondSheet.appendRow([
      "sku", "category", "shape", "carat", "color", "clarity", "cut",
      "certification", "price_inr", "price_per_carat_inr", "in_stock", "notes", "last_updated"
    ]);
    diamondSheet.appendRow(["SHV-SOL-050-EF-VVS1", "solitaire", "round", 0.50, "E", "VVS1", "Excellent", "GIA", 145000, 290000, "TRUE", "Certified natural solitaire. Excluding 3% GST and making charges.", "Today 10:00 AM"]);
    diamondSheet.appendRow(["SHV-SOL-100-F-VVS1", "solitaire", "round", 1.00, "F", "VVS1", "Excellent", "GIA", 485000, 485000, "TRUE", "Certified natural solitaire. Excluding 3% GST and making charges.", "Today 10:00 AM"]);
    diamondSheet.appendRow(["SHV-SOL-100-E-IF", "solitaire", "round", 1.00, "E", "IF", "Ideal", "GIA", 640000, 640000, "TRUE", "Certified natural solitaire. Excluding 3% GST and making charges.", "Today 10:00 AM"]);
    diamondSheet.appendRow(["SHV-SOL-100-G-VS1", "solitaire", "oval", 1.00, "G", "VS1", "Excellent", "IGI", 345000, 345000, "TRUE", "Certified natural oval solitaire. Excluding 3% GST and making charges.", "Today 10:00 AM"]);
    diamondSheet.appendRow(["SHV-RING-075-F-VS1", "ring", "round", 0.75, "F", "VS1", "Excellent", "IGI", 235000, 313333, "TRUE", "18K gold solitaire ring mount. Excluding 3% GST and making charges.", "Today 10:00 AM"]);
    diamondSheet.appendRow(["SHV-NCK-300-EF-VVS", "necklace", "round", 3.00, "E-F", "VVS", "Excellent", "IGI", 385000, 128333, "TRUE", "Bridal diamond necklace set in 18K gold. Excluding 3% GST and making charges.", "Today 10:00 AM"]);
    diamondSheet.appendRow(["SHV-LSE-200-GH-VS", "loose_diamond", "pear", 2.00, "G", "VS2", "Very Good", "GIA", 720000, 360000, "TRUE", "Loose parcel/stone pricing indicative; confirm before billing.", "Today 10:00 AM"]);
  }

  var logSheet = ss.getSheetByName(SHEET_CALL_LOGS) || ss.insertSheet(SHEET_CALL_LOGS);
  if (logSheet.getLastRow() === 0) {
    logSheet.appendRow([
      "Timestamp_IST", "Session_ID", "Client_Name", "Contact_Number", "Short_Address",
      "Requirement", "Preferred_Time", "Language", "Outcome",
      "Recording_Link", "Transcript_PDF_Link"
    ]);
  }

  Logger.log("Setup complete! Your API_KEY is: " + apiKey);
}
