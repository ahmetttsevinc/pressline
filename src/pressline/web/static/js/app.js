/*
 * Small behaviours shared by every page. No inline handlers exist in the
 * markup; everything is attached here through data attributes:
 *
 *   data-dismiss-notice       button removing its .notice
 *   dialog[data-autoshow]     dialog swapped into #dialog-host opens as a modal
 *   data-dialog-close         button closing its dialog
 *   data-welcome / -dismiss   first-visit banner, remembered in localStorage
 *   data-range-output="id"    range input mirroring its value into <output id>
 *   data-autosubmit           select submitting its form on change
 *   data-copy-target="id"     button copying the text of element #id
 *   data-progress="0..100"    progress bar width (set through the CSSOM)
 */
(function () {
  "use strict";

  var WELCOME_KEY = "pressline.welcomeDismissed";
  var focusAfterDialog = null;
  var restoreFocusToList = false;

  function storageGet(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (error) {
      return null; // storage disabled (privacy mode): the banner simply shows again
    }
  }

  function storageSet(key, value) {
    try {
      window.localStorage.setItem(key, value);
    } catch (error) {
      /* storage disabled: dismissing works for this page view only */
    }
  }

  function showNotice(message) {
    var host = document.getElementById("notices");
    if (!host) {
      return;
    }
    var notice = document.createElement("div");
    notice.className = "notice notice-error";
    notice.setAttribute("role", "alert");
    notice.setAttribute("data-testid", "flash");
    var text = document.createElement("span");
    text.className = "notice-text";
    text.textContent = message;
    var close = document.createElement("button");
    close.type = "button";
    close.className = "notice-close";
    close.setAttribute("data-dismiss-notice", "");
    close.setAttribute("aria-label", "Dismiss notice");
    close.textContent = "×";
    notice.appendChild(text);
    notice.appendChild(close);
    host.replaceChildren(notice);
  }

  // ---- dialogs ------------------------------------------------------------

  function openDialogs(root) {
    root.querySelectorAll("dialog[data-autoshow]").forEach(function (dialog) {
      if (!dialog.open) {
        dialog.showModal();
      }
      var first =
        dialog.querySelector("[autofocus]") ||
        dialog.querySelector("textarea, input:not([type=hidden]), select") ||
        dialog.querySelector("button");
      if (first) {
        first.focus();
      }
      dialog.addEventListener("close", function () {
        var host = document.getElementById("dialog-host");
        if (host && host.contains(dialog)) {
          host.replaceChildren();
        }
        restoreFocus();
      });
    });
  }

  function restoreFocus() {
    if (focusAfterDialog && document.body.contains(focusAfterDialog)) {
      focusAfterDialog.focus();
    } else {
      var heading = document.querySelector("#open-alarms-title, #batch-alarms-title");
      (heading || document.getElementById("main")).focus();
    }
    focusAfterDialog = null;
  }

  // ---- event wiring -------------------------------------------------------

  document.addEventListener("click", function (event) {
    var target = event.target instanceof Element ? event.target : null;
    if (!target) {
      return;
    }
    var dismiss = target.closest("[data-dismiss-notice]");
    if (dismiss) {
      var notice = dismiss.closest(".notice");
      if (notice) {
        notice.remove();
      }
      return;
    }
    var close = target.closest("[data-dialog-close]");
    if (close) {
      var dialog = close.closest("dialog");
      if (dialog) {
        dialog.close();
      }
      return;
    }
    var welcomeDismiss = target.closest("[data-welcome-dismiss]");
    if (welcomeDismiss) {
      var banner = welcomeDismiss.closest("[data-welcome]");
      if (banner) {
        banner.hidden = true;
      }
      storageSet(WELCOME_KEY, "1");
      return;
    }
    var copy = target.closest("[data-copy-target]");
    if (copy) {
      copyText(copy);
    }
  });

  function copyText(button) {
    var source = document.getElementById(button.getAttribute("data-copy-target"));
    if (!source) {
      return;
    }
    var done = function () { button.textContent = "Copied"; };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(source.textContent.trim()).then(done, function () { selectText(source); });
    } else {
      selectText(source);
      button.textContent = "Selected: press Ctrl+C";
    }
  }

  function selectText(element) {
    var range = document.createRange();
    range.selectNodeContents(element);
    var selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  document.addEventListener("input", function (event) {
    var input = event.target;
    if (input instanceof HTMLInputElement && input.hasAttribute("data-range-output")) {
      var output = document.getElementById(input.getAttribute("data-range-output"));
      if (output) {
        output.textContent = input.value + " rpm";
      }
    }
  });

  document.addEventListener("change", function (event) {
    var select = event.target;
    if (select instanceof HTMLSelectElement && select.hasAttribute("data-autosubmit") && select.form) {
      select.form.requestSubmit();
    }
  });

  function applyProgress(root) {
    root.querySelectorAll("[data-progress]").forEach(function (bar) {
      var value = Math.max(0, Math.min(100, Number(bar.getAttribute("data-progress")) || 0));
      bar.style.width = value + "%";
    });
  }

  function showWelcome() {
    var banner = document.querySelector("[data-welcome]");
    if (banner && storageGet(WELCOME_KEY) !== "1") {
      banner.hidden = false;
    }
  }

  // ---- htmx integration ---------------------------------------------------

  document.addEventListener("htmx:beforeRequest", function (event) {
    var source = event.detail && event.detail.elt;
    if (source && source.closest && source.closest("[data-testid=alarm-ack-button]")) {
      focusAfterDialog = source;
    }
  });

  document.addEventListener("htmx:afterSwap", function (event) {
    var target = event.detail && event.detail.target;
    if (!target) {
      return;
    }
    if (target.id === "dialog-host") {
      if (target.querySelector("dialog")) {
        openDialogs(target);
      } else {
        // Acknowledged: focus the alarm list now and again once it has been reloaded.
        restoreFocusToList = true;
        focusAlarmList();
        window.setTimeout(function () { restoreFocusToList = false; }, 3000);
      }
    }
    applyProgress(target);
  });

  function focusAlarmList() {
    var heading = document.querySelector("#open-alarms h2[tabindex], #batch-alarms h2[tabindex]");
    if (heading) {
      heading.focus();
    }
  }

  document.addEventListener("htmx:afterSettle", function (event) {
    var target = event.detail && event.detail.target;
    var focusLost = !document.activeElement || document.activeElement === document.body;
    if (restoreFocusToList && focusLost && target && (target.id === "open-alarms" || target.id === "batch-alarms")) {
      focusAlarmList(); // the reloaded list replaced the focused heading
    }
  });

  document.addEventListener("htmx:sendError", function () {
    showNotice("The server could not be reached. Check the connection and try again.");
  });

  document.addEventListener("DOMContentLoaded", function () {
    applyProgress(document);
    showWelcome();
  });
})();
