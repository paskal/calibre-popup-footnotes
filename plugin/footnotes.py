# Copyright (C) 2026 Dmitry Verkhoturov
# SPDX-License-Identifier: GPL-3.0-only
"""Prepare footnotes in an EPUB or AZW3 book for pop-up display.

A footnote is a short link (the reference) to a block of text (the note). EPUB 3 and AZW3
receive footnote markup. EPUB 2 receives only the reshaping unless the EPUB
output preference or command-line override selects version 3. Recognised notes:

- two-way links: the note links back to its reference (most converters);
- <dl> notes lists, one <dt>/<dd> group per note;
- Calibre's own FB2 conversion output: a one-way link whose title attribute
  holds the note text, the note being a heading plus paragraphs;
- one-way links where the book types both the reference and the note
  (epub:type or DPUB-ARIA roles), as in pandoc's EPUB 3 output;
- one-way links marked type="note", as in FB2, to a paragraph that opens with the
  link's label or to a section whose heading is that label.

A book with nothing left to mark is not touched at all.
"""
import copy
import itertools
import re
import unicodedata
from urllib.parse import quote, unquote

EPUB_NS = 'http://www.idpf.org/2007/ops'
XHTML_NS = 'http://www.w3.org/1999/xhtml'
ETYPE = '{%s}type' % EPUB_NS
NOTE_BLOCKS = {'aside', 'div', 'p', 'section', 'li', 'dt', 'dd'}
HEADINGS = {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
# a note reference is a short marker: "1", "[12]", "*", "†", "12)"
MAX_REF_TEXT = 8
# a note is text, not a chapter; anything longer is a chapter-level backlink
MAX_NOTE_TEXT = 6000
# what a note reference looks like when it is not in superscript: "1", "[12]", "(12)", "12)", "¹²", "*", "†",
# a single letter or a lower-case Roman numeral ("a", "iv")
MARKER = re.compile(r'^[\[(]?(\d{1,4}|[a-z]|(?=[ivx])x{0,3}(ix|iv|v?i{0,3}))[\])]?\.?$|^[¹²³⁴⁵⁶⁷⁸⁹⁰]{1,4}$|^[*†‡§¶#]{1,3}$')
# a note never spans table structure; a target in a table cell is a cross-reference
TABLE = {'td', 'th', 'tr', 'table', 'thead', 'tbody', 'tfoot'}
# block-level children whose text is not the prose around a reference
NOT_PROSE = NOTE_BLOCKS | HEADINGS | {'a', 'ul', 'ol', 'dl', 'table', 'figure', 'blockquote', 'pre'}
# the block whose inline text is the prose around a reference
PROSE_BLOCKS = NOTE_BLOCKS | HEADINGS | {'body', 'td', 'th', 'blockquote', 'figure', 'figcaption', 'caption'}
# elements a book may type as a note that can become an <aside> as they are
NOTE_CONTAINERS = {'aside', 'section', 'div', 'p', 'li'}
NOTE_TYPES = {'footnote', 'endnote', 'rearnote'}
NOTE_ROLES = {'doc-footnote', 'doc-endnote'}
BRACKETED = re.compile(r'^[\[(]\d{1,4}[\])]$')
ROLE_TYPES = {'doc-noteref': 'noteref', 'doc-footnote': 'footnote', 'doc-endnote': 'endnote'}
# the word a note's own label may open with: "Footnote 3:", "Anm. 3:", "Note 3:"
NOTE_WORD = (r'(?:foot|end)?notes?|fn|fu(?:\u00df|ss)noten?|anm(?:erkung)?|nota|noot|voetnoot|remarque|'
             r'\u043f\u0440\u0438\u043c(?:\u0435\u0447\u0430\u043d\u0438\u0435)?|\u0441\u043d\u043e\u0441\u043a\u0430')


def local(el):
    tag = el.tag
    return tag.rpartition('}')[2] if isinstance(tag, str) else ''


def text_of(el):
    """Visible text of an element; a comment or processing instruction has none."""
    if not isinstance(el.tag, str):
        return ''
    return ''.join(el.itertext()).strip()


def resolve(container, base, href):
    """(name, fragment) for an internal href, None for external links."""
    if not href or '://' in href or href.startswith(('mailto:', 'data:')):
        return None
    path, _, frag = href.partition('#')
    if not frag:
        return None
    frag = unquote(frag)
    if not path:
        return base, frag
    name = container.href_to_name(path, base)
    return (name, frag) if name else None


# an exploded AZW3 keeps epub:type as a plain type attribute; set per book by find_pairs
PLAIN_TYPE = [False]
# normalised text per element, cached for one find_pairs run
TEXT_CACHE = {}
# every element some link in the book points at, set by find_pairs: where the next note begins
TARGETED = {}
# references that link to a whole file holding their note, set by find_pairs: {<a>: (fragment, note element)}
WHOLE_FILE = {}
# Reserved fragment names in each reading document, including legacy named anchors.
FRAGMENTS = {}
# {(name, fragment): labels} the contents points at, without the entries calibre copied from note links; set
# by find_pairs
CONTENTS = {}
# {document name: {fragment: element}}, filled on demand for one run (cleared by find_pairs)
LANDINGS = {}
# every element a link that reads as a note label points at, wherever that link stands (a table cell, a line
# of its own), set by find_pairs: {element: [links]}
LABELLED = {}
# typed labels that stand alone (a table cell, a line of links) and were taken as references, set by find_pairs
ALONE = set()
# labels that are not markers by their spelling alone: "[aa]", "{268}", "(\u20201)", "[*1]", "[A]", "68.1". A link
# with one is a reference only when its note opens with the same label in a link back to it; find_pairs lists
# those links here
ECHO_LABEL = re.compile(r'[\[({](?:\d{1,4}|[a-z]{1,3}|[A-Z]|[*\u2020\u2021\u00a7\u00b6#]{1,3}\d{0,4})[\])}]\.?|\d{1,4}\.\d{1,3}')
ECHOED = set()
# references whose note counts only by the newer rules (a label the note repeats, a plain reference in a heading to
# a note only its wrapper names): such a note keeps every link, see tidy_note. Set by find_pairs
NEWLY = set()
# accepted references that stand inside another note, set by find_pairs
NESTED = set()
# accepted references in the further paragraphs of a note, which its <aside> will take in, set by grouped_notes
GROUPED = set()
# what a book may type a link or its destination as that is not a note
OTHER_LINKS = {'biblioref', 'glossref', 'doc-biblioref', 'doc-glossref', 'index-locator', 'index-xref-preferred',
               'index-xref-related', 'doc-pagebreak', 'pagebreak'}
OTHER_PLACES = {'bibliography', 'biblioentry', 'glossary', 'glossterm', 'glossdef', 'index', 'doc-bibliography',
                'doc-biblioentry', 'doc-glossary', 'doc-index', 'doc-chapter', 'chapter', 'math', 'figure'}


def typed_otherwise(a, *places, chapters=False):
    """The book types the link, or one of the places (with what is around each), as something that is not a
    note: a citation and its bibliography entry, a glossary term, an index locator, a formula; with chapters, a
    chapter as well."""
    def kinds(x):
        return types_of(x) | set((x.get('role') or '').split())
    other = OTHER_PLACES if chapters else OTHER_PLACES - {'doc-chapter', 'chapter'}
    return bool(OTHER_LINKS & kinds(a)) or any(
        other & kinds(x) for el in places if el is not None for x in (el, *el.iterancestors()))


def main_text(el):
    """The book marks the element as its main text or as a section of it: <main>, role="main", bodymatter, a
    chapter."""
    return local(el) == 'main' or 'main' in (el.get('role') or '').split() or 'bodymatter' in types_of(el) \
        or declared_section(el)


# elements the table of contents points at, for one find_pairs run
LISTED = set()
# elements any link of the book points at, for one find_pairs run
LINKED = set()

# a section of the book a publisher types: never a note, whatever links to it and back
SECTION_TYPES = {'chapter', 'part', 'volume', 'division', 'preface', 'prologue', 'epilogue', 'foreword',
                 'introduction', 'afterword', 'conclusion', 'appendix', 'acknowledgments', 'dedication',
                 'colophon', 'titlepage', 'toc', 'index', 'glossary', 'bibliography'}


def unused_id(name, base):
    taken = FRAGMENTS.setdefault(name, set())
    result = base
    for suffix in itertools.count(2):
        if result not in taken:
            break
        result = '%s-%d' % (base, suffix)
    taken.add(result)
    return result


def types_of(el, marked=False):
    """epub:type values plus the plain type attribute, which an exploded AZW3 uses for epub:type. With
    marked=True (is this already done?) the plain attribute counts only in an AZW3: in an EPUB a plain
    type="noteref", left by converting a fixed AZW3, is not markup Send to Kindle reads."""
    out = set((el.get(ETYPE) or '').split())
    if not marked or PLAIN_TYPE[0]:
        out |= set((el.get('type') or '').split())
    if not marked:
        # DPUB-ARIA roles say the same; a Kindle reads only epub:type, so they never count as done
        out |= {ROLE_TYPES[r] for r in (el.get('role') or '').split() if r in ROLE_TYPES}
    return out


def ntext(el):
    """The element's text without whitespace, cached for one find_pairs run."""
    t = TEXT_CACHE.get(el)
    if t is None:
        t = TEXT_CACHE[el] = re.sub(r'\s+', '', text_of(el))
    return t


def declared_section(el):
    """The book types the element as a chapter or another section of its own (epub:type or a DPUB-ARIA role)."""
    roles = {r[4:] for r in (el.get('role') or '').split() if r.startswith('doc-')}
    return bool(SECTION_TYPES & (types_of(el) | roles))


def declared_backlink(a):
    """The book says the link returns from a note to its reference."""
    return 'doc-backlink' in (a.get('role') or '').split() or 'backlink' in types_of(a)


def hidden_inline(el):
    """The element's own attributes hide it: hidden, or an inline display:none or visibility:hidden."""
    return el.get('hidden') is not None or bool(re.search(
        r'(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse))\s*(?:!\s*important\s*)?(?:;|$)',
        el.get('style') or '', re.I))


def is_note(el, marked=False):
    """A note in the form this plugin produces: an <aside> (or <li>) typed as a note."""
    return local(el) in {'aside', 'li'} and bool(NOTE_TYPES & types_of(el, marked))


def declared_note(el):
    """Any element the book itself types as a note, whatever its tag."""
    return bool(NOTE_TYPES & types_of(el))


def superscript_inside(a):
    """All of the link's text is superscript inside it, as calibre writes FB2 links typed as notes. Only the
    outermost <sup> counts: calibre wraps an FB2 marker that is already a superscript in a second one."""
    outer = [x for x in a.iter() if local(x) == 'sup' and
             not any(local(p) == 'sup' for p in x.iterancestors() if p is not a and a in p.iterancestors())]
    return bool(outer) and re.sub(r'\s+', '', ''.join(text_of(x) for x in outer)) == re.sub(r'\s+', '', text_of(a))


def is_superscript(a):
    """The link is a superscript: inside <sup>, or all of its text is."""
    return any(local(x) == 'sup' for x in a.iterancestors()) or superscript_inside(a)


def looks_like_marker(a):
    """A note reference: marker text ("1", "[2]", "*", "iv"), a link that is all superscript, one the
    book already types as a noteref, or one whose label its note repeats (ECHOED)."""
    return 'noteref' in types_of(a) or bool(MARKER.match(text_of(a))) or is_superscript(a) or a in ECHOED


def marked_word(a):
    """The link wraps one word and, in an element of its own at the end, a note mark: <a>law.<span>*</span></a>."""
    last = a[-1] if len(a) else None
    if last is None or not isinstance(last.tag, str) or local(last) not in {'span', 'sup', 'small', 'b', 'i', 'em', 'strong'} \
            or (last.tail or '').strip() or not re.fullmatch(r'[*\u2020\u2021\u00a7\u00b6]{1,3}', ntext(last)):
        return False  # (a number there can be part of the word: CO<sub>2</sub>)
    word = text_of(a)[:-len(text_of(last))] if text_of(last) else ''
    return bool(re.fullmatch(r'[^\W\d_][\w\u2019\'-]{0,29}[.,;:!?\u201d\u2019"\')]{0,3}', word))


def prose_of(el):
    """The inline text of el outside links and child blocks: the words a reader reads around a reference."""
    parts = [el.text or '']
    for kid in el:
        if isinstance(kid.tag, str) and local(kid) not in NOT_PROSE:
            parts.append(prose_of(kid))
        parts.append(kid.tail or '')
    return ''.join(parts)


PROSE_CACHE = {}


def opens_block(link):
    """Nothing but whitespace comes before the link in its block: a note's label ("1. The note…"),
    not a reference inside prose."""
    block = link.getparent()
    while block is not None and local(block) not in NOTE_BLOCKS | HEADINGS | {'body', 'td', 'th'}:
        block = block.getparent()
    if block is None:
        return False
    for el in block.iter():
        if el is link:
            return True
        tail_before = el is not block and link not in el.iterdescendants() and re.search(r'\w', el.tail or '')
        if not isinstance(el.tag, str):  # a comment: its own text is not content, its tail is
            if tail_before:
                return False
            continue
        if local(el) in {'img', 'svg', 'object', 'math', 'video', 'audio', 'iframe'} and link not in el.iterdescendants():
            return False  # an illustration before the link is content
        if re.search(r'\w', el.text or '') or tail_before:  # "[" before "←1" is not content
            return False
    return False


def in_running_text(a):
    """The reference sits in prose: its block has letters outside any link (in a table cell, any text,
    such as the number a footnote is on). A contents page, an index or a grid of chapter numbers is links,
    numbers and whitespace."""
    block = a.getparent()
    while block is not None and local(block) not in PROSE_BLOCKS:
        block = block.getparent()
    if block is None:
        return False
    if block not in PROSE_CACHE:  # an index block can hold thousands of links
        if any(local(x) in {'td', 'th'} for x in [block, *block.iterancestors()]):
            # in a table a footnote often sits on a number; punctuation alone is not one
            PROSE_CACHE[block] = re.search(r'\w', prose_of(block)) is not None
        else:
            PROSE_CACHE[block] = re.search(r'[^\W\d_]', prose_of(block)) is not None
    return PROSE_CACHE[block]


def detach(el):
    """Remove el; its tail stays where it was."""
    prev = el.getprevious()
    if prev is not None:
        prev.tail = (prev.tail or '') + (el.tail or '')
    else:
        parent = el.getparent()
        parent.text = (parent.text or '') + (el.tail or '')
    el.getparent().remove(el)
    el.tail = None


def move_after(el, target):
    """Move el, without its tail, to just after target, before target's tail text."""
    detach(el)
    el.tail, target.tail = target.tail, None
    target.addnext(el)


def move_before(el, target):
    """Move el, without its tail, to just before target; the tail stays where el was."""
    prev = el.getprevious()
    if prev is not None:
        prev.tail = (prev.tail or '') + (el.tail or '')
    else:
        parent = el.getparent()
        parent.text = (parent.text or '') + (el.tail or '')
    el.getparent().remove(el)
    el.tail = None
    target.addprevious(el)


def lead_with_media(target):
    """Everything before target in its parent is a media element with no text around it."""
    parent = target.getparent()
    if parent is None or (parent.text or '').strip():
        return False
    before = list(parent)[:list(parent).index(target)]
    return bool(before) and all(isinstance(x.tag, str) and local(x) in CONTENT and not text_of(x) and
                                not (x.tail or '').strip() for x in before)


def opens_note(target, note):
    """Nothing visible precedes target in the note: no text, and no image or other content element."""
    if not at_document_start(target, note):
        return False
    ancestors = set(target.iterancestors())
    for el in note.iter():
        if el is target:
            return True
        if isinstance(el.tag, str) and el not in ancestors and local(el) in CONTENT:
            return False
    return False


def at_document_start(target, body):
    """No text in the document comes before target."""
    if body is None:
        return False
    ancestors = set(target.iterancestors())
    for el in body.iter():
        if el is target:
            return True
        if not isinstance(el.tag, str):
            if (el.tail or '').strip():
                return False
            continue
        # an ancestor's tail comes after the target; any other element visited first precedes it
        if (el.text or '').strip() or (el not in ancestors and (el.tail or '').strip()):
            return False
    return False


def contents_destination(block, toc, name, skip_self=False):
    """The block, or a wrapper around it that adds no text of its own, is a destination of the contents.
    skip_self ignores an entry on the block itself: calibre lists each FB2 note heading in the contents."""
    # a heading note is the heading with the paragraphs after it; compared without whitespace, which
    # differs between joined parts and the text of their parent
    text = text_of(block) + note_text(block) if local(block) in HEADINGS else note_text(block)
    text = re.sub(r'\s+', '', text)
    for el in [block, *block.iterancestors()]:
        if el is not block and ntext(el) != text:
            break
        if el.get('id') and (name, el.get('id')) in toc and not (skip_self and el is block):
            return True
        if local(el) == 'body':
            break
    return False


def toc_targets(container):
    """{(name, fragment): labels} the book's table of contents points at; fragment None for a whole file."""
    out = {}
    try:
        from calibre.ebooks.oeb.polish.toc import get_toc
        for node in get_toc(container).iterdescendants():
            if node.dest:
                out.setdefault((node.dest, unquote(node.frag) if node.frag else None), set()).add(
                    norm(node.title or ''))
    except Exception:
        pass
    return out


def note_block(el, body):
    """The element that becomes the pop-up: an existing note, a <dt> of a notes list, or the nearest block."""
    chain = []
    for anc in [el, *el.iterancestors()]:
        if anc is body:
            break
        if local(anc) in TABLE or local(anc) == 'figure':
            return None  # a table cell or a figure is a cross-reference target, never a note
        chain.append(anc)
    heading = next((x for x in chain if local(x) in HEADINGS), None)
    # a note container the book declares around the heading takes precedence
    if heading is not None and standalone_note_heading(heading) and not any(
            declared_note(x) and local(x) in NOTE_CONTAINERS for x in chain[chain.index(heading) + 1:]):
        return heading
    in_list = any(local(x) in {'dt', 'dd', 'dl'} for x in chain)
    for anc in chain:
        # inside a notes list the term and its description are handled below, typed or not; an <aside>
        # is a note on its own wherever it sits
        if declared_note(anc) and local(anc) in NOTE_CONTAINERS and (local(anc) == 'aside' or not in_list):
            return anc
    if local(el) == 'dl':
        # calibre's DOCX output: one <dl id="note_1"><dt>[←1]</dt><dd>text</dd></dl> per footnote
        el = next((x for x in el if isinstance(x.tag, str) and local(x) == 'dt'), None)
        if el is None:
            return None
    while el is not None and el is not body and local(el) not in NOTE_BLOCKS:
        el = el.getparent()
    if el is None or el is body:
        return None
    li = el.getparent()
    if li is not None and local(li) == 'li' and next((x for x in li if isinstance(x.tag, str)), None) is el:
        # an endnote label in the first paragraph of a list item, or printed before it ("[1] <p>…", "\u0430) <p>…",
        # "Note 1. <p>…"): the note is the whole item. A paragraph after a phrase of the item's own, three words
        # or more, is a note inside the item
        before = (li.text or '') + ''.join(x.tail or '' for x in el.itersiblings(preceding=True))
        if len(re.findall(r'\w+', before)) < 3:
            el = li
    # inside a notes list the term and its description are one note, represented by the <dt>
    for anc in [el, *el.iterancestors()]:
        if anc is body:
            break
        if local(anc) in {'dt', 'dd'}:
            dl = anc.getparent()
            if dl is None or local(dl) != 'dl':
                return None  # <dl><div><dt>…: grouped lists are left alone
            if local(anc) == 'dt':
                return anc
            dt = next((x for x in anc.itersiblings(preceding=True)
                       if isinstance(x.tag, str) and local(x) == 'dt'), None)
            return dt
        if local(anc) == 'dl':
            return None
    return el


def norm(text):
    return ' '.join(text.split())


def heading_note(h):
    """Calibre's FB2 input puts each note in its own file: <h1 id="n_1">1</h1><p>text</p>."""
    level = int(local(h)[1])
    out = []
    for sib in h.itersiblings():
        if not isinstance(sib.tag, str):
            out.append(sib)
            continue
        if local(sib) in {'section', 'article', 'aside', 'nav', 'hr'}:
            break  # a section of its own, or a rule (calibre puts <hr/> before each further FB2 body), ends it
        # a heading of the note's level or above, here or inside a container, ends it; a subtitle (calibre
        # renders <subtitle> as <h5>) or a titled poem (<blockquote><div><h3>) is part of the note. So does
        # the start of another linked place: calibre writes an untitled FB2 note as <div><a id="n_2"/></div>
        if any((local(x) in HEADINGS and int(local(x)[1]) <= level) or x in TARGETED for x in sib.iter()):
            break
        out.append(sib)
    return out


def dt_group(dt):
    """A <dt> with the <dd> elements that follow it, up to the next <dt>."""
    out = [dt]
    for sib in dt.itersiblings():
        if isinstance(sib.tag, str) and local(sib) == 'dt':
            break
        if isinstance(sib.tag, str):
            out.append(sib)
    return out


def only_body_content(el):
    """The body holds this element, optional wrappers and empty layout spacers."""
    while local(el) != 'body':
        parent = el.getparent()
        if parent is None or local(parent) not in {'div', 'section', 'body'} or (parent.text or '').strip():
            return False
        for sib in parent:
            if (sib.tail or '').strip():
                return False
            if sib is not el and isinstance(sib.tag, str) and (
                    local(sib) not in {'div', 'p', 'span', 'br'} or len(sib) or (sib.text or '').strip()):
                return False
        el = parent
    return True


def standalone_note_heading(el):
    """Some publishers put the marker, backlink and all the prose in a single heading."""
    if not (declared_note(el) or any(re.fullmatch(r'(?:footnote|endnote)\d*', c)
                                    for c in (el.get('class') or '').lower().split())):
        return False
    if not only_body_content(el):
        return False
    link = opening_link(el)
    return link is not None and MARKER.fullmatch(ntext(link)) and WORD.search(prose_of(el)) is not None


SPLIT = {}


def split_parts(block):
    """The label block and the text block of a note whose target is an anchor in a block of its own:
    <div><a id="n"/></div><div><a href="#ref">[1]</a></div><div class="note">text</div>, as Project Gutenberg's
    converter wraps the loose anchor and label of an older HTML note. Empty for any other block. Cached for one
    find_pairs run."""
    parts = SPLIT.get(block)
    if parts is None:
        parts = ()
        if anchors_only(block) and note_wrapper(block) is None:
            label = block.getnext()
            text = label.getnext() if label is not None else None
            if text is not None and all(isinstance(x.tag, str) and local(x) in {'div', 'p'} for x in (label, text)) \
                    and not (label.tail or '').strip() and len(label) == 1 and local(label[0]) == 'a' \
                    and label[0].get('href') and ntext(label) == ntext(label[0]) and MARKER.fullmatch(ntext(label)) \
                    and any(NOTE_WRAPPER.fullmatch(c) for c in (text.get('class') or '').lower().split()) \
                    and WORD.search(text_of(text)) and opening_link(text) is None \
                    and not any(isinstance(x.tag, str) and (
                        local(x) in HEADINGS or x in LISTED or x in LINKED or declared_note(x) or main_text(x)
                        or types_of(x) & HEADING_TYPES or 'heading' in (x.get('role') or '').split())
                        for part in (label, text) for x in part.iter()):
                parts = (label, text)
        SPLIT[block] = parts
    return parts


def split_label(note):
    """The label link of a note an earlier run built from an anchor block, a label block and a text block; None
    for any other note. The label block may hold empty anchors besides the link: the id of a heading that was
    folded into the note is kept in one."""
    kids = [k for k in note if isinstance(k.tag, str)]
    if len(kids) < 3 or (note.text or '').strip() or not anchors_only(kids[0]) or local(kids[1]) not in {'div', 'p'}:
        return None
    links = [x for x in kids[1] if not (isinstance(x.tag, str) and empty_anchor(x))]
    if len(links) != 1 or not isinstance(links[0].tag, str) or local(links[0]) != 'a' or not links[0].get('href') \
            or ntext(kids[1]) != ntext(links[0]):
        return None
    return links[0]


def was_split(note):
    """A note an earlier run built from an anchor block, a label block and a text block."""
    return split_label(note) is not None


def note_parts(block):
    """The top-level elements that end up inside the pop-up."""
    if local(block) in HEADINGS:
        if standalone_note_heading(block):
            return [block]
        return [s for s in heading_note(block) if isinstance(s.tag, str)]
    if local(block) == 'dt':
        return dt_group(block)
    return [block, *split_parts(block)]


def note_elements(block):
    """Every element that ends up inside the pop-up."""
    return [el for part in note_parts(block) for el in part.iter()]


NOTE_TEXT_CACHE = {}


def note_text(block):
    """The pop-up's text, cached for one find_pairs run: many references can share one block."""
    t = NOTE_TEXT_CACHE.get(block)
    if t is None:
        t = NOTE_TEXT_CACHE[block] = norm(' '.join(text_of(p) for p in note_parts(block)))
    return t


def titled_note(a, target, body):
    """A link that carries the note text in its title (calibre's FB2 input does this).
    Returns the note block, or the note's heading when the note is a heading plus paragraphs."""
    title = norm(a.get('title') or '')[:40]
    if len(title) < 2 or body is None:
        return None
    # calibre's FB2 output titles every link, cross-references included, but puts a <sup> inside only the
    # links typed as notes; a <sup> around a link is the author's typography
    if not superscript_inside(a):
        return None
    if local(target) in HEADINGS and target.getparent() is body:
        return target if heading_note(target) and title in note_text(target) else None
    block = note_block(target, body)
    if block is None or local(block) in HEADINGS or title not in note_text(block):
        return None
    return block


def wrap_heading_note(h, mark=True):
    """Group the paragraphs after an FB2 note heading and move the link target to the group."""
    from lxml import etree
    parent = h.getparent()
    wrapper = etree.Element('{%s}%s' % (XHTML_NS, 'aside' if mark else 'div'))
    if h.get('id'):
        wrapper.set('id', h.attrib.pop('id'))
    if mark:
        wrapper.set(ETYPE, 'footnote')
    sibs = heading_note(h)
    parent.insert(parent.index(h) + 1, wrapper)
    for sib in sibs:
        wrapper.append(sib)
    return wrapper


def ref_ids(a):
    """The ids a back link may point at: the <a>'s own; those of wrappers that hold only the link
    (calibre's MOBI 6 input puts it on <sup><small id>); an empty anchor right before the link
    (<a id="filepos359"></a><a href=…>[3]</a>, the same input's plain references)."""
    out = {i for i in (a.get('id'), a.get('name')) if i}
    chain = set()
    el = a
    while True:
        p = el.getparent()
        if p is None or local(p) not in {'sup', 'span', 'small', 'b', 'i', 'em', 'strong'} or \
                len(p) != 1 or (p.text or '').strip() or (el.tail or '').strip():
            break
        if p.get('id'):
            out.add(p.get('id'))
        chain.add(p)
        el = p
    # an empty anchor right before the link or before one of its wrappers
    for el in [a, *[x for x in a.iterancestors() if x in chain]]:
        prev = el.getprevious()
        if prev is not None and local(prev) == 'a' and (prev.get('id') or prev.get('name')) and \
                not prev.get('href') and not text_of(prev) and not (prev.tail or '').strip():
            out.update(i for i in (prev.get('id'), prev.get('name')) if i)
    # (the anchor a split note's label returns to, when find_pairs has settled that this link is its reference)
    out |= SPLIT_REFS.get(a, set())
    return out


SPLIT_REFS = {}


def ids_before(a):
    """Ids of the empty anchors in a block of their own right before the block that holds only this link
    (Project Gutenberg's converter wraps the loose anchor and the loose link of an older HTML book in a <div>
    each). A page break is a place in the book, not the reference's anchor."""
    el = a
    while True:
        p = el.getparent()
        if p is None or local(p) not in {'sup', 'span', 'small', 'b', 'i', 'em', 'strong'} or len(p) != 1 \
                or (p.text or '').strip() or (el.tail or '').strip():
            break
        el = p
    holder = el.getparent()
    if holder is None or local(holder) not in {'div', 'p'} or len(holder) != 1 or (holder.text or '').strip() \
            or (el.tail or '').strip():
        return set()
    before = holder.getprevious()
    if before is None or not anchors_only(before):
        return set()
    return {i for x in before if 'pagebreak' not in types_of(x) and 'doc-pagebreak' not in (x.get('role') or '').split()
            for i in (x.get('id'), x.get('name')) if i}


def anchors_only(block):
    """A <div> or <p> holding nothing but empty anchors, with no text after it."""
    # (the cheap tests first: the block before a link can be a long one)
    return isinstance(block.tag, str) and local(block) in {'div', 'p'} and 0 < len(block) <= 4 \
        and not (block.text or '').strip() and not (block.tail or '').strip() \
        and all(isinstance(x.tag, str) and empty_anchor(x) and not (x.tail or '').strip() for x in block)


def whole_file_targets(container, roots, bodies, ids, toc):
    """{<a>: (name, fragment)} for references that link to a whole file holding one note, without an #id:
    <a id="r16" href="note16.html">, where the body of note16.html is a single element, the note, which links back
    to #r16 and has text besides its labels. Left to the usual rules: files the contents points into (chapters),
    files some link reaches with an #id, files holding a heading or navigation, and files whose references have
    different labels or link back from different blocks (several notes). The target is the note block's id, or a
    new one that find_pairs adds to ids and fix_container sets. Fills WHOLE_FILE."""
    WHOLE_FILE.clear()
    by_id = {}
    refs = {}
    minted = {}
    for n, root in roots.items():
        for a in root.iter('{%s}a' % XHTML_NS):
            href = a.get('href') or ''
            path, _, frag = href.partition('#')
            if '://' in href or href.startswith(('mailto:', 'data:')):
                continue
            tn = container.href_to_name(path, n) if path else n
            if tn is None or tn not in roots:
                continue
            if frag:
                by_id.setdefault(tn, set()).add(unquote(frag))
            elif tn != n and ref_ids(a):
                refs.setdefault(tn, []).append((n, a))
    out = {}
    for tn, cites in refs.items():
        body = bodies.get(tn)
        labels = {norm(text_of(a)) for _, a in cites}
        if body is None or len(labels) > 1:
            continue
        if tn in by_id:
            # A note can cite another note. Its own reference id is a return destination,
            # while other fragment targets still rule out treating the whole file as one note.
            nested = {frag for link in body.iter('{%s}a' % XHTML_NS) if link.get('href') and
                      publisher_reference(link) and looks_like_marker(link) for frag in ref_ids(link)}
            if not by_id[tn] <= nested:
                continue
        # calibre builds a contents from links when a book has none ("16" for footnote16.html): an entry labelled
        # with the references' own marker is such a copy, not a chapter
        if any(name == tn and not (frag is None and t <= labels and all(MARKER.match(x) for x in t))
               for (name, frag), t in toc.items()):
            continue
        kids = [k for k in body if isinstance(k.tag, str)]
        if len(kids) != 1 or (body.text or '').strip() or any((k.tail or '').strip() for k in body) or \
                any(local(x) in HEADINGS or local(x) == 'nav' for x in body.iter()):
            continue
        declared = [x for x in body.iter() if declared_note(x) and local(x) in NOTE_CONTAINERS]
        if len(declared) > 1:
            continue
        block = note_block(declared[0] if declared else kids[0], body)
        if block is None:
            continue
        links = [b for b in body.iter('{%s}a' % XHTML_NS) if b.get('href')]
        backs_of = {}
        for n, a in cites:
            aids = {(n, i) for i in ref_ids(a)}
            backs_of[a] = [b for b in links if resolve(container, tn, b.get('href')) in aids]
        # several notes in one wrapper, all labelled "*" or numbered again in each chapter
        if len({note_block(b, body) for bs in backs_of.values() for b in bs}) > 1:
            continue
        for n, a in cites:
            backs = backs_of[a]
            if not backs:
                continue
            # text besides the links back and a leading number: "16 Back" alone is not a note
            rest = note_text(block)
            for b in backs:
                rest = rest.replace(norm(text_of(b)), '', 1)
            if not WORD.search(re.sub(r'^[\W_]*(\d{1,4}|[*\u2020\u2021\u00a7]{1,3}|[a-z])(?!\w)', '', rest)):
                continue
            # one id for the note, however many references reach it
            fid = block.get('id') or minted.get(block)
            if not fid:
                fid = minted[block] = unused_id(tn, 'note-' + sorted(ref_ids(a))[0])
                ids[(tn, fid)] = block
            out[a] = (tn, fid)
            WHOLE_FILE[a] = (fid, block)
    return out


def note_class(block):
    return any(re.fullmatch(r'(?:note|footnote|endnote)(?:\d+|para)?', c) for c in (block.get('class') or '').lower().split())


def styled_note(block):
    return local(block) in {'p', 'aside'} and note_class(block)


def publisher_reference(a):
    """An explicit reference class on the link or its inline formatting, including InDesign exports."""
    for el in itertools.chain([a], a.iterancestors()):
        if local(el) in PROSE_BLOCKS:
            break
        if any(re.fullmatch(r'(?:footnote|endnote)ref\d*|_id(?:footnote|endnote)link', token, re.I)
               for token in (el.get('class') or '').split()):
            return True
    return False


def nested_note_target(a, block):
    return styled_note(block) or (publisher_reference(a) and (a in WHOLE_FILE or is_note(block)))


def note_link(a):
    """type="note" on a link is how FB2 marks a reference to a note; some converters to EPUB keep it."""
    return 'note' in (a.get('type') or '').split()


def labelled_paragraph(block, number):
    """The block is one paragraph that opens with the number as a label ("1. ", "[1] ", "<sup>1</sup>") and has
    words of its own or a web link after it. The other links ("1. <a>The Arrival</a>" in a contents) do not count."""
    lead = lead_block(block)
    if local(block) not in NOTE_CONTAINERS or ntext(lead) != ntext(block) or any(
            local(x) in NOT_PROSE - {'a'} for x in lead.iterdescendants()):
        return False
    label = r'[\[(]?%s[\])]?\.?' % re.escape(number)
    token = re.match(r'\s*(\S+)\s', text_with_breaks(lead))
    raised = []
    printed = element_label(lead, raised) or ''
    if not (token and re.fullmatch(label, token.group(1)) and not lone_letter(token.group(1))) and not (
            raised and raised[0] is not None and re.fullmatch(label, printed)):
        return False
    if not re.search(r'[^\W\d_]', re.sub(r'^\s*' + label, '', prose_of(lead), count=1)) and not any(
            '://' in (x.get('href') or '') for x in lead.iter('{%s}a' % XHTML_NS)):
        return False
    # tidy_note must be able to link the printed label: otherwise it would print the number a second time
    if any(not x.get('href') and marker_text(x) == number and opens_note(x, block) for x in lead.iter('{%s}a' % XHTML_NS)):
        return True
    trial = copy.deepcopy(block)
    insert_number_link(trial, number, '#')
    return text_of(trial) == text_of(block)


def number_heading(target):
    """The heading at a link's target: the one around it, right after it when it is an empty anchor, or the first
    thing inside it."""
    around = next((x for x in [target, *target.iterancestors()] if local(x) in HEADINGS), None)
    if around is not None:
        return around
    inside = target.itersiblings() if empty_anchor(target) else target
    first = next((x for x in inside if isinstance(x.tag, str) and not empty_anchor(x)), None)
    return first if first is not None and local(first) in HEADINGS else None


def labelled_section(block, number):
    """The block opens with a heading that holds only the number, and has words of its own or a web link after it:
    <div id="n1"><h1>1</h1><p>The note.</p></div>, as some converters write an FB2 note."""
    if local(block) not in NOTE_CONTAINERS or WORD.search(block.text or '') or has_title(block):
        return False
    label = next((x for x in block if isinstance(x.tag, str) and not empty_anchor(x)), None)
    # (the same test tidy_note folds a heading by)
    if label is None or local(label) not in HEADINGS or re.sub(r'[\[\]()\s.]', '', text_of(label)) != number:
        return False
    links = list(block.iter('{%s}a' % XHTML_NS))
    linked = {x for a in links for x in a.iter()} | set(label.iter())
    return any(re.search(r'[^\W\d_]', prose_of(x)) for x in block.iter() if isinstance(x.tag, str) and x not in linked) or any(
        '://' in (a.get('href') or '') for a in links)


def before_a_note(name, block, notes, bodies, spine):
    """The next text after the block, there or at the start of the next file, opens one of the notes: the block is
    the first of a list of notes when the contents points at it, not a chapter."""
    def opens_one(el):
        return any(x in notes and at_document_start(x, el) for x in el.iter())
    el = block
    while local(el) != 'body':
        if (el.tail or '').strip():
            return False
        for after in el.itersiblings():
            if isinstance(after.tag, str) and (text_of(after) or any(local(x) in CONTENT for x in after.iter())):
                return opens_one(after)
            if (after.tail or '').strip():
                return False
        el = el.getparent()
        if el is None:
            return False
    following = min((n for n in bodies if n in spine and spine[n] > spine.get(name, len(spine))), key=spine.get, default=None)
    return following is not None and bodies[following] is not None and opens_one(bodies[following])


def opens_section(block, listed=True):
    """The block is a heading, a contents entry or the start of a chapter, as the book types it or, with listed, as its
    contents lists it: the block, a place in it, or a place before it with no text in between."""
    in_contents = LISTED if listed else ()
    def kinds(x):
        return types_of(x) | set((x.get('role') or '').split())
    if any(x in in_contents or kinds(x) & (HEADING_TYPES | {'heading'}) for x in block.iter() if isinstance(x.tag, str)):
        return True
    if main_text(block) or any({'toc', 'doc-toc'} & kinds(x) for x in block.iterancestors()):
        return True
    for el in [block, *block.iterancestors()]:
        parent = el.getparent()
        if parent is None or local(el) == 'body':
            return False
        for before in el.itersiblings(preceding=True):
            if (before.tail or '').strip() or text_of(before):
                return False
            if any(x in in_contents for x in before.iter()):
                return True
        if (parent.text or '').strip():
            return False
        if parent in in_contents or main_text(parent) or kinds(parent) & (HEADING_TYPES | {'heading'}):
            return True
    return False


def phrase_endnote(container, name, ref, tn, target):
    """A linked phrase with a reciprocal quotation in a publisher's numbered backmatter note."""
    if name == tn or not ref_ids(ref) or local(target) != 'a' or not empty_anchor(target):
        return False
    block = target.getparent()
    if block is None or not styled_note(block) or not any(
            types_of(x) & {'backmatter', 'endnotes'} for x in block.iterancestors()):
        return False
    if not re.match(r'^\s*\d{1,4}\b', text_of(block)):
        return False
    back = target.getnext()
    if back is None or local(back) != 'a' or not links_back(container, tn, back, {(name, i) for i in ref_ids(ref)}):
        return False
    prose = (back.tail or '') + ''.join(text_of(x) + (x.tail or '') for x in back.itersiblings())
    return bool(WORD.search(text_of(back)) and WORD.search(prose))


def find_pairs(container):
    """List of (doc name, <a> ref, note doc name, note block element)."""
    from calibre.ebooks.oeb.base import OEB_DOCS
    docs = [n for n, mt in container.mime_map.items() if mt in OEB_DOCS]
    roots = {}
    for n in docs:
        try:
            roots[n] = container.parsed(n)
        except Exception:
            continue
    ids = {}
    names = []
    order = {}
    spine = {}
    try:
        for i, (n, _linear) in enumerate(container.spine_names):
            spine.setdefault(n, i)
    except Exception:
        pass
    for n, root in roots.items():
        for k, el in enumerate(root.iter()):
            order[el] = (spine.get(n, len(spine)), k)
            if not isinstance(el.tag, str):
                continue
            if el.get('id'):
                ids.setdefault((n, el.get('id')), el)
            # old HTML (Word, LibreOffice, Project Gutenberg) marks link targets with <a name>; an id wins
            if local(el) == 'a' and el.get('name'):
                names.append(((n, el.get('name')), el))
    for k, el in names:
        ids.setdefault(k, el)
    FRAGMENTS.clear()
    for name, frag in ids:
        FRAGMENTS.setdefault(name, set()).add(frag)
    bodies = {n: next(iter(root.iter('{%s}body' % XHTML_NS)), None) for n, root in roots.items()}
    # a chapter is a destination in the table of contents; a note never is
    toc = toc_targets(container)
    PLAIN_TYPE[0] = container.book_type == 'azw3'
    TEXT_CACHE.clear()
    PROSE_CACHE.clear()
    NOTE_TEXT_CACHE.clear()
    TARGETED.clear()
    LANDINGS.clear()
    LABELLED.clear()
    ALONE.clear()
    SPLIT.clear()
    SPLIT_REFS.clear()
    ECHOED.clear()
    NEWLY.clear()
    NESTED.clear()
    for n, root in roots.items():
        for a in root.iter('{%s}a' % XHTML_NS):
            if not a.get('href') or MARKER.match(text_of(a)):
                continue
            # the label in one of the spellings above, or a mark that closes a link around the word before it
            # ("<a>Josephus;<span>*</span></a>"): the note then opens with any link back ("[BACK]")
            spelled = bool(ECHO_LABEL.fullmatch(ntext(a)))
            if not spelled and not marked_word(a):
                continue
            # (a link the book types as something else, a citation or a glossary term, is that)
            if typed_otherwise(a, a.getparent()) or declared_backlink(a):
                continue
            dest = resolve(container, n, a.get('href'))
            target = ids.get(dest) if dest else None
            if target is None or opens_block(a) or not in_running_text(a) or any(
                    local(x) == 'nav' for x in a.iterancestors()):
                continue
            block = note_block(target, bodies.get(dest[0]))
            if block is None or typed_otherwise(a, target, block, chapters=True):
                continue  # a bibliography or glossary entry, a formula or a chapter, whatever links it has
            # (a word with a mark needs the book to name the note: the mark alone could be part of the word)
            if not spelled and not (styled_note(block) or declared_note(block) or note_wrapper(block) is not None):
                continue
            label = opening_link(block)
            # (the same label with its inner punctuation: "68.1" is not "6.81")
            if label is not None and label is not a and (
                    not spelled or label_core(ntext(label)) == label_core(ntext(a))) and \
                    resolve(container, dest[0], label.get('href')) in {(n, i) for i in ref_ids(a)}:
                ECHOED.add(a)
                # (a superscript label, or one the book types as a reference to a note it does not declare,
                # counted before; after a conversion both sides are typed)
                if not is_superscript(a) and not ('noteref' in types_of(a) and not declared_note(block)):
                    NEWLY.add(a)
    whole = whole_file_targets(container, roots, bodies, ids, toc)

    def target_of(n, a):
        return whole.get(a) or resolve(container, n, a.get('href'))
    # Some converters target the body id around a single explicitly typed note.
    # Preserve the body's own id and every ordinary link to it.
    body_note_ids = {}
    for n, root in roots.items():
        for a in root.iter('{%s}a' % XHTML_NS):
            if not looks_like_marker(a):
                continue
            dest = resolve(container, n, a.get('href'))
            if not dest or dest not in ids or ids[dest] is not bodies.get(dest[0]):
                continue
            body = ids[dest]
            kids = [k for k in body if isinstance(k.tag, str)]
            if len(kids) != 1 or (body.text or '').strip() or any((k.tail or '').strip() for k in body):
                continue
            note = kids[0]
            refs = {(n, i) for i in ref_ids(a)}
            backs = [b for b in note.iter('{%s}a' % XHTML_NS) if links_back(container, dest[0], b, refs)]
            typed = local(note) in NOTE_CONTAINERS and declared_note(note) and ('noteref' in types_of(a) or backs)
            # Some EPUBs link to a body id around a single publisher-styled note. Its opening
            # backlink and printed marker both identify the citation.
            styled = styled_note(note) and opening_link(note) in backs and (
                re.match(re.escape(ntext(a)) + r'(?=\s|$)', text_of(note)) and MARKER.fullmatch(ntext(a)))
            if typed or styled:
                fid = note.get('id') or body_note_ids.get(note)
                if not fid:
                    fid = unused_id(dest[0], dest[1] + '-note')
                    ids[dest[0], fid] = note
                    body_note_ids[note] = fid
                whole[a] = (dest[0], fid)
                WHOLE_FILE[a] = (fid, note)
    link_texts = {}
    plain_texts = {}
    starts = {}
    # calibre's own inline contents page (its AZW3 output adds one) mirrors the contents; calibre marks its body,
    # and the mark survives the EPUB 3 upgrade, which removes the guide
    generated_toc = {n for n, b in bodies.items() if b is not None and b.get('id') == 'calibre_generated_inline_toc'}
    LINKED.clear()
    for n, root in roots.items():
        for a in root.iter('{%s}a' % XHTML_NS):
            tgt = target_of(n, a)
            if tgt is not None and tgt in ids:
                LINKED.add(ids[tgt])
            # superscript references: what calibre copies into a contents it builds from links (a Word document
            # without headings, Markdown or HTML with few chapters). Contents and navigation entries are not
            # superscript. A whole-file entry is a copy only of a link from another file to that file's start:
            # a chapter's own footnotes and the back links of endnotes land inside it
            # a bracketed marker in prose ("text[1] more") is a reference however it is styled; a bare number after
            # a title ("Poem one 1") is a contents entry
            ref_like = tgt is not None and tgt in ids and (
                is_superscript(a) or 'noteref' in types_of(a) or
                ((tgt in toc or note_link(a)) and BRACKETED.match(re.sub(r'\s+', '', text_of(a))) and in_running_text(a) and
                 (note_link(a) or marker_back_link(container, n, a, tgt, ids, bodies))))
            # (a reference marked the FB2 way is no entry of a contents page, however it is styled)
            marked = note_link(a) and in_running_text(a)
            if tgt is not None and tgt in ids and not is_superscript(a) and n not in generated_toc and \
                    not any(local(x) == 'nav' for x in a.iterancestors()):
                # plain links: a contents page's own entries ("1 Poem one", "Poem one 1")
                if not ref_like and not marked:
                    plain_texts.setdefault(tgt, set()).add(norm(text_of(a)))
                if tgt not in starts:
                    starts[tgt] = at_document_start(ids[tgt], bodies.get(tgt[0]))
                if starts[tgt] and not marked:
                    plain_texts.setdefault((tgt[0], None), set()).add(norm(text_of(a)))
            if ref_like and not any(local(x) == 'nav' for x in a.iterancestors()):
                printed = {norm(text_of(a))}
                if note_link(a):
                    # the contents copies the heading of the note, which may write the number in another way, and
                    # may point at that heading
                    printed |= {x % marker_text(a) for x in ('%s', '%s.', '[%s]', '(%s)', '[%s].', '(%s).')}
                    head = number_heading(ids[tgt])
                    for i in (i for x in head.iter() for i in targets_of(x)) if head is not None else ():
                        link_texts.setdefault((tgt[0], i), set()).update(printed)
                link_texts.setdefault(tgt, set()).update(printed)
                # a whole-file entry copies only a superscript link; "Poem one 1" on a contents page is plain
                if tgt[0] != n and (is_superscript(a) or note_link(a)):
                    if tgt not in starts:
                        starts[tgt] = at_document_start(ids[tgt], bodies.get(tgt[0]))
                    if starts[tgt]:
                        link_texts.setdefault((tgt[0], None), set()).update(printed)
            # where another note begins: targets of note-like links, not of contents or page-list entries
            if tgt is not None and tgt in ids and (looks_like_marker(a) or MARKER.match(ntext(a))) and \
                    not any(local(x) == 'nav' for x in a.iterancestors()):
                LABELLED.setdefault(ids[tgt], []).append((n, a))
                if is_superscript(a) or in_running_text(a):
                    TARGETED.setdefault(ids[tgt], []).append(a)
    # calibre builds the contents from the book's links when it finds no chapters (a Word document
    # without heading styles): entries labelled with a link's own marker text are those links, not chapters
    # ... unless a plain link with the same label points at the same place: then the entry copies a contents
    # page's link to a chapter
    toc = {k: v for k, v in toc.items()
           if not (v <= link_texts.get(k, set()) and all(MARKER.match(t) for t in v)
                   and not v & plain_texts.get(k, set()))}
    CONTENTS.clear()
    CONTENTS.update(toc)
    LISTED.clear()
    LISTED.update(ids[k] for k in toc if k in ids)
    SPLIT.clear()  # (asked for above, before the contents and the labels were known)
    # a reference split like its note: the link alone in its block, its anchor alone in the block before. The
    # anchor is the reference's only when the label of a split note returns to it
    for n, root in roots.items():
        for a in root.iter('{%s}a' % XHTML_NS):
            before = ids_before(a) if a.get('href') and looks_like_marker(a) else None
            if not before:
                continue
            dest = resolve(container, n, a.get('href'))
            target = ids.get(dest) if dest else None
            block = note_block(target, bodies.get(dest[0])) if target is not None else None
            parts = split_parts(block) if block is not None else ()
            # (a note an earlier run put together keeps its label block)
            label = parts[0][0] if parts else split_label(block) if block is not None else None
            back = resolve(container, dest[0], label.get('href')) if label is not None else None
            if back is not None and back[0] == n and back[1] in before:
                SPLIT_REFS[a] = {back[1]}
    chapter_like, listed_symbols = set(), set()
    in_contents = set()

    pairs = []
    other_citations = []
    fb2_links = []
    opening_links = []
    for n, root in roots.items():
        for a in root.iter('{%s}a' % XHTML_NS):
            tgt = target_of(n, a)
            if tgt is None:
                continue
            target = ids.get(tgt)
            if target is None:
                continue
            # navigation links, in the navigation document or in a chapter; that document may hold a chapter too
            if any(local(x) == 'nav' for x in a.iterancestors()) or \
                    any(local(x) == 'nav' for x in [target, *target.iterancestors()]):
                continue
            if declared_backlink(a):
                continue  # the way back from a note, never a reference
            phrase = not looks_like_marker(a) and phrase_endnote(container, n, a, tgt[0], target)
            if len(ntext(a)) > MAX_REF_TEXT and not ('noteref' in types_of(a) or phrase or a in ECHOED):
                continue
            # the contents points at the link's target: a chapter (with one exception, below)
            target_in_toc = tgt in toc
            # a link inside an existing note is that note's back link, not a reference
            outer_note = next((p for p in a.iterancestors() if declared_note(p)), None)
            if outer_note is not None and opens_block(a):
                continue
            # a contents or index entry is a link on its own; a note reference sits in prose. A label the book
            # types as a reference may stand alone (a table cell, a line of links) when its note is declared too
            publisher_ref = publisher_reference(a)
            if not (looks_like_marker(a) or phrase):
                continue
            alone = not (is_superscript(a) or in_running_text(a) or phrase or publisher_ref)
            if alone and not ('noteref' in types_of(a) and MARKER.match(re.sub(r'\s+', '', text_of(a)))):
                continue
            # a two-way link from a heading is usually a chapter title linking to the contents;
            # a superscript marker in a heading is still a note
            in_heading = any(local(p) in HEADINGS for p in a.iterancestors())
            body = bodies.get(tgt[0])
            block = note_block(target, body)
            if alone and (block is None or not declared_note(block) or not (
                    target is block or (empty_anchor(target) and at_document_start(target, block)))):
                continue  # (a label alone that points inside a note, at its number, is no second way into it)
            if alone:
                ALONE.add(a)
            if block is not None and len(note_text(block)) > MAX_NOTE_TEXT:
                continue  # before scanning it: thousands of references can point into one long block
            aids = {(n, i) for i in ref_ids(a)}
            # the back link lives in the note: inside the target, or in its block
            supped = any(local(x) == 'sup' for x in [*a.iter(), *a.iterancestors()])
            backs = [b for b in note_elements(block) if local(b) == 'a' and
                     resolve(container, tgt[0], b.get('href')) in aids] \
                if block is not None and aids and (local(block) not in HEADINGS or standalone_note_heading(block)) else []
            # a back link in a heading is the note's label ("1") or a chapter title pointing at the contents
            has_back = any(looks_like_marker(b) or not any(local(p) in HEADINGS for p in b.iterancestors())
                           for b in backs)
            # A matching opening backlink and opposite publisher styles can establish direction
            # even when the chapter paragraph contains only redaction symbols and a number.
            opener = opening_link(block) if block is not None and backs else None
            note_label = opener is not None and opener in backs and marker_text(opener) == marker_text(a)
            styled_forward = (publisher_ref and note_label and styled_note(block) and not publisher_reference(opener))
            # (the class that names the note may sit on the wrapper around its paragraph: <div class="footnote"><p>)
            # (not when the book types the link or the note as something else: a citation in a heading)
            by_wrapper = in_heading and note_label and not opens_block(a) and not styled_note(block) \
                and note_wrapper(block) is not None and not typed_otherwise(a, target, block)
            heading_ref = in_heading and note_label and not opens_block(a) and (
                styled_note(block) or declared_note(block) or by_wrapper)
            # (a note the book declares counted before; after a conversion the reference is typed as well)
            if by_wrapper and not supped \
                    and not (declared_note(block) and 'noteref' not in types_of(a)):
                NEWLY.add(a)
            two_way = has_back and (supped or not in_heading or heading_ref)
            # a note the book declares, or a reference it types, is not second-guessed by the contents
            declared = 'noteref' in types_of(a) or (block is not None and declared_note(block))
            # a plain link that opens its paragraph ("1 Poem one", "1. The Arrival") is a contents entry; a
            # reference that opens one is a superscript, typed as a noteref, or points at a declared note
            if opens_block(a) and not (is_superscript(a) or declared or phrase or styled_forward):
                if block is not None and not (in_heading or (target_in_toc and not note_link(a))) and in_running_text(a) and \
                        MARKER.fullmatch(ntext(a)):
                    opening_links.append((n, a, tgt[0], block, tgt[1]))
                continue
            titled_block = titled_note(a, target, body)
            # Reshaping an FB2 note in EPUB 2 adds a leading back link. Its superscript reference still
            # carries the note text, even when calibre lists the note in the contents or it has a subtitle.
            reshaped_fb2 = False
            if two_way and titled_block is target is block and local(block) == 'div' and note_label:
                label_block = next((p for p in opener.iterancestors() if local(p) in PROSE_BLOCKS), None)
                reshaped_fb2 = label_block is lead_block(block) and bool(MARKER.fullmatch(marker_text(opener)))
                # The reshaper puts the number before the note's prose. A paragraph holding only the
                # number, followed by a heading, opens a chapter or an appendix.
                if reshaped_fb2 and local(label_block) in LEAD_BLOCKS and label_block is not block and not WORD.search(
                        ntext(label_block).replace(ntext(opener), '', 1)) and not any(
                            local(x) in {'img', 'image', 'svg', 'math'} and x is not opener and
                            opener not in x.iterancestors() for x in label_block.iter()) and any(
                            local(h) in HEADINGS for h in block.iter()):
                    reshaped_fb2 = False
            listed_note = publisher_ref and two_way and any(
                any(styled_note(p) and only_body_content(p) and opening_link(p) is back for p in back.iterancestors())
                for back in backs)
            # calibre's AZW3 contents can point at the first note of a file, or at a wrapper around it. Chapters and
            # sections have numbers: a paragraph styled as a note that opens with the reference's "*" is neither
            symbol_note = two_way and note_label and re.fullmatch(r'\W+', marker_text(a)) and WORD.search(ntext(block)) and any(
                any(styled_note(p) and opening_link(p) is back and (
                    ntext(p) == ntext(block) or (is_note(block, marked=True) and p is lead_block(block)))
                    for p in back.iterancestors()) for back in backs)
            if two_way and not (declared or reshaped_fb2 or listed_note or symbol_note) and (tgt[0], None) in toc and at_document_start(
                    block, body):
                chapter_like.add(id(a))
            if outer_note is not None and two_way and not (nested_note_target(a, block) and opener in backs):
                continue
            if not two_way:
                # a reciprocal link that failed the checks above is not a one-way note either,
                # including a heading target that links back from inside itself
                if backs or (aids and any(
                        local(b) == 'a' and resolve(container, tgt[0], b.get('href')) in aids
                        for b in target.iter())):
                    continue
                one_way = titled_block
                # a reference and a note the book both types (epub:type or a DPUB-ARIA role)
                if one_way is None and block is not None and local(block) not in HEADINGS and \
                        'noteref' in types_of(a) and declared_note(block) and \
                        MARKER.match(re.sub(r'\s+', '', text_of(a))):
                    one_way = block
                if one_way is None and block is not None and styled_note(block) and (
                        target is block or (local(target) == 'a' and not target.get('href') and
                                            at_document_start(target, block) and ntext(target) == ntext(a))):
                    # An unlinked publisher note can repeat the reference's dagger as its leading label.
                    symbol = ntext(a)
                    if symbol in {'†', '‡', '¶', '§'} and re.match(re.escape(symbol) + r'\s+\w', text_of(block)):
                        one_way = block
                if outer_note is not None:
                    one_way = None
                if one_way is None:
                    if block is not None and (note_link(a) or not (in_heading or target_in_toc)) and \
                            in_running_text(a) and (MARKER.fullmatch(ntext(a)) or (
                                is_superscript(a) and label_kind(ntext(a)))):
                        other_citations.append((n, a, tgt[0], block, tgt[1]))
                    # a reference marked the FB2 way, to an unmarked paragraph or section that repeats its label
                    if note_link(a) and outer_note is None and block is not None and (supped or not in_heading) and \
                            MARKER.fullmatch(ntext(a)) and \
                            order[a] < order[block] and \
                            at_document_start(target, block) and not typed_otherwise(a, target, block) and \
                            not opens_section(block, listed=False) and (
                                labelled_paragraph(block, marker_text(a)) or
                                # (a plain number leading to a numbered section is as likely "see chapter 1")
                                (is_superscript(a) or BRACKETED.match(re.sub(r'\s+', '', text_of(a)))) and
                                labelled_section(block, marker_text(a))):
                        fb2_links.append((n, a, tgt[0], block, tgt[1]))
                    continue
                block = one_way
            toc_exempt = reshaped_fb2 or (not two_way and titled_block is not None)
            if symbol_note:
                if target_in_toc or contents_destination(block, toc, tgt[0]):
                    listed_symbols.add(id(a))
            elif (target_in_toc and not toc_exempt) or (not declared and contents_destination(
                    block, toc, tgt[0], skip_self=toc_exempt and (local(block) in HEADINGS or reshaped_fb2))):
                # the contents points at the block, or at a wrapper around it: a chapter, or the first of a list
                # of notes marked the FB2 way (told apart below)
                if not (note_link(a) and two_way):
                    continue
                in_contents.add(id(a))
            if len(note_text(block)) > MAX_NOTE_TEXT:
                continue
            # a note holds a heading only as its leading label ("1"); a block with a real heading is a chapter or
            # a section (calibre's FB2 heading notes are the heading's siblings and are not checked here)
            if local(block) not in HEADINGS and not declared and not reshaped_fb2:
                titled = has_title(block, toc, tgt[0])
                if titled and note_link(a) and two_way and not has_title(block):
                    in_contents.add(id(a))  # only the contents gives its number a title: as above
                    titled = False
                if titled or declared_section(block) or (
                        a in WHOLE_FILE and any(declared_section(x) for x in block.iterancestors())):
                    continue
            if block is a or a in note_elements(block):
                continue
            # which of two linked links is the reference: the one the book types as a noteref; else the one that
            # does not open its paragraph (a note's label does). An untyped symmetric tie has no
            # reliable direction. Use superscript and reading order only for the remaining cases.
            # (a back link the book declares settles it: the other link is the reference)
            if two_way and not phrase and not any(declared_backlink(b) for b in backs):
                b_typed = any('noteref' in types_of(b) for b in backs)
                a_typed = 'noteref' in types_of(a) or (styled_forward and not b_typed)
                a_open, b_open = opens_block(a), any(opens_block(b) for b in backs)
                # (a superscript arrow, "↩", is a back link however it is styled)
                a_sup = is_superscript(a)
                b_sup = any(is_superscript(b) and MARKER.match(re.sub(r'\s+', '', text_of(b))) for b in backs)
                # the pair reads both ways only when the back link is itself a note marker with the id the
                # reference points at
                # (a label in a block of its own with the note's text in the next one is the note's side)
                symmetric = not split_parts(block) and any(tgt[1] in ref_ids(b) and looks_like_marker(b) for b in backs)
                if a_typed != b_typed:
                    if not a_typed:
                        continue
                elif a_open != b_open:
                    if a_open:
                        continue
                elif symmetric and not declared and not (
                        note_link(a) and note_label and not any(note_link(b) for b in backs)):
                    # Equal positions leave the direction ambiguous. A superscript backlink can
                    # otherwise make a reader hide the entire paragraph containing its citation.
                    continue
                elif a_sup != b_sup:
                    if not a_sup:
                        continue
                elif symmetric and order.get(a, (0, 0)) >= order.get(block, (0, 0)):
                    continue
            elif not two_way and order.get(a, (0, 0)) >= order.get(block, (0, 0)):
                continue
            pairs.append((n, a, tgt[0], block, tgt[1]))
    # a file the contents lists whole, opening with the target of a lone link, is a chapter
    # notes referenced from other files; a chapter's own footnotes are referenced from inside it
    # (a note an earlier run made of one-way FB2 links says nothing about the other links to its file)
    made = {block for n, a, tn, block, frag in pairs if note_link(a) and (
        ('noteref' in types_of(a) and is_note(block)) or any(
            re.fullmatch(r'fnref-(?:%s)(?:-\d+)?' % '|'.join(map(re.escape, [*targets_of(block), 'note'])), i)
            for i in ref_ids(a)))}
    per_file = {}
    for n, a, tn, block, frag in pairs:
        # (a listed symbol note says nothing about a numbered block beside it)
        if n != tn and block not in made and id(a) not in in_contents and id(a) not in listed_symbols:
            per_file.setdefault(tn, set()).add(frag)
    # links marked the FB2 way count every citation of their notes, so that the next run counts the same
    fb2_blocks = {p[3] for p in fb2_links}
    fb2_file = {}
    for n, a, tn, block, frag in pairs + fb2_links + [p for p in opening_links + other_citations if p[3] in fb2_blocks]:
        if n != tn and id(a) not in listed_symbols:
            fb2_file.setdefault(tn, set()).add(frag)
    in_contents |= {id(p[1]) for p in pairs if id(p[1]) in chapter_like and
                    len((fb2_file if note_link(p[1]) else per_file).get(p[2], ())) <= 1}
    in_contents |= {id(a) for n, a, tn, block, frag in fb2_links if opens_section(block) or (
        (tn, None) in toc and at_document_start(block, bodies.get(tn)) and len(fb2_file.get(tn, ())) <= 1)}
    # the contents may also point at a list of notes, and so at the first of them: another one comes right after it
    # (last first, so that a row of listed notes before one that is not listed is found in one run)
    fb2_other = {p[3] for p in pairs + fb2_links if note_link(p[1]) and id(p[1]) not in in_contents | listed_symbols}
    for n, a, tn, block, frag in sorted(pairs + fb2_links, key=lambda p: order[p[3]], reverse=True):
        if note_link(a) and block not in fb2_other and before_a_note(tn, block, fb2_other, bodies, spine):
            fb2_other.add(block)

    def chapter(link):
        return id(link[1]) in in_contents and not (note_link(link[1]) and link[3] in fb2_other)
    pairs = [p for p in pairs if not chapter(p)]
    fb2_links = [p for p in fb2_links if not chapter(p)]
    # a block that holds several notes (one <div> around all of them) cannot be one pop-up
    # (only references that qualify count: index entries and page links also point into notes)
    # (a label standing alone points at the declared note itself or at the empty anchor that opens it: never at
    # a second note in the block, so it does not count here)
    targets = {}
    for n, a, tn, block, frag in pairs:
        if a not in ALONE:
            targets.setdefault(block, set()).add(frag)
    shared = {b for b, frags in targets.items() if len(frags) > 1}
    pairs = [p for p in pairs if p[3] not in shared]
    # a reference that sits inside another note is that note's back link, not a reference
    inside = set()
    for p in pairs:
        inside.update(note_elements(p[3]))
    def nested_citation(n, a, tn, block, frag):
        if opens_block(a) or not nested_note_target(a, block):
            return False
        back = opening_link(block)
        return back is not None and links_back(container, tn, back, {(n, i) for i in ref_ids(a)})
    pairs = [p for p in pairs if p[1] not in inside or nested_citation(*p)]
    # <dl><dt>[1]</dt><dd>text</dd>...</dl>: convertible only when every <dt> is a note
    blocks = {p[3] for p in pairs}
    bad = set()
    lists = {}
    for b in blocks:
        if local(b) != 'dt':
            continue
        dl = b.getparent()
        if dl not in lists:  # once per list: a notes list can hold thousands of notes
            kids = [k for k in dl if isinstance(k.tag, str)]
            terms = [k for k in kids if local(k) == 'dt']
            lists[dl] = local(dl) == 'dl' and bool(kids) and local(kids[0]) == 'dt' and \
                all(local(k) in {'dt', 'dd'} for k in kids) and all(k in blocks for k in terms) and \
                all(len(dt_group(k)) >= 2 for k in terms)
        if not lists[dl]:
            bad.add(b)
    pairs = [p for p in pairs if p[3] not in bad]
    fb2_notes = set()
    if fb2_links:
        # links marked the FB2 way add notes only where no rule above found one
        known = shared | {p[3] for p in pairs}
        held = {x for b in known for x in (*b.iterancestors(), *note_elements(b))}
        # a block around a reference whose own note links back to it stays text: inside a note that reference
        # would no longer count
        returns = {}
        for n, a, tn, block, frag in pairs:
            if block not in returns:
                returns[block] = {resolve(container, tn, b.get('href')) for b in note_elements(block)
                                  if local(b) == 'a' and b.get('href')}
            if any((n, i) in returns[block] for i in ref_ids(a)):
                held.update(a.iterancestors())
        for n, a, tn, block, frag in sorted(fb2_links, key=lambda p: order[p[1]]):
            if a not in inside and block not in held:
                fb2_notes.add(block)
                held.update(x for x in (*block.iterancestors(), *block.iter()) if x is not block)
                inside.update(block.iter())
        pairs += [p for p in fb2_links if p[3] in fb2_notes and p[1] not in inside]
        pairs.sort(key=lambda p: order[p[1]])
        # once such a note is marked, a plain link that opens its paragraph counts as a citation of it
        other_citations += [p for p in opening_links if p[3] in fb2_notes]
    if other_citations:
        # A note may link back to just one citation. Other occurrences of the same marker in prose
        # can cite it too, once an independent pair confirms the exact destination.
        confirmed = {(tn, f, block, ntext(a)) for n, a, tn, block, frag in pairs
                     for f in [frag, *targets_of(block)]}
        paired = {p[1] for p in pairs}
        fb2_inside = {x for b in fb2_notes for x in b.iter()}
        for n, a, tn, block, frag in other_citations:
            styled = styled_note(block) or note_class(block) and (block in fb2_notes or a in fb2_inside or note_link(a))
            if a not in paired and (tn, frag, block, ntext(a)) in confirmed and (
                    a not in inside or (styled and not opens_block(a) and block not in a.iterancestors())):
                pairs.append((n, a, tn, block, frag))
        pairs.sort(key=lambda p: order[p[1]])
    NESTED.update(p[1] for p in pairs if p[1] in inside)
    return [p[:4] for p in pairs], len(shared)


def contents_titles(el, name, toc):
    """What the contents calls the element or anything inside it, when that is more than a note's label
    ("Chapter One" for a heading "1"). calibre lists a note heading under its own text, whatever the label
    ("1", "\u0430", "****", "1.1"): an entry that only repeats the element is no title."""
    labels = set()
    for x in el.iter():
        for i in targets_of(x):
            labels |= toc.get((name, i), set())
    own = re.sub(r'[\W_]+', '', text_of(el))
    return {t for t in labels if not label_kind(t) and re.sub(r'[\W_]+', '', t) != own}


def has_title(block, toc=None, name=None):
    """The block holds a heading that is not its leading marker label: a chapter or a section."""
    # (an empty anchor before the label, <a id="n"/><h3>1</h3>, does not count as content)
    first = next((x for x in block if isinstance(x.tag, str) and (text_of(x) or len(x))), None)
    for h in block.iter():
        if local(h) not in HEADINGS:
            continue
        if not (h is first and MARKER.match(re.sub(r'\s+', '', text_of(h)))):
            return True
        if toc and contents_titles(h, name, toc):
            return True  # the contents gives the number a title: a chapter's own heading
    return False


def dl_to_asides(dl, file_targets):
    """Replace a notes list with one <aside epub:type="footnote"> per <dt>/<dd> group."""
    from lxml import etree
    parent, pos = dl.getparent(), dl.getparent().index(dl)
    asides, cur = [], None
    for kid in list(dl):
        if not isinstance(kid.tag, str):
            continue
        if local(kid) == 'dt':
            cur = etree.Element('{%s}aside' % XHTML_NS)
            cur.set(ETYPE, 'footnote')
            # A link to the entire file belongs on the eventual note, including its descriptions.
            if kid in file_targets and kid.get('id') and not dl.get('id'):
                cur.set('id', kid.attrib.pop('id'))
            asides.append(cur)
        kid.tag = '{%s}div' % XHTML_NS
        for el in kid.iter():
            # the new aside is the note now; a typed element inside it would become a second one
            if not isinstance(el.tag, str):
                continue
            for attr in (ETYPE, 'type', 'role'):
                vals = (el.get(attr) or '').split()
                if (NOTE_TYPES | NOTE_ROLES) & set(vals):
                    left = [t for t in vals if t not in NOTE_TYPES | NOTE_ROLES]
                    if left:
                        el.set(attr, ' '.join(left))
                    else:
                        el.attrib.pop(attr, None)
        cur.append(kid)
    for attr in ('class', 'style', 'hidden', 'title', 'lang', '{http://www.w3.org/XML/1998/namespace}lang', 'dir'):
        if attr in dl.attrib:  # hidden="" is as hidden as hidden="hidden"
            for x in asides:
                x.set(attr, dl.get(attr))
    if dl.get('id') and not asides[0].get('id'):
        # links to the list itself keep a target
        asides[0].set('id', dl.get('id'))
    asides[-1].tail = dl.tail
    parent.remove(dl)
    for i, x in enumerate(asides):
        parent.insert(pos + i, x)
    return len(asides)


def remove_keeping_tail(el):
    parent, prev = el.getparent(), el.getprevious()
    if el.tail:
        if prev is not None:
            prev.tail = (prev.tail or '') + el.tail
        else:
            parent.text = (parent.text or '') + el.tail
    parent.remove(el)


CONTENT = {'img', 'svg', 'object', 'math', 'video', 'audio', 'iframe'}
LEAD_BLOCKS = {'p', 'div', 'blockquote', 'section', 'aside', 'li', 'dd', 'dt', 'dl', 'ol', 'ul'}
WORD = re.compile(r'\w')


def links_back(container, tn, link, refs):
    return local(link) == 'a' and bool(link.get('href')) and resolve(container, tn, link.get('href')) in refs


def empty_anchor(el):
    return local(el) == 'a' and not el.get('href') and not len(el) and not WORD.search(el.text or '')


def lead_block(note):
    """The block that holds the note's first content: the note itself, or the first nested block it opens with."""
    el = note
    while not WORD.search(el.text or ''):
        kid = next((x for x in el if isinstance(x.tag, str) and not empty_anchor(x)), None)
        if kid is None or local(kid) not in LEAD_BLOCKS:
            break
        if any(WORD.search(x.tail or '') for x in el[:el.index(kid)]):
            break  # words before the nested block belong to the outer one
        el = kid
    return el


def lead_position(block):
    """Index in block after its leading empty anchors, and whether words precede that point."""
    i = 0
    if WORD.search(block.text or ''):
        return 0
    while i < len(block) and (not isinstance(block[i].tag, str) or empty_anchor(block[i])):
        i += 1
        if WORD.search(block[i - 1].tail or ''):
            break  # the note's words start right after this anchor
    return i


def opening_link(note):
    """The link the note opens with: the first thing in reading order that is a word, an image or a link,
    if that is a link. Punctuation and formatting around it ("[<a>1</a>]") do not count."""
    def walk(el):
        if not isinstance(el.tag, str):
            return 'tail' if WORD.search(el.tail or '') else None
        if local(el) == 'a' and el.get('href'):
            return el
        if local(el) in CONTENT or WORD.search(el.text or ''):
            return 'words'
        for kid in el:
            found = walk(kid)
            if found is not None:
                return found if found != 'tail' else 'words'
            if WORD.search(kid.tail or ''):
                return 'words'
        return None
    for part in dt_group(note) if local(note) == 'dt' else (note, *split_parts(note)):
        found = walk(part)
        if found is not None:
            return None if isinstance(found, str) else found
        if WORD.search(part.tail or ''):
            break
    return None


def starts_with_link(container, tn, note, refs):
    """The note's first content is a link back to one of its references (its number)."""
    link = opening_link(note)
    return link is not None and links_back(container, tn, link, refs)


def shows(el):
    """The element or its tail holds something a reader sees."""
    if not isinstance(el.tag, str):
        return bool(WORD.search(el.tail or ''))
    return local(el) in CONTENT or bool(WORD.search(el.text or '')) or bool(WORD.search(el.tail or ''))


def trailing(link, note):
    """Nothing but whitespace or punctuation follows the link inside the note."""
    if WORD.search(link.tail or ''):
        return False
    after = False
    for el in note.iter():
        if el is link:
            after = True
            continue
        if not after or link in el.iterancestors():
            continue
        if shows(el):
            return False
    for anc in link.iterancestors():
        if anc is note:
            break
        if WORD.search(anc.tail or ''):
            return False
    return True


def meaningful(text):
    """Text holds a letter, a digit, a currency sign or a mathematical sign ("\u221e", "\u00b1", "=", "\u00a3"),
    not only punctuation, arrows or other decoration around a link."""
    if WORD.search(text or ''):
        return True
    for ch in text or '':
        o = ord(ch)
        if unicodedata.category(ch) == 'Sc' or ch in '+=%\u2030\u00b0\u00ac\u00b1\u00d7\u00f7' or (
                0x2200 <= o <= 0x22FF and ch not in '\u226a\u226b'):
            return True
    return False


def only_holds(holder, link):
    """The holder contains the link and nothing else that shows."""
    if meaningful(holder.text):
        return False
    for el in holder.iter():
        if el is holder or el is link or link in el.iterancestors():
            continue
        if shows(el) or meaningful(el.text if isinstance(el.tag, str) else '') or meaningful(el.tail):
            return False
    return not meaningful(link.tail)


def final_note(container, n, a, index):
    """The note element a reference points at, after marking. index caches {name: {id: element}}."""
    tgt = resolve(container, n, a.get('href'))
    if tgt is None:
        return None
    if tgt[0] not in index:
        els = [el for el in container.parsed(tgt[0]).iter() if isinstance(el.tag, str)]
        index[tgt[0]] = {}
        for el in els:  # an id wins over an <a name> of the same value
            if el.get('id'):
                index[tgt[0]].setdefault(el.get('id'), el)
        for el in els:
            if local(el) == 'a' and el.get('name'):
                index[tgt[0]].setdefault(el.get('name'), el)
    el = index[tgt[0]].get(tgt[1])
    return None if el is None else next((x for x in [el, *el.iterancestors()] if is_note(x)), None)


def by_note(container, pairs, marked):
    """Each note once, with every reference that points at it, in reading order: [(note, tn, [(n, a), ...])]."""
    out = {}
    index = {}
    for n, a, tn, block in pairs:
        note = final_note(container, n, a, index) if marked else block
        if note is not None:
            out.setdefault(id(note), (note, tn, []))[2].append((n, a))
    return list(out.values())


def direct_note_links(container, tn, note, cites, refs, dry):
    """Apple Books opens the typed note when a citation points to it directly.
    Keep backlinks and other incoming links to the original target working."""
    links = {}
    for name, ref in cites:
        frag = unquote(ref.get('href').partition('#')[2])
        if frag and frag != note.get('id'):
            links.setdefault(frag, []).append((name, ref))
    if not links:
        return False

    changed = False
    opener = opening_link(note)
    back = resolve(container, tn, opener.get('href')) if opener is not None else None
    anchors = {}
    for el in note.iter():
        for frag in targets_of(el):
            if frag in links and (frag not in anchors or el.get('id') == frag):
                anchors[frag] = el  # an id takes precedence over a legacy name
    for frag, anchor in anchors.items():
        empty = empty_anchor(anchor)
        matching = links[frag]
        if empty:
            if not at_document_start(anchor, note):
                continue
        else:
            # The target can be the backlink itself or the first paragraph holding it.
            # A return to this exact citation identifies a mismatched publisher label too.
            inside = opener is not None and opener in anchor.iterancestors() and marker_text(anchor) == marker_text(opener)
            if back not in refs or (anchor is not opener and anchor not in opener.iterancestors() and not inside):
                continue
            label = marker_text(opener)
            # (calibre's ODT conversion prints an arrow in the link back: "\u21901")
            # ("Footnote 3", as insert_number_link links it; and whatever opens the note of a reference that
            # counts by its note's link back: "[BACK]")
            if not (label_kind(label.lstrip('\u2190\u2191\u21a9')) or re.fullmatch(r'[A-Z]{1,3}', label)
                    or ECHO_LABEL.fullmatch(ntext(opener)) or re.fullmatch(r'(?:%s)\d{1,4}' % NOTE_WORD, label, re.I)
                    or any(ref in ECHOED for _, ref in matching)):
                continue
            # the note holds more than its label: words besides the label (fresh text: tidy_note may just have
            # moved the label into the opener), or an illustration outside the label and a short return link
            backs = [x for x in note.iter('{%s}a' % XHTML_NS) if x is not opener and
                     links_back(container, tn, x, refs) and len(norm(text_of(x))) <= 30]
            def returns(el):
                # the opening label, or a short return link that only other return links follow
                if el is opener:
                    return True
                if not any(el is b for b in backs) or WORD.search(el.tail or ''):
                    return False
                after = False
                for x in note.iter():
                    if x is el:
                        after = True
                        continue
                    if not after or el in x.iterancestors():
                        continue
                    if any(x is b for b in backs):
                        if WORD.search(x.tail or ''):
                            return False
                        continue
                    if any(b in x.iterancestors() for b in backs):
                        continue
                    if shows(x):
                        return False
                return not any(WORD.search(anc.tail or '') for anc in el.iterancestors()
                               if anc is not note and note in anc.iterancestors())
            squeeze = lambda el: re.sub(r'\s+', '', text_of(el))
            if not WORD.search(squeeze(note).replace(squeeze(opener), '', 1)) and not any(
                    isinstance(x.tag, str) and local(x) in CONTENT and not any(
                        returns(p) for p in x.iterancestors() if p is not note)
                    for x in note.iter()):
                continue
            matching = [(name, ref) for name, ref in matching if
                        marker_text(ref) == label or (back[0] == name and back[1] in ref_ids(ref))]
            if not matching:
                continue
            # repeated citations of the confirmed one, with the same marker and target, follow it
            markers = {marker_text(ref) for _, ref in matching}
            matching = [(name, ref) for name, ref in links[frag]
                        if (name, ref) in matching or marker_text(ref) in markers]
        if dry:
            return True
        if not empty and not note.get('id'):
            note.set('id', unused_id(tn, frag + '-whole-note'))
        if note.get('id'):
            # Keep both existing ids for other links, changing only the recognised citations.
            for _, ref in matching:
                path = ref.get('href').partition('#')[0]
                ref.set('href', path + '#' + quote(note.get('id'), safe=''))
        else:
            note.set('id', frag)
            if anchor.get('id') == frag:
                del anchor.attrib['id']
            if anchor.get('name') == frag:
                del anchor.attrib['name']
        changed = True
    return changed


def label_core(label):
    """A label without the brackets and punctuation around it ("[1]:" is "1"); inside punctuation stays ("1.5")."""
    return re.sub(r'^[\s\[(]+|[\s\])\.:]+$', '', label)


def marker_text(link):
    return re.sub(r'[\[\]()\s.]', '', text_of(link)) or norm(text_of(link))


def unwrap(el):
    """Remove the element and keep its text and children where they were."""
    parent, prev = el.getparent(), el.getprevious()
    if el.text:
        if prev is not None:
            prev.tail = (prev.tail or '') + el.text
        else:
            parent.text = (parent.text or '') + el.text
    pos = parent.index(el)
    kids = list(el)
    for k, kid in enumerate(kids):
        parent.insert(pos + k, kid)
    last = kids[-1] if kids else prev
    if el.tail:
        if last is not None:
            last.tail = (last.tail or '') + el.tail
        else:
            parent.text = (parent.text or '') + el.tail
    parent.remove(el)


def inside_sentence(link):
    """The link's words read as part of the note's sentence: plain words that follow unfinished text in their own
    paragraph and are followed by the sentence's punctuation ("My conclusion is <a>the opposite</a>."). A link
    back after finished text, on its own, after a line break, in brackets or holding an arrow is navigation,
    whatever it is called."""
    if not re.fullmatch(r"[\w\s'\u2019-]+", text_of(link)) or not WORD.search(text_of(link)):
        return False
    block = next((p for p in link.iterancestors() if local(p) in PROSE_BLOCKS), None)
    if block is None:
        return False
    parts, own = [], []  # the text before the link, and the part of it that no other link holds

    def walk(x, linked=False):
        if x is link:
            return True
        if not isinstance(x.tag, str):
            parts.append(x.tail or '')
            if not linked:
                own.append(x.tail or '')
            return False
        broken = local(x) == 'br' or (x is not block and local(x) in NOT_PROSE - {'a'})
        if broken:
            parts.append('\0')  # a line break or a block of its own ends what came before
            del own[:]
        inner = linked or (local(x) == 'a' and bool(x.get('href')))  # (an anchor without href is plain text)
        parts.append(x.text or '')
        if not inner:
            own.append(x.text or '')
        if any(walk(kid, inner) for kid in x):
            return True
        if broken:
            parts.append('\0')
            del own[:]
        if x is not block:
            parts.append(x.tail or '')
            if not linked:
                own.append(x.tail or '')
        return False
    walk(block)
    # (a row of links back, "Back to chapter 1, Back to chapter 2.", has no words of the note's own before the last)
    if not re.search(r'[\w,;:]\s*$', ''.join(parts)) or not WORD.search(''.join(own)):
        return False
    after, node = [], link
    while node is not block:
        after.append(node.tail or '')
        for sib in node.itersiblings():
            if isinstance(sib.tag, str):
                if local(sib) == 'br' or local(sib) in NOT_PROSE - {'a'}:
                    break
                after.append(text_of(sib))
            after.append(sib.tail or '')
        else:
            node = node.getparent()
            continue
        break
    # (French sets a space before "!", "?", ";" and ":")
    return bool(re.match(r'[.,;:!?\u2026\u3002\uff01\uff1f]|[ \u00a0\u202f][!?;:]', ''.join(after)))


def landings(container, name):
    """The element each fragment of a document names (an id, else an <a name>; the first of each wins), found in
    one pass and kept for the run: a book of verse notes asks once per note."""
    found = LANDINGS.get(name)
    if found is None:
        found, named = {}, {}
        for el in container.parsed(name).iter():
            if not isinstance(el.tag, str):
                continue
            if el.get('id'):
                found.setdefault(el.get('id'), el)
            if local(el) == 'a' and el.get('name'):
                named.setdefault(el.get('name'), el)
        found = LANDINGS[name] = {**named, **found}  # an id takes precedence over a legacy name, as elsewhere
    return found


def shortly_before(start, stops, limit=4000):
    """One of stops comes after the start of an element in reading order, within limit characters of text."""
    seen = 0
    el, tops = start, (start,)
    while el is not None:
        # start and what it holds, then what follows it at its level, then the same one level up; comments and
        # processing instructions have no text of their own, only the tail that follows them. Children and
        # siblings are taken one at a time: the walk stops at the limit however much lies beyond it
        for top in itertools.chain(tops, el.itersiblings()):
            path = [(top, None)]
            while path:
                x, kids = path[-1]
                if kids is None:
                    if any(x is stop for stop in stops):
                        return True
                    if isinstance(x.tag, str):
                        seen += len(x.text or '')
                    path[-1] = (x, iter(x) if isinstance(x.tag, str) else iter(()))
                else:
                    kid = next(kids, None)
                    if kid is not None:
                        path.append((kid, None))
                        continue
                    path.pop()
                    seen += len(x.tail or '')  # a node's tail is read after everything inside it
                if seen > limit:
                    return False
        el, tops = el.getparent(), ()
        if el is not None:
            seen += len(el.tail or '')
            if seen > limit:
                return False
    return False


def insert_number_link(note, number, href):
    """Reuse a printed label, including one sharing its formatting span with the note text."""
    from lxml import etree
    inline = {'sup', 'span', 'b', 'strong', 'i', 'em', 'small'}
    prefix = re.compile(r'\s*([\[(]?%s[\])]?\.?)(?=\s|$)' % re.escape(number))
    # a label in words, "Footnote 3:", is linked whole; the colon may follow the element that holds the label
    worded = re.compile(r'(\s*\[?)((?:%s)\.?\s+%s)(?=:|$)' % (NOTE_WORD, re.escape(number)), re.I)
    block = lead_block(note)
    i = lead_position(block)
    text = (block[i - 1].tail if i else block.text) or ''
    original = block, i, text
    before = None
    link = etree.Element('{%s}a' % XHTML_NS)
    link.set('href', href)
    while True:
        match = prefix.match(text)
        if match:
            link.text, link.tail = match.group(1), text[match.end():]
            break
        match = worded.match(text) if number.isdigit() else None  # ("Note a:" stays as it was)
        after = (text[match.end():] or (i == len(block) and block is not original[0] and block.tail) or '') if match else ''
        if after[:1] == ':' and not after[1:2].isdigit():  # ("Note 3:16" is the note's text)
            before, link.text, link.tail = match.group(1) or None, match.group(2), text[match.end():]
            break
        kid = block[i] if not text.strip() and i < len(block) else None
        if kid is None or local(kid) not in inline:
            block, i, text = original
            link.text, link.tail = number, '. ' + text.lstrip()
            break
        if marker_text(kid) == number and not any(local(x) == 'a' for x in kid.iter()):
            link.tail, kid.tail = kid.tail, None
            link.append(kid)
            break
        block, i, text = kid, 0, kid.text or ''
    if i:
        block[i - 1].tail = before
    else:
        block.text = before
    block.insert(i, link)
    return link


def tidy_note(container, note, tn, cites, *, mark, dry=False, continuations=()):
    """Shape a note the way a Kindle reads it. cites lists (document, reference) for every reference to the note.
    A Kindle ignores footnote markup in sideloaded books and shows a note from its target up to the next link, so
    a "Back" link and a number heading before the next note leak into the pop-up. Drop short back links at the end
    of the note (keeping their ids), fold a heading holding the note's number into it, and start the note with its
    number as a link back: that link ends the previous note's pop-up. Amazon's Kindle Publishing Guidelines show
    notes in this shape."""
    from lxml import etree
    changed = False
    if cites and all(r in ALONE for m, r in cites):
        # a note cited only by labels that stand alone is marked and otherwise left exactly as the book has it:
        # until those labels counted as references, nothing in it was a label or a link back
        return False
    if local(note) in HEADINGS and not standalone_note_heading(note):
        # The FB2 reference targets a heading followed by the note's paragraphs.
        if dry:
            return True
        note = wrap_heading_note(note, mark=False)
        changed = True
    # In EPUB 2 the term holds the number and its descriptions hold the text.
    # A note grouped with its continuations in EPUB 2 ends in its last continuation paragraph.
    descriptions = dt_group(note)[1:] if local(note) == 'dt' else [
        el for el in continuations if isinstance(el.tag, str)]
    n, a = cites[0]
    refs = {(m, i) for m, r in cites for i in ref_ids(r)}
    # A phrase citation has an existing printed locator and a quoted backlink. Keep both.
    # This identity check also works after a previous conversion redirected the phrase.
    if not MARKER.fullmatch(ntext(a)) and not is_superscript(a) and (
            styled_note(note) or styled_note(lead_block(note))) and any(
                types_of(el) & {'backmatter', 'endnotes'} for el in note.iterancestors()):
        if not mark or all(resolve(container, m, r.get('href')) == (tn, note.get('id')) for m, r in cites):
            return changed
        if dry:
            return True
        if not note.get('id'):
            note.set('id', unused_id(tn, 'endnote-' + (sorted(ref_ids(a)) or ['target'])[0]))
        for _, ref in cites:
            ref.set('href', ref.get('href').partition('#')[0] + '#' + quote(note.get('id'), safe=''))
        return True
    number = marker_text(a)
    kept = []
    returned = []  # where the back links and number headings removed below pointed

    # 0. an empty link back at the start takes the printed number next to it, so the steps below see the note
    # as if the book had put the number inside the link (again after step 2 removes an opening number heading)
    def fill_opener():
        """None when nothing was done, else True; "dry" when a dry run found work."""
        link = opening_link(note)
        if link is None or not links_back(container, tn, link, refs) or len(link) or text_of(link) \
                or hidden_inline(link):  # a number moved into a hidden link would disappear
            return None
        held = link.getnext()
        if held is not None and not isinstance(held.tag, str):
            held = None
        # an element holding just the label, set apart from the note's words by a space, a block or the end
        # (the end of an inline element is not an end when its tail goes on: "<cite>…<span>A</span></cite>lthough")
        edge = held
        while edge is not None and edge.getnext() is None and not edge.tail and edge.getparent() is not note \
                and local(edge.getparent()) not in (NOT_PROSE - {'a'}) | PROSE_BLOCKS:
            edge = edge.getparent()
        nxt = edge.getnext() if edge is not None else None
        apart = edge is not None and ((edge.tail or '')[:1].isspace() or not edge.tail and (
            nxt is None or isinstance(nxt.tag, str) and local(nxt) in (NOT_PROSE - {'a'}) | {'br'}))
        # the label of the citation this link returns to, then that of the first citation (as before); an
        # image-only citation has none
        back = resolve(container, tn, link.get('href'))
        cited = next((r for m, r in cites if back in {(m, i) for i in ref_ids(r)}), a)
        cores = []
        for r in (cited, a):
            core = label_core(text_of(r))
            # (a thin space inside a citation, "1 234", is often left out of the printed label)
            for c in (core, re.sub(r'\s+', '', core)):
                if c and marker_text(r) and c not in cores:
                    cores.append(c)
        for core in cores:
            # the printed label with its inner punctuation ("2.1" is not "21")
            printed = re.match(r'\s*([\[(]?' + re.escape(core) + r'[\])]?[.:]?)(?=\s|$)', link.tail or '')
            if printed:
                if dry:
                    return "dry"
                link.text = printed.group(1)
                link.tail = link.tail[printed.end():]
                TEXT_CACHE.pop(link, None)
                return True
            if not (link.tail or '').strip() and held is not None and local(held) in INLINE_WRAPPERS | {'sup'} \
                    and label_core(text_of(held)) == core and apart and not any(
                        local(x) == 'a' or local(x) in CONTENT for x in held.iter() if isinstance(x.tag, str)):
                # the printed number in its own element ("<sup>1</sup>") becomes the link's text, formatting kept
                if dry:
                    return "dry"
                space, prev = link.tail or '', link.getprevious()
                if prev is not None:
                    prev.tail = (prev.tail or '') + space
                else:
                    link.getparent().text = (link.getparent().text or '') + space
                link.tail, held.tail = held.tail, None
                link.append(held)
                TEXT_CACHE.pop(link, None)
                return True
        return None
    filled = fill_opener()
    if filled == "dry":
        return True
    changed = changed or bool(filled)

    # 1. short back links at the very end of the note, last first, until none is left. Two kinds of link stay,
    # whatever they say, because before this rule saw them their words were outside any note or led to no
    # reference: those in the blocks after the first of a note that fills a wrapper of its own, and those that
    # lead to a label standing alone
    wrapped = note_wrapper(note) is not None
    # (the note's own first block is the element it opens with; a note that opens with bare text, also after
    # an empty anchor or a comment, has none. A heading holding only a label does not count: step 2 folds it
    # into the block after it, and the next run must find the same first block)
    first = None
    if not WORD.search(note.text or ''):
        for c in note:
            # (the same test step 2 folds a heading by)
            passed = not isinstance(c.tag, str) or empty_anchor(c) or (
                local(c) in HEADINGS and re.sub(r'[\[\]()\s.]', '', text_of(c)) == number)
            if not passed:
                first = c
            if not passed or WORD.search(c.tail or ''):
                break
    later = [c for c in note if isinstance(c.tag, str) and local(c) in WRAPPED_BLOCKS and c is not first] if wrapped else []
    lone = {(m, i) for m, r in cites if r in ALONE for i in ref_ids(r)}
    # a note that counts only by the newer rules (NEWLY, or a note split over three blocks) keeps every link too:
    # until those rules, nothing in it was a link back, and a locator at its end ("Compare p. 47") would go with
    # its words
    untouched = all(r in NEWLY for m, r in cites) or bool(split_parts(note)) or was_split(note)
    def kept_whole(x):
        return untouched or resolve(container, tn, x.get('href')) in lone or any(
            x is part or part in x.iterancestors() for part in (*later, *(descriptions if wrapped else ())))
    while True:
        opener = opening_link(note)
        end = next((p for p in reversed(descriptions) if text_of(p) or any(local(x) in CONTENT for x in p.iter())), note)
        b = next((x for x in reversed(list(end.iter('{%s}a' % XHTML_NS))) if links_back(container, tn, x, refs)
                  and x is not opener and len(norm(text_of(x))) <= 30 and trailing(x, end)
                  and not kept_whole(x)), None)
        if b is None:
            break
        holder = b.getparent()
        # (the holder goes with its link only when it holds no link this step leaves alone)
        gone = holder if holder is not end and holder.getparent() is not None and only_holds(holder, b) and not any(
            kept_whole(y) for y in holder.iter('{%s}a' % XHTML_NS) if y is not b and y.get('href')) else b
        rest = norm(' '.join(text_of(p) for p in (note, *descriptions))).replace(norm(text_of(gone)), '', 1)
        if opener is not None and links_back(container, tn, opener, refs):
            rest = rest.replace(norm(text_of(opener)), '', 1)  # the number label is not the note's text
        # a printed label alone ("A", "iv", "\u00b9", or whatever its citation prints) is not the note's text
        # either; checked on all that is left, before a plain label is taken off the front ("p. 4" is text)
        # (punctuation the link leaves around itself does not count: "iv (<a>Ibid.</a>).")
        left = re.sub(r'[\W_]+', '', rest)
        label_only = label_kind(left) or (left and any(left == re.sub(r'[\W_]+', '', text_of(r)) for m, r in cites))
        rest = re.sub(r'^[\W_]*(\d{1,4}|[*\u2020\u2021\u00a7]{1,3}|[a-z])(?!\w)', '', rest)  # nor is a plain one
        if not WORD.search(rest) or label_only:
            break  # the link holds all of the note's words
        if dry:
            return True
        returned.append(resolve(container, tn, b.get('href')))
        if inside_sentence(b):
            # the linked words belong to the note's sentence: they stay, the link goes
            kept[:0] = targets_of(b)
            unwrap(b)
        else:
            kept[:0] = [i for x in gone.iter() for i in targets_of(x)]
            remove_keeping_tail(gone)
        changed = True
    # 2. headings holding the note's number, right before the note or opening it
    while True:
        prev = note.getprevious()
        while prev is not None and not isinstance(prev.tag, str):
            prev = prev.getprevious()
        block = lead_block(note)
        i = lead_position(block)
        first = block[i] if not WORD.search(block.text or '') and i < len(block) \
            and not (i and WORD.search(block[i - 1].tail or '')) else None
        if prev is not None and isinstance(prev.tag, str) and local(prev) in HEADINGS and chapter_heading(prev, tn):
            prev = None
        h = next((x for x in (prev, first) if x is not None and isinstance(x.tag, str) and local(x) in HEADINGS
                  and re.sub(r'[\[\]()\s.]', '', text_of(x)) == number), None)
        if h is None:
            break
        if dry:
            return True
        # the ids that links marked the FB2 way lead to stay on the whole note: the next run would take an anchor
        # in its first paragraph for a note of that paragraph alone
        cited = {resolve(container, m, r.get('href')) for m, r in cites if note_link(r)} \
            if h is first and h.getparent() is note else ()
        landed = [i for x in h.iter() for i in targets_of(x) if (tn, i) in cited]
        kept[:0] = [i for x in h.iter() for i in targets_of(x) if i not in landed]
        returned.extend(resolve(container, tn, x.get('href')) for x in h.iter('{%s}a' % XHTML_NS)
                        if links_back(container, tn, x, refs))
        remove_keeping_tail(h)
        for i in landed:
            if note.get('id'):
                anchor = etree.Element('{%s}a' % XHTML_NS)
                anchor.set('id', i)
                note.insert(0, anchor)
            else:
                note.set('id', i)
        changed = True
    # 3. the note starts with its number as a link back
    def own_mark(link):
        """The note already opens with its mark in a link to a place just before its reference ("\u2020 1:3" back to
        the verse) and holds no link back to the reference itself: that link is its label and its way back. A link
        whose words only start with the number ("1 Corinthians") is a cross-reference."""
        there = resolve(container, tn, link.get('href'))
        if not number or there is None or there[0] not in {m for m, r in cites} or there == (tn, note.get('id')):
            return False
        if {'biblioref', 'glossref', 'doc-biblioref', 'doc-glossref'} & (types_of(link) | set((link.get('role') or '').split())):
            return False  # the book says where this link leads, and it is not back to the text
        words = text_with_breaks(link).strip()
        mark = re.match(r'[\[(]?%s[\])]?[.:]?(?=\s|$)' % re.escape(label_core(number)), words)
        if mark is None or not (label_kind(number) == 'symbol' or not re.search(r'[^\W\d_]', words[mark.end():])):
            return False
        if returned or any(links_back(container, tn, x, refs) for part in (note, *descriptions)
                           for x in part.iter('{%s}a' % XHTML_NS)):
            return False
        landing = landings(container, there[0]).get(there[1])
        # (the bibliography or another section is not the place this note is cited from)
        # a verse is marked by its number, inline; a link to a block (a chapter label, but also a paragraph or an
        # equation) counts only when it names the place after the mark ("\u2020 1:1"), which a bare "[1]" does not
        if landing is None or (local(landing) in PROSE_BLOCKS | NOTE_BLOCKS | TABLE and not WORD.search(words[mark.end():])) \
                or any({'bibliography', 'biblioentry', 'glossary', 'doc-bibliography', 'doc-biblioentry', 'doc-glossary'}
                       & (types_of(x) | set((x.get('role') or '').split())) for x in (landing, *landing.iterancestors())):
            return False
        return shortly_before(landing, [r for m, r in cites if m == there[0]])
    filled = fill_opener()
    if filled == "dry":
        return True
    changed = changed or bool(filled)
    link = opening_link(note)
    if link is None or not (links_back(container, tn, link, refs) or own_mark(link)):
        if dry:
            return True
        # the citation the note's back links return to (those removed above, else one still in the note),
        # else the first one
        returned = returned or [resolve(container, tn, x.get('href')) for part in (note, *descriptions)
                                for x in part.iter('{%s}a' % XHTML_NS) if links_back(container, tn, x, refs)]
        # (of links marked the FB2 way, one the next run takes for a reference: not one inside another note, nor a
        # plain link that opens its paragraph or stands in a heading, unless this run types it; one in a further
        # paragraph of another note only when there is no other)
        fit = [(m, r) for m, r in cites if note_link(r) and r not in NESTED and (
            is_superscript(r) or not (opens_block(r) or any(local(x) in HEADINGS for x in r.iterancestors())))]
        typed = [(m, r) for m, r in cites if mark and note_link(r)]
        first = next((c for c in fit + typed if c[1] not in GROUPED), next(iter(fit), (n, a)))
        n, a = next(((m, r) for m, r in cites if any((m, i) in returned for i in ref_ids(r))), first)
        number = number or marker_text(a)  # an image-only first citation prints no label: take this one's
        rid = next((i for i in sorted(ref_ids(a)) if (n, i) in returned), None) or next(iter(ref_ids(a)), None)
        if rid is None:
            rid = unused_id(n, 'fnref-' + (note.get('id') or 'note'))
            a.set('id', rid)
            refs.add((n, rid))
        href = container.name_to_href(n, tn) + '#' + quote(rid, safe='')
        opener_link = link
        label_anchor = next((el for el in note.iter('{%s}a' % XHTML_NS)
                             if not el.get('href') and marker_text(el) == number and at_document_start(el, note)), None)
        if label_anchor is not None and not opens_note(label_anchor, note) and not (
                lead_with_media(label_anchor) and opens_note(label_anchor.getparent()[0], note)):
            label_anchor = None
        if label_anchor is not None:
            link = label_anchor
            if not opens_note(link, note):
                # Only images precede the printed number: move it in front so the note opens with it.
                move_before(link, link.getparent()[0])
            for _ in range(20):
                # Invisible hyperlinks would open the note in front of the printed number: move them after it.
                if opener_link is None or opener_link is link or text_of(opener_link) or any(
                        isinstance(x.tag, str) and local(x) in CONTENT for x in opener_link.iter()):
                    break
                move_after(opener_link, link)
                opener_link = opening_link(note)
            link.set('href', href)
        else:
            link = insert_number_link(note, number, href)
        changed = True
    # ids of removed links and headings stay as targets, just before the number
    for i in kept:
        anchor = etree.Element('{%s}a' % XHTML_NS)
        anchor.set('id', i)
        link.addprevious(anchor)
    if mark and container.book_type == 'epub' and direct_note_links(container, tn, note, cites, refs, dry):
        return True
    return changed


def chapter_heading(h, name):
    """A number heading right before a note is a chapter's own when the contents lists it under a title
    ("Chapter 1"; calibre lists a note heading "1" as "1"), when the book types the heading itself as a chapter,
    or when it opens a section the book types as one. All hold whatever tidying does to the notes around it."""
    if contents_titles(h, name, CONTENTS) or declared_section(h):
        return True
    return any(declared_section(x) and at_document_start(h, x) for x in h.iterancestors())


def marker_back_link(container, n, a, tgt, ids, bodies):
    """The target's block links back to the reference with a marker ("[1]"): a note, not a poem or a section whose
    "Contents" link returns to a contents page."""
    block = note_block(ids[tgt], bodies.get(tgt[0]))
    if block is None:
        return False
    aids = {(n, i) for i in ref_ids(a)}
    if not aids:
        return False
    return any(local(b) == 'a' and MARKER.match(re.sub(r'\s+', '', text_of(b))) and
               resolve(container, tgt[0], b.get('href')) in aids for b in note_elements(block))


def targets_of(el):
    """The fragment names an element answers to: its id, and an <a name> of old HTML."""
    if not isinstance(el.tag, str):
        return []
    return list(dict.fromkeys(i for i in (el.get('id'), el.get('name') if local(el) == 'a' else None) if i))


def wrap_paragraphs(first, following):
    """Keep the original elements and their formatting inside a common note block."""
    from lxml import etree
    group = etree.Element('{%s}aside' % XHTML_NS)
    first.addprevious(group)
    if first.get('id'):
        group.set('id', first.attrib.pop('id'))
    for el in [first, *following]:
        group.append(el)
    for attr in (ETYPE, 'role', 'type'):
        tokens = (first.get(attr) or '').split()
        semantic = [t for t in tokens if t in NOTE_TYPES | NOTE_ROLES]
        if semantic:
            group.set(attr, ' '.join(semantic))
            rest = [t for t in tokens if t not in semantic]
            if rest:
                first.set(attr, ' '.join(rest))
            else:
                del first.attrib[attr]
    group.tail, group[-1].tail = group[-1].tail, None
    return group


def starts_another_note(el, name, toc, dedicated):
    """An incoming citation starts a new note. A return link can land in a continuation."""
    for child in el.iter():
        if not isinstance(child.tag, str):
            continue
        if any((name, i) in toc for i in targets_of(child)):
            return True
        for link in TARGETED.get(child, ()):
            if not dedicated or not any(styled_note(p) and opening_link(p) is link for p in link.iterancestors()):
                return True
    return False


CONTINUATION_CLASS = re.compile(r'(?:footnote|endnote)(?:int|i|text|para|[-_]?cont(?:inuation)?)|footnotext')
SECTION_LABEL = re.compile(
    r'(?:chapter|part|section|book)\s+(?:\d+|[ivxlcdm]+|one|two|three|four|five|six|seven|eight|nine|ten|eleven|'
    r'twelve|\w+teen|twenty|thirty|forty|fifty|first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|'
    r'last)(?:\s*[:.\u2013\u2014-]\s*(?:[^.!?]|[.!?](?=\s)|\.(?=[a-z]\.)){1,60}[.!?]?|\.)?', re.I)


INLINE_WRAPPERS = {'span', 'b', 'strong', 'i', 'em', 'small', 'font'}


def lone_letter(token):
    """A single letter is an ordinary word ("a new edition") unless punctuation marks it as a label."""
    return bool(re.fullmatch(r'[a-z]', token))


def label_kind(label):
    """digit, alpha (letters and Roman numerals) or symbol; None when label is not a note marker. Brackets,
    a full stop or a colon around the label do not matter, and neither does case."""
    # punctuation around the label only: "3:16", "12:30" and "1.5" are not labels
    bare = re.fullmatch(r'[\[(]?(.+?)[\])]?[.:]?', re.sub(r'\s+', '', label or ''))
    core = bare.group(1).lower() if bare else ''
    if not core or not MARKER.fullmatch(core):
        return None
    if re.fullmatch(r'\d+|[¹²³⁴⁵⁶⁷⁸⁹⁰]+', core):
        return 'digit'
    if re.fullmatch(r'[a-z]+', core):
        return 'alpha'
    return 'symbol'


def text_with_breaks(el):
    """Visible text with a space for each <br>, so a line break still separates a label from its prose."""
    parts = []
    def walk(x):
        if not isinstance(x.tag, str):
            parts.append(x.tail or '')
            return
        if local(x) == 'br':
            parts.append(' ')
        parts.append(x.text or '')
        for kid in x:
            walk(kid)
        if x is not el:
            parts.append(x.tail or '')
    walk(el)
    return ''.join(parts)


def element_label(el, raised=None):
    """The label held whole by the paragraph's first visible inline element: a superscript (letters included),
    a CSS-styled span or other formatting, or a destination anchor, even when it touches the prose
    ("<sup>2</sup>Text") or follows an empty anchor. None when the paragraph does not open that way."""
    node = el
    in_sup = False
    sup_el = None
    while True:
        if (node.text or '').strip():
            if node is el:
                return None
            label = re.sub(r'\s+', '', text_of(node))
            core = re.sub(r'[\[\]().:]', '', label)
            if label_kind(label) and (in_sup or (core == core.lower() and not lone_letter(core))):
                if raised is not None:
                    raised.append(sup_el)
                return label
            return None
        first = None
        for kid in node:
            if not isinstance(kid.tag, str) or (empty_anchor(kid) and not text_of(kid)) or (
                    local(kid) in INLINE_WRAPPERS and not text_of(kid) and not any(
                        isinstance(x.tag, str) and local(x) in CONTENT for x in kid.iter())):
                if (kid.tail or '').strip():
                    if node is el:
                        return None
                    label = re.sub(r'\s+', '', text_of(node))
                    core = re.sub(r'[\[\]().:]', '', label)
                    if label_kind(label) and (in_sup or (core == core.lower() and not lone_letter(core))):
                        if raised is not None:
                            raised.append(sup_el)
                        return label
                    return None
                continue
            first = kid
            break
        if first is None:
            return None
        if local(first) not in INLINE_WRAPPERS | {'sup'} and not (local(first) == 'a' and not first.get('href')):
            return None
        if local(first) == 'sup' and sup_el is None:
            sup_el = first
        in_sup = in_sup or local(first) == 'sup'
        node = first


def opens_with_label(el, kinds):
    """The paragraph opens with a note label of a kind the file's cited notes use ("2", "[2].", "ii.", "**",
    "(b)", "²", or a label in its own inline element). A lettered sub-point "(a)" inside numbered notes is
    note prose, not the next note."""
    text = text_with_breaks(el)
    token = re.match(r'\s*(\S+)(?:\s|$)', text)
    if token:
        word = token.group(1)
        core = re.sub(r'[\[\]().:]', '', word)
        if core == core.lower() and not lone_letter(word) and (
                label_kind(word) in kinds or re.fullmatch(r'[*†‡]{1,3}', core)):
            return True
    if re.match(r'\s*[¹²³⁴⁵⁶⁷⁸⁹⁰]', text) and 'digit' in kinds:
        return True
    raised = []
    label = element_label(el, raised)
    if label is None:
        return False
    # a superscript that holds just the label opens a note whatever its kind: sub-points are written "(a)" or
    # "a.", not raised ("<sup><i>n</i> + 1</sup>" is not a label)
    whole_sup = bool(raised) and raised[0] is not None and re.sub(r'\s+', '', text_of(raised[0])) == label and \
        not any(isinstance(x.tag, str) and local(x) in CONTENT for x in raised[0].iter())
    if whole_sup and label_kind(label) not in kinds:
        # a raised number of another kind that runs straight into a word is the word's own ("<sup>14</sup>C")
        node = raised[0]
        while not node.tail and node.getnext() is None and node.getparent() is not el:
            node = node.getparent()
        nxt = node.getnext()
        after = node.tail or (text_with_breaks(nxt) if nxt is not None and isinstance(nxt.tag, str) else '')
        whole_sup = not re.match(r'\w', after)
    return label_kind(label) in kinds or whole_sup or \
        bool(re.fullmatch(r'[*†‡]{1,3}', re.sub(r'[\[\]().:]', '', label)))


def section_label(el, text):
    """Some endnote sections open with a short chapter label ("Chapter 2", "Part Two: Arrival") or a short
    paragraph set entirely in bold. A sentence that only starts with such a word is note prose."""
    return bool(SECTION_LABEL.fullmatch(text)) or (len(text) <= 60 and any(
        local(x) in {'b', 'strong'} and text_of(x) == text for x in el.iterdescendants()))


NOTE_WRAPPER = re.compile(r'(?:foot|end)?note')
# a label opening a block, whatever kind the wrapper's first note uses: bracketed in either case ("[A]", "(b)",
# "[ 12 ]", "[2a]", "(*)"), a number ("1. ", "12) ", "2: ", "1816 ", "\u00b2"), a letter ("A. ", "b) ", "A: ") or a symbol
ANY_LABEL = re.compile(r'\s*(?:[\[(]\s*[\w*\u2020\u2021\u00a7\u00b6#]{1,4}\s*[\])]'
                       r'|\d{1,4}[.):]?(?=\s|$)|[A-Za-z][.):](?=\s|$)'
                       r'|[\u00b9\u00b2\u00b3\u2074-\u2079\u2070]{1,4}|[*\u2020\u2021\u00a7\u00b6#]{1,3})')
# blocks whose own opening is checked inside a later block of a wrapper
INNER_BLOCKS = {'p', 'div', 'li', 'blockquote', 'dt', 'dd'}
HEADING_TYPES = {'bridgehead', 'title', 'subtitle', 'chapter', 'part', 'division'}
WRAPPED_BLOCKS = {'p', 'div', 'blockquote', 'ul', 'ol', 'dl', 'table', 'pre', 'hr', 'figure'}


def note_wrapper(block):
    """The <div> around a note when its class names it a note's wrapper, else None."""
    parent = block.getparent()
    if parent is None or local(parent) != 'div' or (parent.text or '').strip() or declared_section(parent) or not any(
            NOTE_WRAPPER.fullmatch(c) for c in (parent.get('class') or '').lower().split()):
        return None  # (a <div class="note"> the book types as a chapter is a chapter)
    return parent


def rest_of_wrapper(container, block, starts, name, toc, kinds, cited, head=()):
    """What follows a note inside the wrapper the book gives it alone (<div class="footnote">, as Project Gutenberg
    writes a note of several blocks): quotations, verse and further paragraphs of the same note. None when the
    wrapper is not plainly one note's. head lists the siblings another rule has already joined to the note: they
    count as part of it, as they will on the next run, when they sit inside its <aside>."""
    if note_wrapper(block) is None or any((name, i) in toc for i in targets_of(block.getparent())):
        return None  # (a wrapper the contents lists is a chapter, whatever its class)
    # the note opens its wrapper; a heading holding only a label may stand before it (tidy_note folds it in)
    number = marker_text(cited[0][1]) if cited else ''
    for el in block.itersiblings(preceding=True):
        # (a label of any kind, or the note's own number as tidy_note compares it before folding the heading)
        if (el.tail or '').strip() or (isinstance(el.tag, str) and not (
                local(el) in HEADINGS and (label_kind(text_of(el)) or (
                    number and re.sub(r'[\[\]()\s.]', '', text_of(el)) == number))
                and not chapter_heading(el, name) and not declared_section(el))):
            return None
    if (block.tail or '').strip() or any((x.tail or '').strip() for x in head):
        return None
    if not head and local(block) != 'p':
        # a note container (a <div>, an <aside>) takes the rest of its wrapper only when it plainly holds text
        # of its own: a word of three letters or more besides its labels ("Compare" before a verse is enough;
        # "pp. 12" is not). A container holding only its
        # number in any spelling (a heading "1" or "iii", "[ 1 ]", "[A1]/[B1]", and the number link a run adds
        # or leaves after folding the heading) is left as it was: what follows is not plainly its text, and
        # once the heading is folded it would pass for the note's own first block. A paragraph holding only the
        # label is the note's opening line and stays its first block, so its wrapper is joined
        # (each element's text apart; a label the citations print is taken out whole, however it is spaced
        # or formatted, in both forms: "a1.2" as printed and "a12" as the number is compared elsewhere)
        # first the whole container as step 2 compares a heading with the note's number: without brackets,
        # spaces and full stops it is nothing but the citations' labels, once or repeated ("[abc]/[def]" for
        # "[abc/def]", and "abc/def. [abc]/[def]" after a run has added the number link)
        whole = marker_text(block).lower()
        for label in sorted({marker_text(a).lower() for n, a in cited}, key=len, reverse=True):
            if label:
                whole = whole.replace(label, '')
        if not WORD.search(whole):
            return None
        printed = {form(text_of(a)).lower() for n, a in cited
                   for form in (label_core, lambda t: re.sub(r'[\[\]()\s.]', '', t))}
        own = ' '.join(block.itertext()).lower()
        for label in sorted(printed, key=len, reverse=True):
            if label:
                own = re.sub(r'\s*'.join(re.escape(c) for c in label if not c.isspace()), ' ', own)
        if not any(not label_kind(w) for w in re.findall(r'[^\W\d_]{3,}', own)):
            return None
    following = list((head[-1] if head else block).itersiblings())
    body = [x for part in (block, *head) if isinstance(part.tag, str) for x in part.iter()]
    # links that cite this note: the ones paired with it, and any other marker link into it
    incoming = [*(a for n, a in cited), *(link for x in body for link in TARGETED.get(x, ()))]
    own_ids = {i for x in body for i in targets_of(x)}
    def there(link):
        """Where a link in the notes document leads: (document, fragment)."""
        return resolve(container, name, link.get('href'))
    cited_ids = {(n, i) for n, a in cited for i in ref_ids(a)}
    def into_note(link):
        """A link in a later block whose address is this note, whatever kind of link it is."""
        to = resolve(container, name, link.get('href'))
        return to is not None and to[0] == name and to[1] in own_ids
    for el in following:
        if (el.tail or '').strip():
            return None  # words of the wrapper's own, outside any block
        if not isinstance(el.tag, str):
            continue
        if local(el) not in WRAPPED_BLOCKS:
            return None  # a bare link or other inline content is not a block of the note
        # another note or a section, however it is told apart: cited, typed, or a block (the one after the note
        # or one inside it) opening with a link, a label of its own or a section label
        if starts_another_note(el, name, toc, False):
            return None
        for x in el.iter():
            if not isinstance(x.tag, str):
                continue
            if x in LABELLED and 'pagebreak' not in types_of(x) and 'doc-pagebreak' not in (x.get('role') or '').split():
                # a block with content of its own, or an anchor whose block links back to the label
                blocky = (x is el or local(x) in INNER_BLOCKS) and bool(
                    text_of(x) or any(local(y) in CONTENT for y in x.iter()))
                labels = {(n, i) for n, link in LABELLED[x] for i in ref_ids(link)} | {
                    (n, i) for n, link in LABELLED[x] for anc in link.iterancestors()
                    if ntext(anc) == ntext(link) for i in targets_of(anc)}  # (a table cell holding only the label)
                if blocky or any(local(y) == 'a' and there(y) in labels for y in el.iter()):
                    return None  # cited by a label of its own, also one alone in a table: another note
            if x in starts or declared_note(x) or declared_section(x) or local(x) in HEADINGS \
                    or types_of(x) & HEADING_TYPES or 'heading' in (x.get('role') or '').split() \
                    or any(x is link for link in incoming) or (local(x) == 'a' and into_note(x)):
                return None  # (a block that cites this note is the text, not the note)
            if local(x) == 'a' and declared_backlink(x) and there(x) not in cited_ids:
                return None  # a way back the book declares, to somewhere this note is not cited from: another note
            if (x is el or local(x) in INNER_BLOCKS) and (
                    opening_link(x) is not None or ANY_LABEL.match(text_with_breaks(x))
                    or section_label(x, text_of(x)) or opens_with_label(x, kinds)):
                return None
    if not any(isinstance(el.tag, str) and (text_of(el) or any(local(x) in CONTENT for x in el.iter())) for el in following):
        return None
    if sum(len(note_text(el)) for el in [block, *head, *following] if isinstance(el.tag, str)) > MAX_NOTE_TEXT:
        return None  # too long for a pop-up: the note keeps what it had, as before
    return following


def note_continuations(container, pairs, toc):
    """Prose following a confirmed note, with a publisher style or an identifiable note-file boundary."""
    by_file = {}
    groups = {}
    for _, _, name, block in pairs:
        by_file.setdefault(name, set()).add(block)
    for name, starts in by_file.items():
        basename = name.rsplit('/', 1)[-1]
        dedicated = re.search(r'(?:footnote|endnote)s?(?:_split)?[_-]?\d+\.x?html?$', basename, re.I)
        split = '_split' in basename.lower()  # a file calibre split from a notes collection
        notes_file = re.fullmatch(r'(?:foot|end)?notes?\.x?html?', basename, re.I)
        # the label kinds the file's cited notes use decide which openings start another note
        file_kinds = {label_kind(marker_text(x)) for n, a, tn, b in pairs if tn == name
                      for x in (a, opening_link(b)) if x is not None} - {None} or {'digit', 'symbol'}
        cited_by = {}
        for n, a, tn, b in pairs:
            if tn == name:
                cited_by.setdefault(b, []).append((n, a))
        for block in starts:
            if split_parts(block):
                groups[block] = list(split_parts(block))  # the anchor's block, then the label and the text
                continue
            if local(block) not in {'p', 'aside', 'div', 'section'}:
                continue
            if local(block) in {'div', 'section'} and note_wrapper(block) is None:
                continue  # only the wrapper rule below takes these
            # the note's own citations and printed label decide which openings start another note
            kinds = {label_kind(marker_text(x)) for n, a in cited_by.get(block, ())
                     for x in (a, opening_link(block)) if x is not None} - {None} or file_kinds
            parent = block.getparent()
            if parent is None:
                continue
            rest = rest_of_wrapper(container, block, starts, name, toc, kinds, cited_by.get(block, ()))
            if rest:
                groups[block] = rest
                continue
            if local(block) in {'div', 'section'}:
                continue
            styles = set((block.get('class') or '').lower().split())
            if local(block) == 'aside':
                # A note grouped on an earlier pass keeps its classes on its opening paragraph.
                opening = lead_block(block)
                if opening is not None and opening is not block:
                    styles |= set((opening.get('class') or '').lower().split())
            in_file = (dedicated or notes_file) and only_body_content(parent) and not (parent.text or '').strip()
            single = dedicated and in_file and len(starts) == 1 and block.getprevious() is None and (name, None) not in toc
            # A sequence of otherwise unstyled notes may have prose between two confirmed starts.
            bounded = notes_file and in_file and len(starts) >= 2 and parent[0] in starts
            collected = []
            explicit_count = 0
            between = []  # comments keep their place between the paragraphs they separate
            for el in block.itersiblings():
                if not isinstance(el.tag, str):
                    if (el.tail or '').strip() or (el.getprevious().tail or '').strip():
                        break
                    between.append(el)
                    continue
                if el in starts:
                    if bounded:
                        explicit_count = len(collected)
                    break
                if local(el) != 'p' or (el.getprevious().tail or '').strip() or declared_note(el):
                    break
                if types_of(el) & HEADING_TYPES or 'heading' in (el.get('role') or '').split():
                    break
                if starts_another_note(el, name, toc, single):
                    break
                cls = set((el.get('class') or '').lower().split())
                # A class the note itself carries cannot tell its continuation from the next note.
                continuation = any(CONTINUATION_CLASS.fullmatch(c) for c in cls - styles)
                if continuation:
                    collected.extend(between)
                    between = []
                    collected.append(el)
                    explicit_count = len(collected)
                    continue
                text = text_of(el)
                if (local(block) == 'aside' or ((not single or split) and section_label(el, text)) or
                        opening_link(el) is not None or opens_with_label(el, kinds)):
                    break
                # These names describe note prose. Generic body-text styles cannot establish a boundary.
                styled = (styles & {'foot', 'note', 'footnote', 'endnote'} and (
                    bool(styles & cls & {'foot', 'note', 'footnote', 'endnote'}) or any(
                        re.fullmatch(r'(?:footnote|endnote)\d+', c) for c in cls))) or any(
                    CONTINUATION_CLASS.fullmatch(c) for c in styles & cls)
                if not single and not styled and not (bounded and styles == cls and
                                                      re.search(r'[.!?…][”’"\')\]]*$', text)):
                    break
                collected.extend(between)
                between = []
                collected.append(el)
                if single or styled:
                    explicit_count = len(collected)
            if explicit_count:
                groups[block] = collected[:explicit_count]
                # what the wrapper holds after those paragraphs, checked as the next run would check it
                more = rest_of_wrapper(container, block, starts, name, toc, kinds, cited_by.get(block, ()), head=groups[block])
                if more:
                    groups[block] = groups[block] + more
    return groups


def grouped_notes(container):
    """A note that exceeds the limit with its continuations is left intact in every output format."""
    pairs, shared = find_pairs(container)
    groups = note_continuations(container, pairs, toc_targets(container)) if pairs else {}
    # (note_text of a split note already holds its label and text blocks)
    oversized = {block for block, following in groups.items()
                 if sum(len(note_text(el)) for el in [block, *following]
                        if isinstance(el.tag, str) and not any(el is x for x in split_parts(block))) > MAX_NOTE_TEXT}
    if oversized:
        pairs = [p for p in pairs if p[3] not in oversized]
        for block in oversized:
            del groups[block]
    # a reference that counts only by the newer rules stays an ordinary link when all its note would hold is
    # labels ("[hv] {268}", the verse after it left outside by the checks above): the link leads to the note
    # in its place, as before
    cited = {}
    for p in pairs:
        cited.setdefault(p[3], []).append(p[1])
    bare = set()
    for block, refs in cited.items():
        # (a reference the book types counted before, whatever its note holds)
        if all(a in NEWLY and 'noteref' not in types_of(a) for a in refs) and not split_parts(block):
            text = ' '.join(note_text(el) for el in [block, *groups.get(block, ())] if isinstance(el.tag, str))
            opener = opening_link(block)
            if opener is not None:
                text = text.replace(norm(text_of(opener)), ' ', 1)
            if not re.search(r'\w', ECHO_LABEL.sub(' ', text)):
                bare.add(block)
    if bare:
        pairs = [p for p in pairs if p[3] not in bare]
        for block in bare:
            groups.pop(block, None)
    more = {el for following in groups.values() for el in following}
    GROUPED.clear()
    GROUPED.update(p[1] for p in pairs if any(x in more for x in p[1].iterancestors()))
    return pairs, shared, groups


def unmarked(pairs):
    """Pairs still to mark, and marked ones whose reference links to the whole note file."""
    return [p for p in pairs if p[1] in WHOLE_FILE or
            not ('noteref' in types_of(p[1], marked=True) and is_note(p[3], marked=True))]


def add_note_markup(container, epub_version):
    """AZW3 and EPUB 3 always take markup. EPUB 2 follows the output preference."""
    if container.book_type == 'azw3' or container.opf_version_parsed.major >= 3:
        return True
    if epub_version is None:
        from calibre.ebooks.conversion.config import load_defaults
        epub_version = load_defaults('epub_output').get('epub_version', '2')
    return epub_version == '3'


def log_unchanged(pairs, log):
    log('Pop-up Footnotes: found %d footnote links, %d notes, nothing to change' % (
        len({p[1] for p in pairs}), len({p[3] for p in pairs})))


def fix_container(container, log=print, epub_version=None):
    """Return counts of processed references and notes. A book requiring no changes stays untouched."""
    from calibre.ebooks.oeb.parse_utils import ensure_namespace_prefixes
    from calibre.ebooks.oeb.polish.upgrade import upgrade_book

    pairs, shared, groups = grouped_notes(container)
    if shared:
        log('footnotes: skipped %d blocks that hold several notes each' % shared)
    if not pairs:
        return 0, 0
    mark = add_note_markup(container, epub_version)
    todo = unmarked(pairs) if mark else []
    if mark and container.opf_version_parsed.major < 3:
        if not todo and not groups and not any(tidy_note(container, note, tn, cites, mark=mark, dry=True)
                                for note, tn, cites in by_note(container, pairs, marked=True)):
            log_unchanged(pairs, log)
            return 0, 0
        upgrade_book(container, lambda m: None, remove_ncx=False)
        # the upgrade re-parses and replaces documents; find the pairs again on the new trees
        pairs, shared, groups = grouped_notes(container)
        todo = unmarked(pairs)
    changed = set()
    grouped = set()
    if mark:
        wrappers = {}
        for block, following in groups.items():
            if local(block) == 'aside':
                block.tail, following[-1].tail = following[-1].tail, None
                for el in following:
                    block.append(el)
            else:
                wrappers[block] = wrap_paragraphs(block, following)
        if groups:
            for a, (fid, el) in WHOLE_FILE.items():
                WHOLE_FILE[a] = (fid, wrappers.get(el, el))
            grouped = {a for _, a, _, block in pairs if block in groups}
            changed.update(tn for _, _, tn, block in pairs if block in groups)
            pairs = [(n, a, tn, wrappers.get(block, block))
                     for n, a, tn, block in pairs]
            todo = unmarked(pairs)
    notes = set()
    lists = []
    for n, a, tn, block in todo:
        types = (a.get(ETYPE) or '').split()
        if 'noteref' not in types:
            a.set(ETYPE, ' '.join(types + ['noteref']))
        if a in WHOLE_FILE:
            # a whole-file link opens the file, not the pop-up: point it at the note
            fid, el = WHOLE_FILE[a]
            if not el.get('id'):
                el.set('id', fid)
            a.set('href', a.get('href').partition('#')[0] + '#' + quote(el.get('id'), safe=''))
        changed.update((n, tn))
        if block in notes:
            continue
        notes.add(block)
        if local(block) == 'dt':
            if block.getparent() not in lists:
                lists.append(block.getparent())
            continue
        if local(block) in HEADINGS:
            if not standalone_note_heading(block):
                wrap_heading_note(block)
                continue
            # Keep the heading's formatting and contents inside the pop-up.
            block = wrap_paragraphs(block, [])
        if local(block) != 'li':
            block.tag = '{%s}aside' % XHTML_NS
        btypes = [t for t in (block.get(ETYPE) or '').split() if t not in {'footnote', 'endnote', 'rearnote'}]
        block.set(ETYPE, ' '.join(btypes + ['footnote']))
    file_targets = {el for _, el in WHOLE_FILE.values()}
    for dl in lists:
        dl_to_asides(dl, file_targets)
    processed_refs = grouped | {a for n, a, tn, block in todo}
    for note, tn, cites in by_note(container, pairs, marked=mark):
        extra = () if mark else groups.get(note, ())
        if tidy_note(container, note, tn, cites, mark=mark, continuations=extra):
            changed.update([tn] + [m for m, r in cites])
            processed_refs.update(a for n, a in cites)
    for n in changed:
        if mark:
            root = ensure_namespace_prefixes(container.parsed(n), {'epub': EPUB_NS})
            container.replace(n, root)
        container.dirty(n)
    if pairs and not processed_refs:  # (the upgrade above can leave no pairs)
        log_unchanged(pairs, log)
    return len(processed_refs), len({block for n, a, tn, block in pairs if a in processed_refs})


def open_book(src, tdir):
    from calibre.ebooks.oeb.polish.container import get_container
    from calibre.utils.logging import Log
    quiet = Log()
    quiet.filter_level = Log.ERROR
    return get_container(src, log=quiet, tdir=tdir, tweak_mode=True)


def fix_file(src, dst, log=print, epub_version=None):
    """Write the fixed book to dst and return (pairs, notes); (0, 0) and no dst when nothing to do."""
    import tempfile
    with tempfile.TemporaryDirectory() as tdir:
        container = open_book(src, tdir)
        pairs, notes = fix_container(container, log, epub_version)
        if pairs:
            container.commit(dst)
    return pairs, notes


def survey(container, epub_version=None):
    """Read-only description of what fix_container would do, for reports."""
    pairs, shared, groups = grouped_notes(container)
    mark = add_note_markup(container, epub_version)
    pending = {p[1] for p in unmarked(pairs)} if mark else set()
    if mark:
        pending.update(a for _, a, _, block in pairs if block in groups)
    for note, tn, cites in by_note(container, pairs, marked=mark):
        extra = () if mark else groups.get(note, ())
        if tidy_note(container, note, tn, cites, mark=mark, dry=True, continuations=extra):
            pending.update(a for n, a in cites)
    todo = [p for p in pairs if p[1] in pending]
    sample = [(text_of(a)[:10], text_of(b)[:70]) for n, a, tn, b in todo[:: max(1, len(todo) // 6)]]
    tags = {}
    for p in todo:
        tags[local(p[3])] = tags.get(local(p[3]), 0) + 1
    return {'pairs': len(pairs), 'todo': len(todo), 'shared_blocks': shared, 'note_tags': tags,
            'epub': container.opf_version_parsed.major, 'sample': sample}


def main(args):
    """Command line: survey BOOK..., fix SRC DST, fixall OUTDIR BOOK... Returns the exit status."""
    import argparse
    import json
    import os
    import sys
    import tempfile
    if args and args[0] == '--':
        args = args[1:]
    parser = argparse.ArgumentParser(usage='%(prog)s [--epub-version 2|3] {survey BOOK... | fix SRC DST | fixall OUTDIR BOOK...}')
    parser.add_argument('--epub-version', choices=('2', '3'), help="override calibre's EPUB output version")
    parser.add_argument('command', choices=('survey', 'fix', 'fixall'))
    parser.add_argument('paths', nargs='*')
    try:
        options = parser.parse_intermixed_args(args)
    except SystemExit as e:
        return e.code
    paths = options.paths
    if not paths or (options.command == 'fix' and len(paths) != 2) or (options.command == 'fixall' and len(paths) < 2):
        parser.print_usage()
        return 2

    def log(message):  # stdout carries the JSON
        print(message, file=sys.stderr)

    status = 0
    if options.command == 'survey':
        for p in paths:
            try:
                with tempfile.TemporaryDirectory() as tdir:
                    print(json.dumps({'file': p, **survey(open_book(p, tdir), options.epub_version)}, ensure_ascii=False))
            except Exception as e:
                print(json.dumps({'file': p, 'error': repr(e)}, ensure_ascii=False))
                status = 1
    elif options.command == 'fix':
        src, dst = paths
        if os.path.exists(dst):
            log('refusing to overwrite %s' % dst)
            return 2
        pairs, notes = fix_file(src, dst, log=log, epub_version=options.epub_version)
        print(json.dumps({'pairs': pairs, 'notes': notes}))
        # nothing written: exit non-zero so "fix A B && calibredb add_format ID B" stops
        status = 0 if pairs else 3
    else:
        outdir, used = paths[0], set()
        for p in paths[1:]:
            base, ext = os.path.splitext(os.path.basename(p))
            name, k = base + ext, 1
            while name in used or os.path.exists(os.path.join(outdir, name)):
                k += 1
                name = '%s-%d%s' % (base, k, ext)
            used.add(name)
            try:
                pairs, notes = fix_file(p, os.path.join(outdir, name), log=log, epub_version=options.epub_version)
                print(json.dumps({'file': p, 'out': os.path.join(outdir, name) if pairs else None,
                                  'pairs': pairs, 'notes': notes}, ensure_ascii=False))
            except Exception as e:
                print(json.dumps({'file': p, 'error': repr(e)}, ensure_ascii=False))
                status = 1
    return status


if __name__ == '__main__':
    # calibre-debug -e footnotes.py -- survey BOOK.epub ...
    # calibre-debug -e footnotes.py -- fix SRC.epub DST.epub
    # calibre-debug -e footnotes.py -- fixall OUTDIR BOOK.epub ...
    import sys
    sys.exit(main(sys.argv[1:]))
