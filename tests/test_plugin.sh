#!/bin/sh
# End-to-end check of the installed plugin in a throwaway calibre configuration: conversion to EPUB
# and AZW3 and adding a book mark the notes, and nothing is marked with the plugin disabled.
# CALIBRE_BIN: directory holding calibre's command line tools, with a trailing slash; empty when
# they are on PATH (macOS: /Applications/calibre.app/Contents/MacOS/).
set -eu
bin=${CALIBRE_BIN:-}
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
export CALIBRE_CONFIG_DIRECTORY="$tmp/config"
name="Pop-up Footnotes"
failed=0

epub_version() { unzip -p "$1" '*.opf' | sed -n 's/.*<package[^>]* version="\([0-9.]*\)".*/\1/p'; }
epub_refs() { unzip -p "$1" '*.html' '*.xhtml' '*.htm' 2>/dev/null | grep -o 'epub:type="noteref"' | wc -l | tr -d ' '; }
azw3_notes() {
	mkdir -p "$tmp/inspect" && (cd "$tmp/inspect" && "${bin}calibre-debug" --inspect-mobi "$1" >/dev/null 2>&1)
	n=$(find "$tmp/inspect" -name raw_text.html -exec grep -o '<aside[^>]*type="footnote"' {} + | wc -l | tr -d ' ')
	rm -rf "$tmp/inspect"
	echo "$n"
}
# ids of the notes that became pop-ups, sorted and comma-separated
epub_note_ids() { unzip -p "$1" '*.html' '*.xhtml' '*.htm' 2>/dev/null | grep -o '<aside[^>]*epub:type="footnote"[^>]*>' |
	grep -o ' id="[^"]*"' | cut -d'"' -f2 | sort | paste -sd, -; }
# ids of the links marked as references, sorted and comma-separated
epub_noteref_ids() { unzip -p "$1" '*.html' '*.xhtml' '*.htm' 2>/dev/null | grep -o '<a [^>]*epub:type="noteref"[^>]*>' |
	grep -o ' id="[^"]*"' | cut -d'"' -f2 | sort | paste -sd, -; }
azw3_note_ids() {
	mkdir -p "$tmp/inspect" && (cd "$tmp/inspect" && "${bin}calibre-debug" --inspect-mobi "$1" >/dev/null 2>&1)
	find "$tmp/inspect" -name raw_text.html -exec grep -o '<aside[^>]*type="footnote"[^>]*>' {} + |
		grep -o ' id="[^"]*"' | cut -d'"' -f2 | sort | paste -sd, -
	rm -rf "$tmp/inspect"
}
check() {
	if [ "$2" = "$3" ]; then echo "ok   $1: $2"; else
		echo "FAIL $1: got $2, want $3"
		failed=1
	fi
}

"$root/build.sh" "$tmp/plugin.zip" >/dev/null
"${bin}calibre-customize" -a "$tmp/plugin.zip" >/dev/null
check "installed version supersedes the 1.2 betas" "$("${bin}calibre-debug" -c 'from calibre.customize.ui import find_plugin; print(find_plugin("Pop-up Footnotes").version >= (1, 3, 0))')" True
"${bin}calibre-debug" -e "$root/tests/make_sample.py" -- "$tmp/sample.epub"
check "sample has no markup" "$(epub_refs "$tmp/sample.epub")" 0

# With calibre's stock preference, an EPUB 2 keeps its version and gets a leading number link.
"${bin}ebook-convert" "$tmp/sample.epub" "$tmp/default.epub" >/dev/null 2>&1
check "default EPUB version" "$(epub_version "$tmp/default.epub")" 2.0
check "default EPUB has no footnote markup" "$(epub_refs "$tmp/default.epub")" 0
check "default EPUB starts both notes with back links" "$(unzip -p "$tmp/default.epub" '*.html' '*.xhtml' 2>/dev/null | grep -Eo '<a [^>]*href="[^"]*#r[12]"[^>]*>[12]</a>' | wc -l | tr -d ' ')" 2
"${bin}ebook-convert" "$tmp/sample.epub" "$tmp/default.azw3" >/dev/null 2>&1
check "AZW3 with EPUB version 2" "$(azw3_notes "$tmp/default.azw3")" 2
"${bin}ebook-convert" "$root/tests/sample.fb2" "$tmp/fb2-v2.epub" >/dev/null 2>&1
check "FB2 first converted with EPUB version 2" "$(epub_version "$tmp/fb2-v2.epub")" 2.0

"${bin}calibre-debug" -c 'from calibre.ebooks.conversion.config import GuiRecommendations, save_defaults; save_defaults("epub_output", GuiRecommendations({"epub_version": "3"}))'
"${bin}ebook-convert" "$tmp/sample.epub" "$tmp/on.epub" >/dev/null 2>&1
check "conversion to EPUB" "$(epub_refs "$tmp/on.epub")" 2
check "requested EPUB version" "$(epub_version "$tmp/on.epub")" 3.0
"${bin}ebook-convert" "$tmp/sample.epub" "$tmp/on.azw3" >/dev/null 2>&1
check "AZW3 with EPUB version 3" "$(azw3_notes "$tmp/on.azw3")" 2
check "job details of a book already marked" "$("${bin}ebook-convert" "$tmp/on.azw3" "$tmp/again.azw3" 2>&1 | grep "^Pop-up Footnotes")" \
	"Pop-up Footnotes: found 2 footnote links, 2 notes, nothing to change"
# calibredb refuses to run while the calibre GUI is open, even on another library
if "${bin}calibredb" --with-library "$tmp/library" add "$tmp/sample.epub" >"$tmp/add.log" 2>&1; then
	check "adding to a library" "$(epub_refs "$(find "$tmp/library" -name '*.epub')")" 2
else
	echo "FAIL adding to a library: calibredb add failed:"
	cat "$tmp/add.log"
	failed=1
fi

# calibre's own FB2 output, both ways: one-way titled notes, and in AZW3 a contents entry per note
# (sample.fb2 also holds a doubly superscript note and two cross-references that must stay plain links)
"${bin}ebook-convert" "$root/tests/sample.fb2" "$tmp/fb2.epub" >/dev/null 2>&1
check "FB2 converted to EPUB" "$(epub_note_ids "$tmp/fb2.epub")" "n_1,n_2"
"${bin}ebook-convert" "$root/tests/sample.fb2" "$tmp/fb2.azw3" >/dev/null 2>&1
check "FB2 converted to AZW3" "$(azw3_note_ids "$tmp/fb2.azw3")" "n_1,n_2"
"${bin}ebook-convert" "$tmp/fb2-v2.epub" "$tmp/fb2-upgraded.epub" >/dev/null 2>&1
check "FB2 notes after EPUB 2 to EPUB 3" "$(epub_note_ids "$tmp/fb2-upgraded.epub")" "n_1,n_2"
"${bin}ebook-convert" "$tmp/fb2-v2.epub" "$tmp/fb2-upgraded.azw3" >/dev/null 2>&1
check "FB2 notes after EPUB 2 to AZW3" "$(azw3_note_ids "$tmp/fb2-upgraded.azw3")" "n_1,n_2"

# a Word document without heading styles: calibre builds the contents from its footnote links
python3 "$root/tests/make_docx.py" "$tmp/notes.docx"
"${bin}ebook-convert" "$tmp/notes.docx" "$tmp/docx.epub" >/dev/null 2>&1
check "Word document converted to EPUB" "$(epub_refs "$tmp/docx.epub")" 2
"${bin}ebook-convert" "$tmp/notes.docx" "$tmp/docx.azw3" >/dev/null 2>&1
check "Word document converted to AZW3" "$(azw3_notes "$tmp/docx.azw3")" 2

# HTML input of numbered poems behind a contents page: calibre builds the contents from the links, and
# the poems must stay chapters
# (each poem has a superscript endnote whose back link is superscript too: only the notes become pop-ups)
"${bin}ebook-convert" "$root/tests/poems/index.html" "$tmp/poems.epub" >/dev/null 2>&1
check "numbered poems stay chapters" "$(epub_note_ids "$tmp/poems.epub")" "n1,n2,n3"

# poems behind a contents page that puts each number after the title, with notes linking to the poems
"${bin}ebook-convert" "$root/tests/poems-after/index.html" "$tmp/poems-after.epub" >/dev/null 2>&1
check "poems with numbers after the title stay chapters" "$(epub_refs "$tmp/poems-after.epub")" 0

# the classic name-anchor endnote idiom, notes file read before later chapters, plain back links; the
# contents uses words, so calibre builds its contents from the note links
"${bin}ebook-convert" "$root/tests/endnotes/index.html" "$tmp/endnotes.epub" >/dev/null 2>&1
check "endnotes read before their chapters" "$(epub_noteref_ids "$tmp/endnotes.epub")" "r1,r2,r3"

# Markdown in one file: calibre lists its footnote links in the contents it builds
"${bin}ebook-convert" "$root/tests/notes.md" "$tmp/md.epub" >/dev/null 2>&1
check "Markdown converted to EPUB" "$(epub_refs "$tmp/md.epub")" 2

# an AZW3 the plugin never saw (calibre adds its own contents page to it), converted to EPUB with the plugin
"${bin}calibre-customize" --disable-plugin "$name" >/dev/null
"${bin}ebook-convert" "$tmp/notes.docx" "$tmp/plain.azw3" >/dev/null 2>&1
"${bin}calibre-customize" --enable-plugin "$name" >/dev/null
"${bin}ebook-convert" "$tmp/plain.azw3" "$tmp/from-plain-azw3.epub" >/dev/null 2>&1
check "EPUB converted from an unprocessed AZW3" "$(epub_refs "$tmp/from-plain-azw3.epub")" 2

# an old MOBI 6 file (made with the plugin off) converted to EPUB: references carry their id on a wrapper
"${bin}calibre-debug" -e "$root/tests/make_sample.py" -- --paragraph-notes "$tmp/para.epub"
"${bin}calibre-customize" --disable-plugin "$name" >/dev/null
"${bin}ebook-convert" "$tmp/para.epub" "$tmp/old.mobi" --mobi-file-type old >/dev/null 2>&1
"${bin}calibre-customize" --enable-plugin "$name" >/dev/null
"${bin}ebook-convert" "$tmp/old.mobi" "$tmp/from-mobi.epub" >/dev/null 2>&1
check "EPUB converted from a MOBI 6 file" "$(epub_refs "$tmp/from-mobi.epub")" 2

# an AZW3 fixed on import, converted to EPUB later (the email path): the EPUB still gets epub:type
"${bin}ebook-convert" "$tmp/on.azw3" "$tmp/from-azw3.epub" >/dev/null 2>&1
check "EPUB converted from a fixed AZW3" "$(epub_refs "$tmp/from-azw3.epub")" 2

"${bin}calibre-customize" --disable-plugin "$name" >/dev/null
"${bin}ebook-convert" "$tmp/sample.epub" "$tmp/off.epub" >/dev/null 2>&1
check "conversion with the plugin disabled" "$(epub_refs "$tmp/off.epub")" 0
"${bin}ebook-convert" "$tmp/sample.epub" "$tmp/off.azw3" >/dev/null 2>&1
check "AZW3 with the plugin disabled" "$(azw3_notes "$tmp/off.azw3")" 0

exit $failed
