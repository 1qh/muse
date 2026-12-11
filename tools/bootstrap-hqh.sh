#!/bin/sh
set -eu
[ "$#" -eq 0 ] || {
  echo 'usage: bootstrap-hqh.sh' >&2; exit 2
}
root=$(cd "$(dirname "$0")/.." && pwd -P)
workspace=$(dirname "${root}")
[ "${root}" = "${HOME}/muse/muse" ] || {
  echo "clone muse at ${HOME}/muse/muse: preflight requires that path" >&2
  exit 1
}
export PATH="/opt/homebrew/bin:${HOME}/.bun/bin:${PATH}"
data_readonly=${MUSE_HQH_DATA_READONLY-0}
case "${data_readonly}" in
  0 | 1) ;;
  *)
    echo 'MUSE_HQH_DATA_READONLY must be 0 or 1' >&2
    exit 2
    ;;
esac
for command in brew gh git uv python3 ffmpeg ffprobe; do
  command -v "${command}" > /dev/null || {
    echo "missing prerequisite: ${command}" >&2; exit 1
  }
done
for repo in muse-spike mslite muse-sheets; do
  if [ ! -d "${workspace}/${repo}" ]; then
    gh repo clone "1qh/${repo}" "${workspace}/${repo}"
  fi
done
spike="${workspace}/muse-spike"
mslite="${workspace}/mslite"
run="${workspace}/hqh-repro"
runtime="${run}/runtime"
mkdir -p "${runtime}"
gh release download hqh-runtime --repo 1qh/muse-spike --pattern hqh-runtime-v1.tar.gz \
  --dir "${runtime}" --skip-existing
tar -xzf "${runtime}/hqh-runtime-v1.tar.gz" -C "${runtime}"
if (cd "${runtime}" && shasum -a 256 -c SHA256SUMS) > "${run}/runtime-check.log" 2>&1; then
  cat "${run}/runtime-check.log"
else
  proof_exit=$?
  cat "${run}/runtime-check.log" >&2
  exit "${proof_exit}"
fi
python3 - "${root}/tools/hqh-sounds.json" "${runtime}/picks.json" << 'PY'
import json
import pathlib
import sys

expected, actual = (json.loads(pathlib.Path(name).read_text()) for name in sys.argv[1:])
if expected != actual:
    raise SystemExit('runtime sound picks differ from the configured picks')
PY
data="${HOME}/mslite/SoundFonts"
for name in PianoLayer Percussion; do
  filename="SoundFonts/${name}.sf2"
  compact=$(awk -v name="${filename}" '$2 == name { print $1 }' "${runtime}/SHA256SUMS")
  original=$(awk -v name="${filename}" '$2 == name { print $1 }' "${runtime}/UPSTREAM-SHA256SUMS")
  [ -n "${compact}" ] && [ -n "${original}" ] || {
    echo "missing provenance: ${name}" >&2; exit 1
  }
  if [ ! -e "${data}/${name}.sf2" ]; then
    [ "${data_readonly}" = 0 ] || {
      echo "read-only soundfont data lacks ${name}.sf2" >&2
      exit 1
    }
    mkdir -p "${data}"
    /bin/cp -c "${runtime}/${filename}" "${data}/${name}.sf2"
  fi
  digest=$(shasum -a 256 "${data}/${name}.sf2")
  digest=${digest%% *}
  [ "${digest}" = "${compact}" ] || [ "${digest}" = "${original}" ] || {
    echo "${data}/${name}.sf2 differs from both verified inputs" >&2
    exit 1
  }
done
brew install git-filter-repo poppler
for style in Regular RegularItalic Bold BoldItalic; do
  if [ ! -f "${HOME}/Library/Fonts/SF-Pro-Display-${style}.otf" ]; then
    brew install --cask font-sf-pro
    break
  fi
done
sh "${root}/setup.sh"
sh "${mslite}/setup.sh"
if [ ! -d "${spike}/.venv" ]; then
  sh "${root}/tools/setup-reader-env.sh" "${spike}/.venv" 'homr[cpu]'
fi
"${spike}/.venv/bin/homr" --init > "${run}/homr-init.log" 2>&1
audio="${spike}/audio2sheet"
if [ ! -d "${audio}/env-all" ]; then
  sh "${root}/tools/setup-reader-env.sh" "${audio}/env-all" librosa numpy pretty_midi
fi
"${audio}/env-all/bin/python" -c 'import librosa, numpy, pretty_midi'
export MUSE_HQH_APP="${root}/.build/mscore-pipeline/MuseScoreLite.app/Contents/MacOS/mscore"
mkdir -p "${root}/.build/mscore-pipeline"
sh "${mslite}/pipeline-copy.sh" /Applications/MuseScoreLite.app \
  "${root}/.build/mscore-pipeline/MuseScoreLite.app" org.musescore.MuseScoreLite.pipeline \
  "${root}/tools/hqh-sounds.json"
export PYTHONPATH="${root}/src"
export MUSE_PRIVATE="${spike}/private"
export MUSE_MSCORE="${root}/tools/hqh-mscore.sh"
export MUSE_HOMR="${spike}/.venv/bin/homr"
export MUSE_AUDIOCHECK="${audio}/audiocheck"
export MUSE_BUILD_STATE="${run}/state"
mkdir -p "${run}/state" "${run}/sheets" "${run}/work" "${run}/videos"
source="${MUSE_PRIVATE}/source"
sources="${source}/DinhDung:${source}/ThaiHoc:${source}/ThanhHung:${source}/Orchestral"
sources="${sources}:${source}/HoQuangHieu:${source}/Audio"
set -- "${source}/HoQuangHieu/"*.pdf
[ "$#" -ge 1 ] && [ -f "$1" ] || {
  echo 'no HQH source PDFs' >&2; exit 1
}
[ "$#" -eq 13 ] || {
  echo "expected 13 HQH sources, found $#" >&2; exit 1
}
for pdf; do
  name=${pdf##*/}
  set -- "$@" "${name%-*}"
  shift
done
"${root}/.venv/bin/python" -m muse.build "${sources}" "${run}/sheets" "${run}/work" "$@" < /dev/null
"${root}/.venv/bin/python" -m muse.practice "${sources}" "${run}/work" "${run}/videos" "$@" < /dev/null
sh "${root}/tools/fingerprint-hqh.sh" "${run}/videos" "${run}/hashes"
