/* Playback controller for the live spider view. Owns the queue, walk/read
   phases, reduced-motion sequence and timer lifecycle. It never touches DOM. */
(function () {
  "use strict";

  var WALK_MS = 600;
  var READ_MS = 1400;
  var MAX_TRAIL = 8;

  function noop() {}

  function create(options) {
    options = options || {};
    var hooks = {
      onStart: options.onStart || noop,
      onWalk: options.onWalk || noop,
      onRead: options.onRead || noop,
      onReadEnd: options.onReadEnd || noop,
      onReducedPage: options.onReducedPage || noop,
      onReset: options.onReset || noop,
      onFinish: options.onFinish || noop,
    };
    var reducedMotion = options.reducedMotion || function () { return false; };
    var hasPage = options.hasPage || function () { return true; };
    var state = {
      queue: [],
      played: {},
      currentPageId: null,
      playbackActive: false,
      phase: "idle",
      playIndex: 0,
      playTotal: 0,
      token: 0,
      walkTimer: null,
      readTimer: null,
      destroyed: false,
    };

    function snapshot() {
      return {
        queue: state.queue.slice(),
        played: Object.keys(state.played),
        currentPageId: state.currentPageId,
        playbackActive: state.playbackActive,
        phase: state.phase,
        playIndex: state.playIndex,
        playTotal: state.playTotal,
        walkTimer: state.walkTimer,
        readTimer: state.readTimer,
        destroyed: state.destroyed,
      };
    }

    function clearTimers() {
      if (state.walkTimer) {
        clearTimeout(state.walkTimer);
        state.walkTimer = null;
      }
      if (state.readTimer) {
        clearTimeout(state.readTimer);
        state.readTimer = null;
      }
    }

    function live(token) {
      return !state.destroyed && token === state.token;
    }

    function finish() {
      if (state.destroyed) return;
      clearTimers();
      // Invalidate callbacks that were already queued when playback ended.
      state.token += 1;
      state.playbackActive = false;
      state.phase = "idle";
      state.playIndex = 0;
      state.playTotal = 0;
      hooks.onFinish(state.currentPageId, snapshot());
    }

    function next(token) {
      if (!live(token)) return;
      var nextId = state.queue.shift();
      if (nextId === undefined) {
        finish();
        return;
      }
      if (!hasPage(nextId)) {
        next(token);
        return;
      }
      state.played[nextId] = true;
      state.currentPageId = nextId;
      state.playIndex += 1;
      state.phase = "walk";
      hooks.onWalk(nextId, snapshot());
      state.walkTimer = setTimeout(function () {
        if (!live(token)) return;
        state.walkTimer = null;
        state.phase = "read";
        hooks.onRead(nextId, snapshot());
        state.readTimer = setTimeout(function () {
          if (!live(token)) return;
          state.readTimer = null;
          state.phase = "idle";
          hooks.onReadEnd(nextId, snapshot());
          next(token);
        }, READ_MS);
      }, WALK_MS);
    }

    function reduced(token, ids) {
      var pages = ids.filter(hasPage);
      state.queue = [];
      if (!pages.length) {
        finish();
        return;
      }
      pages.forEach(function (id, index) {
        if (!live(token)) return;
        state.played[id] = true;
        state.currentPageId = id;
        state.playIndex = index + 1;
        state.phase = "read";
        hooks.onReducedPage(id, index, snapshot());
      });
      if (!live(token)) return;
      finish();
    }

    function start(ids, startOptions) {
      if (state.destroyed || !ids || !ids.length) return;
      var list = startOptions && startOptions.initial ? ids.slice(-MAX_TRAIL) : ids;
      state.queue = list.filter(function (id) { return !state.played[id]; });
      if (!state.queue.length) {
        finish();
        return;
      }
      clearTimers();
      state.token += 1;
      var token = state.token;
      state.playbackActive = true;
      state.phase = "idle";
      state.playIndex = 0;
      state.playTotal = state.queue.length;
      hooks.onStart(snapshot());
      if (reducedMotion()) {
        reduced(token, state.queue.slice());
        return;
      }
      next(token);
    }

    function append(ids) {
      if (state.destroyed || !state.playbackActive || !ids) return 0;
      var extra = ids.filter(function (id) {
        return !state.played[id] && state.queue.indexOf(id) === -1;
      });
      state.queue = state.queue.concat(extra);
      state.playTotal += extra.length;
      return extra.length;
    }

    function replay(ids) {
      if (state.destroyed || !ids || !ids.length) return;
      clearTimers();
      state.token += 1;
      state.queue = [];
      state.played = {};
      state.currentPageId = null;
      state.playbackActive = false;
      state.phase = "idle";
      state.playIndex = 0;
      state.playTotal = 0;
      hooks.onReset(snapshot());
      start(ids, { initial: true });
    }

    function destroy() {
      if (state.destroyed) return;
      state.destroyed = true;
      state.token += 1;
      clearTimers();
      state.queue = [];
      state.playbackActive = false;
      state.phase = "idle";
    }

    return {
      start: start,
      append: append,
      replay: replay,
      destroy: destroy,
      snapshot: snapshot,
      pageId: function () { return state.currentPageId; },
      active: function () { return state.playbackActive; },
      phase: function () { return state.phase; },
      index: function () { return state.playIndex; },
      total: function () { return state.playTotal; },
    };
  }

  window.SpiderPlayback = { create: create, WALK_MS: WALK_MS, READ_MS: READ_MS };
})();
