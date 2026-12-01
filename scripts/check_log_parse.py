"""Parse every line of an Nginx access log with the project's NginxLogParser.

Usage (run with the BACKEND venv Python so the ``app`` package and its
dependencies are importable):

    backend\\.venv\\Scripts\\python.exe scripts\\check_log_parse.py <log-path>

Behaviour:
  * Reads the log file (UTF-8, replacement errors) and takes every
    non-blank line.
  * Parses each line with
    ``app.modules.traffic_analysis.parser.NginxLogParser``.
  * Prints the total, parsed and rejected line counts, plus the first
    three rejected lines so failures can be inspected directly.
  * Exits 0 only when NOTHING was rejected; exits 1 when at least one
    line was rejected; exits 2 for usage / file-not-found errors.

The backend directory is added to ``sys.path`` automatically, so the
script can be called from any working directory.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Number of rejected lines to echo before truncating.
_MAX_SHOWN_REJECTED = 3


def _import_parser() -> type:
    """Import NginxLogParser with the backend package on sys.path."""
    backend_dir = Path(__file__).resolve().parents[1] / "backend"
    sys.path.insert(0, str(backend_dir))
    from app.modules.traffic_analysis.parser import NginxLogParser

    return NginxLogParser


def main(argv: list[str]) -> int:
    """Run the check and return the process exit code."""
    if len(argv) != 2:
        print("usage: check_log_parse.py <log-path>", file=sys.stderr)
        return 2

    log_path = Path(argv[1])
    if not log_path.is_file():
        print(f"ERROR: log file not found: {log_path}", file=sys.stderr)
        return 2

    parser_cls = _import_parser()
    parser = parser_cls()

    lines = [
        line
        for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line.strip()
    ]

    rejected = [line for line in lines if parser.parse_line(line) is None]
    parsed_count = len(lines) - len(rejected)

    print(f"total lines:  {len(lines)}")
    print(f"parsed:       {parsed_count}")
    print(f"rejected:     {len(rejected)}")

    for line in rejected[:_MAX_SHOWN_REJECTED]:
        print(f"REJECTED: {line}")

    if len(rejected) > _MAX_SHOWN_REJECTED:
        print(f"... and {len(rejected) - _MAX_SHOWN_REJECTED} more rejected lines")

    return 0 if not rejected else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
