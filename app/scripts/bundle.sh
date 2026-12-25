#!/bin/sh
# Build Freefall.app and FixtureApp.app into app/build/.
#
#   scripts/bundle.sh                  release build, stable local signature
#   FREEFALL_CONFIG=debug scripts/bundle.sh debug build (faster, smaller disk use)
#   FREEFALL_BUNDLE_OUT=/path/to/new-folder scripts/bundle.sh
#                                      isolated output, refuses existing folders
#   FREEFALL_SIGN_ID="Developer ID Application: Name (TEAMID)" scripts/bundle.sh
#                                      Developer ID signature with hardened runtime
#                                      and a secure timestamp (ready to notarize)
#   FREEFALL_SIGNING=stable scripts/bundle.sh
#                                      a stable identity, so macOS keeps the app's
#                                      privacy permissions across rebuilds (this Mac
#                                      only). `make app` uses this (public #831).
#                                      Which identity: the local one if this Mac
#                                      already has it (from an earlier build), else
#                                      your Apple Development identity when there is
#                                      exactly one, else a self-signed one that
#                                      local-identity.sh creates in its own keychain.
#                                      FREEFALL_LOCAL_SIGN=1 is the older name.
#   FREEFALL_SIGNING=adhoc scripts/bundle.sh (also `make app-adhoc`)
#                                      ad-hoc signature: every rebuild drops the
#                                      permissions. The DMG build (scripts/build_dmg.sh)
#                                      never uses a local identity.
#
# Notarization is a separate, manual step (xcrun notarytool); this script never
# uploads anything.
set -eu
cd "$(dirname "$0")/.."

CONFIG="${FREEFALL_CONFIG:-release}"
SIGN_ID="${FREEFALL_SIGN_ID:-}"
OUT="build"
if [ -n "${FREEFALL_BUNDLE_OUT:-}" ]; then
  OUT="$FREEFALL_BUNDLE_OUT"
  # Reserve a fresh directory before writing any packages. A typo must
  # never replace another build or a user's installed application.
  mkdir "$OUT" || { echo "Specify a new output folder with an existing parent." >&2; exit 2; }
fi
# A secure timestamp needs a certificate Apple's timestamp server accepts; a local one has none.
TIMESTAMP="--timestamp"
SIGN_KC=""
# The user's keychain search list, one path per line, without the quotes
# `security list-keychains` prints around each.
keychains() {
  entries="$(security list-keychains -d user)" || return 1
  printf '%s\n' "$entries" | sed -e 's/^[[:space:]]*"//' -e 's/"[[:space:]]*$//'
}
# Set the search list to the paths on stdin, each one argument (never eval).
set_keychains() {
  set --
  while IFS= read -r kc; do
    [ -n "$kc" ] && set -- "$@" "$kc"
  done
  security list-keychains -d user -s "$@"
}
# Creation adds a keychain to the search list. Restore the list immediately,
# before compiling. Later builds pass the existing keychain to codesign.
local_identity() (
  if [ ! -f "$LOCAL_KC" ]; then
    OLD_KCS="$(keychains)"
    trap 'printf "%s\n" "$OLD_KCS" | set_keychains' EXIT
  fi
  scripts/local-identity.sh
)
# Which stable identity. Reads `security find-identity -v -p codesigning` on
# stdin; $1 is 1 when the local signing keychain already exists. Prints
# "local", or "dev <SHA-1> <name>" for the only Apple Development identity.
# The local one wins when it exists: switching identity would drop the grants
# it already holds once more.
sign_choice() {
  if [ "$1" = 1 ]; then cat >/dev/null; echo local; return; fi
  devs="$(grep -E '^[[:space:]]*[0-9]+\) [0-9A-F]{40} "Apple Development: [^"]+"$' || true)"
  if [ -n "$devs" ] && [ "$(printf '%s\n' "$devs" | wc -l | tr -d ' ')" = 1 ]; then
    printf '%s\n' "$devs" | sed -E 's/^[[:space:]]*[0-9]+\) ([0-9A-F]{40}) "(.*)"$/dev \1 \2/'
  else
    echo local
  fi
}

SIGNING="${FREEFALL_SIGNING:-stable}"
[ "${FREEFALL_LOCAL_SIGN:-0}" = 1 ] && SIGNING=stable
case "$SIGNING" in
  adhoc|stable) ;;
  *) echo "error: FREEFALL_SIGNING must be adhoc or stable, not $SIGNING" >&2; exit 2 ;;
esac
LOCAL_KC="$HOME/Library/Keychains/freefall-signing.keychain-db"
SIGNED_WITH=""
if [ -n "$SIGN_ID" ]; then
  SIGNED_WITH="the identity in FREEFALL_SIGN_ID"
elif [ "$SIGNING" = stable ]; then
  have_local=0
  [ -f "$LOCAL_KC" ] && have_local=1
  identities=""
  if [ "$have_local" = 0 ]; then
    identities="$(security find-identity -v -p codesigning)"
  fi
  choice="$(printf '%s\n' "$identities" | sign_choice "$have_local")"
  TIMESTAMP="--timestamp=none"  # a local build needs no secure timestamp (and no network)
  case "$choice" in
    dev\ *)
      SIGN_ID="$(printf '%s\n' "$choice" | cut -d' ' -f2)"
      SIGNED_WITH="your Apple Development identity ($(printf '%s\n' "$choice" | cut -d' ' -f3-))"
      ;;
    *)
      SIGN_ID="$(local_identity)"
      SIGN_KC="$LOCAL_KC"
      SIGNED_WITH="the local identity \"Freefall Local Signing\" (its own keychain, $LOCAL_KC)"
      ;;
  esac
  if [ "${#SIGN_ID}" -ne 40 ] || ! printf '%s\n' "$SIGN_ID" | grep -Eq '^[[:xdigit:]]{40}$'; then
    echo "error: no valid stable signing identity. Refusing to fall back to ad hoc." >&2
    exit 1
  fi
fi

sign() {
  if [ -n "$SIGN_KC" ]; then codesign --keychain "$SIGN_KC" "$@"; else codesign "$@"; fi
}

echo "==> swift build -c $CONFIG (FreefallApp, FixtureApp, freefall-client)"
swift build -c "$CONFIG" --product FreefallApp
swift build -c "$CONFIG" --product FixtureApp
swift build -c "$CONFIG" --product freefall-client
BIN="$(swift build -c "$CONFIG" --show-bin-path)"

make_app() {
  name="$1"; exe="$2"; plist="$3"; ents="$4"; icon="${5:-}"
  app="$STAGE/$name.app"
  mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
  cp "$BIN/$exe" "$app/Contents/MacOS/$name"
  cp "$plist" "$app/Contents/Info.plist"
  if [ -n "$icon" ]; then
    cp "$icon" "$app/Contents/Resources/$(basename "$icon")"
  fi
  if [ "$name" = Freefall ]; then
    # The benchmark's model picks (best overall, best value, best local per
    # provider), read by the app for its defaults and the Models page.
    cp ../src/freefall/model_picks.json "$app/Contents/Resources/model_picks.json"
  fi
  printf 'APPL????' > "$app/Contents/PkgInfo"
  if [ -n "$SIGN_ID" ]; then
    sign --force --options runtime "$TIMESTAMP" --entitlements "$ents" --sign "$SIGN_ID" "$app"
  else
    codesign --force --options runtime --entitlements "$ents" --sign - "$app"
  fi
  if [ -n "$SIGN_KC" ]; then
    codesign --verify --strict -R="certificate leaf = H\"$SIGN_ID\"" "$app"
  else
    codesign --verify --strict "$app"
  fi
  echo "    built $OUT/$name.app ($(codesign -dv "$app" 2>&1 | grep -E '^(Identifier|Signature)' | tr '\n' ' '))"
}

mkdir -p "$OUT"
# Finish signing and verification before replacing any working installation.
STAGE="$(mktemp -d "$OUT/.signing.XXXXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
make_app "Freefall" FreefallApp Resources/Freefall-Info.plist Resources/Freefall.entitlements Resources/AppIcon.icns
make_app "FixtureApp" FixtureApp Resources/FixtureApp-Info.plist Resources/FixtureApp.entitlements
# Headless client next to the apps, same signature.
cp "$BIN/freefall-client" "$STAGE/freefall-client"
if [ -n "$SIGN_ID" ]; then
  sign --force --options runtime "$TIMESTAMP" --entitlements Resources/Client.entitlements --sign "$SIGN_ID" "$STAGE/freefall-client"
else
  codesign --force --options runtime --entitlements Resources/Client.entitlements --sign - "$STAGE/freefall-client"
fi
codesign --verify --strict "$STAGE/freefall-client"
plutil -lint "$STAGE/Freefall.app/Contents/Info.plist" "$STAGE/FixtureApp.app/Contents/Info.plist" >/dev/null
for product in FixtureApp.app freefall-client Freefall.app; do
  if [ -z "${FREEFALL_BUNDLE_OUT:-}" ] && [ -e "$OUT/$product" ]; then
    mv "$OUT/$product" "$STAGE/old-$product"
  fi
  if ! mv "$STAGE/$product" "$OUT/$product"; then
    if [ -e "$STAGE/old-$product" ]; then
      mv "$STAGE/old-$product" "$OUT/$product" || trap - EXIT
    fi
    exit 1
  fi
done
echo "==> done: $OUT/Freefall.app $OUT/FixtureApp.app $OUT/freefall-client"
if [ -z "$SIGN_ID" ]; then
  echo "    signing: ad hoc. Each rebuild drops macOS permissions (Screen Recording, Accessibility, Microphone)."
  echo "    make app signs with a stable identity so they stay; FREEFALL_SIGN_ID signs with a Developer ID (docs/app.md)."
elif [ "$SIGNING" = stable ] && [ "$SIGNED_WITH" != "the identity in FREEFALL_SIGN_ID" ]; then
  echo "    signing: $SIGNED_WITH."
  echo "    Why: macOS ties Screen Recording, Accessibility and Microphone to the signature, so with a stable"
  echo "    one they survive rebuilds. Builds signed this way run only on this Mac."
  echo "    Undo: make app-adhoc (ad-hoc signature, permissions drop on each rebuild)."
  if [ -n "$SIGN_KC" ]; then
    echo "    Remove the local identity: make forget-signing (then allow Freefall again after the next build)."
  fi
fi
