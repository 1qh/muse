#!/bin/sh
set -eu
[ "$#" -eq 0 ] || {
  echo 'usage: setup-preflight.sh' >&2; exit 2
}
root=$(cd "$(dirname "$0")/.." && pwd -P)
if [ -x "${HOME}/book/tool-preflight.sh" ]; then
  exit 0
fi
[ ! -e "${HOME}/book/tool-preflight.sh" ] && [ ! -L "${HOME}/book/tool-preflight.sh" ] || {
  echo "${HOME}/book/tool-preflight.sh exists but is not executable" >&2
  exit 1
}
command -v gh > /dev/null || {
  echo 'setup needs gh authenticated for 1qh/book' >&2
  exit 1
}
mkdir -p "${root}/.build"
checkout="${root}/.build/preflight-book"
if [ ! -e "${checkout}" ]; then
  gh repo clone 1qh/book "${checkout}" -- --depth 1 --filter=blob:none --no-checkout
  git -C "${checkout}" sparse-checkout set --no-cone /tool-preflight.sh
  git -C "${checkout}" checkout
fi
[ -x "${checkout}/tool-preflight.sh" ] || {
  echo "${checkout}/tool-preflight.sh missing or not executable" >&2
  exit 1
}
mkdir -p "${HOME}/book"
ln -s "${checkout}/tool-preflight.sh" "${HOME}/book/tool-preflight.sh"
