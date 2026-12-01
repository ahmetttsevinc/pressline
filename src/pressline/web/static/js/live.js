/*
 * Live dashboard: keeps the charts and live figures current from the
 * WebSocket feed /ws/live?machine=<code>.
 *
 * - Reconnects with exponential backoff plus jitter (1 s doubling to 30 s).
 * - Any message, heartbeats included, proves the connection is alive; with
 *   no message for LIVENESS_MS the socket is closed and re-opened.
 * - KPI tiles and the open alarm list are server-rendered fragments: a
 *   message carrying new alarms makes HTMX reload both at once, otherwise
 *   the KPI tiles are reloaded at most every KPI_INTERVAL_MS.
 * - Charts keep at most config.maxPoints points; updates are not animated.
 * - A message for another batch than the one rendered reloads the page, so
 *   spec limits and batch figures always belong to the running batch.
 */
(function () {
  "use strict";

  var configElement = document.getElementById("live-config");
  if (!configElement || typeof window.Chart === "undefined" || !window.PressLineCharts) {
    return;
  }
  var config = JSON.parse(configElement.textContent);
  var charts = window.PressLineCharts;
  var theme = charts.theme;

  var BACKOFF_START_MS = 1000;
  var BACKOFF_MAX_MS = 30000;
  var LIVENESS_MS = 45000;
  var STALL_MS = 15000;
  var KPI_INTERVAL_MS = 5000;
  var ALARM_REFRESH_GAP_MS = 1000;

  var socket = null;
  var attempts = 0;
  var stopped = false;
  var reconnectTimer = null;
  var livenessTimer = null;
  var stallTimer = null;
  var lastKpiRefresh = 0;
  var lastAlarmRefresh = 0;
  var pendingAlarmRefresh = null;
  var hadConnection = false;

  var elements = {
    connection: document.getElementById("connection-status"),
    connectionLabel: document.getElementById("connection-label"),
    lastUpdate: document.getElementById("last-update"),
    rpm: document.getElementById("machine-rpm"),
    revolution: document.getElementById("live-revolution"),
    machineState: document.getElementById("machine-state"),
    meanWeight: document.getElementById("live-mean-weight"),
    deviating: document.getElementById("deviating-stations"),
  };

  var dateFormat = new Intl.DateTimeFormat("sv-SE", {
    timeZone: config.timezone,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
  var zoneFormat = new Intl.DateTimeFormat("en-GB", { timeZone: config.timezone, timeZoneName: "short" });
  var clockFormat = new Intl.DateTimeFormat("en-GB", {
    timeZone: config.timezone,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });

  function clockLabel(iso) {
    var date = new Date(iso);
    return isNaN(date.getTime()) ? "" : clockFormat.format(date);
  }

  function zoneName(date) {
    var part = zoneFormat.formatToParts(date).filter(function (p) { return p.type === "timeZoneName"; })[0];
    return part ? part.value : "";
  }

  // ---- charts -------------------------------------------------------------

  var stationLabels = [];
  for (var station = 1; station <= config.stationCount; station += 1) {
    stationLabels.push(String(station));
  }

  function mean(values) {
    var finiteValues = values.filter(charts.finite);
    if (!finiteValues.length) {
      return null;
    }
    return finiteValues.reduce(function (sum, v) { return sum + v; }, 0) / finiteValues.length;
  }

  function barColours(forces, deviating) {
    var flagged = {};
    deviating.forEach(function (s) { flagged[s] = true; });
    return forces.map(function (_, index) {
      return flagged[index + 1] ? theme.critical : theme.series;
    });
  }

  function forceReference(forces) {
    var turretMean = mean(forces);
    return turretMean === null ? [] : [{
      value: turretMean,
      label: "Turret mean " + turretMean.toFixed(2) + " kN",
      color: theme.reference,
      dash: [5, 4],
      fit: true,
    }];
  }

  var initialForces = config.forces.length ? config.forces : [];
  var forceChart = new window.Chart(document.getElementById("force-chart"), {
    type: "bar",
    data: {
      labels: stationLabels,
      datasets: [{
        label: "Main force (kN)",
        data: initialForces,
        backgroundColor: barColours(initialForces, []),
        borderRadius: { topLeft: 2, topRight: 2 },
        borderSkipped: "bottom",
        categoryPercentage: 0.86,
        barPercentage: 0.92,
      }],
    },
    options: {
      scales: {
        x: charts.axis("Station", { grid: { display: false }, ticks: { color: theme.text, autoSkip: false, maxRotation: 0, font: { size: 10 } } }),
        y: charts.axis("Main force (kN)", { beginAtZero: true }),
      },
      plugins: {
        referenceLines: { lines: forceReference(initialForces) },
        tooltip: {
          callbacks: {
            title: function (items) { return "Station " + items[0].label; },
            label: function (item) { return item.parsed.y.toFixed(2) + " kN"; },
          },
        },
      },
    },
  });

  function weightReferences() {
    if (!config.spec) {
      return [];
    }
    return [
      { value: config.spec.target, label: "Target " + config.spec.target.toFixed(1), color: theme.reference, dash: [5, 4], fit: true },
      { value: config.spec.usl, label: "USL " + config.spec.usl.toFixed(1), color: theme.spec, dash: [2, 3], fit: false },
      { value: config.spec.lsl, label: "LSL " + config.spec.lsl.toFixed(1), color: theme.spec, dash: [2, 3], fit: false },
    ];
  }

  var weightRevolutions = config.weights.map(function (p) { return p.rev; });
  var weightChart = new window.Chart(document.getElementById("weight-chart"), {
    type: "line",
    data: {
      labels: config.weights.map(function (p) { return clockLabel(p.ts); }),
      datasets: [{
        label: "Mean weight (mg)",
        data: config.weights.map(function (p) { return p.mean; }),
        borderColor: theme.series,
        backgroundColor: theme.series,
        borderWidth: 2,
        pointRadius: 0,
        pointHoverRadius: 4,
        tension: 0,
      }],
    },
    options: {
      interaction: { mode: "index", intersect: false },
      scales: {
        x: charts.axis("Time (" + zoneName(new Date()) + ")", { grid: { display: false }, ticks: { color: theme.text, maxTicksLimit: 7, maxRotation: 0, autoSkipPadding: 16 } }),
        y: charts.axis("Mean weight (mg)"),
      },
      plugins: {
        referenceLines: { lines: weightReferences(), minSpan: 4 },
        tooltip: {
          callbacks: {
            title: function (items) {
              return "Revolution " + weightRevolutions[items[0].dataIndex] + " at " + items[0].label;
            },
            label: function (item) { return item.parsed.y.toFixed(2) + " mg"; },
          },
        },
      },
    },
  });

  function showChart(id) {
    var empty = document.querySelector('[data-chart-empty="' + id + '"]');
    if (empty) {
      empty.hidden = true;
    }
  }

  // ---- page figures -------------------------------------------------------

  function setConnection(state, label) {
    if (elements.connection) {
      elements.connection.setAttribute("data-state", state);
    }
    if (elements.connectionLabel) {
      elements.connectionLabel.textContent = label;
    }
  }

  function setMachineState(producing) {
    if (!elements.machineState) {
      return;
    }
    elements.machineState.textContent = producing ? "Producing" : "No data";
    elements.machineState.classList.toggle("state-running", producing);
    elements.machineState.classList.toggle("state-idle", !producing);
  }

  function setTimestamp(iso) {
    var date = new Date(iso);
    if (isNaN(date.getTime()) || !elements.lastUpdate) {
      return;
    }
    var time = document.createElement("time");
    time.setAttribute("datetime", date.toISOString());
    time.setAttribute("title", date.toISOString().replace("T", " ").replace(/\.\d+Z$/, " UTC"));
    time.textContent = dateFormat.format(date) + " ";
    var zone = document.createElement("span");
    zone.className = "tz";
    zone.textContent = zoneName(date);
    time.appendChild(zone);
    elements.lastUpdate.replaceChildren(time);
  }

  function setText(element, text) {
    if (element) {
      element.textContent = text;
    }
  }

  // ---- fragments ----------------------------------------------------------

  function refreshKpis(force) {
    var now = Date.now();
    if (!window.htmx || (!force && now - lastKpiRefresh < KPI_INTERVAL_MS)) {
      return;
    }
    lastKpiRefresh = now;
    window.htmx.trigger(document.body, "pressline:kpis");
  }

  function refreshAlarms() {
    if (!window.htmx || pendingAlarmRefresh !== null) {
      return;
    }
    var wait = Math.max(0, lastAlarmRefresh + ALARM_REFRESH_GAP_MS - Date.now());
    pendingAlarmRefresh = window.setTimeout(function () {
      pendingAlarmRefresh = null;
      lastAlarmRefresh = Date.now();
      window.htmx.trigger(document.body, "pressline:alarms");
      refreshKpis(true);
    }, wait);
  }

  // ---- messages -----------------------------------------------------------

  function onRevolution(message) {
    if (message.machine_code !== config.machine) {
      return;
    }
    if ((message.batch_id || null) !== (config.batchId || null)) {
      stop();
      window.location.reload();
      return;
    }
    var forces = message.main_force_kn || [];
    var deviating = message.deviating_stations || [];
    forceChart.data.datasets[0].data = forces;
    forceChart.data.datasets[0].backgroundColor = barColours(forces, deviating);
    forceChart.options.plugins.referenceLines.lines = forceReference(forces);
    forceChart.update("none");
    showChart("force-chart");

    var labels = weightChart.data.labels;
    var values = weightChart.data.datasets[0].data;
    labels.push(clockLabel(message.ts));
    values.push(message.mean_weight_mg);
    weightRevolutions.push(message.revolution_id);
    while (labels.length > config.maxPoints) {
      labels.shift();
      values.shift();
      weightRevolutions.shift();
    }
    weightChart.update("none");
    showChart("weight-chart");

    setText(elements.rpm, charts.number(message.rpm, 0));
    setText(elements.revolution, String(message.revolution_id));
    setText(elements.meanWeight, charts.number(message.mean_weight_mg, 2));
    setText(elements.deviating, deviating.length ? deviating.join(", ") : "none");
    setTimestamp(message.ts);
    setMachineState(true);
    window.clearTimeout(stallTimer);
    stallTimer = window.setTimeout(function () { setMachineState(false); }, STALL_MS);

    if (message.alarms_total > 0) {
      refreshAlarms();
    } else {
      refreshKpis(false);
    }
  }

  function onMessage(event) {
    armLiveness();
    var message;
    try {
      message = JSON.parse(event.data);
    } catch (error) {
      return;
    }
    if (message && message.type === "revolution") {
      onRevolution(message);
    }
  }

  // ---- connection ---------------------------------------------------------

  function armLiveness() {
    window.clearTimeout(livenessTimer);
    livenessTimer = window.setTimeout(function () {
      if (socket) {
        socket.close(4000, "no heartbeat");
      }
    }, LIVENESS_MS);
  }

  function scheduleReconnect() {
    if (stopped) {
      return;
    }
    var base = Math.min(BACKOFF_MAX_MS, BACKOFF_START_MS * Math.pow(2, attempts));
    var delay = base / 2 + Math.random() * (base / 2);
    attempts += 1;
    setConnection("reconnecting", "Reconnecting in " + Math.ceil(delay / 1000) + " s");
    reconnectTimer = window.setTimeout(connect, delay);
  }

  function connect() {
    if (stopped) {
      return;
    }
    var scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
    var url = scheme + "//" + window.location.host + "/ws/live?machine=" + encodeURIComponent(config.machine);
    setConnection(hadConnection ? "reconnecting" : "connecting", hadConnection ? "Reconnecting" : "Connecting");
    socket = new WebSocket(url);
    socket.addEventListener("open", function () {
      attempts = 0;
      setConnection("live", "Live");
      armLiveness();
      if (hadConnection) {
        refreshAlarms();
      }
      hadConnection = true;
    });
    socket.addEventListener("message", onMessage);
    socket.addEventListener("close", function () {
      window.clearTimeout(livenessTimer);
      socket = null;
      scheduleReconnect();
    });
  }

  function stop() {
    stopped = true;
    window.clearTimeout(reconnectTimer);
    window.clearTimeout(livenessTimer);
    if (socket) {
      socket.close(1000, "page closed");
    }
  }

  window.addEventListener("pagehide", stop);
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) {
      window.location.reload(); // restored from the back/forward cache with a closed socket
    }
  });
  connect();
})();
