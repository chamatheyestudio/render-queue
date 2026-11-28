"""
Render Queue: queue up Blender projects and render them one after another in the background.
Built by Matte Black. Runs on Windows, macOS and Linux.

    Render Queue.exe                 open the app
    python app.py --serve 8770       open the same interface in a browser (for testing)
"""
import json
import os
import sys
import threading

import engine as E
import updater as U


def resource(*parts):
    return os.path.join(E.resource_dir(), *parts)


def serve(core, port):
    """Serve the interface and its API on this computer only, for testing in a browser."""
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    from core import Api
    api = Api(core)

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=resource("webui"), **k)

        def log_message(self, *a):
            pass

        def do_POST(self):
            name = self.path.split("/api/", 1)[-1]
            if name.startswith("_") or not callable(getattr(api, name, None)):
                self.send_error(404)
                return
            n = int(self.headers.get("Content-Length") or 0)
            args = json.loads(self.rfile.read(n) or b"[]")
            try:
                result = getattr(api, name)(*args)
                body = json.dumps(result).encode("utf-8")
                self.send_response(200)
            except Exception as exc:
                body = json.dumps({"error": str(exc)}).encode("utf-8")
                self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    core.quit_cb = lambda: os._exit(0)
    print("Render Queue %s on http://127.0.0.1:%d" % (E.APP_VERSION, port), flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


def missing_webview2():
    """Windows without the Edge WebView2 runtime (rare on Windows 10 and 11): say so plainly."""
    url = "https://developer.microsoft.com/microsoft-edge/webview2/#download-section"
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None, "Render Queue needs Microsoft Edge WebView2, which is free and comes with most versions of "
                  "Windows 10 and 11.\n\nThe download page will open now. Install the Evergreen Runtime, then "
                  "open Render Queue again.", "Render Queue", 0x40)
    except Exception:
        pass
    import webbrowser
    webbrowser.open(url)


def run_window(core):
    import webview
    from core import Api
    api = Api(core)
    width, height = 1320, 860
    try:  # fit smaller screens, such as laptops
        scr = webview.screens[0]
        width, height = min(width, int(scr.width * 0.92)), min(height, int(scr.height * 0.88))
    except Exception:
        pass
    window = webview.create_window(
        "Render Queue", url=resource("webui", "index.html"), js_api=api, width=width, height=height,
        min_size=(min(900, width), min(600, height)), background_color="#0e0e11", text_select=False)
    core.window = window

    def quit_app():
        core.force_close = True
        core._cancel_estimates()
        window.destroy()
    core.quit_cb = quit_app

    def on_closing():
        if core.runner.running and not core.force_close:
            core.close_requested = True  # the page asks whether to stop the render
            return False
        core._cancel_estimates()
        return True
    window.events.closing += on_closing

    def on_loaded():
        # Dropping .blend files or folders from Explorer / Finder onto the window
        try:
            from webview.dom import DOMEventHandler

            def on_drop(e):
                files = (e.get("dataTransfer") or {}).get("files") or []
                paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
                if paths:
                    api.add_paths(paths)
            window.dom.document.events.dragover += DOMEventHandler(lambda e: None, True, True)
            window.dom.document.events.drop += DOMEventHandler(on_drop, True, True)
        except Exception:
            pass
    window.events.loaded += on_loaded

    def dark_title_bar():
        # Windows draws the title bar itself; ask for its dark version so it matches the app
        if not E.IS_WIN:
            return
        try:
            import ctypes
            hwnd = window.native.Handle.ToInt32()
            on = ctypes.c_int(1)
            for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (newer, then older Windows 10 builds)
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), ctypes.sizeof(on)) == 0:
                    break
        except Exception:
            pass
    window.events.shown += dark_title_bar

    try:
        webview.start(gui="edgechromium" if E.IS_WIN else None, http_server=True,
                      debug="--debug" in sys.argv, private_mode=False,
                      storage_path=os.path.join(E.data_dir(), "webview"))
    except Exception:
        if E.IS_WIN:
            missing_webview2()
        raise


def main():
    if "--apply-update" in sys.argv:  # the new version putting itself in place
        U.apply_update(sys.argv)
        return
    from core import Core
    core = Core(sys.argv)
    blends = [a for a in sys.argv[1:] if a.lower().endswith(".blend")]
    if blends:
        from core import Api
        Api(core).add_paths(blends)
    if "--serve" in sys.argv:
        i = sys.argv.index("--serve")
        port = int(sys.argv[i + 1]) if i + 1 < len(sys.argv) and sys.argv[i + 1].isdigit() else 8770
        serve(core, port)
    else:
        run_window(core)
    os._exit(0)  # don't wait for background threads


if __name__ == "__main__":
    main()
