#!/bin/sh
set -eu
[ "$#" -ge 2 ] && [ "$#" -le 3 ] || {
  echo 'expected videos, hashes and optional song-key' >&2; exit 2
}
videos=${1:?usage: fingerprint-hqh.sh <videos> <hashes> [song-key]}
hashes=${2:?usage: fingerprint-hqh.sh <videos> <hashes> [song-key]}
expected=13
if [ "$#" -eq 3 ]; then
  set -- "${videos}/$3.mp4"
  expected=1
else
  set -- "${videos}"/*.mp4
fi
mkdir -p "${hashes}"
count=0
for video; do
  [ -f "${video}" ] || {
    echo "missing video: ${video}" >&2; exit 1
  }
  name=$(basename "${video}" .mp4)
  /usr/bin/perl -e 'alarm 3600; exec @ARGV; exit 127' \
    ffmpeg -nostdin -v error -threads 1 -i "${video}" \
    -threads 1 -f framemd5 -an "${hashes}/${name}.frames.new" || {
      echo "${video}: frame decoding failed or exceeded 3600 seconds" >&2
      exit 1
    }
  mv "${hashes}/${name}.frames.new" "${hashes}/${name}.frames"
  /usr/bin/perl -e 'alarm 600; exec @ARGV; exit 127' \
    ffmpeg -nostdin -v error -threads 1 -i "${video}" -f md5 -vn -ac 2 -ar 44100 \
    "${hashes}/${name}.audio.new" || {
      echo "${video}: audio decoding failed or exceeded 600 seconds" >&2
      exit 1
    }
  mv "${hashes}/${name}.audio.new" "${hashes}/${name}.audio"
  ffprobe -v error -show_entries format=duration -of default=noprint_wrappers=1:nokey=1 \
    "${video}" > "${hashes}/${name}.duration"
  count=$((count + 1))
  printf '%s\n' "${name}: decoded hashes saved"
done
[ "${count}" -eq "${expected}" ] || {
  echo "expected ${expected} videos, found ${count}" >&2
  exit 1
}
