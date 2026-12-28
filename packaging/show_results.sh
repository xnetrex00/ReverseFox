#!/bin/bash
# Prints the results of a long check: tables, the end of the logs, pictures as text.
cd "$1" || exit 0
for file in *.csv *.txt *.json; do [ -e "$file" ] && echo "== $file" && cat "$file"; done
for file in *.log; do
  [ -e "$file" ] || continue
  echo "== $file, $(wc -l < "$file") lines"
  grep -E ' (WARNING|ERROR|CRITICAL) ' "$file" | cut -d' ' -f3- | sed -E 's/[0-9]+/N/g' | sort | uniq -c | sort -rn | head -40
  tail -n 25 "$file"
done
for file in *.png; do
  [ -e "$file" ] || continue
  echo "== BASE64 $file"
  base64 -w 200 "$file"
  echo "== END"
done
