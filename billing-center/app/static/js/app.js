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

  /* ---------------------------------------------------- custom file tooltip */
  var fileNameTooltip = document.getElementById("file-name-tooltip");
  var fileNameTooltipTimer = null;

  function hideFileNameTooltip() {
    if (!fileNameTooltip) return;
    fileNameTooltip.classList.remove("is-visible");
    window.clearTimeout(fileNameTooltipTimer);
    fileNameTooltipTimer = window.setTimeout(function () {
      fileNameTooltip.hidden = true;
    }, 140);
  }

  function showFileNameTooltip(element) {
    if (!fileNameTooltip) return;
    var text = element.getAttribute("data-full-name");
    if (!text) return;
    window.clearTimeout(fileNameTooltipTimer);
    fileNameTooltip.textContent = text;
    fileNameTooltip.hidden = false;
    fileNameTooltip.style.left = "0px";
    fileNameTooltip.style.top = "0px";
    var rect = element.getBoundingClientRect();
    var tooltipRect = fileNameTooltip.getBoundingClientRect();
    var margin = 12;
    var left = Math.max(margin, Math.min(rect.left, window.innerWidth - tooltipRect.width - margin));
    var top = rect.bottom + 8;
    if (top + tooltipRect.height > window.innerHeight - margin) {
      top = rect.top - tooltipRect.height - 8;
    }
    fileNameTooltip.style.left = left + "px";
    fileNameTooltip.style.top = Math.max(margin, top) + "px";
    fileNameTooltip.classList.add("is-visible");
  }

  if (fileNameTooltip) {
    document.querySelectorAll("[data-full-name]").forEach(function (element) {
      element.addEventListener("mouseenter", function () {
        showFileNameTooltip(element);
      });
      element.addEventListener("focus", function () {
        showFileNameTooltip(element);
      });
      element.addEventListener("mouseleave", hideFileNameTooltip);
      element.addEventListener("blur", hideFileNameTooltip);
    });
    document.addEventListener("scroll", hideFileNameTooltip, true);
    window.addEventListener("resize", hideFileNameTooltip);
  }

  /* ------------------------------------------------------- create modals */
  var activeCreateModal = null;
  var createModalLastFocused = null;
  var createModalPreviousOverflow = "";

  function closeCreateModal(restoreFocus) {
    if (!activeCreateModal) return;
    activeCreateModal.hidden = true;
    document.body.style.overflow = createModalPreviousOverflow;
    activeCreateModal = null;
    if (restoreFocus && createModalLastFocused && createModalLastFocused.focus) {
      createModalLastFocused.focus();
    }
  }

  function openCreateModal(name) {
    var modal = document.querySelector('[data-create-modal="' + name + '"]');
    if (!modal) return;
    closeCreateModal(false);
    activeCreateModal = modal;
    createModalLastFocused = document.activeElement;
    createModalPreviousOverflow = document.body.style.overflow;
    modal.hidden = false;
    document.body.style.overflow = "hidden";
    window.setTimeout(function () {
      if (activeCreateModal !== modal) return;
      var first = modal.querySelector("input:not([type='hidden']), select, textarea");
      if (first) first.focus();
    }, 80);
  }

  document.querySelectorAll("[data-open-create-modal]").forEach(function (button) {
    button.addEventListener("click", function (event) {
      event.preventDefault();
      openCreateModal(button.getAttribute("data-open-create-modal"));
    });
  });
  document.querySelectorAll("[data-close-create-modal]").forEach(function (button) {
    button.addEventListener("click", function (event) {
      event.preventDefault();
      closeCreateModal(true);
    });
  });
  document.addEventListener("keydown", function (event) {
    if (!activeCreateModal) return;
    if (event.key === "Escape") {
      event.preventDefault();
      closeCreateModal(true);
      return;
    }
    if (event.key !== "Tab") return;
    var controls = Array.prototype.filter.call(
      activeCreateModal.querySelectorAll("button, [href], input, select, textarea"),
      function (element) {
        return !element.disabled && element.getClientRects().length > 0;
      }
    );
    if (!controls.length) return;
    var first = controls[0];
    var last = controls[controls.length - 1];
    if (event.shiftKey && document.activeElement === first) {
      event.preventDefault();
      last.focus();
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault();
      first.focus();
    }
  });
  document.querySelectorAll("[data-create-modal]").forEach(function (modal) {
    if (modal.hidden) return;
    activeCreateModal = modal;
    createModalPreviousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    window.setTimeout(function () {
      var first = modal.querySelector("input:not([type='hidden']), select, textarea");
      if (first) first.focus();
    }, 80);
  });

  /* ------------------------------------------------------ flash auto-dismiss */
  document.querySelectorAll("[data-flash]").forEach(function (alert) {
    var delay = parseInt(alert.getAttribute("data-dismiss-after") || "30000", 10);
    window.setTimeout(function () {
      if (!alert.isConnected) return;
      var reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
      alert.classList.add("is-leaving");
      alert.setAttribute("aria-hidden", "true");
      window.setTimeout(function () {
        if (!alert.isConnected) return;
        var stack = alert.closest(".flash-stack");
        alert.remove();
        if (stack && !stack.querySelector("[data-flash]")) stack.remove();
      }, reduceMotion ? 0 : 1500);
    }, isNaN(delay) ? 30000 : delay);
  });

  /* ------------------------------------------------------ confirmation modal */
  var confirmModal = document.querySelector("[data-confirm-modal]");
  var pendingConfirmForm = null;
  var confirmLastFocused = null;
  var confirmPreviousOverflow = "";
  var confirmedForms = new WeakSet();
  var confirmCountdownTimer = null;

  function closeConfirm(restoreFocus) {
    if (!confirmModal) return;
    window.clearInterval(confirmCountdownTimer);
    confirmModal.hidden = true;
    document.body.style.overflow = confirmPreviousOverflow;
    pendingConfirmForm = null;
    if (restoreFocus && confirmLastFocused && confirmLastFocused.focus) {
      confirmLastFocused.focus();
    }
  }

  function openConfirm(form) {
    if (!confirmModal) return;
    var message = confirmModal.querySelector("[data-confirm-message]");
    var accept = confirmModal.querySelector("[data-confirm-accept]");
    var submit = form.querySelector("button[type='submit']");
    var danger = form.hasAttribute("data-danger");
    var title = document.getElementById("confirm-modal-title");
    var dangerNote = confirmModal.querySelector("[data-confirm-danger-note]");
    if (message) message.textContent = form.getAttribute("data-confirm") || "";
    if (title) {
      title.textContent = danger ? (labels.dangerTitle || "High-risk operation") : (title.getAttribute("data-default-title") || title.textContent);
      title.setAttribute("data-default-title", title.getAttribute("data-default-title") || "Confirm action");
    }
    confirmModal.classList.toggle("is-danger", danger);
    if (dangerNote) dangerNote.hidden = !danger;
    if (accept) {
      var defaultLabel = accept.getAttribute("data-default-label") || accept.textContent;
      accept.setAttribute("data-default-label", defaultLabel);
      var readyLabel = submit && submit.textContent.trim() ? submit.textContent.trim() : defaultLabel;
      accept.setAttribute("data-ready-label", readyLabel);
      accept.textContent = readyLabel;
      accept.classList.toggle("btn-danger", !!(submit && submit.classList.contains("link-danger")));
      accept.classList.toggle("btn-primary", !(submit && submit.classList.contains("link-danger")));
      accept.disabled = false;
    }
    window.clearInterval(confirmCountdownTimer);
    if (danger && accept) {
      var remaining = 3;
      accept.disabled = true;
      var updateCountdown = function () {
        accept.textContent = (labels.dangerCountdown || "Confirm in {seconds}s").replace("{seconds}", String(remaining));
      };
      updateCountdown();
      confirmCountdownTimer = window.setInterval(function () {
        remaining -= 1;
        if (remaining > 0) {
          updateCountdown();
          return;
        }
        window.clearInterval(confirmCountdownTimer);
        accept.disabled = false;
        accept.textContent = readyLabel;
      }, 1000);
    }
    pendingConfirmForm = form;
    confirmLastFocused = document.activeElement;
    confirmPreviousOverflow = document.body.style.overflow;
    confirmModal.hidden = false;
    document.body.style.overflow = "hidden";
    var focusTarget = accept && !accept.disabled ? accept : confirmModal.querySelector("[data-confirm-cancel]");
    if (focusTarget) focusTarget.focus();
  }

  if (confirmModal) {
    confirmModal.querySelectorAll("[data-confirm-cancel]").forEach(function (button) {
      button.addEventListener("click", function () {
        closeConfirm(true);
      });
    });
    var accept = confirmModal.querySelector("[data-confirm-accept]");
    if (accept) {
      accept.addEventListener("click", function () {
        if (!pendingConfirmForm || accept.disabled) return;
        var form = pendingConfirmForm;
        window.clearInterval(confirmCountdownTimer);
        accept.disabled = true;
        confirmedForms.add(form);
        closeConfirm(false);
        if (form.requestSubmit) {
          form.requestSubmit();
        } else {
          form.submit();
        }
      });
    }
    document.addEventListener("keydown", function (event) {
      if (confirmModal.hidden) return;
      if (event.key === "Escape") {
        event.preventDefault();
        closeConfirm(true);
        return;
      }
      if (event.key !== "Tab") return;
      var controls = confirmModal.querySelectorAll("button[data-confirm-cancel], [data-confirm-accept]");
      if (!controls.length) return;
      var first = controls[0];
      var last = controls[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });
  }

  var requestLoading = document.querySelector("[data-request-loading]");
  function clearLoading() {
    if (requestLoading) requestLoading.hidden = true;
    document.querySelectorAll("[data-loading]").forEach(function (element) {
      delete element.dataset.loading;
      element.removeAttribute("aria-busy");
    });
  }
  window.addEventListener("pageshow", clearLoading);

  /* --------------------------------------------------- submit button states */
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (form.matches("[data-confirm]") && !confirmedForms.has(form)) {
        var question = form.getAttribute("data-confirm");
        if (question && confirmModal) {
          event.preventDefault();
          openConfirm(form);
          return;
        }
      }
      if (form.matches("[data-confirm]")) confirmedForms.delete(form);
      var submit = form.querySelector("button[type='submit']");
      if (!submit || submit.disabled) return;
      var label = submit.getAttribute("data-submit-label");
      if (label) {
        submit.dataset.originalText = submit.textContent;
        submit.textContent = label;
      }
      submit.disabled = true;
      submit.classList.add("is-loading");

      // Forms that only refresh part of the page spin in place; others veil the whole page.
      var targetSelector = form.getAttribute("data-loading-target");
      var target = null;
      if (targetSelector === "card") {
        target = form.closest(".card");
      } else if (targetSelector) {
        target = document.querySelector(targetSelector);
      }
      if (target) {
        // Centre the spinner on the visible part of the target, not on its full height.
        var rect = target.getBoundingClientRect();
        var visibleCenter = (Math.max(rect.top, 0) + Math.min(rect.bottom, window.innerHeight)) / 2 - rect.top;
        target.style.setProperty("--loading-y", Math.max(28, Math.min(visibleCenter, rect.height - 28)) + "px");
        target.setAttribute("data-loading", "");
        target.setAttribute("aria-busy", "true");
      } else {
        window.setTimeout(function () {
          if (requestLoading && submit.isConnected && submit.disabled) {
            requestLoading.hidden = false;
          }
        }, 180);
      }
      window.setTimeout(function () {
        if (!submit.isConnected) return;
        if (requestLoading) requestLoading.hidden = true;
        if (target) {
          delete target.dataset.loading;
          target.removeAttribute("aria-busy");
        }
        submit.disabled = false;
        submit.classList.remove("is-loading");
        if (submit.dataset.originalText) submit.textContent = submit.dataset.originalText;
      }, 12000);
    });
  });

  /* ------------------------------------------------- preview frames */
  // A sign-in page or an error page inside the preview frame would look like a page within
  // the page. Replace it with one line and keep the rest of the bill detail usable.
  document.querySelectorAll("iframe.pdf-frame").forEach(function (frame) {
    frame.addEventListener("load", function () {
      var doc;
      try {
        doc = frame.contentDocument;
      } catch (error) {
        return;
      }
      var body = doc && doc.body;
      if (!body) return;
      var expired = body.querySelector("[data-login-form]");
      var failed = body.querySelector("[data-error-page]");
      if (!expired && !failed) return;
      frame.hidden = true;
      var labels = window.I18N || {};
      var note = document.createElement("p");
      note.className = "empty-inline";
      note.textContent = expired ? labels.frameSessionExpired : labels.frameLoadFailed;
      frame.parentNode.insertBefore(note, frame.nextSibling);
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
    var billListLink = document.querySelector("[data-bill-list-link]");
    if (billListLink && /(?:[?&])view=publish(?:&|$)/.test(window.location.search)) {
      window.location.href = billListLink.href;
      return;
    }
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
      var isXlsx = file.type === "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" || /\.xlsx$/i.test(file.name);
      if (!isPdf && !isXlsx) {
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
