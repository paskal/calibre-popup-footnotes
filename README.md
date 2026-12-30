# Pop-up Footnotes

A [calibre](https://calibre-ebook.com) plugin that prepares notes in EPUB and AZW3 books for pop-up display. It was written for the Kindle. The processed notes were also tested in Apple Books on a Mac and an iPhone, in KOReader and in Foliate, and a reader reported that they appear inline in Kobalt.

![Three Kindle screenshots: the page with the note number circled; before the plugin, tapping it jumps to the notes page; after, the note opens in a pop-up](https://github.com/user-attachments/assets/5c9450ed-e594-4c70-81e8-97eb60750fb8)

For numbered notes, the plugin uses the number as a link back to the text, as shown in the [Kindle Publishing Guidelines](https://kindlegen.s3.amazonaws.com/AmazonKindlePublishingGuidelines.pdf) (section 11.3.12).

The position of the link matters for books copied to a Kindle over USB. Tested on a Kindle with calibre-made MOBI and AZW3 files, the device ignores the footnote markup and shows a note from its target up to the next link. A "Back" link at the end of a note, or a number heading before the next note, then leaks into the pop-up; a note that starts with its number link does not.

## If pop-ups do not work on your reader

In calibre, open **Preferences → Output options → EPUB output**, set **EPUB version** to **3**, then convert the book to EPUB again and transfer the new copy to your reader. Some readers use EPUB 3 footnote markup to display pop-ups. With calibre's default setting of **2**, the plugin keeps EPUB 2 books in EPUB 2 and reshapes their notes. Books already in EPUB 3 receive footnote markup with either setting.

![calibre's Preferences, EPUB output page, with the "EPUB version" setting at the bottom](https://github.com/user-attachments/assets/31b38ed6-f119-465d-aa88-b1220523bfa5)

To see what the plugin did, open the details of the conversion job in calibre and look for a line beginning with "Pop-up Footnotes:". It gives the number of footnote links processed, or ends with "nothing to change" when the notes are already prepared for the chosen EPUB version, by the publisher or by the plugin when the book was added or converted before. With EPUB version 2, changing the setting to 3 can still add footnote markup. If there is no such line, the plugin did not run, recognised no footnotes or skipped them (several notes in one block, or a note that is too long). Version 1.3.1 and earlier also print no line when there is nothing to change.

## What it does

The plugin runs on every EPUB or AZW3 file added to the library, and on the final file of every conversion to EPUB or AZW3. That includes the conversion calibre performs before emailing a book. For each book it:

- in EPUB 3 and AZW3, marks each recognised reference with `epub:type="noteref"` and each note with `epub:type="footnote"`, turning the note's block into an `<aside>` (a note that is a list item stays an `<li>`);
- upgrades an EPUB 2 book that needs footnote markup only when calibre's EPUB output version is set to 3, keeping the NCX table of contents;
- folds a heading containing only the note's number into the note (a heading the contents lists under a title, or one that opens a section typed as a chapter, stays), removes short back links at the end of the note (such as "Back" or "Вернуться"; links in the later blocks of a note of several blocks inside its own footnote wrapper, and links back to a label the plugin takes as a reference only because the book types it (one standing alone in a table cell or a paragraph), are kept; a note cited only by such labels is marked and otherwise left as it is), and starts the note with its number as a link back when it does not already start with one;
- leaves the file untouched when there is nothing to mark or reshape.

If a note links back to the start of a verse instead of the reference itself, the plugin can recognise an opening link such as `† 1:3` and avoid repeating the marker.

It recognises these ways of writing footnotes:

- **Two-way links.** The reference links to the note and the note links back to it, also when the back link points at a wrapper around the reference or an empty anchor just before it, as in calibre's conversion of old MOBI 6 files. A reference may also link to a whole file that holds its note (`href="note16.html"`, with no `#id`) when the file holds only that note, in one element, and the note links back to the reference; when adding footnote markup, the plugin then points the reference at the note. Link targets marked with `<a name>`, as in HTML saved from Word or LibreOffice and in older Project Gutenberg books, count like ids. The plugin recognises references by their label (such as `1`, `[12]`, `(3)`, `¹`, `*` or `iv`), superscript markup or `noteref` type. In running text, a reference can also use a label such as `[aa]`, `{268}`, `(†1)`, `[*1]`, `[A]` or `68.1` if the note opens with the same label in a link back. A link can include the preceding word if the mark is a symbol in its own element, as in `<a>law.<span>*</span></a>`, the note opens with a link back and the note has footnote markup or sits in a `div` with a footnote class. The rules for repeated labels and words with a symbol exclude links marked as citations, glossary references or index locators and targets marked as bibliography entries, glossary terms or formulae. A reference without superscript markup normally appears in running text. A superscript reference can appear in a heading. A plain reference after a word in the heading also counts if the note opens with a matching link back and the note has footnote markup or sits in a `div` with a footnote class. A recognised label can stand alone in a table cell or paragraph if the book explicitly marks both the reference and the note, as Sphinx does. A link the book types as the way back (`role="doc-backlink"`) is never taken for the reference. Contributors can find the rules for telling the reference from the note's label in `find_pairs()` in `plugin/footnotes.py`.
- **Typed one-way links.** A reference without a link back counts when the book types both the reference (`epub:type="noteref"` or `role="doc-noteref"`) and the note (`epub:type="footnote"` or `"endnote"`, or `role="doc-footnote"` or `"doc-endnote"`), as pandoc's EPUB 3 output does. A one-way symbol such as a dagger can also identify a publisher-styled note paragraph that starts with the same symbol.
- **One-way links marked as in FB2.** A link with `type="note"`, the mark FB2 uses for a note reference, counts when its label is a marker such as `1`, `[1]` or `*` and it leads to one of two layouts. The first is a single paragraph that opens with the same label and a space, such as `1. Text`, or with the label as a superscript. The second, for a superscript link or a number in brackets, is a section that opens with a heading holding only the label, followed by the text of the note. The link stays as it is when the book types the link or its target as something else, such as a citation, a bibliography entry, a heading or the start of a chapter. It also stays when the contents lists the target, with two exceptions. The first is an entry that leads to the target or to its number heading and only repeats the number of a superscript or bracketed link. The second is a list of notes marked the same way: its first notes count when the contents leaves out a later one.
- **Publisher layouts.** A note can occupy a whole heading in its own file or continue across several paragraphs. In EPUB 3 and AZW3, the plugin can include quotations, verse and other blocks inside the same `<div class="footnote">`, as in Project Gutenberg books. It groups them only when they appear to form a single note. It can also combine three consecutive blocks containing an anchor, a linked label and the note text, in that order, if the last block has a note class such as `note` and holds no heading and nothing the book marks as main text. All three blocks must be in the same file. In EPUB 3 it can also redirect references to the whole note. A linked phrase can also identify an endnote when the publisher supplies a numbered note in the back matter with a reciprocal quotation.
- **Definition lists.** Notes written as `<dl><dt>[1]</dt><dd>text</dd>…</dl>`, as in some technical books. In EPUB 3 and AZW3, a list is converted only when every `<dt>` in it is a note; each `<dt>` and the `<dd>` elements after it become one note. calibre converts each Word footnote into a separate definition list. In OpenDocument Text (ODT) conversions, a reference may point to the `<dt>` containing the label. In EPUB 3, the plugin can redirect it to the whole note even when the back link reads `←1`.
- **calibre's FB2 conversion.** calibre converts FB2 notes to one-way links that carry the note text in a `title` attribute, with each note as a heading followed by paragraphs. The paragraphs are wrapped into the note. Such a link counts as a note only when its text is a superscript inside the link, which is how calibre writes FB2 links typed as notes (`type="note"`). Untyped FB2 notes may be missed, and untyped cross-references with superscript text inside the link may be mistaken for notes.

Other ways of writing footnotes are not recognised, and unusual layouts can be misread. The tests cover the shapes above, including real calibre conversions of FB2, Word, old MOBI, HTML and Markdown books.

Some links are left alone:

- links recognised as contents or index entries, ordinary links to phrases or chapters, and links to a section the book types as a chapter or a similar part (`epub:type="chapter"`, `role="doc-chapter"`);
- notes in table cells, and blocks that hold several recognised notes at once;
- notes whose first block exceeds 6,000 characters (if later blocks take a note over that limit, only its opening part may be marked);
- reciprocal marker links whose direction is ambiguous, and one-way links without a recognised note layout.

## Known limitations

Some layouts are known to be handled wrongly. If you encounter one, please [open an issue](https://github.com/paskal/calibre-popup-footnotes/issues) with a small sample that shows the problem.

In short: some note layouts can lose text or change a note's label, and a short link at the end of a note can be removed even when its words belong to the sentence. Some notes are missed, particularly when they span several paragraphs or have several references. Ordinary sections can be mistaken for notes, and neighbouring text can be included in a note or left out of it.

<details>
<summary>The full list</summary>

Note text or targets that can change:

- Words that end a note and link back to its reference stay only when they are plain words that follow unfinished text and are followed by punctuation (`My conclusion is <a href="#r">the opposite</a>.`). Without the closing punctuation they are removed as a back link, and a back link written in that position (`Note text <a href="#r">back</a>.`) stays as text. A linked page reference that leads back to the note's own reference can disappear: `Compare <a href="#r">p. 47</a>.` becomes `Compare .`. In the later blocks of a note inside its own footnote wrapper, and where the link leads back to a typed label standing alone (recognised only by its type), the link itself is kept, so a plain "Back" there stays in the pop-up. A note also keeps its trailing back links if the plugin recognises it solely by a repeated label, a word with a symbol, a plain heading reference or its three separate blocks. If another kind of reference also cites the note, the plugin may remove a trailing back link.
- A reference labelled `1.2` gets the label `12` in the note, and a heading `1.2` just before note 12 is folded into that note.
- If the plugin recreates a decimal label after folding a heading into the note, it can turn `68.1` into `681`. A second conversion can then remove a linked page reference at the end of that note.
- When a back link with an old `<a name>` is removed, the name can come back as an id that another element of the document already has.
- A pre-formatted note that opens with an empty link back loses the spaces before its printed number.
- Two headings holding the note's number, one after another (`<h2>1</h2><h3>1</h3>`), are both folded into the note.
- A chapter heading that holds only a number, sits right before a note with the same number and is listed in the contents by that number alone (or not at all) is folded into the note.
- In a definition-list note targeted at its `<dd>`, the reference points just after the note's number instead of at the note.
- If a previous conversion added a duplicate number, as in `3. Footnote 3:`, converting the processed copy again may leave both numbers in place.

Notes that are not recognised:

- A note label in the middle of a paragraph (`Source: <a href="#r">1</a> The original manuscript.`).
- A note the book types (`role="doc-footnote"`) in a notes file that comes before the text citing it in reading order.
- A note whose only link back ends a continuation paragraph.
- A note cited both through its id and through an anchor or label at its start, or both through a declared note and its label.
- A typed reference to a `<dd>` typed as the footnote.
- A note cited only by a one-way `type="note"` link, in any of these cases:
  - the note does not open with the link's label (a number that a list adds by itself does not count), has the label in a paragraph of its own, or wraps several paragraphs in one element without a heading that holds the label;
  - the label is in a heading of its own, and the link is neither a superscript nor a number in brackets, or no element encloses both the heading and the text of the note;
  - a label that is not a superscript touches the text (`[1]Text`), is followed by a colon (`1: Text`) or is a letter with no punctuation (`a Text`);
  - the markup around the label keeps the plugin from turning it into a link (`[<sup>1</sup>] Text`);
  - the text after the label has no letters (`1. 1945.`) or is only a link that is not a web address;
  - the note comes before the link in reading order, or only another note cites it (a citation in a further paragraph of that note may still count);
  - the contents lists the note and every such note directly after it, unless the entries only repeat the numbers of superscript or bracketed links;
  - the link is not a superscript and opens its paragraph or stands in a heading.
- A second `[1]` reference to a note when calibre's table of contents was built from the book's links.
- A whole-file note whose text is only a number ("1945."), a whole-file note whose number and back link sit in separate paragraphs, and a whole-file note linked from a `<nav>` "Next" link as well.
- A declared footnote inside a figure caption, and a titled one-way note cited from inside another whole-file note.
- A note cited from a heading whose back link sits in a continuation paragraph is marked only on a second run.
- An empty link back at the start of a note keeps the note's number outside it when the number touches the text (`<sup>1</sup>See`).
- A note opening with more than 20 empty links before its number gets a second link back when the book is converted again.
- Plain labels such as `[aa]`, `{1}` or `68.1` without a matching link back at the start of the note, and unsupported labels such as `[C99]`.
- A reference such as `[aa]` or a word followed by a symbol may be missed if its note is inside a section marked as a chapter. Such a reference may also remain an ordinary link if the pop-up would contain only labels, as in `[hv] {268}`.
- A plain reference at the start of a heading or in a heading that otherwise contains only a number, as in `3. [mu]`. A plain heading reference may also be missed if neither the note nor its wrapper has footnote markup.
- A note split into an anchor, a label and a text block when the anchor and the label are in different files.
- A link containing several words before its mark, a word followed by a number in its own element (`Fig.<span>1</span>`), or an empty link whose number is supplied by CSS.
- When `[923]` and `[924]` both point to one note labelled `[923, 924]`, only the first reference may be marked.
- A note with a two-way link may be missed when the table of contents points at it or at a wrapper around it. calibre may add such a contents entry when it makes an AZW3. The plugin can still recognise the note if its label is a symbol such as `*`, linked back to the text at the start of a paragraph with a footnote class such as `class="footnote"`.
- In an AZW3 conversion, calibre may add a note's definition list to the table of contents. The plugin can then mistake the list for a chapter and skip the note.

Text that can be taken for a note, or joined to one:

- An untyped titled link with a superscript, pointing at an ordinary section (after calibre's FB2 conversion this looks exactly like a note).
- An ordinary numbered paragraph or a short chapter headed only by its number, if a link marked `type="note"` with the same number leads to it.
- Two notes in one block: two cited `<span>`s in one `<div>`, or a note written as text in a `<div>` followed by another in a child `<p>`.
- Two notes in one paragraph can appear in the same pop-up, leaving the second reference as an ordinary link.
- When a note cited by a one-way `type="note"` link has several paragraphs with no element around them all, the pop-up may hold only the first.
- When a note's number and id are in a heading of their own, converting the book to EPUB 2 and the result to EPUB 3 may leave only the first paragraph of the note in the pop-up. Converting the original book to EPUB 3 keeps the whole note.
- A quotation, verse or list can fall outside the pop-up. If the number and verse occupy separate list items, the pop-up may contain only the number.
- Even inside a footnote wrapper, the plugin may omit later blocks if the combined text exceeds 6,000 characters or a block appears to start another note or section. A heading, an opening link or a label such as `[2]` can trigger this check. A note container that holds only its label (as an earlier version of the plugin left a note whose label has a line to itself) also keeps only that label; converting the original book again gives the whole note.
- The plugin may mistake a label or a back link for prose and include the next paragraph of the wrapper in the pop-up. Examples include adjacent labels such as `XLI` and `XLIX`, a repeated Greek label with a separately formatted final `Σ`, `[ABC]/[DEF]` followed by a year, and a label followed by a "Back" link. With `ABC.ABC 1945. ↩`, the paragraph may first appear in the pop-up on a second conversion.
- A note paragraph inside a list item that follows only one or two words of the item's own (`<li>Summary.<p id="n">…`) makes the whole item the note; after three words or more the note is that paragraph alone, also when those words are the note's own label (`<li>Note to page 5 <p id="n">…`).
- A numbered section whose image, or an empty anchor before its figure, is a reference target with a link back; a section whose only link back sits in a `<nav>`.
- A bibliography reference typed as `biblioref`, two whole-file references to the rows of one table, and a file holding only links back.
- An appendix after a heading note in the same file, a page-break anchor that cuts a heading note short, and an uncited numbered note after a phrase endnote when the file also has lettered notes.
- A continuation paragraph opening with a superscript that is not a label ends a note when the note's own label is of the same kind (`<sup>14</sup>C` after a numbered note), and a note whose raised label is of another kind and touches its text (`<sup>a</sup>Text` after a numbered note) is joined to the note before it; a superscript label written with an underline, hidden or holding an embedded image is misread.
- A network-path link (`//publisher.example/n.html`) is treated as a link to the book's own `n.html`.

Other:

- If the saved EPUB output version in Preferences is 3, the plugin may upgrade a book to EPUB 3 even when you select EPUB 2 for that conversion.

</details>

## Installation

Download `popup-footnotes-<version>.zip` from the [latest release](https://github.com/paskal/calibre-popup-footnotes/releases/latest). In calibre, open Preferences, then Plugins, and choose "Load plugin from file".

On macOS, these commands download the latest release and install it:

```sh
url=$(curl -fsSL https://api.github.com/repos/paskal/calibre-popup-footnotes/releases/latest | grep -o 'https://[^"]*/popup-footnotes-[0-9.]*\.zip' | head -n 1) &&
  curl -fsSL -o /tmp/popup-footnotes.zip "$url" &&
  /Applications/calibre.app/Contents/MacOS/calibre-customize -a /tmp/popup-footnotes.zip
```

On Linux and Windows, run `calibre-customize -a` with the path of the downloaded zip.

Restart calibre afterwards. To remove the plugin, run `calibre-customize -r "Pop-up Footnotes"` (on macOS, `/Applications/calibre.app/Contents/MacOS/calibre-customize`).

The plugin requires calibre 7 or later and is tested with calibre 9.19.

## Books already in the library

If an earlier version hid a paragraph in the reading view, convert again from the original book. The processed file can contain a footnote declaration on a reading paragraph that is indistinguishable from the author’s own markup.

The plugin only processes books when they are added or converted. To fix a book that is already in the library, extract `footnotes.py` from the release zip, or use `plugin/footnotes.py` in this repository, and give its full path in the commands below. Run it with calibre's Python. Then put the result back into the library with the calibre GUI closed:

```sh
calibre-debug -e footnotes.py -- survey BOOK.epub
calibre-debug -e footnotes.py -- fix BOOK.epub FIXED.epub && calibredb add_format BOOK_ID FIXED.epub
```

`survey` reports which references need processing. `fix` refuses to overwrite an existing file and exits with status 3 when the book needs no changes, so `add_format` runs only when a fixed copy was written. `fixall OUTDIR BOOK.epub …` writes a fixed copy of each book that needs one into the existing directory `OUTDIR`, and exits with status 1 if any book failed.

To override the saved preference for one command, pass `--epub-version 2` or `--epub-version 3`. For example:

```sh
calibre-debug -e footnotes.py -- fix --epub-version 3 BOOK.epub FIXED.epub
```

## MOBI

The plugin does not process MOBI files: calibre has no way to edit them in place. Use AZW3 instead. A MOBI file made with `--mobi-file-type both` holds the same KF8 content as AZW3, plus an older MOBI 6 copy, so converting an EPUB the plugin has already fixed gives a MOBI whose KF8 part keeps the markup.

On a Kindle, replacing an old MOBI 6 file with one that has a KF8 part may reset the reading position, because the device keeps separate reading data for the two formats.

## Development

The tests build small synthetic books, so they need no real e-books:

```sh
calibre-debug -e tests/test_footnotes.py   # unit tests of note detection and the command line
tests/test_plugin.sh                       # installs the plugin into a throwaway configuration
```

`tests/test_plugin.sh` expects calibre's command line tools on `PATH`. On macOS, run `CALIBRE_BIN=/Applications/calibre.app/Contents/MacOS/ tests/test_plugin.sh`, and run the unit tests with `/Applications/calibre.app/Contents/MacOS/calibre-debug -e tests/test_footnotes.py`. `calibredb` refuses to run while the calibre GUI is open, so close it before running the script. `./build.sh` writes the plugin zip to `dist/`.

## Licence

GPL v3, like calibre itself. See [LICENSE](LICENSE).
