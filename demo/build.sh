#!/bin/sh
# 組成展示網站：原本的前端（不含後台）+ 錄好的資料，只在 index.html 多插一行。用法：sh demo/build.sh <輸出資料夾>
set -eu
cd "$(dirname "$0")/.."
mkdir -p "$1"
for f in frontend/*; do
  [ "$f" = frontend/console ] || cp -R "$f" "$1/"
done
cp -R demo/demo.js demo/data.json demo/files "$1/"
sed 's|<script src="boot.js"|<script src="demo.js"></script>\n&|' frontend/index.html > "$1/index.html"
grep -q 'src="demo.js"' "$1/index.html"
