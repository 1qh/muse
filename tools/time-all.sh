#!/bin/sh
# Build every song a published sheets repo holds, each alone, then compare each one's sheets with the published ones.
# usage: time-all.sh <sources joined with :> <published sheets repo> <scratch dir>
# Prints 1 timing line per song, then 1 comparison line per song, and exits non-zero when any build or comparison fails.
set -eu
[ "$#" -eq 3 ] || {
  echo "usage: time-all.sh <sources> <published sheets repo> <scratch dir>" >&2
  exit 2
}
sources=${1:?usage: time-all.sh <sources> <published sheets repo> <scratch dir>}
published=${2:?usage: time-all.sh <sources> <published sheets repo> <scratch dir>}
scratch=${3:?usage: time-all.sh <sources> <published sheets repo> <scratch dir>}
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
repo=$(dirname -- "${here}")
sh "${HOME}/book/tool-preflight.sh" muse-build
found=$(find "${published}" -mindepth 1 -maxdepth 1 -type d ! -name '.*' -exec basename {} \;) || exit 1
songs=$(sort << EOF
${found}
EOF
)
[ -n "${songs}" ] || {
  echo "no song folders in ${published}" >&2
  exit 1
}
status=0
printf '%s\n' "${songs}" | xargs sh "${here}/time-songs.sh" "${sources}" "${scratch}" || status=1
while IFS= read -r song; do
  if (cd "${repo}" && .venv/bin/python tools/same_sheets.py "${published}" "${scratch}/${song}/sheets" "${song}") < /dev/null > /dev/null; then
    echo "${song} same"
  else
    echo "${song} sheet comparison failed"
    status=1
  fi
done << EOF
${songs}
EOF
exit "${status}"
