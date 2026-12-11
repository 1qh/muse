#!/bin/sh
set -eu
root=$(cd "$(dirname "$0")/.." && pwd -P)
target=${1:?usage: setup-reader-env.sh <new environment> <packages>...}
shift
[ "$#" -gt 0 ] || {
  echo 'package list required' >&2; exit 1
}
[ ! -e "${target}" ] || {
  echo "environment exists: ${target}" >&2; exit 1
}
listing=$(uv python list --all-versions --output-format json)
pythons=$(python3 "${root}/tools/pythons.py" << EOF
${listing}
EOF
)
[ -n "${pythons}" ] || {
  echo 'uv lists no released CPython candidates' >&2; exit 1
}
for python in ${pythons}; do
  install_log="${target}.install-${python}.log"
  uv venv --clear --relocatable --python "${python}" "${target}.new"
  if uv pip install --refresh --upgrade --python "${target}.new/bin/python" "$@" > "${install_log}" 2>&1; then
    mv "${target}.new" "${target}"
    echo "installed: ${target}"
    exit 0
  fi
  echo "Python ${python} install refused; diagnostics: ${install_log}" >&2
done
tail -c 4000 "${install_log}" >&2
echo "no released Python installs ${*}" >&2
exit 1
