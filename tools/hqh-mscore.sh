#!/bin/sh
set -eu
app=${MUSE_HQH_APP:?set MUSE_HQH_APP to the pipeline mscore}
bundle=${app%/Contents/MacOS/mscore}
[ "${bundle}" != "${app}" ] && [ -x "${app}" ] || {
  echo "invalid pipeline executable: ${app}" >&2
  exit 1
}
identifier=$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "${bundle}/Contents/Info.plist")
[ "${identifier}" = org.musescore.MuseScoreLite.pipeline ] || {
  echo "pipeline bundle identifier required: ${identifier}" >&2
  exit 1
}
exec "${app}" "$@"
