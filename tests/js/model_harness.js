// A stand-in for the browser, just large enough to run the Models page's script
// (the one the page ends with: kalshi_betting/model_page.py's _SCRIPT) under a
// plain JavaScript runtime: node (CI) or JavaScriptCore's jsc (macOS). Driven
// by tests/test_model_page.py's _run_page_script, which appends the ids the
// page holds (__IDS), those its markup hides (__HIDDEN), the choice each menu
// opens on (__VALUES), the panels of the chart of dots (__PANELS), whether
// the chart library loaded (__NO_PLOTLY), the script itself and a list of
// steps.
// It checks the script's own logic, which view it shows for each choice,
// which charts it asks Plotly to resize, which dots and row names it asks
// Plotly to show, how it opens and sorts a pop-up and which definition it shows
// for the pointer's place, not a browser's rendering or layout.
//
// getElementById returns null for an id the page does not hold, as a
// browser's does, so a script that reaches a missing element fails the run.
// An element keeps the listeners added to it; a ["choose", id, value] step
// sets a menu's value and calls its change listeners, as choosing an option
// does, and a ["click", id] step calls an element's click listeners. A pop-up's
// rows (__TABLES) are made of cells that hold only the figure they are sorted
// by, and a row added again moves to the end, as in a browser. Plotly's
// Plots.resize and update are recorded, in order, and do nothing; with
// __NO_PLOTLY the global Plotly is not defined at all, as when the chart library did not load,
// and no chart has a plot. A chart of dots has one drag area for each of its
// panels, which querySelector finds by the panel's subplot id, as Plotly marks
// them: panel n's (the first is 0) is __PLOT moved right by n times
// __PANEL.step pixels and __PANEL.width wide. The window is __WINDOW's size and
// every box beside the pointer is __BOX's size, all in pixels. A
// ["move", id, x, y] step moves the pointer over a chart to that place in the
// window, ["leave", id] takes it off the chart and ["scroll"] scrolls; a
// ["scroll", n] step scrolls the row of panels n pixels to the right, which
// moves every panel left.
// A table cell whose box says what it holds (__DESCRIBED) has no id: a
// ["point", n] step rests the pointer on the nth one, at __CELL, and
// ["unpoint", n] takes it off. Closing a pop-up calls its close listeners.
// A ["snap", name] step records, for every element the page holds, whether it
// is hidden, the charts asked to resize and the updates asked for (the chart,
// which of its traces show and each panel's row names) since the snapshot
// before, the pop-ups that are open, each header's sort direction, each pop-up's rows in
// order and where each box the script has placed sits, as [left, top], and the
// id of the pop-up it was put in, or "body".
// ES5, which both runtimes have.

var __emit = (typeof print === 'function') ? print : function(s) { console.log(s); };
var __IDS = {};
var __HIDDEN = {};
var __VALUES = {};
var __TABLES = {};
var __PANELS = {};
var __NO_PLOTLY = false;
var __PLOT = { left: 200, top: 200, bottom: 600, height: 400 };
var __PANEL = { step: 300, width: 150 };
var __scrolled = 0;
var __WINDOW = { innerWidth: 1200, innerHeight: 700, listeners: [] };
var __CELL = { left: 40, top: 300, bottom: 330 };
var __DESCRIBED = [];
var __cells = [];
var __BOX = { width: 330, height: 120 };
var __elements = {};
var __resized = [];
var __updates = [];
var __snaps = {};
var __global = (function() { return this; })();

// One row of a pop-up's table, from the figure each of its cells holds
function __row(figures) {
  return {
    figures: figures,
    cells: figures.map(function(figure) {
      return { getAttribute: function() { return figure; } };
    })
  };
}

// Where the drag area of a chart's panel n (0 for the first) is in the window
function __panel(n) {
  var left = __PLOT.left + n * __PANEL.step - __scrolled;
  return {
    left: left, right: left + __PANEL.width,
    top: __PLOT.top, bottom: __PLOT.bottom, height: __PLOT.height
  };
}

// Makes the page's elements and the globals the script reads
function __install() {
  Object.keys(__IDS).forEach(function(id) {
    __elements[id] = {
      id: id,
      hidden: !!__HIDDEN[id],
      value: (__VALUES[id] === undefined) ? '' : __VALUES[id],
      open: false,
      sorted: 'none',
      rows: (__TABLES[id] || []).map(__row),
      style: {},
      offsetWidth: __BOX.width,
      offsetHeight: __BOX.height,
      listeners: { change: [], click: [], close: [], mousemove: [], mouseleave: [] },
      querySelector: function(what) {
        var asked = /^\.nsewdrag\[data-subplot="([a-z0-9]+)"\]$/.exec(what);
        var n = asked ? (__PANELS[id] || []).indexOf(asked[1]) : -1;
        if (__NO_PLOTLY || n < 0) { return null; }
        return { getBoundingClientRect: function() { return __panel(n); } };
      },
      addEventListener: function(type, fn) { this.listeners[type].push(fn); },
      showModal: function() { this.open = true; },
      close: function() {
        this.open = false;
        this.listeners.close.slice().forEach(function(fn) { fn({}); });
      },
      getAttribute: function() { return this.sorted; },
      setAttribute: function(name, value) {
        if (name === 'aria-sort') { this.sorted = value; }
      },
      appendChild: function(row) {
        if (row.id) { row.parentNode = this; return; }
        this.rows.splice(this.rows.indexOf(row), 1);
        this.rows.push(row);
      }
    };
  });
  var body = { id: 'body', appendChild: function(box) { box.parentNode = this; } };
  Object.keys(__elements).forEach(function(id) { __elements[id].parentNode = body; });
  // Each cell: the id of its box, and the id of the pop-up it is in, or null
  __cells = __DESCRIBED.map(function(cell) {
    return {
      listeners: { mouseenter: [], mouseleave: [] },
      addEventListener: function(type, fn) { this.listeners[type].push(fn); },
      getAttribute: function(name) { return name === 'aria-describedby' ? cell[0] : null; },
      getBoundingClientRect: function() { return __CELL; },
      closest: function(what) {
        return (what === 'dialog' && cell[1]) ? __elements[cell[1]] : null;
      }
    };
  });
  __global.document = {
    body: body,
    getElementById: function(id) { return __elements[id] || null; },
    querySelectorAll: function(what) {
      return what === '[aria-describedby^="tip-"]' ? __cells : [];
    }
  };
  __WINDOW.addEventListener = function(type, fn) {
    if (type === 'scroll') { this.listeners.push(fn); }
  };
  __global.window = __WINDOW;
  if (!__NO_PLOTLY) {
    __global.Plotly = {
      Plots: { resize: function(el) { __resized.push(el.id); } },
      update: function(el, data, layout) {
        __updates.push([el.id, data.visible, layout]);
      }
    };
  }
}

// Runs the steps in order, then prints the snapshots as JSON on the last line
function __step(steps) {
  steps.forEach(function(step) {
    if (step[0] === 'choose') {
      var el = __elements[step[1]];
      el.value = step[2];
      el.listeners.change.slice().forEach(function(fn) { fn({ target: el }); });
    } else if (step[0] === 'click') {
      var clicked = __elements[step[1]];
      clicked.listeners.click.slice().forEach(function(fn) { fn({ target: clicked }); });
    } else if (step[0] === 'move' || step[0] === 'leave') {
      var over = __elements[step[1]].listeners;
      (step[0] === 'move' ? over.mousemove : over.mouseleave).slice().forEach(function(fn) {
        fn({ clientX: step[2], clientY: step[3] });
      });
    } else if (step[0] === 'point' || step[0] === 'unpoint') {
      var cell = __cells[step[1]].listeners;
      (step[0] === 'point' ? cell.mouseenter : cell.mouseleave).slice().forEach(function(fn) {
        fn({});
      });
    } else if (step[0] === 'scroll') {
      __scrolled += step[1] || 0;
      __WINDOW.listeners.slice().forEach(function(fn) { fn({}); });
    } else if (step[0] === 'snap') {
      var hidden = {}, open = [], sorted = {}, rows = {}, placed = {}, host = {};
      Object.keys(__elements).forEach(function(id) {
        var element = __elements[id];
        hidden[id] = element.hidden;
        sorted[id] = element.sorted;
        if (element.open) { open.push(id); }
        if (element.style.top) {
          placed[id] = [element.style.left, element.style.top];
          host[id] = element.parentNode.id;
        }
        if (__TABLES[id]) {
          rows[id] = element.rows.map(function(row) { return row.figures; });
        }
      });
      __snaps[step[1]] = {
        hidden: hidden, resized: __resized.slice(), updates: __updates.slice(), open: open,
        sorted: sorted, rows: rows, placed: placed, host: host
      };
      __resized = [];
      __updates = [];
    }
  });
  __emit(JSON.stringify(__snaps));
}
