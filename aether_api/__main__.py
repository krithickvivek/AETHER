"""Start the API:  python -m aether_api   (always on 127.0.0.1; there is deliberately no --host option)."""

import argparse
import json
import os
import sys

from aether_api import BIND_HOST, DEFAULT_PORT, DEV_PORT


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m aether_api", description="AETHER web API.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port to listen on (default {DEFAULT_PORT})")
    parser.add_argument("--dev", action="store_true",
                        help=f"also accept the Vite development server at localhost:{DEV_PORT}")
    parser.add_argument("--dev-port", type=int, default=DEV_PORT,
                        help=f"with --dev: the port of the Vite server whose origin is accepted (default {DEV_PORT}); "
                             "lets browser tests run beside your own development servers")
    parser.add_argument("--read-only", action="store_true",
                        help="refuse every write (POST /runs answers 405 writes_disabled); also set by AETHER_API_READ_ONLY=1")
    parser.add_argument("--dump-openapi", action="store_true",
                        help="print the OpenAPI document (for generating TypeScript types) and exit")
    args = parser.parse_args(argv)

    from aether_api.app import create_app
    from aether_api.security import SecuritySettings

    read_only = args.read_only or os.environ.get("AETHER_API_READ_ONLY", "").strip().lower() in ("1", "true", "yes")
    app = create_app(SecuritySettings(port=args.port, dev=args.dev, dev_port=args.dev_port, read_only=read_only))
    if args.dump_openapi:
        json.dump(app.openapi(), sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return 0

    import uvicorn

    mode = "read-only" if read_only else "writes enabled: POST /runs"
    print(f"AETHER API on http://{BIND_HOST}:{args.port}/api/v1/health ({mode}; Ctrl+C to stop)")
    uvicorn.run(app, host=BIND_HOST, port=args.port, server_header=False, access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
