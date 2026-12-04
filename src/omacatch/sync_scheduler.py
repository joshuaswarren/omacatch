"""Live tailnet sync scheduler: push debounced 2 s after a local save, pull
every 5 s, with a dirty/pending flag so edits are never dropped.

Design (review round 2):
- `note_saved()` marks the scheduler DIRTY and arms the 2 s push debounce.
- If the debounce fires while a worker is in flight, the push is re-armed
  instead of dropped.
- If a push/pull fails (service unreachable), DIRTY stays set and the push
  is retried: on worker completion and on every pull cycle.
- The worker thread runs PURE HTTP only: the bundle is exported on the
  thread that owns the Store (main), and the remote bundle is merged back
  on the main loop via `glib.idle_add` (SQLite connections are
  main-thread-only here).

GLib is injectable (`glib=`) so the retry state machine is unit-testable
headless with a fake clock/callback recorder.
"""

from __future__ import annotations


class SyncScheduler:
    PUSH_DEBOUNCE_MS = 2000
    PULL_INTERVAL_MS = 5000

    def __init__(self, store, cfg, on_state, glib,
                 push_debounce_ms=None, pull_interval_ms=None,
                 export_bundle=None):
        self.store = store
        self.cfg = cfg
        self._on_state = on_state
        self._glib = glib  # required: real GLib or a headless fake
        # None exports on the main thread (legacy); when set, the export runs
        # inside the worker on its own connection.
        self._export = export_bundle
        self.PUSH_DEBOUNCE_MS = push_debounce_ms or self.PUSH_DEBOUNCE_MS
        self.PULL_INTERVAL_MS = pull_interval_ms or self.PULL_INTERVAL_MS
        self._push_source = None
        self._pull_source = None
        self._worker = None
        self._dirty = False
        self._stopped = False
        self._pull_source = self._glib.timeout_add(
            self.PULL_INTERVAL_MS, self._pull_tick)

    # -- public ----------------------------------------------------------

    def note_saved(self) -> None:
        """A local save committed: dirty + arm the debounced push."""
        self._dirty = True
        if self._stopped:
            return
        if self._push_source is not None:
            return  # already armed; it will pick up the new dirty state
        self._push_source = self._glib.timeout_add(self.PUSH_DEBOUNCE_MS,
                                                   self._do_push)

    def stop(self) -> None:
        """Cancel timers; a stopped scheduler ignores every tick."""
        self._stopped = True
        self._dirty = False
        for source in (self._push_source, self._pull_source):
            if source is not None:
                self._glib.source_remove(source)
        self._push_source = self._pull_source = None

    # -- timers ----------------------------------------------------------

    def _pull_tick(self) -> bool:
        if self._stopped:
            return False
        if self._dirty:
            self._start("push")  # a pending edit goes out on this cycle too
        self._start("pull")
        return True  # keep the interval

    def _do_push(self) -> bool:
        self._push_source = None
        if self._stopped:
            return False
        if self._worker is not None and self._worker.is_alive():
            # in flight: re-arm instead of dropping the pending edits
            self._push_source = self._glib.timeout_add(self.PUSH_DEBOUNCE_MS,
                                                       self._do_push)
            return False
        self._start("push")
        return False

    # -- worker ----------------------------------------------------------

    def _start(self, what: str) -> None:
        import threading

        if self._stopped:
            return
        if self._worker is not None and self._worker.is_alive():
            return  # one flight at a time; the next tick catches up
        from . import sync_client

        if self._export is not None:
            export = self._export  # runs inside the worker on its own connection
            local_bundle = None
        else:
            # Store lives on the main thread (sqlite check_same_thread):
            # export HERE and only for a push; a pull has nothing to send.
            local_bundle = self.store.export_bundle() if what == "push" else None
            export = None

        def work():
            try:
                if what == "push":
                    payload = local_bundle if export is None else export()
                    bundle = sync_client.post_bundle(self.cfg, payload)
                    self._dirty = False  # uploaded; pending edits are out
                else:
                    bundle = sync_client.get_bundle(self.cfg)
                self._glib.idle_add(self._apply, None, bundle, what)
            except Exception as e:  # unreachable service is normal, never fatal
                self._glib.idle_add(self._apply, e, None, what)

        self._worker = threading.Thread(target=work, daemon=True)
        self._worker.start()

    def _apply(self, error, bundle, what: str) -> bool:
        self._worker = None
        from . import sync as syncmod

        if error is not None:
            self._on_state("cannot reach sync service")
            if self._dirty and what == "push" and not self._stopped:
                # failed upload: retry after the usual debounce
                self._push_source = self._glib.timeout_add(
                    self.PUSH_DEBOUNCE_MS, self._do_push)
            return False
        summary = syncmod.merge_into(self.store, bundle)
        if summary.get("created") or summary.get("updated") or summary.get("conflicted"):
            self._on_state("notes-changed")
        if self._dirty and not self._stopped:
            # more edits landed while this flight ran: push again
            self._push_source = self._glib.timeout_add(self.PUSH_DEBOUNCE_MS,
                                                       self._do_push)
        self._on_state("synced")
        return False
