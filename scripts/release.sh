#!/bin/sh
# Upload the latest dist snapshot to a dated GitHub release.
set -eu
snapshot_date=$(find data/dist -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort | tail -n 1)
tag="snapshot-${snapshot_date}"
notes="Manual snapshot. See manifest.json, validation.json, DATA_DICTIONARY.md, DATA_NOTICE.md, and DISCLAIMER.md."
if gh release view "${tag}" >/dev/null 2>&1
then
  gh release upload "${tag}" data/dist/"${snapshot_date}"/* --clobber
else
  gh release create "${tag}" data/dist/"${snapshot_date}"/* --title "MyAbandonware data snapshot ${snapshot_date}" --notes "${notes}"
fi
