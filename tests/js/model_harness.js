// A stand-in for the browser, just large enough to run the Models page's script
// (the one the page ends with: kalshi_betting/model_page.py's _SCRIPT) under a
// plain JavaScript runtime: node (CI) or JavaScriptCore's jsc (macOS). Driven
// by tests/test_model_page.py's _run_page_script, which appends the ids the
// page holds (__IDS), those its markup hides (__HIDDEN), the choice each menu
// opens on (__VALUES), whether the chart library loaded (__NO_PLOTLY), the
// script itself and a list of steps.
// It checks the script's own logic, which view it shows for each choice and
// which charts it asks Plotly to resize, not a browser's rendering or layout.
//
// getElementById returns null for an id the page does not hold, as a
// browser's does, so a script that reaches a missing element fails the run.
// A menu keeps the change listeners added to it; a ["choose", id, value] step
// sets its value and calls them, as choosing an option does. Plotly's
// Plots.resize is recorded, in order, and does nothing; with __NO_PLOTLY the
// global Plotly is not defined at all, as when the chart library did not load.
// A ["snap", name] step records, for every element the page holds, whether it
// is hidden, and the charts asked to resize since the snapshot before.
// ES5, which both runtimes have.

var __emit = (typeof print === 'function') ? print : function(s) { console.log(s); };
var __IDS = {};
var __HIDDEN = {};
var __VALUES = {};
var __NO_PLOTLY = false;
var __elements = {};
var __resized = [];
var __snaps = {};
var __global = (function() { return this; })();

// Makes the page's elements and the globals the script reads
function __install() {
  Object.keys(__IDS).forEach(function(id) {
    __elements[id] = {
      id: id,
      hidden: !!__HIDDEN[id],
      value: (__VALUES[id] === undefined) ? '' : __VALUES[id],
      listeners: [],
      addEventListener: function(type, fn) {
        if (type === 'change') { this.listeners.push(fn); }
      }
    };
  });
  __global.document = {
    getElementById: function(id) { return __elements[id] || null; }
  };
  if (!__NO_PLOTLY) {
    __global.Plotly = {
      Plots: { resize: function(el) { __resized.push(el.id); } }
    };
  }
}

// Runs the steps in order, then prints the snapshots as JSON on the last line
function __step(steps) {
  steps.forEach(function(step) {
    if (step[0] === 'choose') {
      var el = __elements[step[1]];
      el.value = step[2];
      el.listeners.slice().forEach(function(fn) { fn({ target: el }); });
    } else if (step[0] === 'snap') {
      var hidden = {};
      Object.keys(__elements).forEach(function(id) { hidden[id] = __elements[id].hidden; });
      __snaps[step[1]] = { hidden: hidden, resized: __resized.slice() };
      __resized = [];
    }
  });
  __emit(JSON.stringify(__snaps));
}
