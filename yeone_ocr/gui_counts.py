"""Count selected pages once, cancelling superseded scans without calling Tk on a worker."""
import threading


def scan(outbox, sequence, key, work, stop):
    from .gui_run_start import recorded_pages
    from .state import page_marks, target_pages

    pdf, scope, force = key
    if stop.is_set():
        return
    try:
        from .pdfio import parse_pages
        all_pages = target_pages(pdf)
        total = len(all_pages)
        pages = parse_pages(scope, total) if scope else all_pages
        if stop.is_set():
            return
        saved = {n for n in recorded_pages(work) if n <= total}
        count = sum(n in saved for n in pages)
        result = {"target": len(pages), "records": count, "to_read": len(pages) - (0 if force else count)}
    except Exception:  # noqa: BLE001 - malformed scope or an unavailable source must clear stale counts
        if not stop.is_set():
            outbox.put(("counts", sequence, None))
            outbox.put(("pagemap", sequence, None))
        return
    if stop.is_set():
        return
    outbox.put(("counts", sequence, result))
    try:
        marks = page_marks(work, pages, force, have=saved, cancelled=stop.is_set)
        data = {"pages": pages, "marks": marks, "coverage": (pdf, total, saved)}
    except (ValueError, OSError, TypeError, AttributeError):
        data = None
    if not stop.is_set():
        outbox.put(("pagemap", sequence, data))


def request(app, refresh=False):
    state = vars(app)
    if not state.get("_cards_ready") or state.get("_closing"):
        return
    pdf = app.pdf()
    key = (pdf, app.v_pages.get().strip(), bool(app.v_force.get()))
    old = state.get("_counts_key")
    if key == old and not refresh:
        return
    timer = state.pop("_counts_job", None)
    if timer is not None:
        app.after_cancel(timer)
    previous = state.pop("_counts_stop", None)
    if previous is not None:
        previous.set()
    app._counts_seq = sequence = state.get("_counts_seq", 0) + 1
    app._counts_key, app._counts = key, None
    if pdf != (state.get("_ocr_coverage") or (None,))[0]:
        app._ocr_coverage = None
    if not pdf or old != key:
        # During debounce the previous strip must not identify pages in the new selection.
        app._strip_pages, app._strip_marks, app._strip_cells = [], {}, (1, [])
        tip = state.get("_strip_tip")
        if tip is not None and tip.text:
            tip.text = ""
            tip._leave()
    if not pdf:
        return
    app._counts_stop = stop = threading.Event()
    work = app.work()

    def launch():
        if stop.is_set() or state.get("_closing"):
            return
        state.pop("_counts_job", None)
        threading.Thread(target=scan, args=(app.q, sequence, key, work, stop),
                         name="book-counts", daemon=True).start()

    if not refresh and old and old[0] == pdf and old[1] != key[1]:
        app._counts_job = app.after(130, launch)
    else:
        launch()
