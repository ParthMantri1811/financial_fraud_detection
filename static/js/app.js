/**
 * app.js — Dashboard UI logic for SubsetGuard Fraud Intelligence Suite.
 * Handles forms, table renders, dynamic toggles, and SVG loop graphs.
 */

(function () {
  const $ = (id) => document.getElementById(id);

  const els = {
    healthBadge: $("health-badge"),
    batchSelect: $("batch-select"),
    csvFile: $("csv-file"),
    btnSeed: $("btn-seed"),
    btnDetect: $("btn-detect"),
    btnRefreshAlerts: $("btn-refresh-alerts"),
    detectForm: $("detect-form"),
    txTableBody: $("tx-table-body"),
    txCount: $("tx-count"),
    alertsContainer: $("alerts-container"),
    resultsSummary: $("results-summary"),
    toast: $("toast"),
    
    // Rules Toggles
    ruleStruct: $("rule-struct-enabled"),
    ruleCirc: $("rule-circ-enabled"),
    ruleFirst: $("rule-first-enabled"),
    ruleVeloc: $("rule-veloc-enabled"),
    ruleLate: $("rule-late-enabled"),
  };

  /** Set of transaction IDs highlighted across the main table */
  let highlightedIds = new Set();

  function showToast(message, type = "success") {
    els.toast.hidden = false;
    els.toast.textContent = message;
    els.toast.className = `toast ${type}`;
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => {
      els.toast.hidden = true;
    }, 4500);
  }

  function formatMoney(n) {
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: "USD",
    }).format(n);
  }

  function getSelectedBatchId() {
    const val = els.batchSelect.value;
    return val ? parseInt(val, 10) : null;
  }

  async function checkHealth() {
    try {
      await API.health();
      els.healthBadge.textContent = "API online";
      els.healthBadge.className = "badge badge-ok";
    } catch {
      els.healthBadge.textContent = "API offline";
      els.healthBadge.className = "badge badge-error";
    }
  }

  async function loadBatches(selectId = null) {
    const data = await API.batches();
    const current = selectId ?? getSelectedBatchId();

    els.batchSelect.innerHTML = '<option value="">— Select a batch —</option>';
    for (const batch of data.batches) {
      const opt = document.createElement("option");
      opt.value = batch.id;
      opt.textContent = `#${batch.id} — ${batch.filename} (${batch.transaction_count} txs)`;
      els.batchSelect.appendChild(opt);
    }

    if (current && data.batches.some((b) => b.id === current)) {
      els.batchSelect.value = String(current);
    }
  }

  function renderTransactions(transactions) {
    highlightedIds = new Set();

    if (!transactions.length) {
      els.txTableBody.innerHTML =
        '<tr><td colspan="6" class="empty">No transactions in this batch</td></tr>';
      els.txCount.textContent = "0 rows";
      els.txCount.className = "badge badge-muted";
      return;
    }

    els.txCount.textContent = `${transactions.length} transaction${transactions.length === 1 ? "" : "s"}`;
    els.txCount.className = "badge badge-info";

    els.txTableBody.innerHTML = transactions
      .map(
        (tx) => `
      <tr data-id="${tx.id}">
        <td>${tx.id}</td>
        <td class="amount-cell">${formatMoney(tx.amount)}</td>
        <td>${escapeHtml(tx.description || "—")}</td>
        <td>${escapeHtml(tx.transaction_date || "—")}</td>
        <td><span class="acc-badge">${escapeHtml(tx.account_id || "—")}</span></td>
        <td>${tx.counterparty_id ? `<span class="acc-badge">${escapeHtml(tx.counterparty_id)}</span>` : '<span class="text-muted">—</span>'}</td>
      </tr>`,
      )
      .join("");
  }

  function highlightTransactionIds(ids) {
    highlightedIds = new Set(ids);
    els.txTableBody.querySelectorAll("tr[data-id]").forEach((row) => {
      const id = parseInt(row.dataset.id, 10);
      row.classList.toggle("highlight", highlightedIds.has(id));
    });
  }

  function escapeHtml(str) {
    const div = document.createElement("div");
    div.textContent = str;
    return div.innerHTML;
  }

  /**
   * Generates a premium inline SVG visualization representing a circular transfer loop.
   * If there are exactly 2 nodes (A <-> B), draws curves to avoid line overlapping.
   */
  function generateLoopSVG(nodes, transactions) {
    // nodes is like ["ACC-1002", "ACC-1003", "ACC-1004", "ACC-1002"]
    const uniqueNodes = Array.from(new Set(nodes.slice(0, -1)));
    const N = uniqueNodes.length;
    const cx = 200, cy = 130, R = 85;

    const positions = {};
    uniqueNodes.forEach((node, k) => {
      const theta = (2 * Math.PI * k) / N - Math.PI / 2;
      positions[node] = {
        x: cx + R * Math.cos(theta),
        y: cy + R * Math.sin(theta),
      };
    });

    let svgContent = `
      <div class="svg-loop-container">
        <div class="svg-loop-container-title">Interactive Loop Visualizer</div>
        <svg viewBox="0 0 400 260" class="loop-svg">
          <defs>
            <marker id="arrow" viewBox="0 0 10 10" refX="21" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1.5 L 9 5 L 0 8.5 z" fill="#c084fc" />
            </marker>
          </defs>
    `;

    // Draw Edges (Transfers)
    for (let i = 0; i < nodes.length - 1; i++) {
      const u = nodes[i];
      const v = nodes[i + 1];
      const p1 = positions[u];
      const p2 = positions[v];

      if (p1 && p2) {
        const amt = transactions[i] ? formatMoney(transactions[i].amount) : "";
        let pathD = "";
        let lx = 0, ly = 0;

        if (N === 2) {
          // Arc curve for bi-directional 2-node cycles
          const dx = p2.x - p1.x;
          const dy = p2.y - p1.y;
          const mx = (p1.x + p2.x) / 2;
          const my = (p1.y + p2.y) / 2;
          // Normal vector offset
          const ox = -dy * 0.25;
          const oy = dx * 0.25;
          const ctrlX = mx + (i === 0 ? ox : -ox);
          const ctrlY = my + (i === 0 ? oy : -oy);

          pathD = `M ${p1.x} ${p1.y} Q ${ctrlX} ${ctrlY} ${p2.x} ${p2.y}`;
          // Label offset along the curve
          lx = mx + (i === 0 ? ox * 0.65 : -ox * 0.65);
          ly = my + (i === 0 ? oy * 0.65 : -oy * 0.65);
        } else {
          // Straight line for polygon structures
          pathD = `M ${p1.x} ${p1.y} L ${p2.x} ${p2.y}`;
          lx = (p1.x + p2.x) / 2;
          ly = (p1.y + p2.y) / 2;
        }

        svgContent += `
          <path d="${pathD}" class="edge-path" marker-end="url(#arrow)" />
          <g>
            <rect x="${lx - 32}" y="${ly - 9}" width="64" height="18" class="edge-text-bg" />
            <text x="${lx}" y="${ly + 4}" class="edge-text">${amt}</text>
          </g>
        `;
      }
    }

    // Draw Nodes
    uniqueNodes.forEach((node) => {
      const p = positions[node];
      svgContent += `
        <g>
          <circle cx="${p.x}" cy="${p.y}" r="22" class="node-circle node-circle-pulsing" />
          <text x="${p.x}" y="${p.y + 4}" class="node-text">${escapeHtml(node)}</text>
        </g>
      `;
    });

    svgContent += `
        </svg>
      </div>
    `;
    return svgContent;
  }

  function renderAlerts(alerts, summaryText) {
    els.resultsSummary.textContent = summaryText;

    if (!alerts.length) {
      els.alertsContainer.innerHTML =
        '<div class="empty-state">No suspicious alerts triggered for the current criteria config.</div>';
      return;
    }

    const allHighlight = new Set();
    const cards = alerts.map((alert, index) => {
      const txs = alert.transactions || [];
      txs.forEach((t) => allHighlight.add(t.id));

      const rows = txs
        .map(
          (tx) => `
        <tr>
          <td>${tx.id}</td>
          <td class="amount-cell">${formatMoney(tx.amount)}</td>
          <td>${escapeHtml(tx.description || "—")}</td>
          <td>${escapeHtml(tx.transaction_date || "—")}</td>
          <td><span class="acc-badge">${escapeHtml(tx.account_id || "—")}</span></td>
          <td>${tx.counterparty_id ? `<span class="acc-badge">${escapeHtml(tx.counterparty_id)}</span>` : '<span class="text-muted">—</span>'}</td>
        </tr>`,
        )
        .join("");

      // Format custom rule types labels
      let niceType = alert.fraud_type;
      if (alert.fraud_type === "structuring") niceType = "Structuring";
      if (alert.fraud_type === "circular") niceType = "Circular Loop";
      if (alert.fraud_type === "first_time_payment") niceType = "New Counterparty";
      if (alert.fraud_type === "velocity") niceType = "Rapid Velocity";
      if (alert.fraud_type === "late_night") niceType = "Late-Night Transfer";

      // Detect circular transfer loop path string and draw SVG
      let cycleSvgHtml = "";
      if (alert.fraud_type === "circular") {
        // extract node sequence from loop.
        // The description usually tells: Circular loop detected: A ➔ B ➔ C ➔ A
        const match = alert.description.match(/detected:\s+([A-Za-z0-9\-\s➔]+)\s+involving/);
        if (match && match[1]) {
          const sequence = match[1].split("➔").map(s => s.trim());
          if (sequence.length >= 2) {
            cycleSvgHtml = generateLoopSVG(sequence, txs);
          }
        }
      }

      return `
        <article class="alert-card alert-card-${alert.fraud_type}">
          <header>
            <h3>
              <span class="alert-rule-type alert-rule-type-${alert.fraud_type}">${niceType}</span>
              Alert #${index + 1}
            </h3>
            <div style="display: flex; gap: 1rem; align-items: center;">
              <span class="alert-meta">Amount: <strong>${formatMoney(alert.total)}</strong></span>
              <span class="alert-meta">${txs.length} transaction${txs.length === 1 ? "" : "s"}</span>
            </div>
          </header>
          <div class="alert-desc-text">${escapeHtml(alert.description)}</div>
          
          <div class="table-wrap" style="margin-bottom: 0.5rem;">
            <table>
              <thead>
                <tr>
                  <th>ID</th><th>Amount</th><th>Description</th><th>Date</th><th>Sender</th><th>Recipient</th>
                </tr>
              </thead>
              <tbody>${rows}</tbody>
            </table>
          </div>
          ${cycleSvgHtml}
        </article>`;
    });

    els.alertsContainer.innerHTML = cards.join("");
    highlightTransactionIds([...allHighlight]);
  }

  async function loadTransactionsForBatch(batchId) {
    const data = await API.transactions(batchId);
    renderTransactions(data.transactions);
  }

  async function onBatchChange() {
    const batchId = getSelectedBatchId();
    els.alertsContainer.innerHTML = '<div class="empty-state">No active scans have been performed yet.</div>';
    els.resultsSummary.textContent = "Configure rules and run analysis to view intelligence reports.";

    if (!batchId) {
      renderTransactions([]);
      return;
    }

    try {
      await loadTransactionsForBatch(batchId);
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function onSeed() {
    els.btnSeed.disabled = true;
    try {
      const data = await API.seed();
      showToast(data.message + ` (batch #${data.batch_id})`);
      await loadBatches(data.batch_id);
      els.batchSelect.value = String(data.batch_id);
      await loadTransactionsForBatch(data.batch_id);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      els.btnSeed.disabled = false;
    }
  }

  async function onFileSelected(event) {
    const file = event.target.files[0];
    if (!file) return;

    try {
      const data = await API.upload(file);
      showToast(data.message + ` (batch #${data.batch_id})`);
      await loadBatches(data.batch_id);
      els.batchSelect.value = String(data.batch_id);
      await loadTransactionsForBatch(data.batch_id);
    } catch (err) {
      showToast(err.message, "error");
    }

    event.target.value = "";
  }

  async function onDetect(event) {
    event.preventDefault();
    const batchId = getSelectedBatchId();
    if (!batchId) {
      showToast("Please select or load a batch first.", "error");
      return;
    }

    // Ensure at least one rule is checked
    if (!els.ruleStruct.checked && 
        !els.ruleCirc.checked && 
        !els.ruleFirst.checked && 
        !els.ruleVeloc.checked && 
        !els.ruleLate.checked) {
      showToast("Please enable at least one intelligence rule to scan.", "error");
      return;
    }

    els.btnDetect.disabled = true;
    const origText = els.btnDetect.innerHTML;
    els.btnDetect.innerHTML = '<span class="scan-icon">⚡</span> Conducting Scan…';

    try {
      const payload = {
        batch_id: batchId,
        rules: {
          structuring: {
            enabled: els.ruleStruct.checked,
            target: parseFloat($("target").value) || 50000.0,
            tolerance: parseFloat($("tolerance").value) || 0,
            min_subset_size: parseInt($("min-subset").value, 10) || 2,
            max_solutions: parseInt($("max-solutions").value, 10) || 10,
          },
          circular: {
            enabled: els.ruleCirc.checked,
            min_cycle_length: parseInt($("circ-min-len").value, 10) || 2,
            max_cycle_length: parseInt($("circ-max-len").value, 10) || 5,
          },
          first_time_payment: {
            enabled: els.ruleFirst.checked,
            threshold: parseFloat($("first-threshold").value) || 10000.0,
          },
          velocity: {
            enabled: els.ruleVeloc.checked,
            max_tx_count: parseInt($("veloc-count").value, 10) || 3,
            time_window_minutes: parseInt($("veloc-window").value, 10) || 60,
          },
          late_night: {
            enabled: els.ruleLate.checked,
            threshold: parseFloat($("late-threshold").value) || 5000.0,
            start_hour: parseInt($("late-start").value, 10) || 23,
            end_hour: parseInt($("late-end").value, 10) || 5,
          },
        },
      };

      const data = await API.detect(payload);
      const alerts = data.alerts || [];
      renderAlerts(
        alerts,
        data.message || `Found ${alerts.length} suspicious alert(s).`,
      );
      showToast(`Scan complete — Flagged ${alerts.length} suspicious anomaly(s)`);
    } catch (err) {
      showToast(err.message, "error");
    } finally {
      els.btnDetect.disabled = false;
      els.btnDetect.innerHTML = origText;
    }
  }

  async function onRefreshAlerts() {
    const batchId = getSelectedBatchId();
    if (!batchId) {
      showToast("Select a batch first", "error");
      return;
    }

    try {
      const data = await API.alerts(batchId);
      renderAlerts(
        data.alerts,
        `Retrieved ${data.count} alert(s) from historical database for batch #${batchId}.`,
      );
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function bindEvents() {
    els.batchSelect.addEventListener("change", onBatchChange);
    els.btnSeed.addEventListener("click", onSeed);
    els.csvFile.addEventListener("change", onFileSelected);
    els.detectForm.addEventListener("submit", onDetect);
    els.btnRefreshAlerts.addEventListener("click", onRefreshAlerts);
  }

  async function init() {
    bindEvents();
    await checkHealth();

    try {
      await loadBatches();
    } catch {
      /* API may be down on first paint */
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})();
