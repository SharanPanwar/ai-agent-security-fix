"""Start the Approval Desk:  python -m desk  [--port 8765] [--no-browser] [--data-dir desk_data] [--seed-demo]"""

import argparse
import secrets
import webbrowser

from .core import Desk
from .server import make_server


def main():
    parser = argparse.ArgumentParser(description="Approval Desk and AI agent governance dashboard")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--data-dir", default="desk_data", help="where the audit log and policy history are saved")
    parser.add_argument("--memory-only", action="store_true", help="do not save anything to disk")
    parser.add_argument("--seed-demo", action="store_true", help="add a few fixed demo requests so every tab has something to show")
    args = parser.parse_args()

    key = secrets.token_urlsafe(16)  # the reviewer key; a new one every start
    governance_key = secrets.token_urlsafe(16)  # a separate key, only for activating a policy
    desk = Desk(data_dir=None if args.memory_only else args.data_dir)
    if args.seed_demo:
        from .demo import seed
        seed(desk)
    server = make_server(desk, key, port=args.port, governance_key=governance_key)
    url = f"http://127.0.0.1:{args.port}/?key={key}"
    print("Approval Desk is running. Open this link (it holds your reviewer key):")
    print(url)
    print(f"Governance key (needed only to activate a policy): {governance_key}")
    print("Saved to: " + ("nothing (memory only)" if args.memory_only else f"{args.data_dir}/ (audit log and policy history; pending requests are NOT saved)"))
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
