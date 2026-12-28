"""Start the Approval Desk:  python -m desk  [--port 8765] [--no-browser]"""

import argparse
import secrets
import webbrowser

from .core import Desk
from .server import make_server


def main():
    parser = argparse.ArgumentParser(description="Approval Desk for the sales assistant")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    key = secrets.token_urlsafe(16)  # the reviewer key; a new one every start
    server = make_server(Desk(), key, port=args.port)
    url = f"http://127.0.0.1:{args.port}/?key={key}"
    print("Approval Desk is running. Open this link (it holds your reviewer key):")
    print(url)
    print("Press Ctrl+C to stop.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


main()
