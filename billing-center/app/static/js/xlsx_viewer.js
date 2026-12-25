/* Read-only spreadsheet preview: renders the first worksheet of an uploaded XLSX file with Univer. */
(function () {
  "use strict";

  var stage = document.querySelector("[data-xlsx-stage]");
  var canvas = document.querySelector("[data-xlsx-viewer]");
  var loading = document.querySelector("[data-xlsx-loading]");
  var errorBox = document.querySelector("[data-xlsx-error]");
  var snapshot = window.BILL_SNAPSHOT;
  if (!stage || !canvas) return;

  function showError(error) {
    if (loading) loading.hidden = true;
    canvas.hidden = true;
    if (errorBox) errorBox.hidden = false;
    if (window.console && error) console.error("[xlsx-preview]", error);
  }

  try {
    var core = window.UniverCore;
    if (!snapshot || !core || !window.UniverSheetsUi) throw new Error("viewer assets are unavailable");

    var chinese = (document.documentElement.lang || "").toLowerCase().indexOf("zh") === 0;
    var locale = chinese ? core.LocaleType.ZH_CN : core.LocaleType.EN_US;
    var packs = chinese
      ? [window.UniverDesignZhCN, window.UniverUiZhCN, window.UniverSheetsZhCN, window.UniverSheetsUiZhCN,
         window.UniverDocsUiZhCN, window.UniverSheetsFormulaUiZhCN, window.UniverSheetsNumfmtUiZhCN]
      : [window.UniverDesignEnUS, window.UniverUiEnUS, window.UniverSheetsEnUS, window.UniverSheetsUiEnUS,
         window.UniverDocsUiEnUS, window.UniverSheetsFormulaUiEnUS, window.UniverSheetsNumfmtUiEnUS];
    var locales = {};
    locales[locale] = core.mergeLocales.apply(core, packs.filter(Boolean));

    var univer = new core.Univer({ locale: locale, locales: locales });
    univer.registerPlugin(window.UniverEngineRender.UniverRenderEnginePlugin);
    univer.registerPlugin(window.UniverEngineFormula.UniverFormulaEnginePlugin);
    univer.registerPlugin(window.UniverUi.UniverUIPlugin, {
      container: canvas,
      header: false,
      toolbar: false,
      contextMenu: false
    });
    univer.registerPlugin(window.UniverDocs.UniverDocsPlugin);
    univer.registerPlugin(window.UniverDocsUi.UniverDocsUIPlugin);
    univer.registerPlugin(window.UniverSheets.UniverSheetsPlugin);
    univer.registerPlugin(window.UniverSheetsUi.UniverSheetsUIPlugin);
    univer.registerPlugin(window.UniverSheetsFormula.UniverSheetsFormulaPlugin);
    univer.registerPlugin(window.UniverSheetsFormulaUi.UniverSheetsFormulaUIPlugin);
    univer.registerPlugin(window.UniverSheetsNumfmt.UniverSheetsNumfmtPlugin);
    univer.registerPlugin(window.UniverSheetsNumfmtUi.UniverSheetsNumfmtUIPlugin);

    var api = window.UniverCoreFacade.FUniver.newAPI(univer);
    // Univer 1.7 returns the workbook synchronously; older releases returned a promise.
    Promise.resolve(api.createWorkbook(snapshot)).then(function (workbook) {
      // Viewer mode keeps selecting, copying, scrolling and zooming, but rejects every change.
      // Each step is optional: a failing permission call must not hide the rendered sheet.
      var steps = [
        function () { return workbook.getWorkbookPermission().setMode("viewer"); },
        function () { return api.setPermissionDialogVisible(false); }
      ];
      return steps.reduce(function (chain, step) {
        return chain.then(function () {
          try {
            return Promise.resolve(step());
          } catch (error) {
            return Promise.reject(error);
          }
        }).catch(function (error) {
          if (window.console) console.warn("[xlsx-preview]", error);
        });
      }, Promise.resolve());
    }).then(function () {
      if (loading) loading.hidden = true;
    }).catch(showError);
  } catch (error) {
    showError(error);
  }
})();
