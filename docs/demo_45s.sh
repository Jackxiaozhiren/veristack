#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT=/tmp/veristack-launch-demo
rm -rf "$OUT"
printf '\n[1/4] three-stage demo (no API key)\n'
(cd "$ROOT" && uv run veristack demo --out "$OUT" >/dev/null)
printf '[2/4] scan summary\n'
python3 -c "import json;d=json.load(open('$OUT/scan.json'));print('score',d['overall'],'issues',d['issue_count'],'gate',d['quality_gate_passed'])"
printf '[3/4] certification decision\n'
python3 -c "import json;d=json.load(open('$OUT/certification.json'));print(d['status'],'rate',round(d['automation_rate'],3),'bound',round(d['error_upper_bound'],4))"
printf '[4/4] MCP tools\n'
printf '%s\n' '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' | \
  (cd "$ROOT" && uv run veristack mcp --project "$OUT") | \
  python3 -c "import sys,json;print([t['name'] for t in json.loads(sys.stdin.readline())['result']['tools']])"
printf '\nArtifacts: %s\n' "$OUT"
