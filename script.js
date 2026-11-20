"use strict";

const $ = selector => document.querySelector(selector);
const CO_SENSOR = "PT08.S1(CO)";
const POLLUTANTS = ["CO", "NO2", "NOx", "Benzene"];
const ASSESSMENTS = "atmos-ngo-history";
const NOTES = "atmos-ngo-field-notes";

const escapeHTML = value => String(value ?? "").replace(/[&<>"']/g, character =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character]
);
const esc = escapeHTML;

let model = null;

async function api(url, payload) {
  const response = await fetch(url, payload === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });

  const data = await response.json();

  if (!response.ok) {
    throw new Error(typeof data.detail === "string"
      ? data.detail : "Check the entered values and try again.");
  }

  return data;
}

function records(key) {
  try {
    const data = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(data) ? data.filter(item => item && typeof item === "object") : [];
  } catch {
    return [];
  }
}

function saveRecord(key, item) {
  localStorage.setItem(key, JSON.stringify([item, ...records(key)].slice(0, 500)));
}

function download(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

// Show one dashboard at a time. Browser Back and Forward also work.
function showDashboard(moveFocus = false) {
  const sections = [...document.querySelectorAll("[data-dashboard]")];
  const requested = window.location.hash.slice(1);
  const active = sections.find(section => section.id === requested) || $("#overview");

  sections.forEach(section => { section.hidden = section !== active; });

  document.querySelectorAll("nav a").forEach(link => {
    const selected = link.getAttribute("href") === `#${active.id}`;
    link.classList.toggle("active", selected);
    if (selected) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });

  if (moveFocus) {
    const heading = active.querySelector("h1, h2");
    heading.setAttribute("tabindex", "-1");
    heading.focus({ preventScroll: true });
    window.scrollTo(0, 0);
  }
}

window.addEventListener("hashchange", () => showDashboard(true));

function pollutantCards(items) {
  return `<div class="grid">${items.map(item => `
    <article class="tile">
      <span>${esc(item.label)}</span>
      <strong>${item.value == null ? "No data" : `${esc(item.value)} ${esc(item.unit)}`}</strong>
      <small>${esc(item.time || (item.samples !== undefined
        ? `${item.samples} matching records · ${item.basis}` : ""))}</small>
    </article>`).join("")}</div>`;
}

async function loadSummary() {
  try {
    const data = await api("/monitoring/summary");

    $("#summary").innerHTML = `
      <p class="muted">${esc(data.first)} to ${esc(data.last)} · Source time</p>
      ${pollutantCards(data.pollutants)}
      <p><strong>Latest historical CO:</strong> ${esc(data.co_status)}.
        One-hour CO reference: ${esc(data.co_reference)} mg/m³.</p>`;

    $("#historical-alerts").innerHTML = `
      <p>${esc(data.co_above_count)} archived hourly CO observations above reference.</p>
      ${data.recent_high_co.map(item => `<div class="row">
        ${esc(item.time)} — <strong>${esc(item.value)} mg/m³</strong>
      </div>`).join("")}`;
  } catch (error) {
    $("#summary").textContent = error.message;
    $("#historical-alerts").textContent = error.message;
  }
}

function toggleMode() {
  const sensorMode = $("#mode").value === "sensor";
  $("#sensor-fields").hidden = !sensorMode;
  $("#sensor-fields").disabled = !sensorMode;
}

async function loadFeatures() {
  try {
    model = await api("/features");
    $("#model-status").textContent = `CO model: ${model.model_name}`;

    $("#sensor-inputs").innerHTML = model.sensor_inputs.map((name, i) => `
      <label>${esc(name)} ${name === CO_SENSOR ? "· required" : "· optional"}
        <input type="number" step="any" data-sensor="${i}"
          ${name === CO_SENSOR ? "required" : ""}
          ${name === "RH" ? 'min="0" max="100"' : name === "AH" ? 'min="0"' : ""}
          placeholder="${model.examples[name] === undefined
            ? "Enter reading" : `e.g. ${esc(model.examples[name])}`}">
      </label>`).join("");
  } catch {
    $("#model-status").textContent = "CO model unavailable";
    $("#mode").querySelector('[value="sensor"]').disabled = true;
    $("#mode").value = "profile";
  }
  toggleMode();
}

$("#mode").addEventListener("change", toggleMode);

function selectedTimestamp() {
  const value = $("#reading-timestamp").value;
  if (!value) return undefined;
  const [date, time] = value.split("T");
  return `${date.split("-").reverse().join("-")} ${time.slice(0, 5)}`;
}

$("#reading-timestamp").addEventListener("input", event => {
  $("#time-note").textContent = event.target.value
    ? "The selected date and time will be used."
    : "Current date and time will be used automatically.";
});

$("#use-current-time").addEventListener("click", () => {
  $("#reading-timestamp").value = "";
  $("#time-choice").open = false;
  $("#time-note").textContent = "Current date and time will be used automatically.";
  const first = $("#sensor-fields input[data-sensor]:enabled");
  (first || $("#run-assessment")).focus();
});

// Enter moves to the next sensor. Last sensor → Run assessment button.
$("#assessment-form").addEventListener("keydown", event => {
  const input = event.target;
  if (event.key !== "Enter" || event.isComposing || !input.matches("[data-sensor]")) return;

  event.preventDefault();
  if (event.repeat || !input.reportValidity()) return;

  const fields = [...event.currentTarget.querySelectorAll("input[data-sensor]:enabled")];
  const next = fields[fields.indexOf(input) + 1];
  (next || $("#run-assessment")).focus();
});

$("#assessment-form").addEventListener("submit", async event => {
  event.preventDefault();

  const button = $("#run-assessment");
  const result = $("#assessment-result");
  const errorBox = $("#assessment-error");
  errorBox.textContent = "";
  result.textContent = "Preparing assessment…";
  button.disabled = true;

  try {
    const timestamp = selectedTimestamp();

    if ($("#mode").value === "profile") {
      const data = await api("/monitoring/profile", { timestamp });
      result.innerHTML = `
        <h3>No-sensor historical profile</h3>
        <p>Selected time pattern: ${esc(data.timestamp)}.</p>
        ${pollutantCards(data.pollutants)}
        <p>These are historical medians, not readings or a forecast. ${esc(data.recommendation)}</p>`;
      return;
    }

    if (!model) throw new Error("The CO model is unavailable.");

    const features = {};
    for (const input of document.querySelectorAll("input[data-sensor]")) {
      if (input.value === "") continue;
      const number = Number(input.value);
      if (!Number.isFinite(number) || number === -200) {
        throw new Error("Enter valid numbers. Leave missing optional fields blank.");
      }
      features[model.sensor_inputs[Number(input.dataset.sensor)]] = number;
    }

    const data = await api("/predict", { features, timestamp });

    result.innerHTML = `
      <h3>Provisional same-hour CO estimate</h3>
      <strong class="reading">${esc(data.value)} ${esc(data.unit)}</strong>
      <span class="badge ${data.status === "Above reference" ? "warning" : ""}">${esc(data.status)}</span>
      <p>${esc(data.timestamp)} · ${esc(data.model)} · Reference: ${esc(data.reference_mg_m3)} mg/m³</p>
      <p><strong>NGO follow-up:</strong> ${esc(data.ngo_recommendation)}</p>
      ${data.missing_optional_inputs.length
        ? `<p class="muted">Imputed fields: ${data.missing_optional_inputs.map(esc).join(", ")}.</p>` : ""}
      <button id="assessment-pdf" type="button" class="secondary">Download assessment PDF</button>`;

    $("#assessment-pdf").onclick = async () => {
      try {
        const response = await fetch("/reports/assessment.pdf", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ features, timestamp: data.timestamp })
        });
        if (!response.ok) throw new Error("Could not generate the PDF.");
        download(await response.blob(), "atmos-co-assessment.pdf");
      } catch (error) {
        errorBox.textContent = error.message;
      }
    };

    try {
      saveRecord(ASSESSMENTS, { ...data, features });
      showSavedAlerts();
    } catch {
      errorBox.textContent = "Estimate ready, but browser storage is unavailable.";
    }
  } catch (error) {
    result.textContent = "No result for this request.";
    errorBox.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

function chart(data) {
  const values = data.points.map(point => point.value).filter(Number.isFinite);
  if (!values.length) return "<p>No values available in this time range.</p>";

  const top = Math.max(1, ...values) * 1.08;
  const x = i => 60 + 670 * i / Math.max(1, data.points.length - 1);
  const y = value => 190 - 165 * value / top;
  let path = "", dots = "", connected = false;

  data.points.forEach((point, i) => {
    if (!Number.isFinite(point.value)) {
      connected = false;
      return;
    }
    const px = x(i).toFixed(1);
    const py = y(point.value).toFixed(1);
    path += `${connected ? "L" : "M"}${px} ${py} `;
    dots += `<circle cx="${px}" cy="${py}" r="3">
      <title>${esc(point.time)}: ${esc(point.value)} ${esc(data.unit)}</title></circle>`;
    connected = true;
  });

  const grid = [0, top / 2, top].map(value =>
    `<line x1="60" x2="730" y1="${y(value)}" y2="${y(value)}"></line>
     <text x="54" y="${y(value) + 4}" text-anchor="end">${value.toFixed(1)}</text>`
  ).join("");

  const label = time => data.resolution === "daily"
    ? time.slice(0, 10) : time.slice(5, 16).replace("T", " ");

  return `<div class="scroll"><svg class="chart" viewBox="0 0 760 220"
    role="img" aria-label="${esc(data.pollutant)} chart in ${esc(data.unit)}">
    ${grid}<path d="${path.trim()}"></path>${dots}
    <text x="60" y="211">${esc(label(data.points[0].time))}</text>
    <text x="730" y="211" text-anchor="end">${esc(label(data.points.at(-1).time))}</text>
    </svg></div>
    <details><summary>View chart values</summary><div class="scroll"><table>
    <thead><tr><th>Source time</th><th>${esc(data.unit)}</th></tr></thead><tbody>
    ${data.points.map(point => `<tr><td>${esc(point.time.replace("T", " "))}</td>
      <td>${point.value == null ? "No data" : esc(point.value)}</td></tr>`).join("")}
    </tbody></table></div></details>`;
}

async function loadTrend(event) {
  if (event) event.preventDefault();
  const query = new URLSearchParams({
    pollutant: $("#trend-pollutant").value,
    resolution: $("#resolution").value
  });
  if ($("#trend-day").value) query.set("day", $("#trend-day").value);

  try {
    const data = await api(`/monitoring/trends?${query}`);
    $("#trend-result").innerHTML =
      `<h3>${esc(data.pollutant)} · ${esc(data.unit)}</h3>${chart(data)}`;
  } catch (error) {
    $("#trend-result").textContent = error.message;
  }
}

async function loadForecast(event) {
  if (event) event.preventDefault();
  const query = new URLSearchParams({ pollutant: $("#forecast-pollutant").value });

  try {
    const data = await api(`/monitoring/forecast?${query}`);
    $("#forecast-result").innerHTML = `
      <p><strong>Archived cutoff:</strong> ${esc(data.cutoff)}.
      <strong>Backtest MAE:</strong> ${data.backtest_mae == null
        ? "Unavailable" : `${esc(data.backtest_mae)} ${esc(data.unit)}`}
      (${esc(data.backtest_scored)} scored hours).</p>
      <p class="muted">${esc(data.method)}</p>${chart(data)}`;
  } catch (error) {
    $("#forecast-result").textContent = error.message;
  }
}

function showSavedAlerts() {
  const flagged = records(ASSESSMENTS).filter(item => item.status === "Above reference");

  $("#saved-alerts").innerHTML = flagged.length
    ? flagged.slice(0, 12).map(item => `<div class="row">
        <strong>${esc(item.value)} mg/m³</strong> · ${esc(item.timestamp || item.date)}
        <br>${esc(item.ngo_recommendation || "Verify with a reference CO measurement.")}
      </div>`).join("")
    : "<p>No above-reference estimates saved in this browser.</p>";
}

function showNotes() {
  const saved = records(NOTES);
  $("#notes-list").innerHTML = saved.length
    ? saved.map(item => `<div class="row"><strong>${esc(item.area)}</strong>
      · ${esc(item.status)}<br>${esc(item.action)}</div>`).join("")
    : "<p>No field notes saved.</p>";
}

$("#notes-form").addEventListener("submit", event => {
  event.preventDefault();

  const area = $("#note-area").value.trim();
  const action = $("#note-action").value.trim();
  if (!area || !action) return;

  try {
    saveRecord(NOTES, { area, action, status: $("#note-status").value });
    event.currentTarget.reset();
    showNotes();
  } catch {
    $("#notes-list").textContent = "Browser storage is unavailable.";
  }
});

$("#export-assessments").addEventListener("click", () => {
  const quote = value => {
    let text = String(value ?? "");
    if (/^\s*[=+\-@]/.test(text)) text = "'" + text;
    return `"${text.replace(/"/g, '""')}"`;
  };

  const rows = [
    ["Timestamp", "CO estimate (mg/m³)", "Model", "Status", "NGO follow-up"],
    ...records(ASSESSMENTS).map(item => [
      item.timestamp || item.date, item.value, item.model, item.status, item.ngo_recommendation
    ])
  ];

  const csv = rows.map(row => row.map(quote).join(",")).join("\r\n");
  download(new Blob([csv], { type: "text/csv;charset=utf-8" }), "atmos-assessments.csv");
});

async function loadMetrics() {
  try {
    const data = await api("/metrics");
    const number = value => value == null ? "—" : Number(value).toFixed(3);

    $("#model-metrics").innerHTML = `
      <p>${esc(data.evaluation_note || data.message || "")}</p>
      <div class="scroll"><table><thead><tr>
        <th>Model</th><th>Validation MAE</th><th>Test MAE</th><th>Test RMSE</th><th>Test R²</th>
      </tr></thead><tbody>
      ${(data.models || []).map(row => `<tr>
        <td>${esc(row.name)}${row.name === data.selected ? " · selected" : ""}</td>
        <td>${number(row.validation_mae)}</td><td>${number(row.mae)}</td>
        <td>${number(row.rmse)}</td><td>${number(row.r2)}</td>
      </tr>`).join("")}</tbody></table></div>`;
  } catch (error) {
    $("#model-metrics").textContent = error.message;
  }
}

for (const selector of ["#trend-pollutant", "#forecast-pollutant"]) {
  $(selector).innerHTML = POLLUTANTS.map(name => `<option>${name}</option>`).join("");
}

$("#trend-form").addEventListener("submit", loadTrend);
$("#forecast-form").addEventListener("submit", loadForecast);

showDashboard();
showSavedAlerts();
showNotes();
loadSummary();
loadFeatures();
loadTrend();
loadForecast();
loadMetrics();