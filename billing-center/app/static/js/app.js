/* Globallyfulfill Billing Center — progressive interactions (no framework). */
(function () {
  "use strict";

  var labels = window.I18N || {};

  /* -------------------------------------------- language switch (no route) */
  document.querySelectorAll("[data-lang-form]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var target = form.querySelector("input[name='next']");
      var nextUrl = target ? target.value : window.location.pathname + window.location.search;
      fetch(form.getAttribute("action"), {
        method: "POST",
        headers: { "X-Lang-Switch": "1" },
        credentials: "same-origin"
      }).then(function () {
        window.location.href = nextUrl || window.location.href;
      }).catch(function () {
        form.submit();
      });
    });
  });

  var money = new Intl.NumberFormat("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2
  });

  function formatMoney(value, currency) {
    return (currency || "USD") + " " + money.format(value || 0);
  }

  /* ---------------------------------------------------------- password eye */
  document.querySelectorAll("[data-toggle-password]").forEach(function (button) {
    button.addEventListener("click", function () {
      var field = button.closest(".input-affix");
      var input = field ? field.querySelector("input") : null;
      if (!input) return;
      var show = input.type === "password";
      var showLabel = labels.showPassword || "Show password";
      var hideLabel = labels.hidePassword || "Hide password";
      input.type = show ? "text" : "password";
      button.setAttribute("aria-pressed", show ? "true" : "false");
      button.setAttribute("aria-label", show ? hideLabel : showLabel);
      var label = button.querySelector("[data-password-label]");
      if (label) label.textContent = show ? hideLabel : showLabel;
      input.focus();
    });
  });

  /* ------------------------------------------- login lock countdown timer */
  var loginForm = document.querySelector("[data-login-form]");
  if (loginForm) {
    var lockSeconds = parseInt(loginForm.getAttribute("data-lock-seconds") || "0", 10);
    if (lockSeconds > 0) {
      var submitButton = loginForm.querySelector("button[type='submit']");
      var lockAlert = document.querySelector("[data-lock-message]");
      var lockText = lockAlert ? lockAlert.querySelector("span:last-child") : null;
      var rateLimit = labels.rateLimit || "Too many attempts. Try again in {time}.";
      var formatLeft = function (total) {
        var minutes = Math.floor(total / 60);
        var seconds = total % 60;
        var parts = [];
        if (minutes) parts.push(minutes + " " + (labels.minUnit || "min"));
        if (seconds || !minutes) parts.push(seconds + " " + (labels.secUnit || "sec"));
        return parts.join(" ");
      };
      var tick = function () {
        if (lockSeconds <= 0) {
          if (submitButton) submitButton.disabled = false;
          if (lockAlert) lockAlert.hidden = true;
          return;
        }
        if (submitButton) {
          submitButton.disabled = true;
          submitButton.classList.remove("is-loading");
        }
        if (lockText) lockText.textContent = rateLimit.replace("{time}", formatLeft(lockSeconds));
        lockSeconds -= 1;
        window.setTimeout(tick, 1000);
      };
      tick();
    }
  }

  /* --------------------------------------------------- generate password */
  var randomInt = function (max) {
    if (window.crypto && window.crypto.getRandomValues) {
      var buffer = new Uint32Array(1);
      window.crypto.getRandomValues(buffer);
      return buffer[0] % max;
    }
    return Math.floor(Math.random() * max);
  };

  document.querySelectorAll("[data-generate-password]").forEach(function (button) {
    button.addEventListener("click", function () {
      var selector = button.getAttribute("data-target") || "#initial_password";
      var input = document.querySelector(selector);
      if (!input) return;
      var lower = "abcdefghijkmnopqrstuvwxyz";
      var upper = "ABCDEFGHJKLMNPQRSTUVWXYZ";
      var digits = "23456789";
      var symbols = "!@#$%^&*";
      var all = lower + upper + digits + symbols;
      var chars = [
        lower[randomInt(lower.length)],
        upper[randomInt(upper.length)],
        digits[randomInt(digits.length)],
        symbols[randomInt(symbols.length)]
      ];
      while (chars.length < 16) chars.push(all[randomInt(all.length)]);
      for (var i = chars.length - 1; i > 0; i -= 1) {
        var j = randomInt(i + 1);
        var swap = chars[i];
        chars[i] = chars[j];
        chars[j] = swap;
      }
      input.type = "text";
      input.value = chars.join("");
      input.focus();
      input.select();
    });
  });

  /* ------------------------------------------------ access scope dialog */
  var closeAccess = function (element) {
    var details = element.closest("details.access-details");
    if (details) details.open = false;
  };
  document.querySelectorAll("[data-close-access]").forEach(function (element) {
    element.addEventListener("click", function (event) {
      event.preventDefault();
      closeAccess(element);
    });
  });
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    document.querySelectorAll("details.access-details[open]").forEach(function (details) {
      details.open = false;
    });
  });

  /* ----------------------------------------------------------- error modal */
  var errorModal = document.querySelector("[data-error-modal]");
  var showError = function (message) {
    if (!errorModal) return;
    var target = errorModal.querySelector("[data-error-text]");
    if (target) target.textContent = message;
    errorModal.hidden = false;
    var close = errorModal.querySelector("[data-close-error]");
    if (close) close.focus();
  };
  if (errorModal) {
    errorModal.querySelectorAll("[data-close-error]").forEach(function (button) {
      button.addEventListener("click", function () {
        errorModal.hidden = true;
      });
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !errorModal.hidden) errorModal.hidden = true;
    });
  }

  /* --------------------------------------------------- submit button states */
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (form.matches("[data-confirm]")) {
        var question = form.getAttribute("data-confirm");
        if (question && !window.confirm(question)) {
          event.preventDefault();
          return;
        }
      }
      var submit = form.querySelector("button[type='submit']");
      if (!submit || submit.disabled) return;
      var label = submit.getAttribute("data-submit-label");
      if (label) {
        submit.dataset.originalText = submit.textContent;
        submit.textContent = label;
      }
      submit.disabled = true;
      submit.classList.add("is-loading");
      window.setTimeout(function () {
        if (!submit.isConnected) return;
        submit.disabled = false;
        submit.classList.remove("is-loading");
        if (submit.dataset.originalText) submit.textContent = submit.dataset.originalText;
      }, 12000);
    });
  });

  /* --------------------------------------------------------- account menu */
  var accountMenu = document.querySelector("[data-account-menu]");
  if (accountMenu) {
    var trigger = accountMenu.querySelector("[data-account-trigger]");
    var popover = accountMenu.querySelector("[data-account-popover]");
    var setOpen = function (open) {
      if (!trigger || !popover) return;
      trigger.setAttribute("aria-expanded", open ? "true" : "false");
      popover.hidden = !open;
    };
    trigger.addEventListener("click", function (event) {
      event.stopPropagation();
      setOpen(popover.hidden);
    });
    document.addEventListener("click", function (event) {
      if (!accountMenu.contains(event.target)) setOpen(false);
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape") setOpen(false);
    });
  }

  /* --------------------------------------------------------- year filter */
  document.querySelectorAll("[data-autosubmit]").forEach(function (field) {
    field.addEventListener("change", function () {
      if (field.form) field.form.submit();
    });
  });

  /* ---------------------------------------------------------------- tabs */
  var tabs = document.querySelectorAll("[data-tab]");
  tabs.forEach(function (tab) {
    tab.addEventListener("click", function () {
      var name = tab.getAttribute("data-tab");
      tabs.forEach(function (other) {
        var active = other === tab;
        other.classList.toggle("is-active", active);
        other.setAttribute("aria-selected", active ? "true" : "false");
        other.setAttribute("tabindex", active ? "0" : "-1");
        var panel = document.querySelector('[data-panel="' + other.getAttribute("data-tab") + '"]');
        if (panel) panel.hidden = !active;
      });
      var panel = document.querySelector('[data-panel="' + name + '"]');
      if (panel) panel.setAttribute("tabindex", "-1");
    });
    tab.addEventListener("keydown", function (event) {
      if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
      event.preventDefault();
      var list = Array.prototype.slice.call(tabs);
      var index = list.indexOf(tab);
      var next = event.key === "ArrowRight" ? (index + 1) % list.length : (index - 1 + list.length) % list.length;
      list[next].focus();
      list[next].click();
    });
  });

  /* -------------------------------------------------------------- drawer */
  var drawer = document.querySelector("[data-drawer]");
  var overlay = document.querySelector("[data-overlay]");
  var lastFocused = null;

  function openDrawer() {
    if (!drawer || !overlay) return;
    lastFocused = document.activeElement;
    drawer.hidden = false;
    overlay.hidden = false;
    document.body.style.overflow = "hidden";
    var first = drawer.querySelector("select, input, textarea, button");
    if (first) first.focus();
  }

  function closeDrawer() {
    if (!drawer || !overlay) return;
    drawer.hidden = true;
    overlay.hidden = true;
    document.body.style.overflow = "";
    if (lastFocused && lastFocused.focus) lastFocused.focus();
  }

  document.querySelectorAll("[data-open-drawer]").forEach(function (button) {
    button.addEventListener("click", openDrawer);
  });
  document.querySelectorAll("[data-close-drawer]").forEach(function (button) {
    button.addEventListener("click", closeDrawer);
  });
  if (overlay && drawer && !drawer.hidden) {
    document.body.style.overflow = "hidden";
  }
  if (overlay) overlay.addEventListener("click", closeDrawer);

  /* --------------------------------------------------------- upload zone */
  var zone = document.querySelector("[data-upload-zone]");
  if (zone) {
    var input = zone.querySelector("[data-upload-input]");
    var fileLabel = zone.querySelector("[data-upload-file]");
    var maxMb = parseInt(zone.getAttribute("data-max-mb") || "20", 10);

    var showFile = function () {
      if (!input.files || !input.files.length) {
        if (fileLabel) {
          fileLabel.hidden = true;
          fileLabel.textContent = "";
        }
        return;
      }
      var file = input.files[0];
      if (fileLabel) {
        fileLabel.hidden = false;
        fileLabel.textContent = file.name + " · " + (file.size / 1048576).toFixed(1) + " MB";
      }
      var isPdf = file.type === "application/pdf" || /\.pdf$/i.test(file.name);
      if (!isPdf) {
        if (fileLabel) {
          fileLabel.hidden = true;
          fileLabel.textContent = "";
        }
        input.value = "";
        showError(labels.onlyPdf || "Only PDF files are accepted.");
        return;
      }
      if (file.size > maxMb * 1048576) {
        if (fileLabel) {
          fileLabel.hidden = true;
          fileLabel.textContent = "";
        }
        input.value = "";
        showError((labels.tooLarge || "This PDF is larger than {mb} MB.").replace("{mb}", String(maxMb)));
      }
    };

    input.addEventListener("change", showFile);
    ["dragenter", "dragover"].forEach(function (name) {
      zone.addEventListener(name, function (event) {
        event.preventDefault();
        zone.classList.add("is-dragover");
      });
    });
    ["dragleave", "drop"].forEach(function (name) {
      zone.addEventListener(name, function (event) {
        event.preventDefault();
        zone.classList.remove("is-dragover");
      });
    });
    zone.addEventListener("drop", function (event) {
      if (event.dataTransfer && event.dataTransfer.files.length) {
        input.files = event.dataTransfer.files;
        showFile();
      }
    });
    if (input.files && input.files.length) showFile();
  }

  /* ---------------------------------------------------------- line editor */
  var editor = document.querySelector("[data-line-editor]");
  if (editor) {
    var rows = editor.querySelector("[data-line-rows]");
    var template = document.getElementById("line-row-template");
    var totalLabel = editor.querySelector("[data-line-total]");
    var amountInput = document.getElementById("amount");
    var currencyInput = document.getElementById("currency");

    var parseAmount = function (raw) {
      var value = parseFloat(String(raw || "").replace(/,/g, ""));
      return isNaN(value) ? 0 : value;
    };

    var recalc = function () {
      if (!rows) return;
      var sum = 0;
      rows.querySelectorAll('input[name="line_amount"]').forEach(function (field) {
        sum += parseAmount(field.value);
      });
      if (!totalLabel) return;
      var currency = currencyInput ? currencyInput.value.trim().toUpperCase() : "USD";
      var text = formatMoney(sum, currency);
      if (amountInput && amountInput.value.trim()) {
        var target = parseAmount(amountInput.value);
        if (Math.abs(target - sum) > 0.004) {
          var suffix = labels.billAmount || "· bill amount {amount}";
          text += " " + suffix.replace("{amount}", formatMoney(target, currency));
        }
      }
      totalLabel.textContent = text;
    };

    var bindRow = function (row) {
      row.querySelectorAll("input").forEach(function (field) {
        field.addEventListener("input", recalc);
      });
      var remove = row.querySelector("[data-remove-line]");
      if (remove) {
        remove.addEventListener("click", function () {
          row.remove();
          recalc();
        });
      }
    };

    rows.querySelectorAll(".line-row").forEach(bindRow);

    var addLine = editor.querySelector("[data-add-line]");
    if (addLine && template) {
      addLine.addEventListener("click", function () {
        var fragment = template.content.cloneNode(true);
        var row = fragment.querySelector(".line-row");
        rows.appendChild(fragment);
        bindRow(row);
        var description = row.querySelector('input[name="line_description"]');
        if (description) description.focus();
        recalc();
      });
    }

    if (amountInput) amountInput.addEventListener("input", recalc);
    if (currencyInput) currencyInput.addEventListener("input", recalc);
    recalc();
  }

  /* ------------------------------------------------------------ void modal */
  var voidModal = document.querySelector("[data-void-modal]");
  if (voidModal) {
    var voidForm = voidModal.querySelector("[data-void-form]");
    var voidLabel = voidModal.querySelector("[data-void-label]");
    var voidTrigger = null;

    var closeVoid = function () {
      voidModal.hidden = true;
      document.body.style.overflow = "";
      if (voidTrigger && voidTrigger.focus) voidTrigger.focus();
    };

    document.querySelectorAll("[data-void-bill]").forEach(function (button) {
      button.addEventListener("click", function () {
        voidTrigger = button;
        var id = button.getAttribute("data-bill-id");
        var label = button.getAttribute("data-bill-label");
        if (voidForm) voidForm.action = "/admin/bills/" + encodeURIComponent(id) + "/void";
        if (voidLabel) voidLabel.textContent = label || labels.thisBill || "this bill";
        voidModal.hidden = false;
        document.body.style.overflow = "hidden";
        var reason = voidModal.querySelector("#void-reason");
        if (reason) {
          reason.value = "";
          reason.focus();
        }
      });
    });

    voidModal.querySelectorAll("[data-close-void]").forEach(function (button) {
      button.addEventListener("click", closeVoid);
    });

    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      if (!voidModal.hidden) {
        closeVoid();
        return;
      }
      if (drawer && !drawer.hidden) closeDrawer();
    });
  }
})();
