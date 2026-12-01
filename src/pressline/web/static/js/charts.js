/*
 * Shared Chart.js setup for PressLine: theme from CSS custom properties,
 * quiet axes, and the "referenceLines" plugin that draws horizontal
 * reference lines (target, spec limits, control limits, turret mean).
 *
 * No inline styles or scripts are needed: colours come from app.css via
 * getComputedStyle, so the CSP stays at script-src 'self'.
 */
(function () {
  "use strict";

  if (typeof window.Chart === "undefined") {
    return;
  }
  var Chart = window.Chart;

  function cssVar(name, fallback) {
    var value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return value || fallback;
  }

  var theme = {
    series: cssVar("--chart-series", "#2f6db5"),
    critical: cssVar("--chart-critical", "#c4302b"),
    reference: cssVar("--chart-reference", "#4a5260"),
    spec: cssVar("--chart-spec", "#b3261e"),
    control: cssVar("--chart-control", "#a15c00"),
    grid: cssVar("--chart-grid", "#e7eaee"),
    text: cssVar("--chart-text", "#566070"),
    surface: cssVar("--surface", "#ffffff"),
    font: cssVar("--font-sans", "system-ui, sans-serif"),
  };

  Chart.defaults.font.family = theme.font;
  Chart.defaults.font.size = 11;
  Chart.defaults.color = theme.text;
  Chart.defaults.animation = false;
  Chart.defaults.maintainAspectRatio = false;
  Chart.defaults.responsive = true;
  Chart.defaults.plugins.legend.display = false;
  Chart.defaults.plugins.tooltip.backgroundColor = "rgba(28, 36, 48, 0.94)";
  Chart.defaults.plugins.tooltip.padding = 8;
  Chart.defaults.plugins.tooltip.cornerRadius = 3;
  Chart.defaults.plugins.tooltip.displayColors = false;

  function finite(value) {
    return typeof value === "number" && isFinite(value);
  }

  /*
   * options.plugins.referenceLines = {
   *   lines: [{ value, label, color, dash: [4, 4], fit: true }],
   *   minSpan: number   // smallest visible y range (keeps noise from looking dramatic)
   * }
   * Lines with fit: true extend the y axis; others are drawn when in range,
   * otherwise noted at the top or bottom edge ("USL 525.0 above").
   */
  var referenceLines = {
    id: "referenceLines",
    afterDataLimits: function (chart, args, options) {
      var scale = args.scale;
      if (scale.axis !== "y" || !options || !options.lines) {
        return;
      }
      var min = finite(scale.min) ? scale.min : Infinity;
      var max = finite(scale.max) ? scale.max : -Infinity;
      options.lines.forEach(function (line) {
        if (line.fit && finite(line.value)) {
          min = Math.min(min, line.value);
          max = Math.max(max, line.value);
        }
      });
      if (!finite(min) || !finite(max)) {
        return;
      }
      if (options.minSpan && max - min < options.minSpan) {
        var middle = (max + min) / 2;
        min = middle - options.minSpan / 2;
        max = middle + options.minSpan / 2;
      }
      var pad = (max - min) * 0.06;
      var anchoredAtZero = scale.options.beginAtZero && min >= 0;
      scale.min = anchoredAtZero ? 0 : min - pad;
      scale.max = max + pad;
    },
    beforeDatasetsDraw: function (chart, args, options) {
      if (!options || !options.lines) {
        return;
      }
      var area = chart.chartArea;
      var scale = chart.scales.y;
      var ctx = chart.ctx;
      var above = [];
      var below = [];
      ctx.save();
      ctx.font = "11px " + theme.font;
      options.lines.forEach(function (line) {
        if (!finite(line.value)) {
          return;
        }
        if (line.value > scale.max) {
          above.push(line);
          return;
        }
        if (line.value < scale.min) {
          below.push(line);
          return;
        }
        var y = Math.round(scale.getPixelForValue(line.value)) + 0.5;
        ctx.strokeStyle = line.color;
        ctx.lineWidth = line.width || 1.25;
        ctx.setLineDash(line.dash || []);
        ctx.beginPath();
        ctx.moveTo(area.left, y);
        ctx.lineTo(area.right, y);
        ctx.stroke();
        if (line.label) {
          ctx.setLineDash([]);
          var text = line.label;
          var width = ctx.measureText(text).width;
          ctx.fillStyle = theme.surface;
          ctx.fillRect(area.right - width - 8, y - 15, width + 6, 13);
          ctx.fillStyle = theme.text;
          ctx.textAlign = "right";
          ctx.textBaseline = "bottom";
          ctx.fillText(text, area.right - 4, y - 3);
        }
      });
      ctx.setLineDash([]);
      ctx.fillStyle = theme.text;
      ctx.textAlign = "right";
      if (above.length) {
        ctx.textBaseline = "top";
        ctx.fillText(above.map(function (l) { return l.label + " above"; }).join(" / ") + " ↑", area.right - 4, area.top + 3);
      }
      if (below.length) {
        ctx.textBaseline = "bottom";
        ctx.fillText(below.map(function (l) { return l.label + " below"; }).join(" / ") + " ↓", area.right - 4, area.bottom - 3);
      }
      ctx.restore();
    },
  };
  Chart.register(referenceLines);

  function axis(title, extra) {
    var options = {
      title: { display: true, text: title, color: theme.text, font: { size: 11, weight: "600" } },
      grid: { color: theme.grid, drawTicks: false },
      border: { display: false },
      ticks: { color: theme.text, padding: 6 },
    };
    Object.keys(extra || {}).forEach(function (key) {
      options[key] = extra[key];
    });
    return options;
  }

  function number(value, decimals) {
    return finite(value) ? value.toFixed(decimals) : "n/a";
  }

  window.PressLineCharts = {
    theme: theme,
    axis: axis,
    number: number,
    finite: finite,
  };
})();
