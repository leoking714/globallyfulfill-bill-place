/* Centred, fit-to-width PDF preview for XLSX bills, rendered with PDF.js. */
(function () {
  "use strict";

  var root = document.querySelector("[data-pdf-viewer]");
  if (!root || !window.pdfjsLib) return;

  var url = root.getAttribute("data-pdf-url");
  var pagesEl = document.querySelector("[data-pdf-pages]");
  var loading = document.querySelector("[data-pdf-loading]");
  var errorBox = document.querySelector("[data-pdf-error]");
  var pageLabel = document.querySelector("[data-pdf-page]");
  var fitButton = document.querySelector("[data-pdf-fit]");
  var pageGutter = 24;
  var pdf = null;
  var pages = [];
  var fitScale = 1;
  var zoomFactor = 1;
  var ratio = Math.min(2.5, window.devicePixelRatio || 1);
  var pageText = "";
  var observer = null;
  var scrollTimer = null;
  var resizeTimer = null;

  pdfjsLib.GlobalWorkerOptions.workerSrc = root.getAttribute("data-pdf-worker");

  function showError(error) {
    if (loading) loading.hidden = true;
    if (errorBox) errorBox.hidden = false;
    if (window.console && error) console.error("[pdf-preview]", error);
  }

  function currentScale() {
    return fitScale * zoomFactor;
  }

  function updatePageLabel() {
    if (!pageLabel || !pages.length) return;
    var top = pagesEl.getBoundingClientRect().top;
    var middle = top + pagesEl.clientHeight / 2;
    var current = 1;
    for (var index = 0; index < pages.length; index += 1) {
      var rect = pages[index].holder.getBoundingClientRect();
      if (rect.top + rect.height >= middle) {
        current = index + 1;
        break;
      }
    }
    pageLabel.textContent = pageText.replace("{page}", current).replace("{total}", pages.length);
  }

  function renderPage(index) {
    var entry = pages[index];
    if (!entry || entry.scale === currentScale() || entry.pending) return;
    if (entry.task) {
      try {
        entry.task.cancel();
      } catch (error) {
        /* the previous render is already finished */
      }
    }
    entry.pending = true;
    pdf.getPage(index + 1).then(function (page) {
      var viewport = page.getViewport({ scale: currentScale() });
      var canvas = entry.canvas;
      var context = canvas.getContext("2d");
      canvas.width = Math.floor(viewport.width * ratio);
      canvas.height = Math.floor(viewport.height * ratio);
      canvas.style.width = Math.floor(viewport.width) + "px";
      canvas.style.height = Math.floor(viewport.height) + "px";
      entry.holder.style.width = canvas.style.width;
      entry.holder.style.height = canvas.style.height;
      entry.pending = false;
      entry.scale = currentScale();
      var transform = ratio === 1 ? null : [ratio, 0, 0, ratio, 0, 0];
      entry.task = page.render({ canvasContext: context, viewport: viewport, transform: transform });
      return entry.task.promise;
    }).then(function () {
      if (loading) loading.hidden = true;
    }).catch(function (error) {
      entry.pending = false;
      if (!error || error.name !== "RenderingCancelledException") showError(error);
    });
  }

  function renderVisiblePages() {
    var viewport = pagesEl.getBoundingClientRect();
    for (var index = 0; index < pages.length; index += 1) {
      var rect = pages[index].holder.getBoundingClientRect();
      // Render the page when it is within one screen of the visible area.
      if (rect.bottom > viewport.top - viewport.height && rect.top < viewport.bottom + viewport.height) {
        renderPage(index);
      }
    }
    updatePageLabel();
  }

  function layout() {
    var available = Math.max(200, pagesEl.clientWidth - pageGutter * 2);
    var widest = 1;
    for (var index = 0; index < pages.length; index += 1) {
      widest = Math.max(widest, pages[index].baseWidth);
    }
    fitScale = available / widest;
    for (var item = 0; item < pages.length; item += 1) {
      var entry = pages[item];
      entry.holder.style.width = Math.floor(entry.baseWidth * currentScale()) + "px";
      entry.holder.style.height = Math.floor(entry.baseHeight * currentScale()) + "px";
    }
    renderVisiblePages();
  }

  function setZoom(factor) {
    zoomFactor = Math.min(6, Math.max(0.4, factor));
    if (fitButton) fitButton.classList.toggle("is-active", zoomFactor === 1);
    layout();
  }

  window.pdfjsLib.getDocument(url).promise.then(function (pdfDocument) {
    pdf = pdfDocument;
    pageText = root.getAttribute("data-pdf-page-text") || "{page} / {total}";
    var measured = [];
    for (var index = 1; index <= pdfDocument.numPages; index += 1) {
      measured.push(
        pdfDocument.getPage(index).then(function (page) {
          var viewport = page.getViewport({ scale: 1 });
          return { width: viewport.width, height: viewport.height };
        })
      );
    }
    return Promise.all(measured).then(function (sizes) {
      sizes.forEach(function (size) {
        var holder = window.document.createElement("div");
        holder.className = "pdf-page";
        var canvas = window.document.createElement("canvas");
        holder.appendChild(canvas);
        pagesEl.appendChild(holder);
        pages.push({ holder: holder, canvas: canvas, baseWidth: size.width, baseHeight: size.height, scale: 0, task: null, pending: false });
      });
      layout();
      if (window.IntersectionObserver) {
        observer = new IntersectionObserver(renderVisiblePages, { root: pagesEl, rootMargin: "100% 0px" });
        pages.forEach(function (entry) { observer.observe(entry.holder); });
      }
    });
  }).catch(showError);

  var zoomOut = document.querySelector("[data-pdf-zoom-out]");
  var zoomIn = document.querySelector("[data-pdf-zoom-in]");
  if (zoomOut) zoomOut.addEventListener("click", function () { setZoom(zoomFactor / 1.2); });
  if (zoomIn) zoomIn.addEventListener("click", function () { setZoom(zoomFactor * 1.2); });
  if (fitButton) fitButton.addEventListener("click", function () { setZoom(1); });

  pagesEl.addEventListener("scroll", function () {
    if (scrollTimer) window.clearTimeout(scrollTimer);
    scrollTimer = window.setTimeout(renderVisiblePages, 80);
  });
  window.addEventListener("resize", function () {
    if (resizeTimer) window.clearTimeout(resizeTimer);
    resizeTimer = window.setTimeout(function () {
      pages.forEach(function (entry) { entry.scale = 0; });
      layout();
    }, 150);
  });
})();
