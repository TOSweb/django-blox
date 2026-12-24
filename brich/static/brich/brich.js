/* brich -- turns a <textarea data-brich> into a HugeRTE editor.
 *
 * The widget emits one <script src> per field, so this file is executed once
 * per editor on the page. Everything below the guard runs exactly once; the
 * later copies return immediately.
 *
 * Nothing here knows about the project it is dropped into. The only contract
 * is the two data attributes the Python widget writes.
 */
(function () {
  "use strict";

  if (window.brich) { return; }
  var brich = window.brich = {};

  /* Where the vendored bundle sits, derived from this file's own URL rather
   * than from a setting -- STATIC_URL differs between projects and between
   * debug and collected static, and a hardcoded path is wrong in one of them. */
  var here = document.currentScript && document.currentScript.src;
  var base = here ? here.replace(/brich\.js(\?.*)?$/, "hugerte") : "/static/brich/hugerte";

  var loading = null;

  function core() {
    if (loading) { return loading; }
    loading = new Promise(function (resolve, reject) {
      if (window.hugerte) { resolve(window.hugerte); return; }
      var s = document.createElement("script");
      s.src = base + "/hugerte.min.js";
      s.onload = function () { resolve(window.hugerte); };
      s.onerror = function () { reject(new Error("brich: cannot load " + s.src)); };
      document.head.appendChild(s);
    });
    return loading;
  }

  function dark() {
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  }

  /* The sibling that gates this field, inside the same formset row.
   *
   * A formset names its controls "blocks-2-body" and "blocks-2-kind", so the
   * sibling is this field's own name with the last segment swapped. Searching
   * the form for [name$="-kind"] instead would find row 0's select from row 2
   * and gate every row on the first one's value. */
  function sibling(ta, field) {
    var name = ta.name.replace(/[^-]+$/, field);
    var scope = ta.form || document;
    return scope.querySelector('[name="' + name + '"]');
  }

  function open(ta, gate) {
    if (!gate) { return true; }
    var sib = sibling(ta, gate.field);
    /* No sibling means the gate cannot decide. Edit rather than refuse: a
     * renamed field should cost the gate, not the editor. */
    if (!sib) { return true; }
    var value = sib.value;
    if (gate.only) { return gate.only.indexOf(value) !== -1; }
    if (gate.unless) { return gate.unless.indexOf(value) === -1; }
    return true;
  }

  function attach(ta, config) {
    return core().then(function (hugerte) {
      var options = {};
      for (var k in config) { if (config.hasOwnProperty(k)) { options[k] = config[k]; } }
      options.target = ta;
      options.base_url = base;
      /* Only the .min files are vendored. Without this HugeRTE asks for
       * plugin.js and every plugin 404s while the editor still draws, so the
       * toolbar comes up with half its buttons missing and no error on it. */
      options.suffix = ".min";
      options.skin = dark() ? "oxide-dark" : "oxide";
      options.content_css = dark() ? "dark" : "default";
      options.setup = function (editor) {
        ta.brichEditor = editor;
        /* Write back on every change, not only on submit. Blox's "Add row"
         * and the filter bar both read textarea values straight from the DOM. */
        editor.on("change keyup", function () { editor.save(); });
      };
      return hugerte.init(options);
    }).catch(function (err) {
      /* Leave the plain textarea in place. It still submits, so a failed
       * editor costs formatting, not the user's text. */
      if (window.console) { console.error(err); }
    });
  }

  function detach(ta) {
    var editor = ta.brichEditor;
    if (!editor) { return; }
    editor.save();          // content back into the textarea before it goes
    editor.remove();
    ta.brichEditor = null;
  }

  function apply(ta) {
    var config;
    try { config = JSON.parse(ta.getAttribute("data-brich") || "{}"); }
    catch (e) { config = {}; }

    var gate = null;
    try {
      var raw = ta.getAttribute("data-brich-gate");
      if (raw) { gate = JSON.parse(raw); }
    } catch (e) { gate = null; }

    if (gate && !ta.brichWired) {
      var sib = sibling(ta, gate.field);
      if (sib) {
        sib.addEventListener("change", function () { apply(ta); });
        ta.brichWired = true;
      }
    }

    var want = open(ta, gate);
    var has = !!ta.brichEditor;
    if (want === has) { return; }
    if (want) { attach(ta, config); } else { detach(ta); }
  }

  function upgrade(root) {
    var found = (root || document).querySelectorAll("textarea[data-brich]");
    for (var i = 0; i < found.length; i++) {
      var ta = found[i];
      /* The inline template row. form.html keeps it inside <template> and
       * string-replaces __prefix__ when a row is added, so it is not in the
       * document -- but a project that renders it differently would upgrade a
       * row that is never submitted and then clone the editor's DOM into
       * every new one. */
      if (ta.name.indexOf("__prefix__") !== -1) { continue; }
      if (ta.brichSeen) { continue; }
      ta.brichSeen = true;
      apply(ta);
    }
  }
  brich.upgrade = upgrade;

  function watch() {
    upgrade(document);
    /* Rows added by "Add row" arrive after load, so a one-shot pass on
     * DOMContentLoaded would leave every added row a plain textarea. */
    if (!window.MutationObserver) { return; }
    new MutationObserver(function (records) {
      for (var i = 0; i < records.length; i++) {
        var added = records[i].addedNodes;
        for (var j = 0; j < added.length; j++) {
          if (added[j].nodeType === 1) { upgrade(added[j]); }
        }
      }
    }).observe(document.body, { childList: true, subtree: true });
  }

  /* Every editor's content is written back on submit as well as on change:
   * a form submitted by script, or by Enter in another field, may never fire
   * the editor's own blur. */
  document.addEventListener("submit", function () {
    if (window.hugerte && window.hugerte.triggerSave) { window.hugerte.triggerSave(); }
  }, true);

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", watch);
  } else {
    watch();
  }
})();
