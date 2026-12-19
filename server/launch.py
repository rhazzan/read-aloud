"""Cross-terminal entry point for the local ReadAloud server.

Both wrappers in bin/ call this file, so PowerShell and bash start exactly the
same server with the same options.
"""
from __future__ import annotations

import argparse
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="read_aloud-start",
        description="Start the local ReadAloud server (Ctrl+C to stop).",
    )
    parser.add_argument("--host", default="127.0.0.1", help="Address to listen on.")
    parser.add_argument("--port", type=int, default=8765, help="Port to listen on.")
    parser.add_argument("--reload", action="store_true", help="Restart on source changes.")
    args = parser.parse_args()

    # A friendlier failure than uvicorn's retry loop when the app is already up.
    with socket.socket() as probe:
        if probe.connect_ex((args.host, args.port)) == 0:
            print(
                f"ReadAloud is already running at http://{args.host}:{args.port}",
                file=sys.stderr,
            )
            return 1

    try:
        import uvicorn  # noqa: F401 - checked before printing the startup line
    except ImportError:
        print(
            "ReadAloud: missing Python packages. Run start.bat once to finish setup.",
            file=sys.stderr,
        )
        return 1

    print(f"ReadAloud -> http://{args.host}:{args.port}  (Ctrl+C to stop)")
    uvicorn.run("server.main:app", host=args.host, port=args.port, reload=args.reload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
