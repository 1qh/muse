#!/bin/sh
set -eu
[ "$#" -eq 2 ] || {
  echo 'expected soundfonts folder and new output folder' >&2; exit 2
}
root=$(cd "$(dirname "$0")/.." && pwd -P)
input=${1:?usage: pack-hqh-runtime.sh <absolute soundfonts folder> <new absolute output folder>}
out=${2:?usage: pack-hqh-runtime.sh <absolute soundfonts folder> <new absolute output folder>}
case "${input}:${out}" in
  /*:/*) ;;
  *)
    echo 'absolute paths required' >&2
    exit 1
    ;;
esac
[ ! -e "${out}" ] || {
  echo "output exists: ${out}" >&2; exit 1
}
for command in bun gh git; do
  command -v "${command}" > /dev/null || {
    echo "missing prerequisite: ${command}" >&2; exit 1
  }
done
mkdir -p "${out}/.deps" "${out}/runtime/SoundFonts"
gh repo clone 1qh/soundfonts4u-clean "${out}/.deps/source" -- --depth 1 --filter=blob:none --sparse
git -C "${out}/.deps/source" sparse-checkout set patches
cd "${out}/.deps"
bun add spessasynth_core > "${out}/install.log" 2>&1
set -- "${out}/.deps/source"/patches/spessasynth_core@*.patch
[ "$#" -eq 1 ] && [ -f "$1" ] || {
  echo 'expected one raw-generator patch' >&2; exit 1
}
patch=${1:?raw-generator patch required}
if git -C node_modules/spessasynth_core apply --check "${patch}" > "${out}/patch-check.log" 2>&1; then
  cat "${out}/patch-check.log"
else
  proof_exit=$?
  cat "${out}/patch-check.log" >&2
  exit "${proof_exit}"
fi
git -C node_modules/spessasynth_core apply "${patch}"
HQH_SOURCE_DIR="${input}" HQH_RUNTIME_DIR="${out}/runtime" bun run - << 'JS'
import { BasicSoundBank, SoundBankCloner, SoundBankLoader } from 'spessasynth_core'
import { join } from 'node:path'
const sourceDir = process.env.HQH_SOURCE_DIR
const runtimeDir = process.env.HQH_RUNTIME_DIR
if (!sourceDir || !runtimeDir) throw new Error('soundfont paths required')
await BasicSoundBank.ready
for (const [name, programs] of [['PianoLayer', [8, 28]], ['Percussion', [52]]]) {
  const source = SoundBankLoader.fromArrayBuffer(await Bun.file(join(sourceDir, `${name}.sf2`)).arrayBuffer())
  const selected = source.presets.filter(preset => programs.includes(preset.program))
  if (selected.length !== programs.length) throw new Error(`${name}: ambiguous or missing preset numbers`)
  const target = new BasicSoundBank('sf2', false)
  target.soundBankInfo.name = name
  target.soundBankInfo.creationDate = source.soundBankInfo.creationDate
  const cloner = new SoundBankCloner(target, { addToBank: true, reuseByName: false, reuseChildren: 'identity' })
  for (const preset of selected) cloner.clonePreset(preset)
  target.removeUnusedElements()
  target.flush(false)
  const losses = target.getSF2Losses()
  if (Object.values(losses).some(value => value !== 0)) throw new Error(JSON.stringify(losses))
  const output = target.writeSF2({ writeDefaultModulators: false, writeExtendedLimits: false })
  await Bun.write(join(runtimeDir, 'SoundFonts', `${name}.sf2`), output)
  console.log(name, selected.map(preset => [preset.bankMSB, preset.program, preset.name]), output.byteLength)
}
JS
/bin/cp -c "${root}/tools/hqh-sounds.json" "${out}/runtime/picks.json"
for name in PianoLayer Percussion; do
  digest=$(shasum -a 256 "${input}/${name}.sf2")
  printf '%s  SoundFonts/%s.sf2\n' "${digest%% *}" "${name}"
done > "${out}/runtime/UPSTREAM-SHA256SUMS"
cd "${out}/runtime"
shasum -a 256 SoundFonts/PianoLayer.sf2 SoundFonts/Percussion.sf2 picks.json UPSTREAM-SHA256SUMS > SHA256SUMS
tar -czf "${out}/hqh-runtime-v1.tar.gz" SoundFonts picks.json SHA256SUMS UPSTREAM-SHA256SUMS
shasum -a 256 "${out}/hqh-runtime-v1.tar.gz" > "${out}/hqh-runtime-v1.tar.gz.sha256"
cat "${out}/hqh-runtime-v1.tar.gz.sha256"
