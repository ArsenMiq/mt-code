"""Command-line entry point that starts the HTTP server."""

import argparse

from sample_app.api import create_app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    app = create_app()
    app.run(port=args.port)


if __name__ == "__main__":
    main()
