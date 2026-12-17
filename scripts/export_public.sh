#!/bin/sh
# 把開發 repo 的某個版本匯出成公開 repo 的一個 commit（不帶開發歷史）。
# 用法：scripts/export_public.sh <公開 repo 的本機 clone> [ref，預設 HEAD] [commit 訊息]
# 略過的路徑見 .gitattributes 的 export-ignore。匯出後到公開 clone 檢查 diff 再 push。
set -eu
dest=$1; ref=${2:-HEAD}; msg=${3:-"Sync from development ($(git rev-parse --short "$ref"))"}
[ -d "$dest/.git" ] || { echo "$dest 不是 git clone" >&2; exit 1; }
# 先清掉公開 clone 的工作區（保留 .git），讓刪除的檔案也會同步
git -C "$dest" rm -rq --ignore-unmatch . >/dev/null
git archive --worktree-attributes "$ref" | tar -x -C "$dest"
git -C "$dest" add -A
if grep -rIl -i -E "toolmen|ntu\.edu|C:/Users/" "$dest" --exclude-dir=.git --exclude=export_public.sh; then
  echo "上面的檔案含內部資訊，停止" >&2; exit 1
fi
git -C "$dest" commit -q -m "$msg" && git -C "$dest" log --oneline -1
