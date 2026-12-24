from __future__ import annotations

import os
from pathlib import Path

_server = None


def run(port=8765, outdir=None, ffmpeg=None, quickjs=None, build_commit=None):
    """Start the Flask app on loopback for the Android WebView."""
    global _server
    if ffmpeg and Path(ffmpeg).is_file():
        os.environ["SCRAPIX_FFMPEG"] = str(ffmpeg)
    if quickjs and Path(quickjs).is_file():
        os.environ["SCRAPIX_QUICKJS"] = str(quickjs)
    if build_commit:
        os.environ["SCRAPIX_BUILD_COMMIT"] = str(build_commit)

    from werkzeug.serving import make_server
    from scrapix.web import create_app

    port = int(port)
    output = Path(outdir) if outdir else Path.home() / "downloads" / "scrapix"
    pdf_store = output.parent / "pdfs" if outdir else None
    pdf_inbox = output.parent / "pdf_inbox" if outdir else None
    app = create_app(
        output,
        allowed_hosts={f"127.0.0.1:{port}", f"localhost:{port}"},
        pdf_store=pdf_store,
        pdf_inbox=pdf_inbox,
    )
    _server = make_server("127.0.0.1", port, app, threaded=True)
    _server.serve_forever()


def stop():
    global _server
    server, _server = _server, None
    if server is not None:
        server.shutdown()
