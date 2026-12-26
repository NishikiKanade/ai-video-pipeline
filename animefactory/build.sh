#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mkdir -p out_classes
find src -name "*.java" -print0 | xargs -0 javac -encoding UTF-8 -d out_classes
echo "animefactory compiled -> out_classes"
