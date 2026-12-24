"""QuakeWatch in its own desktop window: `quakewatch desktop`."""
import logging
import os
import threading
import time
from pathlib import Path

log = logging.getLogger("quakewatch")

ICON = Path(__file__).with_name("icon.ico")
# Let the alarm sound without a click first, and keep the page at full speed when hidden.
BROWSER_FLAGS = ("--autoplay-policy=no-user-gesture-required "
                 "--disable-background-timer-throttling --disable-renderer-backgrounding "
                 "--disable-backgrounding-occluded-windows")
ON_TOP_S = 60


def current_alerts(state):
    """A key for each alert in force, from the same state the dashboard shows."""
    keys = {("event", e["id"]) for e in state["events"] if e["alerted"] and e["status"] == "active"
            and state["now"] - e["home"]["s_arrival"] < ON_TOP_S}
    own = state["local"] and state["local"]["alert"]
    return keys | ({("own", own["time"])} if own else set())


def raise_on_alert(state, window, stop, every=.3):
    """Bring the window to the front once for each alert, even if it was minimised."""
    seen, release = set(), None
    while not stop.wait(every):
        try:
            new = current_alerts(state()) - seen
            if new:
                seen |= new
                window.restore()
                window.show()
                window.on_top = True
                release = time.monotonic() + ON_TOP_S
            elif release and time.monotonic() > release:
                window.on_top, release = False, None
        except Exception:
            log.exception("could not bring the window to the front")


def run(url, state, stop):
    """Show the window. Returns when the user closes it."""
    try:
        import webview
    except ImportError:
        raise SystemExit('The desktop window needs one more package: pip install "quakewatch[desktop]"')
    os.environ["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = BROWSER_FLAGS
    window = webview.create_window(
        "QuakeWatch", url + "/?desktop", width=1180, height=800, min_size=(420, 480),
        background_color="#11161a", confirm_close=True,
        localization={"global.quitConfirmation": "Close QuakeWatch? It will stop watching for "
                      "earthquakes. To keep it watching, minimise it instead."})
    webview.start(raise_on_alert, (state, window, stop), icon=str(ICON))
    stop.set()


def main():
    """Entry point without a console window, so errors go to a file and a message box."""
    from . import cli
    folder = Path.home() / ".cache" / "quakewatch"
    folder.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(filename=folder / "desktop.log", filemode="w", encoding="utf-8",
                        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    import sys
    try:
        cli.main([*sys.argv[1:], "desktop"])
    except (Exception, SystemExit) as e:
        if isinstance(e, SystemExit) and not e.code:
            return
        log.exception("stopped")
        import tkinter.messagebox
        tkinter.Tk().withdraw()
        tkinter.messagebox.showerror("QuakeWatch", f"QuakeWatch could not start.\n\n{e}")
