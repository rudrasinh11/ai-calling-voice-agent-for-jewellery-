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

/**
 * POST endpoint: appends post-call logs into `Call_Logs` or updates daily rates.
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
    var action = String(body.action || "log_call");

    if (action === "log_call") {
      var logSheet = ss.getSheetByName(SHEET_CALL_LOGS) || ss.insertSheet(SHEET_CALL_LOGS);
      if (logSheet.getLastRow() === 0) {
        logSheet.appendRow([
          "Timestamp",
          "Call_ID",
          "Caller_Phone",
          "Language",
          "Customer_Name",
          "Inquired_Specs",
          "Quoted_Price_INR",
          "Action_Taken",
          "Duration_Sec",
          "Transcript_URL",
          "Transcript_Summary"
        ]);
      }

      logSheet.appendRow([
        new Date().toISOString(),
        body.call_id || "",
        body.caller_phone || "",
        body.language || "unknown",
        body.customer_name || "",
        typeof body.inquired_specs === "string"
          ? body.inquired_specs
          : JSON.stringify(body.inquired_specs || {}),
        body.quoted_price_inr || "",
        body.call_action || "completed",
        body.duration_seconds || "",
        body.transcript_url || "",
        body.transcript_text || body.summary || ""
      ]);

      return jsonResponse_({ status: "ok", action: "logged", sheet: SHEET_CALL_LOGS });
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
      "Timestamp", "Call_ID", "Caller_Phone", "Language", "Customer_Name",
      "Inquired_Specs", "Quoted_Price_INR", "Action_Taken", "Duration_Sec",
      "Transcript_URL", "Transcript_Summary"
    ]);
  }

  Logger.log("Setup complete! Your API_KEY is: " + apiKey);
}
