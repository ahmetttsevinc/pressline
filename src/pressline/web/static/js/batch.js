/*
 * Batch detail: X-bar and S control charts from the JSON block #spc-config.
 * Points beyond the control limits are drawn larger and in the critical colour.
 */
(function () {
  "use strict";

  var configElement = document.getElementById("spc-config");
  if (!configElement || typeof window.Chart === "undefined" || !window.PressLineCharts) {
    return;
  }
  var config = JSON.parse(configElement.textContent);
  var charts = window.PressLineCharts;
  var theme = charts.theme;
  var limits = config.limits;
  if (!limits) {
    return;
  }
  var clockFormat = new Intl.DateTimeFormat("en-GB", {
    timeZone: config.timezone,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
  var zoneFormat = new Intl.DateTimeFormat("en-GB", { timeZone: config.timezone, timeZoneName: "short" });
  var zonePart = config.times.length
    ? zoneFormat.formatToParts(new Date(config.times[0])).filter(function (p) { return p.type === "timeZoneName"; })[0]
    : null;
  var timeAxisTitle = "Time" + (zonePart ? " (" + zonePart.value + ")" : "");
  var labels = config.times.map(function (iso) { return clockFormat.format(new Date(iso)); });

  function outside(value, low, high) {
    return value > high || value < low;
  }

  function controlChart(canvasId, values, center, lower, upper, valueTitle, decimals) {
    var flagged = values.map(function (v) { return outside(v, lower, upper); });
    return new window.Chart(document.getElementById(canvasId), {
      type: "line",
      data: {
        labels: labels,
        datasets: [{
          label: valueTitle,
          data: values,
          borderColor: theme.series,
          backgroundColor: flagged.map(function (f) { return f ? theme.critical : theme.series; }),
          pointBorderColor: flagged.map(function (f) { return f ? theme.critical : theme.series; }),
          pointRadius: flagged.map(function (f) { return f ? 3.5 : 0; }),
          pointHoverRadius: 4,
          borderWidth: 1.5,
          tension: 0,
        }],
      },
      options: {
        interaction: { mode: "index", intersect: false },
        scales: {
          x: charts.axis(timeAxisTitle, { grid: { display: false }, ticks: { color: theme.text, maxTicksLimit: 8, maxRotation: 0, autoSkipPadding: 16 } }),
          y: charts.axis(valueTitle),
        },
        plugins: {
          referenceLines: {
            lines: [
              { value: upper, label: "UCL " + upper.toFixed(decimals), color: theme.control, dash: [4, 3], fit: true },
              { value: center, label: "CL " + center.toFixed(decimals), color: theme.reference, fit: true },
              { value: lower, label: "LCL " + lower.toFixed(decimals), color: theme.control, dash: [4, 3], fit: true },
            ],
          },
          tooltip: {
            callbacks: {
              title: function (items) {
                return "Revolution " + config.revolutions[items[0].dataIndex] + " at " + items[0].label;
              },
              label: function (item) {
                var note = flagged[item.dataIndex] ? " (beyond control limits)" : "";
                return item.parsed.y.toFixed(decimals) + " mg" + note;
              },
            },
          },
        },
      },
    });
  }

  controlChart("xbar-chart", config.means, limits.center, limits.lclX, limits.uclX, "Subgroup mean (mg)", 2);
  controlChart("s-chart", config.stds, limits.sBar, limits.lclS, limits.uclS, "Subgroup std dev (mg)", 3);
})();
