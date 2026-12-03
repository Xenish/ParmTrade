#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ -n "${PYTHON:-}" ]]; then python_cmd=("$PYTHON"); elif [[ -x /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 ]]; then python_cmd=(arch -x86_64 /Library/Frameworks/Python.framework/Versions/3.13/bin/python3); else python_cmd=(python3); fi
case "${1:-all}" in
  extract) "${python_cmd[@]}" -B extract.py ;;
  analyze) "${python_cmd[@]}" -B analyze.py && "${python_cmd[@]}" -B oracle_trace.py ;;
  all) "${python_cmd[@]}" -B extract.py && "${python_cmd[@]}" -B analyze.py && "${python_cmd[@]}" -B oracle_trace.py ;;
  *) exit 2 ;;
esac
