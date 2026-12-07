#!/bin/zsh
set -euo pipefail
project_dir=${0:A:h:h}
output="$project_dir/build"
product="$output/WeCalendar.app"
mkdir -p "$output"
work=$(mktemp -d "$output/.wecalendar.XXXXXXXX")
trap '/bin/rm -rf -- "$work"' EXIT

contents="$work/WeCalendar.app/Contents"
runtime="$contents/Resources/service"
mkdir -p "$contents/MacOS" "$runtime/static" "$work/WeCalendar.iconset"
cd "$project_dir"
cp macos/Info.plist "$contents/"
cp app.py calendar_writer.py extractor.py history_dates.py planner.py store.py \
   transcript_context.py wechat_transcript.py write_calendar.js mac_source.swift \
   mac_history.swift mac_history_common.swift mac_ocr_capture.swift mac_ocr_layout.swift mac_ocr_scan.swift "$runtime/"
cp static/index.html static/app.js static/planner.js static/style.css static/planner.css "$runtime/static/"

/usr/bin/xcrun swiftc -parse-as-library -O -target "$(uname -m)-apple-macos13.0" -module-cache-path "$work/modules" \
    macos/main.swift -o "$contents/MacOS/WeCalendar"
/usr/bin/xcrun swift -module-cache-path "$work/modules" macos/Icon.swift "$work/WeCalendar.iconset"
/usr/bin/iconutil -c icns "$work/WeCalendar.iconset" -o "$contents/Resources/WeCalendar.icns"
/usr/bin/codesign --force --sign - "$work/WeCalendar.app"
/usr/bin/codesign --verify --strict "$work/WeCalendar.app"

if [[ -e "$product" ]]; then
    mv "$product" "$work/previous.app"
fi
if ! mv "$work/WeCalendar.app" "$product"; then
    if [[ -d "$work/previous.app" ]]; then mv "$work/previous.app" "$product"; fi
    exit 1
fi
print -r -- "$product"
