# Copyright (C) 2026 Dmitry Verkhoturov
# SPDX-License-Identifier: GPL-3.0-only
"""Tests for footnotes.py on small synthetic books.

Run with calibre's Python: calibre-debug -e tests/test_footnotes.py
"""
import contextlib
import io
import itertools
import json
import collections
import os
import re
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'plugin'))

import footnotes  # noqa: E402

XHTML = '''<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>t</title></head><body>%s</body></html>'''

OPF = '''<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="uid">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
<dc:title>Test</dc:title><dc:language>en</dc:language><dc:identifier id="uid">test-book</dc:identifier>
</metadata>
<manifest><item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>%s</manifest>
<spine toc="ncx">%s</spine>
</package>'''

NCX = '''<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
<head><meta name="dtb:uid" content="test-book"/></head><docTitle><text>Test</text></docTitle>
<navMap>%s</navMap></ncx>'''

NAV_POINT = '<navPoint id="p%d" playOrder="%d"><navLabel><text>%s</text></navLabel><content src="%s"/></navPoint>'

CONTAINER = '''<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
<rootfiles><rootfile full-path="content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>'''


def make_epub(path, docs, toc=None, nav=None):
    """docs: list of (file name, body markup) in spine order; toc: list of (label, src), default the first
    file; nav: the name of a document to declare as the EPUB 3 navigation document."""
    toc = toc or [('Start', docs[0][0])]
    points = ''.join(NAV_POINT % (i, i, label, src) for i, (label, src) in enumerate(toc, 1))
    items = ''.join('<item id="d%d" href="%s" media-type="application/xhtml+xml"%s/>'
                    % (i, n, ' properties="nav"' if n == nav else '') for i, (n, _) in enumerate(docs))
    spine = ''.join('<itemref idref="d%d"/>' % i for i in range(len(docs)))
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('mimetype', 'application/epub+zip', compress_type=zipfile.ZIP_STORED)
        z.writestr('META-INF/container.xml', CONTAINER)
        opf = OPF % (items, spine)
        z.writestr('content.opf', opf.replace('version="2.0"', 'version="3.0"') if nav else opf)
        z.writestr('toc.ncx', NCX % points)
        for name, body in docs:
            z.writestr(name, XHTML % body)


def read_docs(path):
    with zipfile.ZipFile(path) as z:
        docs = {n: z.read(n).decode('utf-8') for n in z.namelist() if n.endswith('.html')}
        opf = z.read('content.opf').decode('utf-8')
    return docs, opf


def count(pattern, docs):
    return sum(len(re.findall(pattern, t)) for t in docs.values())


NOTEREF = r'epub:type="noteref"'
FOOTNOTE = r'<aside[^>]*epub:type="footnote"'
EP = 'xmlns:epub="http://www.idpf.org/2007/ops"'

TWO_WAY = [
    ('text.html', '<p>Body<a id="r1" href="notes.html#n1"><sup>[1]</sup></a> and more'
                  '<a id="r2" href="notes.html#n2"><sup>[2]</sup></a>.</p>'),
    ('notes.html', '<div id="n1"><p>First note.</p><p><a href="text.html#r1">Back</a></p></div>'
                   '<div id="n2"><p>Second note.</p><p><a href="text.html#r2">Back</a></p></div>'),
]


class Footnotes(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path(self, name):
        return os.path.join(self.tmp.name, name)

    def fix(self, docs, toc=None):
        # a fresh output path for each call: a run that writes nothing must not leave an earlier run's book
        self.calls = getattr(self, 'calls', 0) + 1
        src, dst = self.path('in.epub'), self.path('out-%d.epub' % self.calls)
        make_epub(src, docs, toc)
        pairs, notes = footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3')
        if pairs:
            self.check_invariants(docs, dst)
        return pairs, notes, dst

    def check_invariants(self, docs, dst):
        """What must hold for every book the plugin writes: a second run changes nothing, no link inside a link,
        no repeated id in a document, and no words lost except those of short links back and number headings."""
        from lxml import etree
        again = self.path('again-inv.epub')
        self.assertEqual(footnotes.fix_file(dst, again, log=lambda m: None, epub_version='3'), (0, 0), 'a second run changed the book')
        if os.path.exists(again):
            os.remove(again)
        out = read_docs(dst)[0]
        words = lambda t: re.findall(r'\w+', t)
        dropped = []
        for name, body in docs:
            root = etree.fromstring(('<body xmlns="http://www.w3.org/1999/xhtml">%s</body>' % body).encode('utf-8'),
                                    etree.XMLParser(recover=True))
            for el in root.iter():
                if not isinstance(el.tag, str):
                    continue
                tag = el.tag.split('}')[-1]
                text = ' '.join(''.join(el.itertext()).split())
                # what the plugin may remove: a short link back, and a heading that holds only a note's label
                if tag == 'a' and '#' in (el.get('href') or '') and len(text) <= 30 or (
                        tag in {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'} and footnotes.label_kind(text)):
                    dropped += words(text)
        before = [w for name, body in docs for w in words(re.sub(r'<[^>]+>', ' ', body))]
        after = [w for body in out.values() for w in words(re.sub(r'<[^>]+>', ' ', body.split('<body', 1)[-1]))]
        lost = collections.Counter(before) - collections.Counter(after) - collections.Counter(dropped)
        self.assertFalse(lost, 'words lost: %s' % dict(lost))
        for name, body in out.items():
            root = etree.fromstring(body.encode('utf-8'))
            ids = [el.get('id') for el in root.iter() if isinstance(el.tag, str) and el.get('id')]
            self.assertEqual(len(ids), len(set(ids)), 'repeated id in %s' % name)
            for a in root.iter('{http://www.w3.org/1999/xhtml}a'):
                self.assertFalse([x for x in a.iterancestors('{http://www.w3.org/1999/xhtml}a')], 'link inside a link in %s' % name)

    def test_symmetric_redacted_references_preserve_reading_paragraph(self):
        for prefix, note_prefix in [('[■■] ', ''), ('Chapter prose ', 'Other prose ')]:
            docs = [('text.html', '<p>Ordinary beginning.</p><p>%s<a id="r" href="n.html#n">1</a> Reading text.</p>' % prefix),
                    ('n.html', '<p>%s<a id="n" href="text.html#r"><sup>1</sup></a> The note.</p>' % note_prefix)]
            self.assertEqual(self.fix(docs)[:2], (0, 0))

    def test_indesign_reference_in_redactions_has_a_matching_publisher_note(self):
        docs = [('text.html', '<p>Ordinary beginning.</p><p>[■■] <span id="r"><a class="_idFootnoteLink" '
                              'href="n.html#n">3</a></span> [■■]</p>'),
                ('n.html', '<p class="footnote"><a id="n" href="text.html#r"><sup>3</sup></a>. Redacted source.</p>')]
        pairs, _, dst = self.fix(docs)
        self.assertEqual(pairs, 1)
        out = read_docs(dst)[0]
        self.assertNotIn('<aside', out['text.html'])
        self.assertIn('epub:type="noteref"', out['text.html'])
        self.assertIn('<aside', out['n.html'])

    def test_number_only_popups_retarget_shared_citations_and_keep_anchor(self):
        docs = [('text.html', '<p>Here <a id="r" href="n.html#n">[4]</a> and again <a href="n.html#n">[4]</a>. '
                              '<a href="n.html#n">Original number</a>.</p>'),
                ('n.html', '<p id="n-whole-note">Ordinary paragraph.</p><p><a id="n" href="text.html#r">4.</a> Full note.</p>')]
        pairs, _, dst = self.fix(docs)
        self.assertEqual(pairs, 2)
        out = read_docs(dst)[0]
        self.assertEqual(out['text.html'].count('href="n.html#n-whole-note-2"'), 2)
        self.assertIn('href="n.html#n">Original number', out['text.html'])
        self.assertRegex(out['n.html'], r'<a[^>]*id="n"[^>]*href="text.html#r"[^>]*>4\.</a> Full note\.')

    def test_direct_note_link_uses_reciprocity_with_different_printed_markers(self):
        docs = [('text.html', '<p>Book <a id="r" href="n.html#label">†</a>.</p>'),
                ('n.html', '<p><a id="label" href="text.html#r">*</a> Actual note.</p>')]
        _, _, dst = self.fix(docs)
        out = read_docs(dst)[0]
        self.assertIn('href="n.html#label-whole-note"', out['text.html'])
        self.assertIn('href="text.html#r">*</a>', out['n.html'])

    def test_direct_note_link_to_first_paragraph_includes_the_rest(self):
        docs = [('text.html', '<p>Book <a id="r" role="doc-noteref" href="n.html#start">1</a>. '
                              '<a href="n.html#start">First paragraph</a>.</p>'),
                ('n.html', '<aside role="doc-footnote" id="whole"><p id="start"><a href="text.html#r">1</a> First.</p>'
                           '<p>More prose.</p></aside>')]
        _, _, dst = self.fix(docs)
        out = read_docs(dst)[0]
        self.assertIn('href="n.html#whole"', out['text.html'])
        self.assertIn('href="n.html#start">First paragraph', out['text.html'])

    def test_dedicated_heading_contains_the_whole_note(self):
        docs = [('text.html', '<p>Book<a href="note.html#n" id="r">*</a> and '
                              '<a id="ch" href="appendix.html#title">2</a>.</p>'),
                ('note.html', '<h2 id="n" class="footnote"><sup><a href="text.html#r">*</a></sup> '
                              'A blue <i>shell</i>.</h2>'),
                ('appendix.html', '<h2 id="title" class="footnote"><a href="text.html#ch">2</a> Appendix</h2><p>Chapter prose.</p>')]
        pairs, _, dst = self.fix(docs)
        self.assertEqual(pairs, 1)
        out = read_docs(dst)[0]
        self.assertRegex(out['note.html'], r'(?s)<aside[^>]*id="n"[^>]*>.*<h2.*A blue <i>shell</i>\.</h2>.*</aside>')
        self.assertNotIn('<aside', out['appendix.html'])

    def test_continuations_stop_before_the_next_note_or_ordinary_prose(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">2</a>, then <a id="s" href="notes.html#m">3</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r">2</a> Copper.</p>'
                               '<p class="footnotei"><em>Silver.</em></p><p class="footnote" id="m">'
                               '<a href="text.html#s">3</a> Green.</p><p>Ordinary prose.</p>')]
        _, _, dst = self.fix(docs)
        from lxml import etree
        tree = etree.fromstring(read_docs(dst)[0]['notes.html'].encode())
        notes = tree.xpath('//*[local-name()="aside"]')
        self.assertEqual(len(notes), 2)
        self.assertEqual(' '.join(notes[0].itertext()).split(), ['2', 'Copper.', 'Silver.'])
        self.assertEqual(''.join(notes[1].itertext()).split(), ['3', 'Green.'])
        self.assertEqual(notes[1].getnext().text, 'Ordinary prose.')

    def test_dedicated_file_keeps_verse_and_its_return_destination(self):
        docs = [('text.html', '<p>Here <a id="r" href="footnote1.html#n">1</a>.</p>'),
                ('footnote1.html', '<div><p class="footnote" id="n"><a href="text.html#r">1</a> Verse.</p>'
                                   '<p class="verse">One.</p><p id="last" class="verse">Two.</p></div>'),
                ('footnote2.html', '<p class="footnote"><a href="footnote1.html#last">*</a> Related note.</p>')]
        _, _, dst = self.fix(docs)
        from lxml import etree
        tree = etree.fromstring(read_docs(dst)[0]['footnote1.html'].encode())
        aside, = tree.xpath('//*[local-name()="aside"]')
        self.assertEqual([footnotes.text_of(p) for p in aside], ['1 Verse.', 'One.', 'Two.'])
        self.assertEqual(aside[-1].get('id'), 'last')

    def test_continuation_does_not_absorb_unmarked_numbered_note(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r">1</a> First.</p>'
                               '<p class="footnote">2 A separate unlinked note.</p>')]
        _, _, dst = self.fix(docs)
        from lxml import etree
        tree = etree.fromstring(read_docs(dst)[0]['notes.html'].encode())
        aside, = tree.xpath('//*[local-name()="aside"]')
        self.assertEqual(footnotes.text_of(aside), '1 First.')
        self.assertEqual(footnotes.text_of(aside.getnext()), '2 A separate unlinked note.')

    def test_explicit_continuations_keep_leading_numbers_and_links(self):
        from lxml import etree
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a> and '
                              '<a id="s" href="notes.html#m">2</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r">1</a> Copper.</p>'
                               '<p class="footnote-cont">1865 was the year.</p>'
                               '<p class="footnotei"><a href="https://example.org">The source</a> gives details.</p>'
                               '<p class="footnotetext">3 more examples.</p>'
                               '<p class="footnote-cont" id="m"><a href="text.html#s">2</a> Silver.</p>')]
        _, _, dst = self.fix(docs)
        first, second = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
        self.assertEqual([footnotes.text_of(p) for p in first],
                         ['1 Copper.', '1865 was the year.', 'The source gives details.', '3 more examples.'])
        self.assertEqual(footnotes.text_of(second), '2 Silver.')

    def test_section_labels_stay_between_notes(self):
        from lxml import etree
        for start, label in [
                ('p', '<p><b>CHAPTER 2</b></p>'),
                ('p', '<p><strong>Interlude.</strong></p>'),
                ('p', '<p>Part Two</p>'),
                ('p', '<p>Interlude</p>'),
                ('aside', '<p %s epub:type="bridgehead">Notes to Chapter Two</p>' % EP),
                ('aside', '<p %s epub:type="bridgehead" class="footnote-cont">Notes to Chapter Two</p>' % EP),
                ('aside', '<p>Read the following section.</p>')]:
            with self.subTest(start=start, label=label):
                notes = '<{tag} id="n1" role="doc-footnote"><a href="text.html#r1">1</a> First.</{tag}>'
                notes += label + '<{tag} id="n2" role="doc-footnote"><a href="text.html#r2">2</a> Second.</{tag}>'
                _, _, dst = self.fix([TWO_WAY[0], ('notes.html', notes.format(tag=start))])
                first, second = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                self.assertEqual(footnotes.text_of(first), '1 First.')
                self.assertEqual(footnotes.local(first.getnext()), 'p')
                self.assertIs(first.getnext().getnext(), second)

    def test_section_label_after_a_notes_heading_stays_between_notes(self):
        from lxml import etree
        notes = ('<h1>Notes</h1><p class="endnote" id="n1"><a href="text.html#r1">1</a> First.</p>'
                 '<p class="endnote"><b>CHAPTER 2</b></p>'
                 '<p class="endnote" id="n2"><a href="text.html#r2">2</a> Second.</p>')
        _, _, dst = self.fix([TWO_WAY[0], ('notes.html', notes)])
        first, second = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
        self.assertEqual(footnotes.text_of(first), '1 First.')
        self.assertEqual(footnotes.text_of(first.getnext()), 'CHAPTER 2')

    def test_shared_continuation_class_does_not_absorb_the_next_note(self):
        from lxml import etree
        for cls in ('footnotepara', 'footnotetext'):
            with self.subTest(cls=cls):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                        ('notes.html', '<p class="%s" id="n"><a href="text.html#r">1</a> First.</p>'
                                       '<p class="%s">2 A separate unlinked note.</p>' % (cls, cls))]
                _, _, dst = self.fix(docs)
                aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                self.assertEqual(footnotes.text_of(aside), '1 First.')
                self.assertEqual(footnotes.text_of(aside.getnext()), '2 A separate unlinked note.')

    def test_comment_between_note_paragraphs_keeps_the_continuation(self):
        from lxml import etree
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r">1</a> First.</p>'
                               '<!-- page break --><p class="footnote-cont">More.</p>')]
        _, _, dst = self.fix(docs)
        aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
        self.assertEqual([footnotes.text_of(p) for p in aside if isinstance(p.tag, str)], ['1 First.', 'More.'])
        self.assertTrue(any(not isinstance(x.tag, str) for x in aside))

    def test_epub2_reshape_ends_the_note_in_its_last_continuation(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r">1</a> The manuscript calls this '
                               '<a href="text.html#r">the red edition</a>.</p>'
                               '<p class="footnote-cont">Second paragraph. <a href="text.html#r">Back</a></p>')]
        src, dst = self.path('in.epub'), self.path('out.epub')
        make_epub(src, docs)
        footnotes.fix_file(src, dst, log=lambda m: None, epub_version='2')
        out = read_docs(dst)[0]['notes.html']
        self.assertIn('the red edition</a>.', out)
        self.assertNotIn('Back', out)

    def test_second_citation_to_the_note_id_is_marked_in_one_pass(self):
        docs = [('text.html', '<p>A <a id="r" href="n.html#label">1</a> and B <a href="n.html#whole">1</a>.</p>'),
                ('n.html', '<p id="whole"><a id="label" href="text.html#r">1</a> First note.</p>')]
        pairs, notes, dst = self.fix(docs)
        self.assertEqual((pairs, notes), (2, 1))
        self.assertEqual(read_docs(dst)[0]['text.html'].count('epub:type="noteref"'), 2)

    def test_length_limit_ignores_source_indentation(self):
        from lxml import etree
        line = 'x' * 59 + ' '
        body = ''.join(line + '\n' + ' ' * 12 for _ in range(90))
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r">1</a> First.</p>'
                               '<p class="footnote-cont">%s</p>' % body)]
        pairs, _, dst = self.fix(docs)
        self.assertEqual(pairs, 1)
        aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
        self.assertEqual(len([p for p in aside if isinstance(p.tag, str)]), 2)

    def test_prose_starting_with_a_section_word_continues_the_note(self):
        from lxml import etree
        for prose in ('Part of the evidence comes from the 1850 census.', 'Chapter 3 discusses this further.',
                      'Book reviews disagreed.', '<b>A whole sentence set in bold, which is still part of the note.</b>'):
            with self.subTest(prose=prose):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                        ('notes.html', '<p class="footnote" id="n"><a href="text.html#r">1</a> First.</p>'
                                       '<p class="footnote">%s</p>' % prose)]
                _, _, dst = self.fix(docs)
                aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                self.assertEqual(len([p for p in aside if isinstance(p.tag, str)]), 2)

    def test_shared_continuation_class_groups_prose_but_not_the_next_note(self):
        from lxml import etree
        for cls in ('footnotepara', 'footnotetext'):
            with self.subTest(cls=cls):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                        ('notes.html', '<h1>Notes</h1><p class="%s" id="n"><a href="text.html#r">1</a> First.</p>'
                                       '<p class="%s">Second paragraph of the same note.</p>'
                                       '<p class="%s">2 A separate note.</p>' % (cls, cls, cls))]
                _, _, dst = self.fix(docs)
                aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                self.assertEqual([footnotes.text_of(p) for p in aside], ['1 First.', 'Second paragraph of the same note.'])
                self.assertEqual(footnotes.text_of(aside.getnext()), '2 A separate note.')

    def test_second_pass_keeps_the_next_note_out_of_a_grouped_note(self):
        from lxml import etree
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                ('notes.html', '<p class="footnotepara" id="n"><a href="text.html#r">1</a> First.</p>'
                               '<p class="footnote-cont">More.</p><p class="footnotepara">2 A separate note.</p>')]
        _, _, dst = self.fix(docs)  # check_invariants runs the second pass
        aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
        self.assertEqual(footnotes.text_of(aside.getnext()), '2 A separate note.')

    def test_text_before_a_comment_ends_the_note(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                ('notes.html', '<aside role="doc-footnote" id="n"><p><a href="text.html#r">1</a> First.</p></aside>'
                               'Stray words<!-- c --><p class="footnote-cont">More.</p>')]
        src, dst = self.path('in.epub'), self.path('out.epub')
        make_epub(src, docs)
        footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3')
        out = read_docs(dst)[0]['notes.html'] if os.path.exists(dst) else docs[1][1]
        self.assertIn('Stray words', out)
        self.assertRegex(out, r'(?s)</aside>\s*Stray words')

    def test_illustrated_reshaped_fb2_note_keeps_its_markup(self):
        src, middle, dst = (self.path(n) for n in ('in.epub', 'v2.epub', 'v3.epub'))
        make_epub(src, [
            ('text.html', '<p>Word<a href="notes.html#n1" title="First note."><sup>[1]</sup></a>.</p>'),
            ('notes.html', '<h1 id="n1">1</h1><p><img src="pic.png" alt=""/></p><h5>Subtitle</h5><p>First note.</p>'),
        ], [('Text', 'text.html')])
        self.assertEqual(footnotes.fix_file(src, middle, epub_version='2'), (1, 1))
        self.assertEqual(footnotes.fix_file(middle, dst, epub_version='3'), (1, 1))

    def test_superscript_number_touching_its_prose_starts_a_new_note(self):
        from lxml import etree
        for cls in ('footnotepara', 'footnote'):
            with self.subTest(cls=cls):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                        ('notes.html', '<h1>Notes</h1><p class="%s" id="n"><a href="text.html#r">1</a> First.</p>'
                                       '<p class="%s"><sup>2</sup>Second note.</p>' % (cls, cls))]
                _, _, dst = self.fix(docs)
                aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                self.assertEqual(footnotes.text_of(aside), '1 First.')

    def test_titled_section_labels_with_punctuation_stay_between_notes(self):
        from lxml import etree
        for cls in ('', ' class="endnote"'):
            for label in ('Chapter 7: The Arrival.', 'Part Two. The Return.', 'Chapter 7: Why Now?',
                          'Chapter 12: St. Petersburg', 'Chapter 7: U.S. History.'):
                with self.subTest(cls=cls, label=label):
                    notes = ('<p%s id="n1"><a href="text.html#r1">1</a> First.</p><p%s>%s</p>'
                             '<p%s id="n2"><a href="text.html#r2">2</a> Second.</p>' % (cls, cls, label, cls))
                    _, _, dst = self.fix([TWO_WAY[0], ('notes.html', notes)])
                    first, second = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                    self.assertEqual(footnotes.text_of(first), '1 First.')
                    self.assertEqual(footnotes.text_of(first.getnext()), label)

    def test_dedicated_note_file_keeps_a_bold_line_and_a_part_label_inside(self):
        from lxml import etree
        for line in ('<p><b>Smith, A History, 1999</b></p>', '<p>Part Two</p>'):
            with self.subTest(line=line):
                docs = [('text.html', '<p>Here <a id="r" href="footnote1.html#n">1</a>.</p>'),
                        ('footnote1.html', '<p id="n"><a href="text.html#r">1</a> First.</p>%s<p>Final.</p>' % line)]
                _, _, dst = self.fix(docs)
                aside, = etree.fromstring(read_docs(dst)[0]['footnote1.html'].encode()).findall('.//{*}aside')
                self.assertEqual(len([p for p in aside if isinstance(p.tag, str)]), 3)

    def test_split_endnotes_file_keeps_its_chapter_labels_outside(self):
        from lxml import etree
        docs = [('text.html', '<p>Here <a id="r" href="endnotes_split_002.html#n">1</a>.</p>'),
                ('endnotes_split_002.html', '<p id="n"><a href="text.html#r">1</a> First.</p>'
                                            '<p>Chapter 3</p><p>2 Another note.</p>')]
        pairs, _, dst = self.fix(docs)
        if pairs:
            out = read_docs(dst)[0]['endnotes_split_002.html']
            aside, = etree.fromstring(out.encode()).findall('.//{*}aside')
            self.assertNotIn('Chapter 3', footnotes.text_of(aside))

    def test_image_before_a_printed_number_is_kept_once(self):
        docs = [('text.html', '<p>Book <a id="r" role="doc-noteref" href="n.html#n">1</a>.</p>'),
                ('n.html', '<aside role="doc-footnote" id="n"><p><img src="d.png" alt=""/><a id="label">1</a> '
                           'First note.</p></aside>')]
        _, _, dst = self.fix(docs)  # check_invariants runs the second pass
        out = read_docs(dst)[0]['n.html']
        self.assertEqual(out.count('href="text.html#r"'), 1)
        from lxml import etree
        aside, = etree.fromstring(out.encode()).findall('.//{*}aside')
        self.assertEqual(footnotes.text_of(aside), '1 First note.')

    def test_wrapped_or_unicode_note_numbers_start_a_new_note(self):
        from lxml import etree
        for second in ('<span class="num"><sup>2</sup></span>Second note.', '<b><sup>2</sup></b>Second note.',
                       '<a id="x2"></a><sup>2</sup>Second note.', '\u00b2 Second note.', '\u00b2Second note.',
                       '<a id="x2"><sup>2</sup></a>Second note.', '<a name="x2"><sup>2</sup></a>Second note.',
                       '<span class="x"></span><sup>2</sup>Second note.', '<span class="sup">2</span>Second note.'):
            with self.subTest(second=second):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                        ('notes.html', '<h1>Notes</h1><p class="footnote" id="n"><a href="text.html#r">1</a> First.</p>'
                                       '<p class="footnote">%s</p>' % second)]
                _, _, dst = self.fix(docs)
                aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                self.assertEqual(footnotes.text_of(aside), '1 First.')

    def test_id_on_the_number_inside_the_backlink_is_retargeted(self):
        for note in ('<aside role="doc-footnote" id="fn"><p><sup id="label">1</sup> Note text.</p></aside>',
                     '<p><a href="text.html#r"><sup id="label">1</sup></a> Note text.</p>'):
            with self.subTest(note=note):
                docs = [('text.html', '<p>Book <a id="r" role="doc-noteref" href="n.html#label">1</a>.</p>'),
                        ('n.html', note)]
                _, _, dst = self.fix(docs)
                self.assertNotIn('href="n.html#label"', read_docs(dst)[0]['text.html'])

    def test_text_after_a_comment_is_not_skipped_by_the_opening_label(self):
        docs = [('text.html', '<p>Book <a id="r" role="doc-noteref" href="n.html#n">1</a>.</p>'),
                ('n.html', '<aside role="doc-footnote" id="n"><p><!--page-->First paragraph. <a id="label">1</a> '
                           'Last.</p></aside>')]
        _, _, dst = self.fix(docs)  # check_invariants runs the second pass
        self.assertEqual(read_docs(dst)[0]['n.html'].count('href="text.html#r"'), 1)

    def test_image_only_citation_is_stable_on_a_second_pass(self):
        docs = [('text.html', '<p>Book <a id="r" role="doc-noteref" href="n.html#n"><img src="dagger.png" alt="*"/></a>.</p>'),
                ('n.html', '<aside role="doc-footnote" id="n"><p><a href="text.html#r"></a> Explanatory text.</p></aside>')]
        self.fix(docs)  # check_invariants fails if the second pass reports a change

    def test_comment_after_a_quoted_backlink_does_not_abort_the_book(self):
        docs = [('text.html', '<p>Read the <a id="r" href="notes.html#label">silver bell rang</a> aloud.</p>'),
                ('notes.html', '<section %s epub:type="backmatter"><p class="note"><span>14</span> '
                               '<a id="label"></a><a href="text.html#r">silver bell rang</a> on Tuesday.<!--page--></p>'
                               '</section>' % EP)]
        pairs, _, _ = self.fix(docs)
        self.assertEqual(pairs, 1)

    def test_image_block_before_the_printed_number_keeps_one_backlink(self):
        docs = [('text.html', '<p>Book <a id="r" href="n.html#n"><sup>1</sup></a> text.</p>'),
                ('n.html', '<div class="footnote" id="n"><p><img src="o.png"/></p><p><img src="d.png"/>'
                           '<a id="label">1</a> First note. <a href="text.html#r">Back</a></p></div>')]
        _, _, dst = self.fix(docs)  # check_invariants runs the second pass
        self.assertEqual(read_docs(dst)[0]['n.html'].count('href="text.html#r"'), 1)

    def test_symbol_labels_of_several_characters_start_a_new_note(self):
        from lxml import etree
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">*</a>.</p>'),
                ('notes.html', '<h1>Notes</h1><p class="footnote" id="n"><a href="text.html#r">*</a> First note.</p>'
                               '<p class="footnote">** Second note.</p>')]
        _, _, dst = self.fix(docs)
        aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
        self.assertEqual(footnotes.text_of(aside), '* First note.')

    def test_named_contents_destination_ends_the_note(self):
        from lxml import etree
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                ('notes.html', '<h1>Notes</h1><p class="footnote" id="n"><a href="text.html#r">1</a> First.</p>'
                               '<p class="footnote"><a name="appendix"></a>Supplementary material.</p>')]
        _, _, dst = self.fix(docs, [('Text', 'text.html'), ('Appendix', 'notes.html#appendix')])
        aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
        self.assertEqual(footnotes.text_of(aside), '1 First.')

    def test_empty_hyperlink_before_the_printed_number_keeps_one_backlink(self):
        docs = [('text.html', '<p>Book <a id="r" href="n.html#n"><sup>1</sup></a> text.</p>'),
                ('n.html', '<div class="footnote" id="n"><p><a href="text.html"></a><a id="lab">1</a> First note. '
                           '<a href="text.html#r">Back</a></p></div>')]
        _, _, dst = self.fix(docs)  # check_invariants runs the second pass
        self.assertEqual(read_docs(dst)[0]['n.html'].count('href="text.html#r"'), 1)
        for note in ('<aside role="doc-footnote" id="n"><h3><a href="text.html"></a></h3><p><a id="lab">1</a> '
                     'First note. <a href="text.html#r">Back</a></p></aside>',
                     '<div class="footnote" id="n"><p><a href="text.html"><span></span></a><a id="lab">1</a> '
                     'First note. <a href="text.html#r">Back</a></p></div>'):
            with self.subTest(note=note):
                _, _, dst = self.fix([docs[0], ('n.html', note)])
                out = read_docs(dst)[0]['n.html']
                self.assertEqual(out.count('href="text.html#r"'), 1)
                self.assertNotRegex(out, r'<h3>[^<]*<a[^>]*href="text.html#r"')

    def test_standalone_heading_with_the_id_on_its_number(self):
        docs = [('text.html', '<p>Book<a href="note.html#n" id="r">1</a>.</p>'),
                ('note.html', '<h2 class="footnote"><sup><a id="n" href="text.html#r">1</a></sup> A blue shell.</h2>')]
        pairs, _, _ = self.fix(docs)
        self.assertEqual(pairs, 1)

    def test_every_marker_form_starts_a_new_note(self):
        from lxml import etree
        for cited, second in [('a', '<sup>b</sup>Second note.'), ('a', '<sup>b</sup> Second note.'),
                              ('a', '<sup>[b]</sup> Second note.'), ('[1].', '[2]. Second note.'),
                              ('i.', 'ii. Second note.'), ('*', '<a id="x2">\u2020</a>Second note.'),
                              ('*', '<a name="x2">**</a>Second note.'), ('1', '(2) Second note.'),
                              ('a', '<sup><i>b</i></sup>Second note.'), ('a', '<sup><span class="x">b</span></sup> Second note.'),
                              ('1', '2.<br/>Second note.'), ('<sup>A</sup>', '<sup>B</sup>Second note.'),
                              ('<sup>I</sup>', '<sup>II</sup>Second note.'), ('1', '* Second note.'),
                              ('1', '<sup>*</sup> Second note.'), ('<sup>1:</sup>', '2: Second note.'),
                              ('<sup>[\u2020]</sup>', '[\u2021] Second note.'), ('1', '<sup><a id="x2"></a>2</sup>Second note.'),
                              ('1', '<span class="num"><a id="x2"></a>2</span>Second note.')]:
            with self.subTest(second=second):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">%s</a>.</p>' % cited),
                        ('notes.html', '<h1>Notes</h1><p class="footnote" id="n"><a href="text.html#r">%s</a> '
                                       'First.</p><p class="footnote">%s</p>' % (cited, second))]
                _, _, dst = self.fix(docs)
                aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                self.assertNotIn('Second', footnotes.text_of(aside))

    def test_words_that_look_like_labels_continue_the_note(self):
        from lxml import etree
        for prose in ('<i>a</i> new edition followed.', '<i>civil</i> wars ended.', 'a new edition followed.'):
            with self.subTest(prose=prose):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                        ('notes.html', '<h1>Notes</h1><p class="footnote" id="n"><a href="text.html#r">1</a> First.</p>'
                                       '<p class="footnote">%s</p>' % prose)]
                _, _, dst = self.fix(docs)
                aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                self.assertEqual(len([p for p in aside if isinstance(p.tag, str)]), 2)

    def test_declared_container_around_a_standalone_heading_wins(self):
        docs = [('text.html', '<p>A <a id="r1" role="doc-noteref" href="note1.html#whole">1</a> and '
                              '<a id="r" href="note1.html#n">1</a>.</p>'),
                ('note1.html', '<section role="doc-footnote" id="whole"><h2 class="footnote">'
                               '<a id="n" href="text.html#r">1</a> A blue shell.</h2></section>')]
        self.fix(docs)  # used to raise KeyError and abort the book

    def test_lettered_sub_points_stay_in_a_numbered_note(self):
        from lxml import etree
        for point in ('(a) that the owner pays.', 'a. that the owner pays.', 'ii. that the owner pays.'):
            with self.subTest(point=point):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                        ('notes.html', '<p class="footnote" id="n"><a href="text.html#r">1</a> The statute provides:</p>'
                                       '<p class="footnote">%s</p><p class="footnote">More of note 1.</p>' % point)]
                _, _, dst = self.fix(docs)
                aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                self.assertEqual(len([p for p in aside if isinstance(p.tag, str)]), 3)

    def test_another_notes_letter_label_does_not_cut_a_numbered_note(self):
        from lxml import etree
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a> and <a id="s" href="notes.html#e">a</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r">1</a> The statute provides:</p>'
                               '<p class="footnote">(a) that the owner pays.</p><p class="footnote">More of note one.</p>'
                               '<p class="note" id="e"><a href="text.html#s">a</a> Editor\'s note.</p>')]
        _, _, dst = self.fix(docs)
        first = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')[0]
        self.assertEqual(len([p for p in first if isinstance(p.tag, str)]), 3)

    def test_verse_times_and_decimals_continue_a_numbered_note(self):
        from lxml import etree
        for prose in ('3:16 is the verse quoted.', '12:30 was the hour.', '1.5 metres high.'):
            with self.subTest(prose=prose):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                        ('notes.html', '<h1>Notes</h1><p class="footnote" id="n"><a href="text.html#r">1</a> First.</p>'
                                       '<p class="footnote">%s</p>' % prose)]
                _, _, dst = self.fix(docs)
                aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                self.assertEqual(len([p for p in aside if isinstance(p.tag, str)]), 2)

    def test_colon_label_and_repeated_citations_are_retargeted_together(self):
        docs = [('text.html', '<p>A <a id="r" href="n.html#n"><sup>1:</sup></a>.</p>'),
                ('n.html', '<p><a id="n" href="text.html#r">1:</a> The note itself.</p>')]
        _, _, dst = self.fix(docs)
        self.assertNotIn('href="n.html#n"', read_docs(dst)[0]['text.html'])
        docs = [('text.html', '<p>Book <a id="r" href="n.html#label">\u2020</a> and <a href="n.html#label">\u2020</a>.</p>'),
                ('n.html', '<p><a id="label" href="text.html#r">*</a> Actual note.</p>')]
        _, _, dst = self.fix(docs)
        self.assertEqual(read_docs(dst)[0]['text.html'].count('href="n.html#label-whole-note"'), 2)

    def test_repeated_colon_or_capital_citations_are_all_marked(self):
        for label in ('1:', 'A'):
            with self.subTest(label=label):
                docs = [('text.html', '<p>A <a id="r" href="n.html#n"><sup>%s</sup></a> and again '
                                      '<a href="n.html#n"><sup>%s</sup></a>.</p>' % (label, label)),
                        ('n.html', '<p><a id="n" href="text.html#r">%s</a> The note itself.</p>' % label)]
                pairs, notes, dst = self.fix(docs)
                self.assertEqual((pairs, notes), (2, 1))
                out = read_docs(dst)[0]['text.html']
                self.assertEqual(count(NOTEREF, {'t': out}), 2)
                self.assertNotIn('href="n.html#n"', out)

    def test_image_only_note_is_the_citation_target(self):
        docs = [('text.html', '<p>A clef <a id="r" href="n.html#n"><sup>1</sup></a>.</p>'),
                ('n.html', '<p><a id="n" href="text.html#r">1</a> <img src="clef.png" alt="Treble clef"/></p>')]
        _, _, dst = self.fix(docs)
        out = read_docs(dst)[0]
        self.assertNotIn('href="n.html#n"', out['text.html'])
        target = re.search(r'href="n.html#([^"]+)"', out['text.html']).group(1)
        self.assertRegex(out['n.html'], r'<aside[^>]*id="%s"' % re.escape(target))

    def test_printed_number_in_its_own_element_moves_into_an_empty_backlink(self):
        for number in ('<sup>1</sup>', '<span>1.</span>'):
            for shape in ('<p class="footnote" id="n"><a href="text.html#r"></a>%s First.</p>'
                          '<p class="footnote-cont">More. <a href="text.html#r">Back</a></p>',
                          '<p class="footnote" id="n"><a href="text.html#r"></a>%s First. <a href="text.html#r">Back</a></p>',
                          '<div class="footnote" id="n"><p><a href="text.html#r"></a>%s First. '
                          '<a href="text.html#r">Back</a></p></div>'):
                with self.subTest(number=number, shape=shape):
                    docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                            ('notes.html', shape % number)]
                    _, _, dst = self.fix(docs)
                    out = read_docs(dst)[0]['notes.html']
                    self.assertIn('<a href="text.html#r">%s</a>' % number, out)
                    self.assertEqual(out.count('href="text.html#r"'), 1)

    def test_number_moved_into_the_backlink_is_not_note_text(self):
        for note in ('<a id="n" href="text.html#r"></a><sup>1</sup>', '<a id="n" href="text.html#r"></a>1'):
            with self.subTest(note=note):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                        ('notes.html', '<p class="footnote">%s</p>' % note)]
                _, _, dst = self.fix(docs)
                self.assertIn('href="notes.html#n"', read_docs(dst)[0]['text.html'])

    def test_note_with_its_id_on_an_empty_backlink_is_the_citation_target(self):
        for number in ('<sup>1</sup>', '<span>1.</span>', '1'):
            with self.subTest(number=number):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                        ('notes.html', '<p class="footnote"><a id="n" href="text.html#r"></a>%s The note words.</p>' % number)]
                _, _, dst = self.fix(docs)
                self.assertIn('href="notes.html#n-whole-note"', read_docs(dst)[0]['text.html'])
                self.assertRegex(read_docs(dst)[0]['notes.html'], r'<aside[^>]*id="n-whole-note"')

    def test_a_formatted_decimal_is_not_taken_for_the_number(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">15</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r"></a><b>1.5</b> metres high.</p>')]
        _, _, dst = self.fix(docs)
        self.assertNotRegex(read_docs(dst)[0]['notes.html'], r'<a href="text.html#r"><b>1\.5</b></a>')

    def test_whitespace_before_a_moved_number_is_kept(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n" style="white-space:pre-wrap">'
                               '<a href="text.html#r"></a>    <sup>1</sup> Verse.</p>')]
        _, _, dst = self.fix(docs)
        self.assertIn('>    <a href="text.html#r"><sup>1</sup></a> Verse.', read_docs(dst)[0]['notes.html'])

    def test_back_arrow_icon_is_not_note_content(self):
        for note in ('<a id="n" href="text.html#r">1</a> <a href="text.html#r"><img src="arrow.png" alt=""/></a>',
                     '<a id="n" href="text.html#r"></a><sup>1</sup> <a href="text.html#r"><img src="arrow.png" alt="back"/></a>'):
            with self.subTest(note=note):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                        ('notes.html', '<p class="footnote">%s</p>' % note)]
                _, _, dst = self.fix(docs)
                self.assertIn('href="notes.html#n"', read_docs(dst)[0]['text.html'])

    def test_number_stays_out_of_a_hidden_backlink(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r" hidden="hidden"></a><sup>1</sup> Note text.</p>')]
        _, _, dst = self.fix(docs)
        self.assertNotRegex(read_docs(dst)[0]['notes.html'], r'hidden="hidden"[^>]*><sup>1</sup>')

    def test_bracketed_colon_number_moves_into_the_backlink(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>[1]:</sup></a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r"></a><sup>[1]:</sup> Note text.</p>')]
        _, _, dst = self.fix(docs)
        self.assertIn('<a href="text.html#r"><sup>[1]:</sup></a>', read_docs(dst)[0]['notes.html'])

    def test_decimal_label_moves_into_the_backlink(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>2.1</sup></a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r"></a><sup>2.1</sup> Note text.</p>')]
        _, _, dst = self.fix(docs)
        self.assertIn('<a href="text.html#r"><sup>2.1</sup></a>', read_docs(dst)[0]['notes.html'])

    def test_a_moved_number_is_treated_like_a_number_already_in_the_link(self):
        for back in ('<a href="text.html#r">Back</a>', '<a href="text.html#r">Ibid., p. 12.</a>',
                     '<a href="text.html#r"><img src="arrow.png" alt=""/></a>'):
            outs = []
            for label in ('<a id="n" href="text.html#r"></a><sup>1</sup>', '<a id="n" href="text.html#r"><sup>1</sup></a>'):
                with self.subTest(back=back, label=label):
                    docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                            ('notes.html', '<p class="footnote">%s %s</p>' % (label, back))]
                    _, _, dst = self.fix(docs)
                    outs.append(re.search(r'href="(notes.html#[^"]+)"', read_docs(dst)[0]['text.html']).group(1))
            self.assertEqual(outs[0], outs[1], back)
            self.assertEqual(outs[0], 'notes.html#n' if 'img' in back else 'notes.html#n-whole-note', back)

    def test_image_only_citation_returned_to_by_the_backlink(self):
        for space in ('', ' '):
            with self.subTest(space=space):
                docs = [('text.html', '<p>One <a id="r1" href="n.html#n"><sup>1</sup></a> and '
                                      '<a id="r2" href="n.html#n"><sup><img src="mark.png" alt="2"/></sup></a>.</p>'),
                        ('n.html', '<p class="footnote" id="n"><a href="text.html#r2"></a>%s<sup>2</sup> Shared note. '
                                   '<a href="text.html#r1">Back</a></p>' % space)]
                self.fix(docs)  # used to raise TypeError

    def test_note_text_inside_a_second_backlink_is_note_content(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                ('notes.html', '<p class="footnote"><a id="n" href="text.html#r">1</a> '
                               '<a href="text.html#r">Ibid., chapter four, page twelve.</a></p>')]
        _, _, dst = self.fix(docs)
        self.assertIn('href="notes.html#n-whole-note"', read_docs(dst)[0]['text.html'])

    def test_number_of_the_citation_the_backlink_returns_to_is_linked(self):
        docs = [('text.html', '<p>One <a id="c1" href="notes.html#n">1</a> and two <a id="c2" href="notes.html#n">2</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#c2"></a><sup>2</sup> Shared note. '
                               '<a href="text.html#c1">Back</a></p>')]
        _, _, dst = self.fix(docs)
        self.assertIn('<a href="text.html#c2"><sup>2</sup></a>', read_docs(dst)[0]['notes.html'])

    def test_a_drop_cap_stays_in_its_word(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>A</sup></a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r"></a><span class="dropcap">A</span>'
                               'lthough dates differ.</p>')]
        pairs, _, dst = self.fix(docs)
        self.assertEqual(pairs, 1)
        self.assertNotIn('<span class="dropcap">A</span></a>', read_docs(dst)[0]['notes.html'])
        docs[1] = ('notes.html', '<p class="footnote" id="n"><a href="text.html#r"></a><span class="dropcap">A</span>'
                                 '<span>lthough</span> dates differ.</p>')
        _, _, dst = self.fix(docs)
        self.assertNotIn('<span class="dropcap">A</span></a>', read_docs(dst)[0]['notes.html'])

    def test_image_only_first_citation_does_not_leave_work_for_a_second_run(self):
        docs = [('text.html', '<p>One <a id="r1" href="n.html#n"><sup><img src="m.png" alt="1"/></sup></a> and '
                              '<a id="r2" href="n.html#n"><sup>1</sup></a>.</p>'),
                ('n.html', '<p class="footnote" id="n"><a href="text.html#r2"></a><sup>1</sup> Shared note. '
                           '<a href="text.html#r1">Back</a></p>')]
        _, _, dst = self.fix(docs)  # check_invariants: the second run changes nothing
        self.assertIn('<a href="text.html#r2"><sup>1</sup></a>', read_docs(dst)[0]['n.html'])

    def test_capital_or_roman_label_outside_the_link_keeps_a_short_note_link(self):
        for label in ('A', 'iv', 'ii'):
            outs = []
            for shape in ('<a id="n" href="text.html#r"></a><sup>%s</sup>', '<a id="n" href="text.html#r"><sup>%s</sup></a>'):
                with self.subTest(label=label, shape=shape):
                    docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>%s</sup></a>.</p>' % label),
                            ('notes.html', '<p class="footnote">%s <a href="text.html#r">Ibid., p. 12.</a></p>' % (shape % label))]
                    _, _, dst = self.fix(docs)
                    out = read_docs(dst)[0]
                    self.assertIn('Ibid., p. 12.', out['notes.html'])
                    outs.append(re.search(r'href="(notes.html#[^"]+)"', out['text.html']).group(1))
            self.assertEqual(outs[0], outs[1], label)

    def test_number_after_an_opening_number_heading_is_linked_in_one_run(self):
        for note in ('<div class="footnote" id="n"><h3>1</h3><p><a href="text.html#r"></a> 1 The note text here.</p></div>',
                     '<div class="footnote" id="n"><h3>1</h3><p><a href="text.html#r"></a><sup>1</sup> The note text.</p></div>'):
            with self.subTest(note=note):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'), ('notes.html', note)]
                _, _, dst = self.fix(docs)  # check_invariants: the second run changes nothing
                self.assertRegex(read_docs(dst)[0]['notes.html'], r'<a href="text.html#r">(1|<sup>1</sup>)</a>')

    def test_two_back_arrow_icons_are_not_note_content(self):
        for cites in (('r1', 'r2'), ('r1', 'r1')):
            with self.subTest(cites=cites):
                docs = [('text.html', '<p>A <a id="r1" href="notes.html#n"><sup>1</sup></a> and '
                                      '<a id="r2" href="notes.html#n"><sup>1</sup></a>.</p>'),
                        ('notes.html', '<p class="footnote"><a id="n" href="text.html#r1">1</a> '
                                       '<a href="text.html#%s"><img src="up.png" alt="Back"/></a> '
                                       '<a href="text.html#%s"><img src="arrow.png" alt="Back"/></a></p>' % cites)]
                _, _, dst = self.fix(docs)
                self.assertNotIn('whole-note', read_docs(dst)[0]['text.html'])

    def test_decimal_printed_label_keeps_its_full_stop(self):
        for prose, linked in (('2.1 The note.', '2.1'), ('21 May was the date.', None)):
            with self.subTest(prose=prose):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>2.1</sup></a>.</p>'),
                        ('notes.html', '<p class="footnote" id="n"><a href="text.html#r"></a>%s</p>' % prose)]
                _, _, dst = self.fix(docs)
                out = read_docs(dst)[0]['notes.html']
                if linked:
                    self.assertIn('<a href="text.html#r">2.1</a> The note.', out)
                self.assertNotIn('<a href="text.html#r">21</a>', out)

    def test_number_element_touching_other_text_stays_outside_the_backlink(self):
        for note in ('<span>1</span><sup>st</sup> May was the date.',
                     '<span>1</span><span style="vertical-align: super">st</span> May was the date.',
                     '<sup>1</sup>\u2044<sub>2</sub> teaspoon per serving.', '<sup>1</sup>See the appendix.',
                     '<span><sup>1</sup></span>See the appendix.'):
            with self.subTest(note=note):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                        ('notes.html', '<p class="footnote"><a id="n" href="text.html#r"></a>%s</p>' % note)]
                _, _, dst = self.fix(docs)
                self.assertIn('<a id="n" href="text.html#r"></a>', read_docs(dst)[0]['notes.html'])
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>A</sup></a>.</p>'),
                ('notes.html', '')]
        for wrapper in ('span', 'cite', 'mark'):
            with self.subTest(wrapper=wrapper):
                docs[1] = ('notes.html', '<p class="footnote"><%s><a id="n" href="text.html#r"></a><span>A</span></%s>'
                                         'lthough dates differ.</p>' % (wrapper, wrapper))
                _, _, dst = self.fix(docs)
                self.assertIn('<a id="n" href="text.html#r"></a><span>A</span>', read_docs(dst)[0]['notes.html'])

    def test_printed_label_without_the_citations_thin_space_is_linked(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>1\u202f234</sup></a>.</p>'),
                ('notes.html', '<p class="footnote"><a id="n" href="text.html#r"></a>1234 Printed note.</p>')]
        _, _, dst = self.fix(docs)
        self.assertIn('href="text.html#r">1234</a> Printed note.', read_docs(dst)[0]['notes.html'])

    def test_shared_note_links_the_first_citations_printed_number(self):
        docs = [('text.html', '<p>One <a id="r1" href="notes.html#n">1</a> and two <a id="r2" href="notes.html#n">2</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r2"></a>1 Shared note. '
                               '<a href="text.html#r1">Back</a></p>')]
        _, _, dst = self.fix(docs)
        self.assertIn('<a href="text.html#r2">1</a> Shared note.', read_docs(dst)[0]['notes.html'])

    def test_number_element_before_a_block_moves_into_the_backlink(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                ('notes.html', '<div class="footnote"><a id="n" href="text.html#r"></a><sup>1</sup><p>The note text.</p></div>')]
        _, _, dst = self.fix(docs)
        self.assertRegex(read_docs(dst)[0]['notes.html'], r'href="text.html#r"[^>]*><sup>1</sup></a><p>')

    def test_finished_label_before_a_formatted_word_is_linked(self):
        for label in ('[1]', '1.', '1'):
            with self.subTest(label=label):
                docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                        ('notes.html', '<p class="footnote"><a id="n" href="text.html#r"></a>%s<i>Ibid.</i> p. 4.</p>' % label)]
                _, _, dst = self.fix(docs)
                self.assertIn('href="text.html#r">%s</a><i>Ibid.</i>' % label, read_docs(dst)[0]['notes.html'])
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                ('notes.html', '<div class="footnote"><a id="n" href="text.html#r"></a>1<p>The note text.</p></div>')]
        _, _, dst = self.fix(docs)
        self.assertIn('href="text.html#r">1</a><p>', read_docs(dst)[0]['notes.html'])

    def test_label_in_words_is_linked_instead_of_printing_the_number_twice(self):
        ref = '<p>Here<a epub:type="noteref" href="#n">3</a> it is.</p>'
        for note, want in (
                ('<p><span id="l">Footnote 3</span>: Kandel 1991.</p>', '<span id="l"><a href="text.html#fnref-n">Footnote 3</a></span>: Kandel'),
                ('<p>Footnote 3: Kandel 1991.</p>', '<p><a href="text.html#fnref-n">Footnote 3</a>: Kandel'),
                ('<p>[Note 3: Kandel 1991.]</p>', '<p>[<a href="text.html#fnref-n">Note 3</a>: Kandel'),
                ('<p><b>Anm. 3</b>: Kandel 1991.</p>', '<b><a href="text.html#fnref-n">Anm. 3</a></b>: Kandel'),
                # words that only happen to end in the number are the note's text
                ('<p>Chapter 3 has the proof.</p>', '<a href="text.html#fnref-n">3</a>. Chapter 3 has'),
                ('<p>Chapter 3: the revolt.</p>', '<a href="text.html#fnref-n">3</a>. Chapter 3: the'),
                ('<p>John 3:16 is the verse meant.</p>', '<a href="text.html#fnref-n">3</a>. John 3:16'),
                ('<p>Note 3:16 is the time.</p>', '<a href="text.html#fnref-n">3</a>. Note 3:16'),
                ('<p>Footnote 31: Kandel 1991.</p>', '<a href="text.html#fnref-n">3</a>. Footnote 31:'),
                ('<p><i>Table 3</i> has the figures: all of them.</p>', '<a href="text.html#fnref-n">3</a>. <i>Table 3</i> has')):
            with self.subTest(note=note):
                docs = [('text.html', '<div %s>%s<aside id="n" epub:type="footnote">%s</aside></div>' % (EP, ref, note))]
                pairs, _, dst = self.fix(docs)
                self.assertEqual(pairs, 1)
                out = read_docs(dst)[0]['text.html']
                self.assertIn(want, out)
                self.assertEqual(out.count('#fnref-n"'), 1)

    def test_reference_to_a_paragraph_of_a_note_labelled_in_words_opens_the_whole_note(self):
        docs = [('text.html', '<div %s><p>Here<a id="r" epub:type="noteref" href="#fn3">3</a> it is.</p>'
                              '<aside epub:type="footnote" id="x"><p id="fn3">Footnote 3: Kandel 1991.</p></aside></div>' % EP)]
        pairs, _, dst = self.fix(docs)  # (checks that a second run changes nothing)
        self.assertEqual(pairs, 1)
        self.assertRegex(read_docs(dst)[0]['text.html'], r'<a id="r"[^>]*href="(text.html)?#x"')
        # a label in words that ends in a letter or a symbol is left alone: the number is printed before it, as before
        for mark in ('a', '*'):
            with self.subTest(mark=mark):
                docs = [('text.html', '<div %s><p>Here<a id="r" epub:type="noteref" href="#fn3">%s</a> it is.</p>'
                                      '<aside epub:type="footnote" id="x"><p id="fn3">Note %s: The text.</p></aside></div>' % (EP, mark, mark))]
                pairs, _, dst = self.fix(docs)
                out = read_docs(dst)[0]['text.html']
                self.assertRegex(out, r'<a id="r"[^>]*href="(text.html)?#x"')
                self.assertNotIn('>Note %s</a>' % mark, out)

    def test_symbol_before_a_removed_back_link_is_kept(self):
        docs = [('text.html', '<p>Body<sup><a id="r" href="notes.html#n">1</a></sup> text.</p>'),
                ('notes.html', '<div id="n"><p>The area is</p><p>\u221e <a href="text.html#r">Back</a></p></div>')]
        pairs, _, dst = self.fix(docs)
        self.assertEqual(pairs, 1)
        self.assertIn('\u221e', read_docs(dst)[0]['notes.html'])

    def test_uncited_superscript_letter_note_ends_a_numbered_note(self):
        from lxml import etree
        docs = [('text.html', '<p>Body<a id="r" href="notes.html#n"><sup>1</sup></a> text.</p>'),
                ('notes.html', '<h1>Notes</h1><p class="footnote" id="n"><a href="text.html#r">1</a> First.</p>'
                               '<p class="footnote"><sup>a</sup> Editor\'s note.</p>')]
        _, _, dst = self.fix(docs)
        aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
        self.assertNotIn('Editor', footnotes.text_of(aside))

    def test_declared_wrapper_around_several_notes_is_not_one_popup(self):
        for wrapper in ('aside', 'div'):
            with self.subTest(wrapper=wrapper):
                docs = [('text.html', '<p>A<sup><a id="r1" href="notes.html#n1">1</a></sup> and '
                                      'B<sup><a id="r2" href="notes.html#n2">2</a></sup>.</p>'),
                        ('notes.html', '<%s xmlns:epub="http://www.idpf.org/2007/ops" epub:type="footnote">'
                                       '<p id="n1"><a href="text.html#r1">1</a> One note.</p>'
                                       '<p id="n2"><a href="text.html#r2">2</a> Two note.</p></%s>' % (wrapper, wrapper))]
                pairs, _, _ = self.fix(docs)
                self.assertEqual(pairs, 0)

    def test_second_link_back_inside_a_note_does_not_merge_on_a_second_run(self):
        docs = [('t.html', '<p>A<sup><a id="r1" href="#n">1</a></sup> and B<sup><a id="r2" href="#late">1</a></sup>.</p>'
                           '<p id="n"><a href="#r1">1</a> First sentence. <a id="late" href="#r2">1</a> Last sentence.</p>')]
        self.fix(docs)  # check_invariants: the second run changes nothing

    def test_two_names_of_a_chapter_opening_do_not_make_it_a_note(self):
        docs = [('text.html', '<p>A<sup><a id="r1" href="ch.html#p1">1</a></sup> b<sup><a id="r2" href="ch.html#old">2</a></sup>.</p>'),
                ('ch.html', '<p id="p1"><a name="old"></a>Chapter opening. <a href="text.html#r1">Back</a> '
                            '<a href="text.html#r2">Back</a></p><p>More chapter prose.</p>')]
        pairs, _, _ = self.fix(docs, [('Start', 'text.html'), ('Chapter', 'ch.html')])
        self.assertEqual(pairs, 0)

    def test_anchor_after_an_image_only_note_is_another_note(self):
        docs = [('text.html', '<p>A<sup><a id="r1" href="n.html#n1">1</a></sup> b<sup><a id="r2" href="n.html#n2">2</a></sup>.</p>'),
                ('n.html', '<p id="n1"><a href="text.html#r1"><img src="a.png" alt=""/></a><img src="b.png" alt=""/><br/>'
                           '<a id="n2"></a>The second note text. <a href="text.html#r2">Back</a></p>')]
        pairs, _, _ = self.fix(docs)
        self.assertEqual(pairs, 0)

    def test_decoration_around_a_removed_back_link_goes_with_it(self):
        for back in ('~~ <a href="text.html#r">Back</a>', '| <a href="text.html#r">Back to text</a> |',
                     '\uffe9 <a href="text.html#r">Back</a>', '\uff1c\uff1c <a href="text.html#r">Back</a>',
                     '\u226a <a href="text.html#r">Back</a>', '\u2b31 <a href="text.html#r">Back</a>'):
            with self.subTest(back=back):
                docs = [('text.html', '<p>Body<sup><a id="r" href="notes.html#n">1</a></sup> text.</p>'),
                        ('notes.html', '<div id="n"><p>1 The note text is here.</p><p>%s</p></div>' % back)]
                _, _, dst = self.fix(docs)
                self.assertEqual(read_docs(dst)[0]['notes.html'].count('<p'), 1)

    def test_underscore_blank_before_a_removed_back_link_is_kept(self):
        docs = [('text.html', '<p>Body<sup><a id="r" href="notes.html#n">1</a></sup> text.</p>'),
                ('notes.html', '<div id="n"><p>Please fill the blank below.</p><p>________ <a href="text.html#r">Back</a></p></div>')]
        _, _, dst = self.fix(docs)
        self.assertIn('________', read_docs(dst)[0]['notes.html'])

    def test_role_typed_reference_after_its_note_is_stable(self):
        docs = [('t.html', '<p>Body<a id="r1" href="#n"><sup>1</sup></a> text.</p><p id="n"><a href="#r1">1</a> The note text.</p>'
                           '<p>Later prose again <a role="doc-noteref" href="#n">[1]</a> more words.</p>')]
        self.fix(docs)  # check_invariants: the second run changes nothing

    def test_typed_citation_after_its_note_in_the_same_file(self):
        docs = [('t.html', '<p>A <a role="doc-noteref" href="#n">1</a> here.</p>'
                           '<p role="doc-footnote" id="n">[<span id="label">1</span>] The note text.</p>'
                           '<p>Later <a role="doc-noteref" href="#label">1</a> again.</p>')]
        pairs, _, _ = self.fix(docs)
        self.assertEqual(pairs, 1)
        for second in ('<a role="doc-noteref" href="#old">1</a> text.</p>', '<a role="doc-noteref" href="#old">[1]</a> text.</p>',
                       'text.</p><h2>Part<a role="doc-noteref" href="#old">1</a></h2>'):
            with self.subTest(second=second):
                docs = [('t.html', '<p>Body<sup><a id="r1" href="#n">1</a></sup> and ' + second +
                                   '<p id="n"><a name="old" href="#r1">1</a> The note text.</p>')]
                self.fix(docs)  # check_invariants: the second run changes nothing

    def test_superscript_expression_does_not_end_a_note(self):
        from lxml import etree
        docs = [('text.html', '<p>Body<a id="r" href="notes.html#n"><sup>1</sup></a> text.</p>'),
                ('notes.html', '<h1>Notes</h1><p class="footnote" id="n"><a href="text.html#r">1</a> First.</p>'
                               '<p class="footnote">%s is the exponent in the second term.</p>')]
        for sup in ('<sup><i>n</i> + 1</sup>', '<sup><i>n</i><img src="m.svg" alt="-1"/></sup>'):
            with self.subTest(sup=sup):
                _, _, dst = self.fix([docs[0], (docs[1][0], docs[1][1] % sup)])
                aside, = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
                self.assertIn('exponent', footnotes.text_of(aside))

    def test_later_typed_citation_into_a_note_keeps_the_earlier_one(self):
        docs = [('a.html', '<p>Text <a role="doc-noteref" href="notes.html#n">1</a> here.</p>'),
                ('notes.html', '<aside role="doc-footnote" id="n"><p>The note text.</p><p id="p2">See also this.</p></aside>'),
                ('b.html', '<p>Later <a role="doc-noteref" href="notes.html#p2">1</a> here.</p>')]
        pairs, _, _ = self.fix(docs)
        self.assertEqual(pairs, 1)

    def test_typed_citation_with_words_does_not_supply_the_note_number(self):
        for note in ('<h2>Notes</h2><p id="n"><a href="text.html#r">1</a> The note text.</p>',
                     '<div id="n"><p>The note text.</p><p><a href="text.html#r">Back</a></p></div>'):
            with self.subTest(note=note):
                docs = [('text.html', '<p>See <a role="doc-noteref" href="n.html#n">see note</a> and '
                                      'body<a id="r" href="n.html#n"><sup>1</sup></a>.</p>'), ('n.html', note)]
                _, _, dst = self.fix(docs)
                out = read_docs(dst)[0]
                self.assertNotIn('fnref', out['text.html'])
                if 'Notes' in note:
                    self.assertIn('<h2>Notes</h2>', out['n.html'])
                else:
                    self.assertIn('<a href="text.html#r">1</a>', out['n.html'])

    def test_citation_to_an_anchor_in_the_notes_first_paragraph_is_stable(self):
        docs = [('t.html', '<p>Body<sup><a id="r" href="#n">1</a></sup> and <a role="doc-noteref" href="#old">1</a> text.</p>'
                           '<div id="n"><p><a name="old" href="#r">1</a> First paragraph.</p><p>Second paragraph.</p></div>')]
        self.fix(docs)  # check_invariants: the second run changes nothing

    def test_punctuated_printed_number_after_an_empty_backlink_is_linked(self):
        docs = [('text.html', '<p>Here <a id="r" href="notes.html#n">1</a>.</p>'),
                ('notes.html', '<p class="footnote" id="n"><a href="text.html#r"></a>1. First.</p>'
                               '<p class="footnote-cont">More. <a href="text.html#r">Back</a></p>')]
        _, _, dst = self.fix(docs)
        self.assertRegex(read_docs(dst)[0]['notes.html'], r'<a href="text.html#r">1\.</a>')

    def test_all_invisible_opening_links_move_behind_the_number(self):
        docs = [('text.html', '<p>Book <a id="r" href="n.html#n"><sup>1</sup></a> text.</p>'),
                ('n.html', '<div class="footnote" id="n"><p><a id="x" href="text.html"></a><a href="text.html"></a>'
                           '<a id="lab">1</a> See <i>Title</i>, p. 4. <a href="text.html#r">Back</a></p></div>')]
        _, _, dst = self.fix(docs)  # check_invariants runs the second pass
        out = read_docs(dst)[0]['n.html']
        self.assertEqual(out.count('href="text.html#r"'), 1)
        self.assertRegex(out, r'1</a>(?:<a[^>]*href="text.html"></a>){2} See <i>Title</i>')

    def test_unstyled_prose_between_two_note_paragraphs(self):
        from lxml import etree
        docs = [TWO_WAY[0], ('notes.html', '<p id="n1"><a href="text.html#r1">1</a> First.</p>'
                              '<p>Further details.</p><p id="n2"><a href="text.html#r2">2</a> Second.</p>'
                              '<p>Outside both notes.</p>')]
        _, _, dst = self.fix(docs)
        first, second = etree.fromstring(read_docs(dst)[0]['notes.html'].encode()).findall('.//{*}aside')
        self.assertEqual(footnotes.text_of(first[-1]), 'Further details.')
        self.assertEqual(footnotes.text_of(second.getnext()), 'Outside both notes.')

    def test_note_length_limit_covers_all_continuations(self):
        from lxml import etree
        first = '<p class="footnote" id="n1">Start. <a href="text.html#r1">Back</a></p>'
        rest = '<p class="footnote-cont">More.</p><p class="footnote-cont">%s</p>'
        for total in (6000, 6001):
            with self.subTest(total=total):
                fill = 'x' * (total - len('Start. Back') - len('More.'))
                docs = [TWO_WAY[0], ('notes.html', first + rest % fill +
                                     '<p id="n2">Short. <a href="text.html#r2">Back</a></p>')]
                src = self.path('length.epub')
                make_epub(src, docs)
                for version in ('2', '3'):
                    with self.subTest(version=version), tempfile.TemporaryDirectory() as work:
                        expected = 2 if total == 6000 else 1
                        stats = footnotes.survey(footnotes.open_book(src, work), epub_version=version)
                        self.assertEqual(stats['todo'], expected)
                        dst = self.path('length-' + version + '.epub')
                        self.assertEqual(footnotes.fix_file(src, dst, epub_version=version), (expected, expected))
                        root = etree.fromstring(read_docs(dst)[0]['notes.html'].encode())
                        note, = root.xpath('//*[@id="n1"]')
                        if total > 6000:
                            self.assertEqual(footnotes.local(note), 'p')
                            self.assertEqual(footnotes.text_of(note), 'Start. Back')
                            self.assertEqual(footnotes.text_of(note.getnext()), 'More.')
                        elif version == '3':
                            self.assertEqual(footnotes.text_of(note[-1]), fill)

    def test_grouped_whole_file_note_owns_the_fragment(self):
        from lxml import etree
        for attr, fragment in [(' id="n16"', 'n16'), ('', 'note-r16')]:
            with self.subTest(fragment=fragment):
                docs = [('text.html', '<p>Body<a id="r16" href="footnote16.html"><sup>16</sup></a>.</p>'),
                        ('footnote16.html', '<div><p%s role="doc-footnote"><a href="text.html#r16">16</a> First.</p>'
                                            '<p>Second paragraph.</p></div>' % attr)]
                _, _, dst = self.fix(docs)
                out = read_docs(dst)[0]
                aside, = etree.fromstring(out['footnote16.html'].encode()).xpath('//*[@id=$id]', id=fragment)
                self.assertEqual(footnotes.local(aside), 'aside')
                self.assertEqual(footnotes.text_of(aside[-1]), 'Second paragraph.')
                self.assertIn('href="footnote16.html#%s"' % fragment, out['text.html'])

    def test_file_note_may_also_contain_a_citation_with_a_return_id(self):
        docs = [('text.html', '<p>Book <span class="footnoteref"><a id="r" href="footnote1.html">1</a></span>.</p>'),
                ('footnote1.html', '<div><p class="footnote"><a href="text.html#r">1</a> First note has '
                                   '<span class="footnoteref"><a id="sub" href="footnote2.html">2</a></span>.</p></div>'),
                ('footnote2.html', '<div><div><p class="footnote"><a href="footnote1.html#sub">2</a> Inner note.</p></div></div>')]
        pairs, _, dst = self.fix(docs)
        self.assertEqual(pairs, 2)
        out = read_docs(dst)[0]
        self.assertEqual(count(NOTEREF, out), 2)
        self.assertIn('href="footnote1.html#sub"', out['footnote2.html'])

    def test_empty_backlink_uses_the_printed_symbol_that_follows(self):
        docs = [('text.html', '<p>Book <a id="r" href="n.html#n">*</a>.</p>'),
                ('n.html', '<p id="n" class="footnote"><span><a href="text.html#r"> </a>* First note.</span></p>')]
        _, _, dst = self.fix(docs)
        out = read_docs(dst)[0]
        self.assertIn('href="text.html#r">*</a> First note.', out['n.html'])

    def test_typed_reference_to_body_preserves_ordinary_body_link(self):
        docs = [('text.html', '<p>Here <a role="doc-noteref" id="r" href="n.html#page">*</a>. '
                              '<a href="n.html#page">Whole page</a>.</p>'),
                ('n.html', '<div role="doc-footnote"><p><a href="text.html#r">*</a> Separate note.</p></div>')]
        src, dst = self.path('in.epub'), self.path('out.epub')
        make_epub(src, docs)
        # The target body carries an id, as in converted Kindle books.
        from calibre.ebooks.oeb.polish.container import get_container
        book = get_container(src)
        book.parsed('n.html').xpath('//*[local-name()="body"]')[0].set('id','page')
        book.dirty('n.html')
        book.commit()
        self.assertEqual(footnotes.fix_file(src, dst, epub_version='3'), (1, 1))
        out = read_docs(dst)[0]
        self.assertIn('n.html#page-note', out['text.html'])
        self.assertIn('href="n.html#page">Whole page', out['text.html'])
        self.assertEqual(footnotes.fix_file(dst, self.path('again.epub'), epub_version='3'), (0, 0))

    def test_one_way_styled_dagger_and_reciprocal_new_symbols(self):
        docs = [('text.html', '<p>One <a href="#n">†</a>, two <a id="r" href="#m">¶</a>, three <a id="s" href="#o">#</a>.</p>'
                              '<p class="note"><a id="n">†</a> Author note.</p><p id="m"><a href="#r">¶</a> Second.</p>'
                              '<p id="o"><a href="#s">#</a> Third.</p><p>See <a href="#ordinary">†</a></p>'
                              '<p id="ordinary">† Plain paragraph.</p>')]
        pairs, _, dst = self.fix(docs)
        self.assertEqual(pairs, 3)
        doc = read_docs(dst)[0]['text.html']
        self.assertEqual(len(re.findall(NOTEREF, doc)), 3)
        self.assertIn('<p id="ordinary">',doc)

    def test_quoted_phrase_endnote_preserves_the_printed_locator(self):
        docs = [('text.html', '<p>Read the <a id="r" href="notes.html#label">silver bell rang</a> aloud. '
                              'Visit <a id="s" href="chapter.html#other">the next chapter</a>.</p>'),
                ('notes.html','<section %s epub:type="backmatter"><p class="note"><span>14</span> '
                              '<a id="label"></a><a href="text.html#r"><i>silver bell rang</i></a> '
                              'Published on Tuesday.</p></section>' % EP),
                ('chapter.html','<p class="note">3 <a id="other"></a><a href="text.html#s">the next chapter</a> Body text.</p>')]
        pairs, _, dst = self.fix(docs)
        self.assertEqual(pairs, 1)
        out = read_docs(dst)[0]
        self.assertEqual(out['notes.html'].count('silver bell rang'), 1)
        self.assertIn('<span>14</span>',out['notes.html'])
        self.assertIn('href="text.html#r"',out['notes.html'])
        self.assertNotIn('<aside',out['chapter.html'])

    def test_grouped_phrase_endnote_keeps_its_quoted_backlink(self):
        from lxml import etree
        docs = [('text.html', '<p>The <a id="r" href="notes.html#label">silver bell rang</a>.</p>'),
                ('notes.html', '<section %s epub:type="endnotes"><p class="note"><span>14</span> '
                               '<a id="label"></a><a href="text.html#r"><i>silver bell rang</i></a> on Tuesday.</p>'
                               '<p class="note">Further details.</p></section>' % EP)]
        _, _, dst = self.fix(docs)
        out = read_docs(dst)[0]
        aside, = etree.fromstring(out['notes.html'].encode()).findall('.//{*}aside')
        self.assertEqual([footnotes.text_of(p) for p in aside], ['14 silver bell rang on Tuesday.', 'Further details.'])
        back, = aside.findall('.//{*}a[@href]')
        self.assertEqual((back.get('href'), footnotes.text_of(back)), ('text.html#r', 'silver bell rang'))
        self.assertIn('href="notes.html#%s"' % aside.get('id'), out['text.html'])

    def test_direct_note_link_accepts_named_and_bracketed_backlinks(self):
        from lxml import etree
        for opener in ('<a name="n" href="text.html#r">1</a>',
                       '[<a id="n" href="text.html#r">1</a>]'):
            with self.subTest(opener=opener):
                docs = [('text.html', '<p>Book <a id="r" href="n.html#n">1</a>. '
                                      '<a href="n.html#n">Printed number</a>.</p>'),
                        ('n.html', '<p>%s First note.</p>' % opener)]
                _, _, dst = self.fix(docs)
                out = read_docs(dst)[0]
                aside, = etree.fromstring(out['n.html'].encode()).findall('.//{*}aside')
                self.assertIn('href="n.html#%s"' % aside.get('id'), out['text.html'])
                self.assertIn('href="n.html#n">Printed number', out['text.html'])
                back, = aside.findall('.//{*}a[@href]')
                self.assertIn('n', footnotes.targets_of(back))
                self.assertEqual(back.get('href'), 'text.html#r')

    def test_note_label_inside_a_span_with_prose_appears_once(self):
        docs = [('text.html','<p>Text <a role="doc-noteref" id="r" href="n.html#f">1</a>.</p>'),
                ('n.html','<p role="doc-endnote" id="f"><span class="endnote">[1] The rest of the note.</span></p>')]
        _, _, dst = self.fix(docs)
        doc = read_docs(dst)[0]['n.html']
        self.assertIn('<span class="endnote"><a href="text.html#r">[1]</a> The rest', doc)

    def test_existing_superscript_number_is_linked_once(self):
        from lxml import etree
        _, docs = self.one_note('<p id="n1"><sup>1</sup> First note. <a href="text.html#r1">Back</a></p>')
        aside, = etree.fromstring(docs['notes.html'].encode()).findall('.//{*}aside')
        self.assertEqual(footnotes.text_of(aside), '1 First note.')
        self.assertEqual(aside.find('.//{*}a/{*}sup').text, '1')


    def test_two_way_links_become_noteref_and_aside(self):
        pairs, notes, dst = self.fix(TWO_WAY)
        self.assertEqual((pairs, notes), (2, 2))
        docs, opf = read_docs(dst)
        self.assertEqual(count(NOTEREF, docs), 2)
        self.assertEqual(count(FOOTNOTE, docs), 2)
        self.assertRegex(opf, r'<package[^>]*version="3.0"')

    def test_reshaped_fb2_notes_still_get_epub3_markup(self):
        for contents, extra in [
                ([('Text', 'text.html'), ('Notes', 'notes.html')], ''),
                ([('Text', 'text.html')], '<h5>Subtitle</h5><p>More.</p>'),
                ([('Text', 'text.html'), ('1', 'notes.html#n1')], '<h5>Subtitle</h5><p>More.</p>')]:
            with self.subTest(contents=contents, extra=extra):
                src, middle, dst = (self.path(n) for n in ('in.epub', 'v2.epub', 'v3.epub'))
                make_epub(src, [
                    ('text.html', '<p>Word<a href="notes.html#n1" title="First note."><sup>[1]</sup></a>.</p>'),
                    ('notes.html', '<h1 id="n1">1</h1><p>First note.</p>' + extra),
                ], contents)
                self.assertEqual(footnotes.fix_file(src, middle, epub_version='2'), (1, 1))
                self.assertEqual(footnotes.fix_file(middle, dst, epub_version='3'), (1, 1))
                docs, _ = read_docs(dst)
                self.assertEqual(count(NOTEREF, docs), 1)
                self.assertEqual(count(FOOTNOTE, docs), 1)
                self.assertIn('First note.', docs['notes.html'])
                if extra:
                    self.assertIn('Subtitle', docs['notes.html'])

    def test_titled_appendix_with_numbered_backlink_stays_a_chapter(self):
        ref = '<p>See <a id="r" href="appendix.html#A" title="Appendix"><sup>1</sup></a>.</p>'
        for opening in ('<h2><a href="text.html#r">1</a> Appendix</h2>',
                        '<p><a href="text.html#r">Contents</a></p><h2>Appendix</h2>',
                        '<p><a href="text.html#r">1</a></p><h1>Appendix</h1>',
                        '<p><a href="text.html#r">1</a></p><h2>Appendix</h2>',
                        '<p><a href="text.html#r">1</a></p><h5>Appendix</h5>',
                        '<p><a href="text.html#r">1<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/></a></p>'
                        '<h2>Appendix</h2>',
                        '<div><a href="text.html#r">1</a></div><h2>Appendix</h2>',
                        '<section><a href="text.html#r">1</a></section><h2>Appendix</h2>',
                        '<blockquote><a href="text.html#r">1</a></blockquote><h2>Appendix</h2>'):
            with self.subTest(opening=opening):
                docs = [('text.html', ref), ('appendix.html', '<div id="A">%s<p>Chapter text.</p></div>' % opening)]
                self.assertEqual(self.fix(docs, [('Appendix', 'appendix.html#A')])[:2], (0, 0))

    def test_second_citation_after_epub2_reshape(self):
        src, middle, dst = (self.path(n) for n in ('in.epub', 'v2.epub', 'v3.epub'))
        make_epub(src, [
            ('text.html', '<p>A<sup><a id="r1" href="notes.html#n1">1</a></sup> and again'
                          '<sup><a id="r2" href="notes.html#n1">1</a></sup>. Other link'
                          '<sup><a id="other" href="notes.html#n1">9</a></sup>.</p>'),
            ('notes.html', '<div id="n1"><p>The note. <a href="text.html#r1">Back</a> '
                           '<a href="text.html#r2">Back</a></p></div>'),
        ])
        self.assertEqual(footnotes.fix_file(src, middle, epub_version='2'), (2, 1))
        self.assertEqual(footnotes.fix_file(middle, dst, epub_version='3'), (2, 1))
        docs, _ = read_docs(dst)
        self.assertEqual(count(NOTEREF, docs), 2)
        self.assertRegex(docs['text.html'], r'<a(?=[^>]*id="r2")(?=[^>]*epub:type="noteref")')
        self.assertNotRegex(docs['text.html'], r'<a(?=[^>]*id="other")(?=[^>]*epub:type="noteref")')
        self.assertNotIn('Back', docs['notes.html'])

    def test_epub3_reference_targets_the_note_instead_of_its_empty_anchor(self):
        from lxml import etree
        for layout, body in [
                ('definition', '<dl><dt><a id="n1"></a></dt><dd><a href="text.html#r1">1</a> One green leaf.</dd></dl>'),
                ('previous beta', '<aside epub:type="footnote" %s><div><a id="n1"></a></div>'
                                  '<div><a href="text.html#r1">1</a> One green leaf.</div></aside>' % EP),
                ('existing id', '<aside id="leaf" epub:type="footnote" %s><a id="n1"></a>'
                                '<a href="text.html#r1">1</a> One green leaf.</aside>' % EP)]:
            with self.subTest(layout=layout):
                src, dst = self.path('in.epub'), self.path('out.epub')
                ref_type = '' if layout == 'definition' else 'epub:type="noteref" ' + EP
                docs = [
                    ('text.html', '<p>The leaf <sup><a id="r1" %s href="notes.html#n1">[1]</a>'
                                  '</sup>. Again <sup><a id="r2" %s href="notes.html#n1">[1]</a>'
                                  '</sup>.</p>' % (ref_type, ref_type)),
                    ('notes.html', body),
                ]
                if layout == 'definition':
                    make_epub(src, docs)
                else:
                    docs.append(('nav.html', '<nav epub:type="toc" %s><ol><li><a href="text.html">Text</a>'
                                             '</li></ol></nav>' % EP))
                    make_epub(src, docs, nav='nav.html')
                self.assertEqual(footnotes.fix_file(src, dst, epub_version='3'), (2, 1))
                docs, _ = read_docs(dst)
                chapter, notes = (etree.fromstring(docs[name].encode()) for name in ('text.html', 'notes.html'))
                aside = notes.find('.//{*}aside')
                expected_id = 'leaf' if layout == 'existing id' else 'n1'
                self.assertEqual(aside.get('id'), expected_id)
                self.assertEqual([a.get('href') for a in chapter.iterfind('.//{*}a')], ['notes.html#' + expected_id] * 2)
                self.assertEqual(len(notes.xpath('//*[@id="n1"]')), 1)
                self.assertIn('One green leaf.', ''.join(aside.itertext()))
                self.assertEqual(footnotes.fix_file(dst, self.path('again.epub'), epub_version='3'), (0, 0))

    def test_epub2_definition_keeps_existing_number_in_description(self):
        for term in ('<dt id="n1"></dt>', '<dt><a id="n1"></a></dt>'):
            with self.subTest(term=term):
                src = self.path('in.epub')
                make_epub(src, [
                    ('text.html', '<p>A<sup><a id="r1" href="notes.html#n1">1</a></sup>.</p>'),
                    ('notes.html', '<dl>' + term + '<dd><a href="text.html#r1">1</a> First note.</dd></dl>'),
                ])
                self.assertEqual(footnotes.fix_file(src, self.path('out.epub'), epub_version='2'), (0, 0))

    def test_epub_output_preference(self):
        for version in ('2', '3'):
            for settings in ({}, {'epub_version': '2'}, {'epub_version': '3'}):
                with self.subTest(version=version, settings=settings):
                    src, dst = self.path('in.epub'), self.path('out.epub')
                    docs = [TWO_WAY[0], ('notes.html', '<h2>1</h2>' + TWO_WAY[1][1])]
                    nav = None
                    if version == '3':
                        nav = 'nav.html'
                        docs.append((nav, '<nav %s epub:type="toc"><ol><li><a href="text.html">Start</a></li></ol></nav>' % EP))
                    make_epub(src, docs, nav=nav)
                    with patch('calibre.ebooks.conversion.config.load_defaults', return_value=settings):
                        self.assertEqual(footnotes.fix_file(src, dst), (2, 2))
                        self.assertEqual(footnotes.fix_file(dst, self.path('again.epub')), (0, 0))
                    out, opf = read_docs(dst)
                    mark = version == '3' or settings.get('epub_version') == '3'
                    self.assertRegex(opf, r'<package[^>]*version="%s[.]0"' % ('3' if mark else '2'))
                    self.assertEqual(count(NOTEREF, out), 2 if mark else 0)
                    self.assertEqual(count(FOOTNOTE, out), 2 if mark else 0)
                    self.assertNotIn('Back', out['notes.html'])
                    self.assertNotIn('<h2', out['notes.html'])
                    self.assertIn('<a href="text.html#r1">1</a>. First note.', out['notes.html'])
                    if not mark:
                        self.assertEqual(count(r'<aside|epub:type=', out), 0)
                    os.remove(dst)

    def test_epub2_definition_list_keeps_its_terms_and_descriptions(self):
        src, dst = self.path('in.epub'), self.path('out.epub')
        make_epub(src, [TWO_WAY[0], ('notes.html',
            '<dl><dt id="n1">1</dt><dd>First note. <a href="text.html#r1">Back</a></dd>'
            '<dt id="n2"><a href="text.html#r2">2</a></dt><dd>Second note.</dd></dl>')])
        self.assertEqual(footnotes.fix_file(src, dst, epub_version='2'), (1, 1))
        out = read_docs(dst)[0]['notes.html']
        self.assertIn('<dt id="n1"><a href="text.html#r1">1</a></dt>', out)
        self.assertRegex(out, r'<dd>First note\.\s*</dd>')
        self.assertIn('<dd>Second note.</dd>', out)
        self.assertNotIn('<aside', out)
        self.assertEqual(footnotes.fix_file(dst, self.path('again.epub'), epub_version='2'), (0, 0))

    def test_epub2_whole_file_link_is_kept_when_reshaping(self):
        src, dst = self.path('in.epub'), self.path('out.epub')
        make_epub(src, [('text.html', '<p>Body<a id="r1" href="n.html"><sup>1</sup></a>.</p>'),
                        ('n.html', '<p>First note. <a href="text.html#r1">Back</a></p>')])
        self.assertEqual(footnotes.fix_file(src, dst, epub_version='2'), (1, 1))
        out, _ = read_docs(dst)
        self.assertIn('href="n.html"', out['text.html'])
        self.assertIn('<a href="text.html#r1">1</a>. First note.', out['n.html'])
        self.assertNotIn('Back', out['n.html'])
        self.assertEqual(footnotes.fix_file(dst, self.path('again.epub'), epub_version='2'), (0, 0))

    def test_epub2_fb2_heading_target_keeps_its_paragraphs_and_id(self):
        src, dst = self.path('in.epub'), self.path('out.epub')
        make_epub(src, [('text.html', '<p>Word<a id="r1" href="n.html#n1" title="First note."><sup>1</sup></a>.</p>'),
                        ('n.html', '<h1 id="n1">1</h1><p>First note.</p><p>Next paragraph.</p>')])
        self.assertEqual(footnotes.fix_file(src, dst, epub_version='2'), (1, 1))
        out = read_docs(dst)[0]['n.html']
        self.assertIn('<div id="n1"><p><a href="text.html#r1">1</a>. First note.</p><p>Next paragraph.</p></div>', out)
        self.assertNotIn('<h1', out)
        self.assertEqual(footnotes.fix_file(dst, self.path('again.epub'), epub_version='2'), (0, 0))

    def test_back_link_is_not_marked_as_a_reference(self):
        # both sides have an id and a short marker, so each link qualifies as the other's reference;
        # only the one read first is the reference
        pairs, notes, dst = self.fix([
            ('text.html', '<p>Body<a id="r1" href="notes.html#b1">[1]</a>.</p>'),
            ('notes.html', '<p><a id="b1" href="text.html#r1">[1]</a> The note.</p>'),
        ])
        self.assertEqual((pairs, notes), (1, 1))
        docs, _ = read_docs(dst)
        self.assertIn('epub:type="noteref"', docs['text.html'])
        self.assertNotIn('aside', docs['text.html'])
        self.assertNotIn('noteref', docs['notes.html'])

    def test_fixed_book_is_not_changed_again(self):
        _, _, dst = self.fix(TWO_WAY)
        again = self.path('again.epub')
        self.assertEqual(footnotes.fix_file(dst, again, log=lambda m: None, epub_version='3'), (0, 0))
        self.assertFalse(os.path.exists(again))

    def test_book_without_notes_is_not_written(self):
        pairs, notes, dst = self.fix([
            ('text.html', '<p>See <a href="more.html#s2">section 2</a>.</p>'),
            ('more.html', '<h2 id="s2">Section 2</h2><p>Text.</p>'),
        ])
        self.assertEqual((pairs, notes), (0, 0))
        self.assertFalse(os.path.exists(dst))

    def test_chapter_title_linking_to_contents_is_not_a_note(self):
        # contents at the end of the book, linked both ways with the chapter heading
        pairs, _, _ = self.fix([
            ('ch1.html', '<h1><a id="t1" href="contents.html#c1">1</a></h1><p>Text.</p>'),
            ('contents.html', '<p id="c1"><a href="ch1.html#t1">1</a></p>'),
        ])
        self.assertEqual(pairs, 0)

    WHOLE_FILE_NOTES = [
        ('chapter3.html', '<h1>Chapter 3</h1><p>Text.<a href="footnote16.html" id="fnt-16"><sup>16</sup></a> More'
                          '<a href="footnote17.html" id="fnt-17"><sup>17</sup></a> text.</p>'),
        ('footnote16.html', '<div class="footnote" id="foot01"><p class="footnote1" id="footnote1">'
                            '<a href="chapter3.html#fnt-16"><sup>16</sup></a>First note.</p></div>'),
        ('footnote17.html', '<div class="footnote" id="foot01"><p class="footnote1" id="footnote1">'
                            '<a href="chapter3.html#fnt-17"><sup>17</sup></a>Second note.</p></div>'),
    ]

    def test_reference_to_a_whole_file_holding_its_note_is_a_note(self):
        # one note per file, the reference links to the file without a fragment
        pairs, notes, dst = self.fix(self.WHOLE_FILE_NOTES)
        self.assertEqual((pairs, notes), (2, 2))
        docs, _ = read_docs(dst)
        self.assertIn('href="footnote16.html#foot01"', docs['chapter3.html'])
        self.assertIn('href="footnote17.html#foot01"', docs['chapter3.html'])
        self.assertEqual(count(NOTEREF, docs), 2)
        self.assertEqual(count(FOOTNOTE, docs), 2)

    def test_whole_file_note_without_an_id_gets_one(self):
        pairs, notes, dst = self.fix([
            ('text.html', '<p>Text.<a href="n1.html" id="r1"><sup>1</sup></a></p>'),
            ('n1.html', '<p><a href="text.html#r1">1</a> The note.</p>'),
        ])
        self.assertEqual((pairs, notes), (1, 1))
        docs, _ = read_docs(dst)
        self.assertIn('href="n1.html#note-r1"', docs['text.html'])
        self.assertRegex(docs['n1.html'], r'<aside id="note-r1" epub:type="footnote">')

    def test_whole_file_link_without_a_link_back_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Text.<a href="ch2.html" id="r1"><sup>2</sup></a></p>'),
            ('ch2.html', '<h1>Chapter 2</h1><p>Text.</p>'),
        ])
        self.assertEqual(pairs, 0)

    def test_whole_file_contents_entry_linked_back_from_a_heading_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('contents.html', '<p><a id="c1" href="ch1.html">1</a></p><p><a id="c2" href="ch2.html">2</a></p>'),
            ('ch1.html', '<h1><a href="contents.html#c1">1</a></h1><p>Text.</p>'),
            ('ch2.html', '<h1><a href="contents.html#c2">2</a></h1><p>Text.</p>'),
        ])
        self.assertEqual(pairs, 0)

    def test_whole_file_note_in_a_definition_list_keeps_its_id(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Text.<a id="r1" href="n1.html"><sup>1</sup></a></p>'),
            ('n1.html', '<dl><dt id="fn1">1.</dt><dd>The note. <a href="text.html#r1">Back</a></dd></dl>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertIn('href="n1.html#fn1"', docs['text.html'])
        self.assertIn('id="fn1"', docs['n1.html'])

    def test_whole_file_with_several_notes_is_left_alone(self):
        for notes in ('<div id="notes"><p><a href="text.html#r1">1</a> First note.</p>'
                      '<p><a href="text.html#r2">2</a> Second note.</p></div>',
                      '<div><a href="text.html#r1">1</a> First note.<br/><a href="text.html#r2">2</a> Second note.</div>'):
            pairs, _, _ = self.fix([
                ('text.html', '<p>Text.<a id="r1" href="notes.html"><sup>1</sup></a> More.'
                              '<a id="r2" href="notes.html"><sup>2</sup></a></p>'),
                ('notes.html', notes),
            ])
            self.assertEqual(pairs, 0, notes)

    def test_whole_file_note_of_several_paragraphs_is_one_note(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Text.<a href="n.html" id="r"><sup>16</sup></a> More text.</p>'),
            ('n.html', '<div class="footnote" id="foot01"><p id="footnote1"><a href="text.html#r"><sup>16</sup></a>'
                       'First paragraph.</p><p>Second paragraph.</p></div>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertIn('href="n.html#foot01"', docs['text.html'])
        self.assertRegex(docs['n.html'], r'<aside[^>]*>(?:(?!</aside>).)*Second paragraph')

    def test_whole_file_link_to_a_chapter_with_a_link_back_inside_is_not_a_note(self):
        chapter = '<h1>Chapter %d</h1><p>Prose.</p><p>As noted <a href="text.html#r%d">earlier</a>, more.</p>'
        for toc in (None, [('Text', 'text.html'), ('Chapter 2', 'ch2.html')]):
            pairs, _, _ = self.fix([
                ('text.html', '<p>See chapter two<a id="r2" href="ch2.html"><sup>2</sup></a> for more.</p>'),
                ('ch2.html', chapter % (2, 2)),
            ], toc)
            self.assertEqual(pairs, 0)
        # a short chapter that opens with a link back is still a chapter when the contents lists it
        pairs, _, _ = self.fix([
            ('text.html', '<p>See chapter two<a id="r2" href="ch2.html"><sup>2</sup></a> for more.</p>'),
            ('ch2.html', '<p><a href="text.html#r2">2</a> Chapter two is short.</p>'),
        ], [('Text', 'text.html'), ('Chapter 2', 'ch2.html')])
        self.assertEqual(pairs, 0)

    def test_whole_file_contents_entries_with_back_links_at_chapter_ends_are_not_notes(self):
        pairs, _, _ = self.fix([
            ('contents.html', '<p>Chapter <a id="c1" href="ch1.html">1</a></p><p>Chapter <a id="c2" href="ch2.html">2</a></p>'),
            ('ch1.html', '<h1>One</h1><p>Text.</p><p><a href="contents.html#c1">Back to contents</a></p>'),
            ('ch2.html', '<h1>Two</h1><p>Text.</p><p><a href="contents.html#c2">Back to contents</a></p>'),
        ])
        self.assertEqual(pairs, 0)

    def test_whole_file_note_must_hold_text_besides_the_link_back(self):
        for note in ('<p>The note explains the term.</p><p><a href="text.html#r">Back</a></p>',
                     '<p><a href="text.html#r">Back to text</a></p><p><a href="text.html#r">1</a> The note.</p>',
                     '<a href="text.html#r">Back to text</a><aside epub:type="footnote" %s><p>'
                     '<a href="text.html#r">1</a> The note.</p></aside>' % EP):
            pairs, _, _ = self.fix([
                ('text.html', '<p>Text.<a id="r" href="n.html"><sup>1</sup></a></p>'),
                ('n.html', note),
            ])
            self.assertEqual(pairs, 0, note)

    def test_typed_whole_file_reference_is_pointed_at_its_note(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Text.<a id="r" epub:type="noteref" %s href="n.html"><sup>1</sup></a></p>' % EP),
            ('n.html', '<aside epub:type="footnote" id="fn" %s><p><a href="text.html#r">1</a> The note.</p></aside>' % EP),
        ])
        self.assertEqual(pairs, 1)
        self.assertIn('href="n.html#fn"', read_docs(dst)[0]['text.html'])

    def test_whole_file_link_with_an_empty_fragment_is_rewritten_once(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Text.<a id="r1" href="n1.html#"><sup>1</sup></a></p>'),
            ('n1.html', '<p id="fn1"><a href="text.html#r1">1</a> The note.</p>'),
        ])
        self.assertEqual(pairs, 1)
        self.assertIn('href="n1.html#fn1"', read_docs(dst)[0]['text.html'])

    def test_note_file_also_reached_with_a_fragment_follows_the_usual_rules(self):
        for note in ('<p id="note"><a href="text.html#r1">1</a> <a id="back2" href="text.html#r2">1</a> The note.</p>',
                     '<div id="note"><p><a href="text.html#r1">1</a> <a href="text.html#r2">1</a> First.</p><p>Second.</p></div>'):
            pairs, notes, dst = self.fix([
                ('text.html', '<p>Text.<a id="r1" href="n.html#note"><sup>1</sup></a> More.'
                              '<a id="r2" href="n.html"><sup>1</sup></a></p>'),
                ('n.html', note),
            ])
            self.assertEqual((pairs, notes), (1, 1), note)
            self.assertIn('href="n.html"', read_docs(dst)[0]['text.html'])

    def test_whole_file_contents_reaching_chapters_through_a_wrapper_id_is_not_a_note(self):
        chapter = '<div id="ch%d"><p><a href="contents.html#c%d">%d</a>. The Title</p><p>Prose.</p></div>'
        pairs, _, _ = self.fix([
            ('contents.html', '<p>Chapter <a id="c1" href="ch1.html">1</a></p><p>Chapter <a id="c2" href="ch2.html">2</a></p>'),
            ('ch1.html', chapter % (1, 1, 1)),
            ('ch2.html', chapter % (2, 2, 2)),
        ], [('One', 'ch1.html#ch1'), ('Two', 'ch2.html#ch2')])
        self.assertEqual(pairs, 0)

    def test_whole_file_note_spread_over_the_body_is_left_alone(self):
        # without one element around the note there is nothing to turn into the pop-up as a whole
        pairs, _, _ = self.fix([
            ('text.html', '<p>Text.<a id="r" href="n.html"><sup>2</sup></a></p>'),
            ('n.html', '<p><a href="text.html#r">2</a> First paragraph.</p><p>Second paragraph.</p>'),
        ])
        self.assertEqual(pairs, 0)

    def test_whole_file_chapter_whose_title_the_contents_reaches_is_not_a_note(self):
        chapter = '<div><p id="t%d"><a href="contents.html#c%d">%d</a>. The Title</p><p>Prose.</p></div>'
        pairs, _, _ = self.fix([
            ('contents.html', '<p>Chapter <a id="c1" href="ch1.html">1</a></p><p>Chapter <a id="c2" href="ch2.html">2</a></p>'),
            ('ch1.html', chapter % (1, 1, 1)),
            ('ch2.html', chapter % (2, 2, 2)),
        ], [('One', 'ch1.html#t1'), ('Two', 'ch2.html#t2')])
        self.assertEqual(pairs, 0)
        # before the EPUB 3 upgrade, which adds navigation links, only the contents tells the chapters apart
        container = footnotes.open_book(self.path('in.epub'), self.tmp.name)
        self.assertEqual(footnotes.survey(container)['pairs'], 0)

    def test_whole_file_note_with_text_beside_its_element_is_left_alone(self):
        for note in ('<p><a href="text.html#r">2</a> First paragraph.</p>Second paragraph.',
                     'Lead text.<p><a href="text.html#r">2</a> First paragraph.</p>',
                     '<p><a href="text.html#r">2</a> First paragraph.</p><!--break-->Second paragraph.'):
            pairs, _, _ = self.fix([
                ('text.html', '<p>Text.<a id="r" href="n.html"><sup>2</sup></a></p>'),
                ('n.html', note),
            ])
            self.assertEqual(pairs, 0, note)

    def test_whole_file_holding_a_local_note_follows_the_usual_rules(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Text.<a id="r" href="n.html"><sup>1</sup></a> More text.</p>'),
            ('n.html', '<section><p><a href="text.html#r">1</a> Section text with a local note'
                       '<a id="lr" href="#fn"><sup>2</sup></a> here.</p><p id="fn"><a href="#lr">2</a> Local note text.</p></section>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertIn('href="n.html"', docs['text.html'])
        self.assertRegex(docs['n.html'], r'<aside id="fn" epub:type="footnote">')

    def test_whole_file_chapter_or_contents_wrapper_is_not_a_note(self):
        for target in ('<section %s epub:type="chapter"><h1>1</h1><p>Chapter text.</p>'
                       '<p><a href="text.html#r">Back to contents</a></p></section>' % EP,
                       '<div><nav><ol><li><a href="text.html#r">1</a> Chapter one</li></ol></nav></div>'):
            pairs, _, _ = self.fix([
                ('text.html', '<p>Chapter <a id="r" href="n.html">1</a></p>'),
                ('n.html', target),
            ])
            self.assertEqual(pairs, 0, target)

    def test_declared_note_inside_a_whole_file_wrapper_is_the_note(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Text.<a id="r1" href="n1.html"><sup>1</sup></a> More text here.</p>'),
            ('n1.html', '<div class="notes"><div epub:type="footnote" id="fn1" %s><p><a href="text.html#r1">1</a> The note.</p>'
                        '</div></div>' % EP),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertIn('href="n1.html#fn1"', docs['text.html'])
        self.assertEqual(docs['n1.html'].count('<aside'), 1)

    def test_whole_file_with_several_notes_under_one_label_is_left_alone(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Text.<a id="r1" href="notes.html"><sup>*</sup></a> More.<a id="r2" href="notes.html"><sup>*</sup></a></p>'),
            ('notes.html', '<div><p><a href="text.html#r1">*</a> First note.</p><p><a href="text.html#r2">*</a> Second note.</p></div>'),
        ])
        self.assertEqual(pairs, 0)
        pairs, _, _ = self.fix([
            ('ch1.html', '<p>One.<a id="r1" href="notes.html"><sup>1</sup></a></p>'),
            ('ch2.html', '<p>Two.<a id="r1" href="notes.html"><sup>1</sup></a></p>'),
            ('notes.html', '<div><p><a href="ch1.html#r1">1</a> Chapter one note.</p><p><a href="ch2.html#r1">1</a> Chapter two note.</p></div>'),
        ])
        self.assertEqual(pairs, 0)

    def test_whole_file_notes_listed_in_a_contents_built_from_links(self):
        # calibre builds a contents from the links when a book has none: "16" for footnote16.html is that copy
        pairs, notes, _ = self.fix(self.WHOLE_FILE_NOTES, [('Chapter 3', 'chapter3.html'), ('16', 'footnote16.html'),
                                                           ('17', 'footnote17.html')])
        self.assertEqual((pairs, notes), (2, 2))

    def test_whole_file_note_in_a_definition_list_labelled_by_its_link_back(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Text.<a id="r1" href="n1.html"><sup>1</sup></a></p>'),
            ('n1.html', '<dl><dt><a href="text.html#r1">1</a></dt><dd>The note.</dd></dl>'),
        ])
        self.assertEqual(pairs, 1)
        self.assertIn('href="n1.html#note-r1"', read_docs(dst)[0]['text.html'])

    def test_whole_file_number_and_back_link_alone_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Text.<a id="r" href="n.html"><sup>16</sup></a></p>'),
            ('n.html', '<p>16 <a href="text.html#r">Back</a></p>'),
        ])
        self.assertEqual(pairs, 0)

    def test_two_references_with_one_label_share_a_minted_id(self):
        pairs, notes, dst = self.fix([
            ('text.html', '<p>Text.<a id="r1" href="n.html"><sup>1</sup></a> Again.<a id="r2" href="n.html"><sup>1</sup></a></p>'),
            ('n.html', '<p><a href="text.html#r1">1</a> <a href="text.html#r2">1</a> The note.</p>'),
        ])
        self.assertEqual((pairs, notes), (2, 1))
        self.assertEqual(read_docs(dst)[0]['text.html'].count('href="n.html#note-r1"'), 2)

    def test_label_the_note_repeats_in_its_link_back_is_a_reference(self):
        text = '<p>Words before<a id="r" href="notes.html#n">%s</a> and after.</p><p>More<a id="q" href="notes.html#m">[zz]</a> prose.</p>'
        other = '<p id="m"><a href="text.html#q">[zz]</a> Another note.</p>'
        for label in ('[aa]', '[xci]', '{268}', '{a}', '(\u20201)', '(\u2020)', '[*1]', '[A]', '68.1', '[12a]'):
            with self.subTest(label=label):
                # "[12a]" is not among the spellings: like "[C99]" it stays a link
                want = 1 if label == '[12a]' else 2
                notes = '<p id="n"><a href="text.html#r">%s</a> The note text.</p>' % label + other
                pairs, _, dst = self.fix([('text.html', text % label), ('notes.html', notes)])
                self.assertEqual(pairs, want)
                out = read_docs(dst)[0]
                self.assertEqual(len(re.findall(r'<a id="r"[^>]*epub:type="noteref"', out['text.html'])), want - 1)
                self.assertEqual(out['notes.html'].count(label), 1)  # the label is not printed a second time
                self.assertIn('The note text.', ''.join(self.aside_texts(out['notes.html'])) if want == 2 else out['notes.html'])
        # Project Gutenberg's shape: the note in a wrapper, an empty anchor before the label
        notes = ('<div class="footnote"><p><a id="n"></a><a href="text.html#r"><span class="label">[aa]</span></a> The note text.</p>'
                 '</div><div class="footnote"><p><a id="m"></a><a href="text.html#q"><span class="label">[zz]</span></a> Another.</p></div>')
        pairs, _, dst = self.fix([('text.html', text % '[aa]'), ('notes.html', notes)])
        self.assertEqual(pairs, 2)

    def test_label_the_note_repeats_stays_a_link_when_the_note_would_hold_only_labels(self):
        # Byron's Works (Project Gutenberg 21811), note [hv]: the label and a page number, then the note's verse
        # and a paragraph opening with a label of its own, which keeps both out of the note
        text = '<p>Words before<a id="r" href="notes.html#n">[hv]</a> and after.</p>'
        note = ('<div class="footnote"><p><a id="n"></a><a href="text.html#r">[hv]</a> <a id="Note_268"></a>{268} </p>'
                '<div class="poem"><p>I breathe but in the hope.</p></div>%s</div>')
        for name, last, want in [('a paragraph with a label of its own ends the wrapper', '<p>[*] [The alteration was sent later.]</p>', 0),
                                 ('a plain paragraph ends the wrapper', '<p>The alteration was sent later.</p>', 1)]:
            with self.subTest(name):
                pairs, out, again = self.run_twice([('text.html', text), ('notes.html', note % last)])
                self.assertEqual(pairs, want)
                self.assertIn(again, (None, (0, 0)))
                self.assertEqual([t.replace(' ', '') for t in self.aside_texts(out['notes.html'])],
                                 ['[hv]{268}Ibreatheinthehope.Thealterationwassentlater.'.replace('breathe', 'breathebut')] * want)
                self.assertEqual('noteref' in out['text.html'], bool(want))

    def test_label_the_note_does_not_repeat_stays_a_link(self):
        text = '<p>Words before<a id="r" href="notes.html#n">[aa]</a> and after.</p>'
        for name, chapter, note in [
                ('another label in the note', text, '<p id="n"><a href="text.html#r">[ab]</a> The note text.</p>'),
                ('no link back', text, '<p id="n">[aa] The note text.</p>'),
                ('the label links elsewhere', text, '<p id="n"><a href="text.html#x">[aa]</a> The note text.</p>'),
                ('the link back does not open the note', text, '<p id="n">The note text. <a href="text.html#r">[aa]</a></p>'),
                ('a reference opening its paragraph', '<p><a id="r" href="notes.html#n">[aa]</a> Words after.</p>',
                 '<p id="n"><a href="text.html#r">[aa]</a> The note text.</p>'),
                ('a row of links', '<p><a id="r" href="notes.html#n">[aa]</a> <a href="notes.html#m">[ab]</a></p>',
                 '<p id="n"><a href="text.html#r">[aa]</a> The note text.</p><p id="m">Other.</p>'),
                ('a word', text.replace('[aa]', 'see'), '<p id="n"><a href="text.html#r">see</a> The note text.</p>'),
                ('a section number', text.replace('[aa]', '(I.)'), '<p id="n"><a href="text.html#r">(I.)</a> The section text.</p>'),
                ('four letters', text.replace('[aa]', '[abcd]'), '<p id="n"><a href="text.html#r">[abcd]</a> The note text.</p>')]:
            with self.subTest(name):
                pairs, _, _ = self.fix([('text.html', chapter + '<p id="x">End.</p>'), ('notes.html', note)])
                self.assertEqual(pairs, 0)

    def test_mark_closing_a_link_around_a_word_is_a_reference(self):
        note = '<div class="footnote"><p><a id="n" href="text.html#r">[BACK]</a> The note text.</p></div>'
        for name, link, want in [
                ('a word and a star', 'Josephus;<span class="fnmark">*</span>', 1),
                ('a word with an apostrophe', 'Moses\u2019<span>\u2020</span>', 1),
                # a number can be part of the word (CO<sub>2</sub>, Fig.<span>1</span>): an ordinary link
                ('a word and a number', 'law.<sup>3</sup>', 0), ('a formula', 'CO<sub>2</sub>', 0),
                # the mark has no element of its own, more than one word, or text after the mark: an ordinary link
                ('no element around the mark', 'Josephus;*', 0),
                ('two words', 'et seq.<span>*</span>', 0),
                ('text after the mark', 'Josephus<span>*</span>;', 0),
                ('a long element instead of a mark', 'Josephus <span>the historian</span>', 0)]:
            with self.subTest(name):
                text = '<p>The word was coined by <a id="r" href="notes.html#n">%s</a> and used later.</p>' % link
                pairs, _, dst = self.fix([('text.html', text), ('notes.html', note)])
                self.assertEqual(pairs, want)
                if want:
                    out = read_docs(dst)[0]
                    self.assertRegex(out['text.html'], r'<a id="r"[^>]*epub:type="noteref"')
                    self.assertEqual(self.aside_texts(out['notes.html']), ['[BACK] The note text.'])
        # the note must open with a link back to this very reference
        for name, notes in [('no link back', '<div class="footnote"><p id="n">The note text.</p></div>'),
                            ('the link back comes last', '<div class="footnote"><p id="n">The note text. '
                                                         '<a href="text.html#r">[BACK]</a></p></div>'),
                            ('a link to another place', '<div class="footnote"><p><a id="n" href="text.html#x">[BACK]</a> The note '
                                                        'text.</p></div>')]:
            with self.subTest(name):
                text = ('<p>The word was coined by <a id="r" href="notes.html#n">Josephus;<span>*</span></a> and used '
                        '<span id="x">later</span>.</p>')
                pairs, _, _ = self.fix([('text.html', text), ('notes.html', notes)])
                self.assertEqual(pairs, 0)

    def test_note_split_into_an_anchor_a_label_and_a_text_block(self):
        # Project Gutenberg's converter wraps each loose anchor and link of an older HTML book in a <div>
        verse = '<div class="w">Gheraert, shertoghen oem,</div>'
        ref = '<div class="w"><a id="r%d"/></div><div class="w"><a href="notes.html#n%d"><sup>[%d]</sup></a></div>'
        note = '<div class="w"><a id="n%d"/></div><div class="w"><a href="text.html#r%d">[%d]</a></div><div class="note"><p>%s</p></div>'
        text = verse + ref % (1, 1, 1) + '<div class="w"><br/></div>' + verse + ref % (2, 2, 2) + verse
        notes = '<h2>Notes</h2>' + note % (1, 1, 1, 'oom') + note % (2, 2, 2, 'See the end of the play.')
        from lxml import etree
        pairs, count, dst = self.fix([('text.html', text), ('notes.html', notes)])
        self.assertEqual((pairs, count), (2, 2))
        out = read_docs(dst)[0]
        self.assertEqual(self.aside_texts(out['notes.html']), ['[1]oom', '[2]See the end of the play.'])
        self.assertEqual(out['text.html'].count('epub:type="noteref"'), 2)
        # each reference opens its whole note, and the note still leads back to the anchor before the reference
        asides = etree.fromstring(out['notes.html'].encode()).findall('.//{*}aside')
        self.assertEqual([x.get('id') for x in asides], ['n1', 'n2'])
        self.assertIn('href="text.html#r1"', out['notes.html'])
        # an EPUB 2 book that takes no markup is left as it is
        src, dst2 = self.path('split-in.epub'), self.path('split-2.epub')
        make_epub(src, [('text.html', text), ('notes.html', notes)])
        self.assertEqual(footnotes.fix_file(src, dst2, log=lambda m: None, epub_version='2'), (0, 0))
        for name, changed, want in [
                # without a note-styled text block, or with words beside the label, these are separate blocks
                ('text block without a note class', notes.replace('class="note"', 'class="w"'), 0),
                ('words beside the label', notes.replace('[1]</a></div>', '[1]</a> see</div>'), 1),
                ('text block opening with a link', notes.replace('<p>oom', '<p><a href="text.html#r2">oom</a>'), 1)]:
            with self.subTest(name):
                pairs, _, dst = self.fix([('text.html', text), ('notes.html', changed)])
                self.assertEqual(pairs, want)
                if pairs:
                    self.assertEqual(self.aside_texts(read_docs(dst)[0]['notes.html']), ['[2]See the end of the play.'])

    def run_twice(self, docs, toc=None, version='3'):
        """(pairs, output documents or the input's when nothing was written, result of a second run)."""
        self.calls = getattr(self, 'calls', 0) + 1
        src, dst, again = (self.path('%s-%d.epub' % (x, self.calls)) for x in ('twice-in', 'twice-out', 'twice-again'))
        make_epub(src, docs, toc)
        pairs, _ = footnotes.fix_file(src, dst, log=lambda m: None, epub_version=version)
        if not os.path.exists(dst):
            return pairs, read_docs(src)[0], None
        return pairs, read_docs(dst)[0], footnotes.fix_file(dst, again, log=lambda m: None, epub_version=version)

    def words_kept(self, docs, out):
        plain = lambda markup: re.findall(r'\w+', re.sub(r'<[^>]+>', ' ', markup))
        for name, body in docs:
            self.assertEqual(collections.Counter(plain(body)) - collections.Counter(plain(XHTML % '') + plain(out[name])),
                             collections.Counter(), name)

    def test_newly_recognised_notes_keep_a_linked_locator(self):
        tail = ' The stream ran dry. Compare <a href="chapter.html#r">%s</a>.'
        for locator in ('p. 47', 'Chapter 3', '“To be.”'):
            for name, chapter, notes in [
                    ('label the note repeats', '<p>See <a id="r" href="notes.html#n">[aa]</a> for details.</p>',
                     '<p id="n"><a href="chapter.html#r">[aa]</a>%s</p>'),
                    ('word and mark', '<p>See <a id="r" href="notes.html#n">Josephus;<span>*</span></a> for details.</p>',
                     '<div class="footnote"><p id="n"><a href="chapter.html#r">[BACK]</a>%s</p></div>'),
                    ('heading reference', '<h2>See <a id="r" href="notes.html#n">[1]</a> for details.</h2>',
                     '<div class="footnote"><p id="n"><a href="chapter.html#r">[1]</a>%s</p></div>'),
                    ('split note', '<p>See <a id="r" href="notes.html#n"><sup>[1]</sup></a> for details.</p>',
                     '<div><a id="n"></a></div><div><a href="chapter.html#r">[1]</a></div><div class="note"><p>%s</p></div>')]:
                for version in ('3', '2'):
                    with self.subTest(name=name, locator=locator, version=version):
                        docs = [('chapter.html', chapter), ('notes.html', notes % (tail % locator))]
                        pairs, out, again = self.run_twice(docs, version=version)
                        self.words_kept(docs, out)
                        self.assertIn(again, (None, (0, 0)))
                        if version == '3':
                            self.assertEqual(pairs, 1)

    def test_page_break_before_a_reference_is_not_its_anchor(self):
        # the label of a three-block note returns to the anchor in the block before its reference; a page break
        # there is a place in the book, and a label leading to it does not make the pair
        ref = '<div><a id="%s"%s></a></div><div><a id="r" href="notes.html#n"><sup>1</sup></a></div><p>Body text of the chapter.</p>'
        note = '<div><a id="n"></a></div><div><a href="chapter.html#%s">[1]</a></div><div class="note"><p>The treaty.</p></div>'
        for name, anchor, attrs, want in [('an anchor', 'a1', '', 1), ('a page break', 'page47', ' role="doc-pagebreak" aria-label="47"', 0),
                                          ('a typed page break', 'page47', ' %s epub:type="pagebreak"' % EP, 0)]:
            with self.subTest(name):
                docs = [('chapter.html', ref % (anchor, attrs)), ('notes.html', note % anchor)]
                pairs, out, again = self.run_twice(docs)
                self.assertEqual(pairs, want)
                self.assertIn(again, (None, (0, 0)))
                self.words_kept(docs, out)

    def test_labels_of_other_things_are_not_references(self):
        text = '<p>See <a id="r" %s href="notes.html#n">%s</a> for details.</p>'
        for name, attrs, label, note in [
                ('a citation the book types', 'role="doc-biblioref"', '[A]',
                 '<p id="n" role="doc-biblioentry"><a href="chapter.html#r">[A]</a> Jane Austen, Emma.</p>'),
                ('a bibliography entry', '', '[A]', '<section role="doc-bibliography"><p id="n"><a href="chapter.html#r">[A]</a> '
                                                   'Jane Austen, Emma.</p></section>'),
                ('a glossary term', 'role="doc-glossref"', '{1}', '<p id="n"><a href="chapter.html#r">{1}</a> A definition.</p>'),
                ('another decimal', '', '68.1', '<p id="n"><a href="chapter.html#r">6.81</a> E = mc².</p>'),
                ('a formula', '', '68.1', '<p id="n" role="math"><a href="chapter.html#r">68.1</a> E = mc².</p>'),
                ('a formula in a span of its paragraph', '', '2.1',
                 '<p><span role="math" id="n"><a href="chapter.html#r">2.1</a> E = mc²</span></p>'),
                ('a bibliography entry in a span of its paragraph', '', '[A]',
                 '<p><span role="doc-biblioentry" id="n"><a href="chapter.html#r">[A]</a> Jane Austen, Emma.</span></p>'),
                ('an index locator', '%s epub:type="index-locator"' % EP, '2.1', '<p id="n"><a href="chapter.html#r">2.1</a> A section.</p>'),
                ('a word and a number', '', 'Fig.<span>1</span>',
                 '<div id="n" role="figure"><a href="chapter.html#r">Return</a><p>Figure 1. A diagram.</p></div>'),
                ('a word and a mark to a place nothing names a note', '', 'Josephus;<span>*</span>',
                 '<p id="n"><a href="chapter.html#r">[BACK]</a> A paragraph of the appendix.</p>')]:
            with self.subTest(name):
                pairs, out, _ = self.run_twice([('chapter.html', text % (attrs, label)), ('notes.html', note)])
                self.assertEqual(pairs, 0)

    def test_split_note_boundaries_and_size(self):
        ref = '<p>See <a id="r" href="notes.html#n"><sup>[1]</sup></a> for details.</p>'
        split = '<div><a id="n"></a></div><div><a href="chapter.html#r">[1]</a></div><div class="note"%s><p>%s</p>%s</div>'
        for name, attrs, body, extra, toc, want in [
                ('a long note', '', 'Word ' * 700, '', None, 1),  # (its text is counted once against the limit)
                ('text block the contents lists', ' id="c"', 'The first sentence.', '', [('Start', 'chapter.html'), ('Title', 'notes.html#c')], 0),
                ('a second note inside the text block', '', 'The note itself.', '<p role="doc-footnote" id="m">[2] Additional note.</p>', None, 0)]:
            with self.subTest(name):
                docs = [('chapter.html', ref + '<p>Also <a role="doc-noteref" href="notes.html#m">[2]</a>.</p>' * bool(extra)),
                        ('notes.html', split % (attrs, body, extra))]
                pairs, out, again = self.run_twice(docs, toc)
                self.words_kept(docs, out)
                self.assertEqual(bool(re.search(r'<a id="r"[^>]*noteref', out['chapter.html'])), bool(want))
                self.assertIn(again, (None, (0, 0)))
        # inside a footnote wrapper that holds more, the three blocks are left: the next run would read it differently
        docs = [('chapter.html', ref), ('notes.html', '<div class="footnote">%s<p>Some more text.</p></div>' % (split % ('', 'The note.', '')))]
        pairs, out, again = self.run_twice(docs)
        self.assertIn(again, (None, (0, 0)))

    def test_split_note_leaves_main_text_in_its_text_block(self):
        ref = '<p>See <a id="r" href="notes.html#n"><sup>[1]</sup></a> for details.</p>'
        split = '<div><a id="n"></a></div><div><a href="chapter.html#r">[1]</a></div><div class="note"%s><p>The note itself.</p>%s</div>'
        for name, attrs, inside in [
                ('a paragraph typed as a chapter', '', '<p role="doc-chapter">An unrelated chapter.</p>'),
                ('a chapter section', '', '<section role="doc-chapter"><p>The chapter begins here.</p></section>'),
                ('a bodymatter section', '', '<section %s epub:type="bodymatter"><p>The new section.</p></section>' % EP),
                ('a main landmark', '', '<div role="main"><p>The novel continues.</p></div>'),
                ('a main element', '', '<main><p>The novel continues.</p></main>'),
                ('the text block is the main landmark', ' role="main"', ''),
                ('the text block is bodymatter', ' %s epub:type="bodymatter"' % EP, '')]:
            with self.subTest(name):
                docs = [('chapter.html', ref), ('notes.html', split % (attrs, inside))]
                pairs, out, again = self.run_twice(docs)
                self.assertEqual((pairs, again), (0, None))
                self.assertNotIn('<aside', out['notes.html'])

    def test_split_note_is_read_the_same_on_a_second_run(self):
        tail = 'The note itself. Compare <a href="chapter.html#r">p. 47</a>.'
        for name, chapter, notes in [
                # the heading is folded into the note and its id kept in an anchor next to the label
                ('a number heading before the note', '<p>See <a id="r" href="notes.html#n"><sup>[1]</sup></a> for details.</p>',
                 '<h3 id="h">1</h3><div><a id="n"></a></div><div><a href="chapter.html#r">[1]</a></div>'
                 '<div class="note"><p>%s</p></div>' % tail),
                # the reference is split like the note, and prints its number another way
                ('a reference with its anchor in the block before', '<div><a id="r"></a></div><div><a href="notes.html#n">'
                 '<sup>\u00b9</sup></a></div><p>Body text of the chapter.</p>',
                 '<div><a id="n"></a></div><div><a href="chapter.html#r">[1]</a></div><div class="note"><p>%s</p></div>' % tail)]:
            with self.subTest(name):
                docs = [('chapter.html', chapter), ('notes.html', notes)]
                pairs, out, again = self.run_twice(docs)
                self.assertEqual((pairs, again), (1, (0, 0)))
                self.assertIn('p. 47', out['notes.html'])
                self.assertEqual(out['notes.html'].count('[1]'), 1)

    def test_notes_that_counted_before_lose_their_back_link_as_before(self):
        back = ' The note text is here. <a href="text.html#r">%s</a>'
        for name, text, notes in [
                ('a superscript label the note repeats', '<p>Words<sup><a id="r" href="notes.html#n">[A]</a></sup> here.</p>',
                 '<p class="footnote" id="n"><a href="text.html#r">[A]</a>%s</p>' % (back % 'Back')),
                ('a typed reference with a label the note repeats', '<p>Words<a role="doc-noteref" id="r" href="notes.html#n">2.1</a> here.</p>',
                 '<p id="n"><a href="text.html#r">2.1</a>%s</p>' % (back % 'Return')),
                ('a heading reference to a note the book declares', '<h2>Chapter title <a id="r" href="notes.html#n">[1]</a></h2><p>Body text.</p>',
                 '<div class="footnote"><p role="doc-footnote" id="n"><a href="text.html#r">[1]</a>%s</p></div>' % (back % 'Back'))]:
            with self.subTest(name):
                pairs, out, again = self.run_twice([('text.html', text), ('notes.html', notes)])
                self.assertEqual((pairs, again), (1, (0, 0)))
                self.assertRegex(self.aside_texts(out['notes.html'])[0], r'The note text is here\.$')

    def test_heading_with_the_notes_label_is_folded_and_the_wrapper_joined_in_one_run(self):
        for label in ('[aa]', '[A]', '68.1', '{1}', '[*1]'):
            with self.subTest(label=label):
                docs = [('chapter.html', '<p>See <a id="r" href="notes.html#n">%s</a> for details.</p>' % label),
                        ('notes.html', '<div class="footnote"><h3>%s</h3><p id="n"><a href="chapter.html#r">%s</a> Note content.</p>'
                                       '<p>Some more text.</p></div>' % (label, label))]
                pairs, out, again = self.run_twice(docs)
                self.assertEqual((pairs, again), (1, (0, 0)))
                self.assertIn('Some more text.', self.aside_texts(out['notes.html'])[0])

    def test_reference_to_a_note_opened_by_back_opens_the_whole_note(self):
        docs = [('text.html', '<p>Coined by <a id="r" href="notes.html#n">Josephus;<span>*</span></a> and used later.</p>'),
                ('notes.html', '<div class="footnote"><p><a id="n" href="text.html#r">[BACK]</a> The note text.</p></div>')]
        pairs, out, again = self.run_twice(docs)
        self.assertRegex(out['text.html'], r'href="notes.html#n-whole-note"')
        self.assertEqual(again, (0, 0))

    def test_reference_in_a_heading_to_a_note_in_a_footnote_wrapper(self):
        note = '<p><a id="n"></a><a href="text.html#r">[1]</a> The note text.</p>'
        for name, heading, notes, want in [
                ('wrapper names the note', '<h3>A title<a id="r" href="notes.html#n">[1]</a></h3>', '<div class="footnote">%s</div>' % note, 1),
                ('two-letter label', '<h3>A title<a id="r" href="notes.html#n">[lt]</a></h3>',
                 '<div class="footnote">%s</div>' % note.replace('[1]', '[lt]'), 1),
                ('notes at the end of a chapter the book types', '<h3>A title<a id="r" href="notes.html#n">[1]</a></h3>',
                 '<section role="doc-chapter"><p>The chapter.</p><div class="footnote">%s</div></section>' % note, 1),
                # nothing names the note: a title linking to its contents entry looks the same
                ('plain wrapper', '<h3>A title<a id="r" href="notes.html#n">[1]</a></h3>', '<div>%s</div>' % note, 0),
                ('no wrapper', '<h3>A title<a id="r" href="notes.html#n">[1]</a></h3>', note, 0),
                ('the link opens the heading', '<h3><a id="r" href="notes.html#n">[1]</a> A title</h3>',
                 '<div class="footnote">%s</div>' % note, 0),
                ('a citation the book types', '<h3>A title<a role="doc-biblioref" id="r" href="notes.html#n">[1]</a></h3>',
                 '<div class="note"><p role="doc-biblioentry" id="n"><a href="text.html#r">[1]</a> Jane Austen, Emma.</p></div>', 0)]:
            with self.subTest(name):
                pairs, _, _ = self.fix([('text.html', heading + '<p>Body text of the chapter.</p>'), ('notes.html', notes)])
                self.assertEqual(pairs, want)

    def test_name_anchors_of_old_html_are_link_targets(self):
        # Word "Save as Web Page", LibreOffice and old Project Gutenberg HTML mark targets with <a name>
        pairs, notes, dst = self.fix([
            ('text.html', '<p>Text<a href="#_ftn1" name="_ftnref1"><span>[1]</span></a> and more'
                          '<a name="FNanchor_2"></a><a href="#Footnote_2"><span>[2]</span></a>.</p>'
                          '<div id="ftn1"><p><a href="#_ftnref1" name="_ftn1">[1]</a> First note.</p></div>'
                          '<p><a name="Footnote_2"></a><a href="#FNanchor_2">[2]</a> Second note.</p>'),
        ])
        self.assertEqual((pairs, notes), (2, 2))

    def test_bracketed_contents_numbers_after_titles_protect_the_poems(self):
        for poem, label in itertools.product(
                ('<div class="poem" id="t%d"><h2>%d</h2><p>Verse.</p><p><a href="contents.html#c%d">Contents</a></p></div>',
                 '<div class="poem" id="t%d"><p class="title">Poem %d</p><p>Verse.</p><p><a href="contents.html#c%d">Contents</a></p></div>',
                 '<div class="poem" id="t%d"><p class="title">Poem %d</p><p>Verse. <sup><a href="contents.html#c%d">\u2191</a></sup></p></div>'),
                ('[%d]', '(%d)')):
            pairs, _, _ = self.fix([
                ('contents.html', ''.join('<p>Poem %d <a id="c%d" href="ch%d.html#t%d">%s</a></p>' % (i, i, i, i, label % i)
                                          for i in (1, 2))),
                ('ch1.html', poem % (1, 1, 1)), ('ch2.html', poem % (2, 2, 2)),
            ], [('Contents', 'contents.html'), (label % 1, 'ch1.html#t1'), (label % 2, 'ch2.html#t2')])
            self.assertEqual(pairs, 0, poem + label)

    def test_typed_reference_to_an_untyped_block_is_left_alone(self):
        for target in ('<section id="ch2"><h2>Two</h2><p>Text.</p></section>', '<p id="ch2">Contents entry.</p>',
                       '<p><a name="ch2"/></p><p>The note.</p>'):
            pairs, _, _ = self.fix([
                ('text.html', '<p>See<a epub:type="noteref" %s href="ch2.html#ch2">2</a> for more.</p>' % EP),
                ('ch2.html', target),
            ])
            self.assertEqual(pairs, 0, target)

    def test_definition_list_note_with_a_footnote_role_is_converted_once(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Text<a id="r" href="#n"><sup>1</sup></a>.</p>'
                          '<dl><dt><a href="#r">1</a></dt><dd id="n" role="doc-footnote">The note.</dd></dl>'),
        ])
        self.assertEqual(pairs, 1)

    def test_id_wins_over_an_earlier_name_of_the_same_value(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Text<a id="r1" href="#n">[1]</a> here.</p><p><a name="n"></a>Other.</p>'
                          '<p id="n"><a href="#r1">[1]</a> The note.</p>'),
        ])
        self.assertEqual(pairs, 1)

    def test_typed_one_way_note_opening_with_its_number_keeps_one_number(self):
        for label in ('<sup>1</sup>', '<span>1</span>', '<b>1.</b>'):
            pairs, _, dst = self.fix([
                ('text.html', '<p>Text<a href="#fn1" id="fnref1" epub:type="noteref" %s><sup>1</sup></a>.</p>'
                              '<aside epub:type="footnote" id="fn1" %s><p>%s The note.</p></aside>' % (EP, EP, label)),
            ])
            self.assertEqual(pairs, 1, label)
            out = read_docs(dst)[0]['text.html']
            self.assertEqual(len(re.findall(r'>1\.?<', out)), 2, out)  # the reference and the note's one number

    def test_typed_reference_without_a_marker_is_left_alone(self):
        for ref in ('<img src="one.png" alt="1"/>', 'see note'):
            pairs, _, _ = self.fix([
                ('text.html', '<p>Text<a href="#fn1" id="r" role="doc-noteref">%s</a>.</p>'
                              '<aside role="doc-footnote" id="fn1"><p>The note.</p></aside>' % ref),
            ])
            self.assertEqual(pairs, 0, ref)

    def test_removed_back_link_keeps_its_name_target(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Claim<a href="#ft1" name="r"><sup>1</sup></a>.</p><p>Note text. <a name="ft1" href="#r">Back</a></p>'),
        ])
        self.assertEqual(pairs, 1)
        out = read_docs(dst)[0]['text.html']
        self.assertIn('href="#ft1"', out)
        self.assertRegex(out, r'<aside\b[^>]*\bid="ft1"')

    def test_one_way_link_to_a_note_opening_with_its_marker_is_left_alone(self):
        # without a link back or a type nothing tells a note from a numbered paragraph, a page or an exercise
        for target in ('<p id="n1">1. The note.</p>', '<p id="n1">[1] The note.</p>',
                       '<p><span class="pagenum"><a id="n1">[1]</a></span> The second chapter opens.</p>'):
            pairs, _, _ = self.fix([
                ('text.html', '<p>Text with a note<a href="notes.html#n1"><sup>1</sup></a> here.</p>'),
                ('notes.html', target),
            ])
            self.assertEqual(pairs, 0, target)

    def test_one_way_link_to_a_block_without_its_marker_is_not_a_note(self):
        for target in ('<p id="n1">The note.</p>', '<p id="n1">2. The note.</p>', '<p id="n1">1</p>',
                       '<div id="n1"><h2>1</h2><p>A poem.</p></div>', '<div id="n1"><p><a href="x.html">1</a> Text.</p></div>'):
            pairs, _, _ = self.fix([
                ('text.html', '<p>Text with a note<a href="notes.html#n1"><sup>1</sup></a> here.</p>'),
                ('notes.html', target),
            ])
            self.assertEqual(pairs, 0, target)

    def test_typed_one_way_reference_is_a_note(self):
        # pandoc's EPUB 3 output: typed references and asides, no links back
        for ref in ('epub:type="noteref" %s' % EP, 'role="doc-noteref"'):
            pairs, _, dst = self.fix([
                ('text.html', '<p>Text<a href="#fn1" id="fnref1" %s>1</a> here.</p>'
                              '<section><aside role="doc-footnote" id="fn1"><p>The note.</p></aside></section>' % ref),
            ])
            self.assertEqual(pairs, 1, ref)
            out = read_docs(dst)[0]['text.html']
            self.assertRegex(out, r'<aside[^>]*epub:type="footnote"[^>]*><p><a href="text.html#fnref1">1</a>')

    FB2_LINK = '<p class="p">Words before<a class="note" type="note" href="notes.html#n1">%s</a> and after.</p>'

    def test_one_way_link_typed_as_an_fb2_note_is_a_note(self):
        from lxml import etree
        for ref, note in (
                ('1', '<p class="p" id="n1">1. The note.</p>'),
                ('[1]', '<p class="p" id="n1">1 The note.</p>'),
                ('<sup>1</sup>', '<p class="p" id="n1">[1] The note.</p>'),
                ('1', '<p class="p" id="n1"><sup>1</sup>The note.</p>'),
                ('1', '<p class="p" id="n1"><b>1.</b> The note.</p>'),
                ('1', '<p class="p"><a id="n1">1</a>. The note.</p>'),
                ('1', '<p class="p"><a id="n1"></a>1. The note.</p>'),
                ('1', '<div class="d" id="n1"><p class="p">1. The note.</p></div>'),
                ('1', '<div class="d" id="n1">1. The note, see <a href="text.html#top">the start</a>.</div>'),
                ('1', '<p class="p" id="n1">1. <a href="http://example.com/a">http://example.com/a</a></p>'),
                ('*', '<p class="p" id="n1">* The note.</p>'),
                ('a', '<p class="p" id="n1">a) The note.</p>'),
                ('iv', '<p class="p" id="n1">iv. The note.</p>')):
            with self.subTest(ref=ref, note=note):
                docs = [('text.html', '<p id="top">Start.</p>' + self.FB2_LINK % ref),
                        ('notes.html', '<p class="p">Ordinary text.</p>%s<p class="p">More text.</p>' % note)]
                pairs, notes, dst = self.fix(docs)
                self.assertEqual((pairs, notes), (1, 1))
                out = read_docs(dst)[0]
                self.assertRegex(out['text.html'], r'<a [^>]*epub:type="noteref"')
                aside, = etree.fromstring(out['notes.html'].encode()).findall('.//{*}aside')
                printed = etree.fromstring('<x>%s</x>' % note)
                self.assertEqual(footnotes.ntext(aside), footnotes.ntext(printed))
                opener = footnotes.opening_link(aside)
                self.assertTrue(opener.get('href').startswith('text.html#'))
                self.assertEqual(footnotes.marker_text(opener), re.sub(r'<[^>]+>|[][]', '', ref))
                untyped = [(n, body.replace(' type="note"', '')) for n, body in docs]
                self.assertEqual(self.fix(untyped)[0], 0)

    def test_link_typed_as_an_fb2_note_to_something_else_is_left_alone(self):
        for name, ref, target in (
                ('another number', '1', '<p id="n1">2. The note.</p>'),
                ('a longer number', '1', '<p id="n1">12. The note.</p>'),
                ('a decimal number', '1', '<p id="n1">1.5 metres of cloth.</p>'),
                ('no label', '1', '<p id="n1">The note.</p>'),
                ('a word', 'a', '<p id="n1">a new edition appeared.</p>'),
                ('a year in two elements', '1', '<p id="n1"><span>1</span>984 was cold.</p>'),
                ('a label alone', '1', '<p id="n1">1.</p>'),
                ('numbers only', '1', '<p id="n1">1 2 3 4</p>'),
                ('the middle of a paragraph', '1', '<p>1. A paragraph with <span id="n1">a place</span> in it.</p>'),
                ('a chapter with a heading', '1', '<div id="n1"><h2>1</h2><p>The chapter opens.</p></div>'),
                ('a section with another number', '<sup>1</sup>', '<div id="n1"><h2>2</h2><p>The note.</p></div>'),
                ('a section with a title', '<sup>1</sup>', '<div id="n1"><h2>1. Arrival</h2><p>The chapter opens.</p></div>'),
                ('a section with a second heading', '<sup>1</sup>', '<div id="n1"><h2>1</h2><p>One.</p><h3>Arrival</h3><p>Two.</p></div>'),
                ('a section with text before its heading', '<sup>1</sup>', '<div id="n1">Words <h2>1</h2><p>The note.</p></div>'),
                ('a section with only a heading', '<sup>1</sup>', '<div id="n1"><h2>1</h2></div>'),
                ('a section with only links', '<sup>1</sup>', '<div id="n1"><h2>1</h2><p><a href="text.html#top">The Arrival</a></p></div>'),
                ('a section with only numbers', '<sup>1</sup>', '<div id="n1"><h2>1</h2><p>1945.</p></div>'),
                ('a section with its number in a paragraph', '<sup>1</sup>', '<div id="n1"><p>1</p><p>The note.</p></div>'),
                ('a long section', '<sup>1</sup>', '<div id="n1"><h2>1</h2><p>%s</p></div>' % ('word ' * 1300)),
                ('a chapter with a heading, typed', '<sup>1</sup>',
                 '<section %s epub:type="chapter" id="n1"><h2>1</h2><p>The chapter opens.</p></section>' % EP),
                ('a titled chapter', '1', '<div id="n1"><h2>1. Arrival</h2></div>'),
                ('a typed chapter', '1', '<section %s epub:type="chapter" id="n1"><p>1 The chapter opens.</p></section>' % EP),
                ('main text', '1', '<div role="main" id="n1"><p>1 The chapter opens.</p></div>'),
                ('several paragraphs', '1', '<div id="n1"><p>1. One.</p><p>Two.</p></div>'),
                ('a paragraph inside', '1', '<div id="n1">1. One.<p>Two.</p></div>'),
                ('a term', '1', '<dl><dt id="n1">1. A term</dt><dd>Its meaning.</dd></dl>'),
                ('a raised word', '<sup>note</sup>', '<p id="n1">note that it rained.</p>'),
                ('a contents entry', '1', '<p id="n1">1. <a href="text.html#top">The Arrival</a></p>'),
                ('a linked label', '1', '<p id="n1"><a href="text.html#top">1</a>. The Arrival.</p>'),
                ('a linked label with words', '1', '<p id="n1"><a href="text.html#top">1. The Arrival</a> opens the book.</p>'),
                ('a bibliography entry', '1', '<p id="n1" role="doc-biblioentry">1. Smith, A Book.</p>'),
                ('a bibliography', '1', '<section role="doc-bibliography"><p id="n1">1. Smith, A Book.</p></section>'),
                ('a glossary', '1', '<section %s epub:type="glossary"><p id="n1">1. Term, a word.</p></section>' % EP),
                ('a table cell', '1', '<table><tr><td id="n1">1. A cell.</td></tr></table>'),
                ('a phrase', 'see the note', '<p id="n1">see the note below.</p>'),
                ('a chapter opening', '1', '<section %s epub:type="chapter"><p id="n1">1 The chapter opens.</p><p>On.</p></section>' % EP),
                ('main text opening', '1', '<div role="main"><p id="n1">1 The chapter opens.</p><p>On.</p></div>'),
                ('a typed contents entry', '1',
                 '<div role="doc-toc"><p>Contents</p><p id="n1">1. The Arrival, <a href="text.html#top">5</a></p></div>'),
                ('a paragraph typed as a heading', '1', '<p id="n1" role="heading">1. The Arrival</p>'),
                ('a paragraph typed as a title', '1', '<p id="n1" %s epub:type="title">1. The Arrival</p>' % EP),
                ('a title in a typed wrapper', '1', '<div %s epub:type="title"><p id="n1">1. The Arrival</p></div>' % EP),
                ('a label after an empty element', '1', '<p><span id="n1"></span>1. The note.</p>'),
                ('a label in brackets of its own', '1', '<p id="n1">[<sup>1</sup>] The note.</p>'),
                ('a label with an anchor inside', '1', '<p><sup><a id="n1"></a>1</sup> The note.</p>'),
                ('an anchor around more than the label', '1', '<p><a id="n1">1. Smith,</a> A Book.</p>')):
            with self.subTest(name):
                self.assertEqual(self.fix([
                    ('text.html', '<p id="top">Start.</p>' + self.FB2_LINK % ref),
                    ('notes.html', '<p>Ordinary text.</p>%s<p>More text.</p>' % target)])[0], 0)
        note = '<p>Ordinary text.</p><p id="n1">1. The Arrival.</p>'
        for name, link in (
                ('a contents page', '<p><a type="note" href="notes.html#n1">1</a></p>'),
                ('navigation', '<nav><p>Go to <a type="note" href="notes.html#n1">1</a></p></nav>'),
                ('a heading', '<h2>Title <a type="note" href="notes.html#n1">1</a></h2>'),
                ('a citation', '<p>Words <a type="note" role="doc-biblioref" href="notes.html#n1">1</a> here.</p>'),
                ('another type', '<p>Words <a type="cite" href="notes.html#n1">1</a> here.</p>'),
                ('a note', '<aside %s epub:type="footnote"><p>Words <a type="note" href="notes.html#n1">1</a> here.</p></aside>' % EP)):
            with self.subTest(name):
                self.assertEqual(self.fix([('text.html', link), ('notes.html', note)])[0], 0)
        self.assertEqual(self.fix([('notes.html', note), ('text.html', self.FB2_LINK % '1')])[0], 0)

    def test_link_typed_as_an_fb2_note_to_a_chapter_in_the_contents_is_left_alone(self):
        text = ('text.html', self.FB2_LINK % '1')
        opening = '<p id="n1">1 The chapter opens.</p><p>It goes on.</p>'
        for body, dest in (('<p>Ordinary text.</p>' + opening, 'notes.html#n1'), (opening, 'notes.html'),
                           ('<p>Ordinary text.</p><div id="c">%s</div>' % opening, 'notes.html#c'),
                           ('<p>Ordinary text.</p><a id="c"></a>' + opening, 'notes.html#c'),
                           ('<p>Ordinary text.</p>' + opening.replace('1 The', '<a id="c"></a>1 The'), 'notes.html#c')):
            for title in ('Chapter One', '1'):
                with self.subTest(dest=dest, title=title):
                    self.assertEqual(self.fix([text, ('notes.html', body)],
                                              [('Start', 'text.html'), (title, dest)])[0], 0)
        self.assertEqual(self.fix([text, ('notes.html', '<section %s epub:type="chapter"><p>Text.</p><p id="n1">1. A note after '
                                                        'the text.</p></section>' % EP)])[0], 1)
        two = [('text.html', self.FB2_LINK % '1' + self.FB2_LINK.replace('#n1', '#n2') % '2'),
               ('notes.html', '<p id="n1">1. One.</p><p id="n2">2. Two.</p>')]
        self.assertEqual(self.fix(two, [('Start', 'text.html'), ('Notes', 'notes.html')])[:2], (2, 2))

    FB2_SECTION = '<div class="c4"><div class="section" id="n%d"><h1 class="c1">%d</h1>%s</div></div>'

    def fb2_sections(self, texts, per_file=False):
        """Notes as sections with their number in a heading, all in one file or each in its own."""
        notes = [self.FB2_SECTION % (k, k, text) for k, text in enumerate(texts, 1)]
        files = [('notes%d.html' % k, note) for k, note in enumerate(notes, 1)] if per_file else [('notes.html', ''.join(notes))]
        return [('text.html', '<h3>Title<a class="note" type="note" id="b1" href="%s#n1"><sup>1</sup></a></h3>' % files[0][0] + ''.join(
            '<p>Words<a class="note" type="note" id="b%d" href="%s#n%d"><sup>%d</sup></a> and after.</p>' % (
                k, files[k - 1 if per_file else 0][0], k, k) for k in range(2, len(texts) + 1)))] + files

    def test_fb2_notes_with_the_number_in_a_heading_are_notes(self):
        texts = ('<p>The first.</p>', '<p>The second.</p><p>Its other paragraph.</p>', '<blockquote><p>A verse.</p></blockquote>',
                 '<p><a href="http://example.com/a">http://example.com/a</a></p>')
        pairs, notes, dst = self.fix(self.fb2_sections(texts))
        self.assertEqual((pairs, notes), (4, 4))
        out = read_docs(dst)[0]
        self.assertEqual(len(re.findall(r'<a [^>]*epub:type="noteref"', out['text.html'])), 4)
        asides = re.findall(r'<aside [^>]*>.*?</aside>', out['notes.html'], re.S)
        self.assertEqual(len(asides), 4)
        for k, (aside, text) in enumerate(zip(asides, texts), 1):
            self.assertIn('id="n%d"' % k, aside)
            self.assertNotIn('<h1', aside)
            self.assertRegex(aside, r'<a href="text.html#b%d">%d</a>\. ' % (k, k))
            self.assertEqual(re.sub(r'<[^>]+>', '', aside), '%d. ' % k + re.sub(r'<[^>]+>', '', text))
        for ref, want in (('[1]', 1), ('1', 0)):
            with self.subTest(ref=ref):
                self.assertEqual(self.fix([('text.html', self.FB2_LINK % ref), ('notes.html', self.FB2_SECTION % (1, 1, texts[0]))])[0], want)
        untyped = [(n, body.replace(' type="note"', '')) for n, body in self.fb2_sections(texts)]
        self.assertEqual(self.fix(untyped)[0], 0)

    def test_first_fb2_note_is_kept_when_the_contents_lists_the_notes(self):
        texts = ['<p>Note text %d.</p>' % k for k in (1, 2, 3)]
        for per_file in (False, True):
            first = 'notes1.html' if per_file else 'notes.html'
            for dest in (first, first + '#n1', first + '#c'):
                for one, two in (('3', '3'), ('2', '3'), ('2', '2')):
                    with self.subTest(per_file=per_file, dest=dest, versions=(one, two)):
                        docs = [(n, body.replace('<div class="c4">', '<div class="c4" id="c">', 1)) for n, body in
                                self.fb2_sections(texts, per_file)]
                        src, dst, again = (self.path(x + '.epub') for x in 'abc')
                        for old in (src, dst, again):
                            if os.path.exists(old):
                                os.remove(old)
                        make_epub(src, docs, [('Start', 'text.html'), ('Notes', dest)])
                        self.assertEqual(footnotes.fix_file(src, dst, log=lambda m: None, epub_version=one), (3, 3))
                        self.assertEqual(footnotes.fix_file(dst, again, log=lambda m: None, epub_version=two),
                                         (3, 3) if one != two else (0, 0))

    def test_every_citation_of_fb2_notes_in_the_contents_is_kept(self):
        each = [('Notes', 'notes.html')] + [(str(k), 'notes.html#n%d' % k) for k in (1, 2, 3)]
        for name, label, toc, more, back in (
                ('each note in the contents', '[%d]', each, '', False),
                ('each note in the contents, one cited by a plain number too', '<sup>%d</sup>', each,
                 '<p>Again<a type="note" href="notes.html#n3">3</a> here.</p>', False),
                ('the first note in the contents, cited twice', '[%d]', [('Notes', 'notes.html#n1')],
                 '<p>Again<a type="note" href="notes.html#n1">[1]</a> here.</p>', False),
                ('the first note in the contents, opening a paragraph too', '[%d]', [('Notes', 'notes.html#n1')],
                 '<p><a type="note" href="notes.html#n1">[1]</a> Words.</p>', False),
                ('a note cited in a heading too', '<sup>%d</sup>', [('Notes', 'notes.html')],
                 '<h3>Again<a type="note" href="notes.html#n2"><sup>2</sup></a></h3>', False),
                ('links back at the end', '<sup>%d</sup>', [('Notes', 'notes.html#n1')], '', True)):
            docs = [('text.html', ''.join('<p>Words<a type="note" id="b%d" href="notes.html#n%d">%s</a> here.</p>' % (
                        k, k, label % k) for k in (1, 2, 3)) + more),
                    ('notes.html', ''.join(self.FB2_SECTION % (k, k, '<p>Note text.</p>' + (
                        '<p><a href="text.html#b%d">back</a></p>' % k if back else '')) for k in (1, 2, 3)))]
            for versions in ('33',) if 'opening' in name else ('33', '23'):
                with self.subTest(name, versions=versions):
                    books = [self.path('%s-%s-%d.epub' % (name.replace(' ', '-'), versions, k)) for k in range(3)]
                    make_epub(books[0], docs, [('Start', 'text.html')] + toc)
                    cited = [footnotes.fix_file(src, dst, log=lambda m: None, epub_version=version)[0]
                             for src, dst, version in zip(books, books[1:], versions)]
                    count = 4 if more else 3
                    self.assertEqual(cited, [count, 0] if versions == '33' else [count, count])
                    out = read_docs(books[1 if versions == '33' else 2])[0]
                    self.assertEqual(out['notes.html'].count('<aside'), 3)
                    self.assertEqual(out['text.html'].count('epub:type="noteref"'), count)

    def test_fb2_notes_in_files_the_contents_lists_by_number_are_kept(self):
        for label, more in (('[%d]', ''), ('<sup>%d</sup>', '<p>Again<a type="note" href="notes2.html#n2">2</a> here.</p>'),
                            ('[%d]', '<h3>Again<a type="note" href="notes2.html#n2">[2]</a></h3>')):
            with self.subTest(label=label, more=more):
                docs = [('text.html', ''.join('<p>Words<a type="note" href="notes%d.html#n%d">%s</a> here.</p>' % (k, k, label % k)
                                              for k in (1, 2)) + more)] + [
                    ('notes%d.html' % k, self.FB2_SECTION % (k, k, '<p>Note text.</p>')) for k in (1, 2)]
                self.assertEqual(self.fix(docs, [('Start', 'text.html'), ('1', 'notes1.html'), ('2', 'notes2.html')])[:2],
                                 (3 if more else 2, 2))

    def test_styled_symbol_notes_the_contents_lists(self):
        text = '<h1>One</h1><p>Words<a id="r1" href="notes.html#%s1"%s>*</a> here<a id="r2" href="notes.html#%s2"%s>*</a>.</p>'
        note = '<p class="%s" id="n%d"><a href="text.html#r%d"><sup>*</sup></a> Note %d.</p>'
        for name, cls, wrap, to, target, kind, want in (
                ('the first note', 'footnote', '%s', 'n', '#n1', '', (2, 2)), ('every note', 'footnote', '%s', 'n', '#n1 #n2', '', (2, 2)),
                ('a wrapper of one note', 'footnote', '<div id="w1"><div>%s</div></div>', 'n', '#w1', '', (1, 1)),
                ('a link to the wrapper', 'footnote', '<div id="w1"><div>%s</div></div>', 'w', '#w1', '', (1, 1)),
                ('a file of one note', 'footnote', '%s', 'n', '#', '', (1, 1)),
                ('links with a type', 'footnote', '%s', 'n', '#n1 #n2', ' type="note"', (2, 2)),
                ('no footnote class', 'text', '%s', 'n', '#n1', '', (1, 1))):
            count = 1 if want == (1, 1) and cls == 'footnote' else 2
            docs = [('text.html', text % (to, kind, to, kind)), ('notes.html', wrap % ''.join(note % (cls, k, k, k) for k in range(1, count + 1)))]
            toc = [('One', 'text.html')] + [('Entry %d' % k, ('notes.html' + t).rstrip('#')) for k, t in enumerate(target.split())]
            for versions in ('33', '23'):
                with self.subTest(name, versions=versions):
                    self.assertIn(want, self.run_versions(docs, toc, versions)[0])

    def test_styled_text_the_contents_lists_is_no_note(self):
        for name, label, block in (
                ('a chapter', '%d', '<p class="note" id="c%d"><a href="contents.html#t%d">%s</a> Main text.</p><p class="note">More.</p>'),
                ('a number line', '%d', '<p class="note" id="c%d"><a href="contents.html#t%d">%s</a></p><p>Main text.</p>'),
                ('a line of symbols', '***', '<p class="note" id="c%d"><a href="contents.html#t%d">%s</a></p><p class="note">Main text.</p>'),
                ('an icon', '<img src="up.png" alt=""/>', '<p class="note" id="c%d"><a href="contents.html#t%d">%s</a> Main text.</p><p class="note">More.</p>'),
                ('a title for a label', '*', '<p class="note" id="c%d"><a href="contents.html#t%d">Note<!--%s--></a></p><p>Main text.</p>'),
                ('a styled line at the top', '*', '<div id="c%d"><p class="note"><a href="contents.html#t%d">%s</a></p><p>The river.</p><p>The sea.</p></div>'),
                ('a styled line at the end', '*', '<div id="c%d"><p>The river.</p><p>The sea.</p><p class="note"><a href="contents.html#t%d">%s</a></p></div>')):
            mark = lambda k: label % k if '%' in label else label
            docs = [('contents.html', '<h1>Contents</h1>' + ''.join('<p>Chapter, page <sup><a id="t%d" href="text.html#c%d">%s</a></sup></p>' % (k, k, mark(k)) for k in (1, 2))),
                    ('text.html', ''.join(block % (k, k, mark(k)) for k in (1, 2)))]
            toc = [('Contents', 'contents.html')] + [('Chapter', 'text.html#c%d' % k) for k in (1, 2)]
            for versions in ('33', '23'):
                with self.subTest(name, versions=versions):
                    self.assertEqual(self.run_versions(docs, toc, versions)[0], [(0, 0), (0, 0)])

    def test_listed_symbol_note_beside_a_chapter(self):
        note = '<p class="footnote" id="n1"><a href="one.html#r1">*</a> Note.</p>'
        for name, link, chapter, last, target in (
                ('the note right after it', ' type="note"', '<a href="contents.html#t1">2</a>', None, '#n1'), ('the note', '', '<a href="contents.html#t1">2</a>', note, '#n1'),
                ('its wrapper', '', '<a href="contents.html#t1">2</a>', '<div id="w1">%s</div>' % note, '#w1'),
                ('a link with a type', ' type="note"', '2.', note, '#n1')):
            docs = [('contents.html', '<h1>Contents</h1><p>Chapter, page <a id="t1" href="text.html#c2"%s>2</a></p>' % link),
                    ('one.html', '<h1>One</h1><p>Words<a id="r1"%s href="text.html#n1"><sup>*</sup></a> here.</p>' % ('' if last else link)),
                    ('text.html', '<p id="c2">%s Main text.</p>%s' % (chapter, '<p>More.</p>' + last if last else note))]
            toc = [('Contents', 'contents.html'), ('One', 'one.html'), ('Two', 'text.html' if last else 'text.html#c2'), ('Note', 'text.html' + target)]
            with self.subTest(name):
                self.assertEqual(self.run_versions(docs, toc, '333')[0], [(1, 1), (0, 0), (0, 0)])

    def test_listed_symbol_note_of_several_paragraphs(self):
        docs = [('text.html', '<p>Words<a id="r1" href="notes.html#n1"><sup>*</sup></a> here<a id="r2" href="notes.html#n2"><sup>†</sup></a>.</p>'),
                ('notes.html', '<p class="footnote" id="n1"><a href="text.html#r1">*</a> One, see<a id="x1" href="notes.html#n2"><sup>†</sup></a>.</p>'
                               '<p class="footnote">It goes on.</p><p id="n2"><a href="text.html#r2">†</a> Two.</p>')]
        self.assertEqual(self.run_versions(docs, [('Text', 'text.html'), ('Notes', 'notes.html#n1')], '333')[0], [(2, 2), (0, 0), (0, 0)])

    def run_versions(self, docs, toc, versions):
        """Results of converting a book, and then each result, to the given EPUB versions, and the last book's files."""
        self.calls = getattr(self, 'calls', 0) + 1
        src, results = self.path('run-%d-0.epub' % self.calls), []
        make_epub(src, docs, toc)
        for k, version in enumerate(versions, 1):
            dst = self.path('run-%d-%d.epub' % (self.calls, k))
            results.append(footnotes.fix_file(src, dst, log=lambda m: None, epub_version=version)[:2])
            src = dst if results[-1][0] else src
        return results, read_docs(src)[0]

    def test_row_of_fb2_notes_in_the_contents_is_marked_in_one_run(self):
        for label, note in (('%d', '<p id="n%d">%d. The note.</p>'),
                            ('<sup>%d</sup>', '<div id="n%d"><h2>%d</h2><p>The note.</p></div>')):
            docs = [('text.html', ''.join('<p>Words<a type="note" href="notes.html#n%d">%s</a> here.</p>' % (k, label % k)
                                          for k in range(1, 7))),
                    ('notes.html', '<h1>Notes</h1>' + ''.join(note % (k, k) for k in range(1, 7)))]
            toc = [('Start', 'text.html')] + [('Entry %d' % k, 'notes.html#n%d' % k) for k in range(1, 5)]
            for versions in ('33', '23'):
                with self.subTest(label=label, versions=versions):
                    self.assertEqual(self.run_versions(docs, toc, versions)[0], [(6, 6), (0, 0) if versions == '33' else (6, 6)])

    def test_fb2_note_cited_in_a_heading_first_links_back_to_the_text(self):
        for note in (self.FB2_SECTION % (1, 1, '<p>The note.</p>'), '<p id="n1">1. The note.</p>'):
            with self.subTest(note=note):
                docs = [('text.html', '<h2>Title <a type="note" href="notes.html#n1">[1]</a></h2>'
                                      '<p>Words<a type="note" href="notes.html#n1">[1]</a> here.</p>'),
                        ('notes.html', '<h1>Notes</h1>' + note)]
                self.assertEqual(self.run_versions(docs, None, '23')[0], [(2, 1), (2, 1)])

    def test_paragraph_around_a_reference_its_note_returns_to_is_not_an_fb2_note(self):
        text = '<p>Words<a type="note" href="notes.html#n1"><sup>1</sup></a> here.</p>' \
               '<p>Words<a type="note" id="r2" href="notes.html#n2"><sup>2</sup></a> here.</p>'
        see = 'One, see<a type="note" id="r9" href="notes.html#n2"><sup>2</sup></a> there.'
        for first in ('<p id="n1">1. %s</p>' % see, '<div id="n1"><h1>1</h1><p>%s</p></div>' % see):
            docs = [('text.html', text), ('notes.html', first + '<p id="n2">2. Two. <a href="notes.html#r9">back</a></p>')]
            for versions, want in (('33', [(2, 1), (0, 0)]), ('23', [(2, 1), (2, 1)])):
                with self.subTest(first=first, versions=versions):
                    results, out = self.run_versions(docs, None, versions)
                    self.assertEqual(results, want)
                    self.assertNotIn('2. 2.', re.sub(r'<[^>]+>', '', out['notes.html']))

    def test_fb2_note_that_cites_a_one_way_typed_note_is_a_note(self):
        typed = '<a %s epub:type="noteref" href="notes.html#n2">2</a>' % EP
        docs = [('text.html', self.FB2_LINK % '1' + '<p>Words %s here.</p>' % typed),
                ('notes.html', '<p id="n1">1. One, see %s.</p><aside id="n2" %s epub:type="footnote">2. Two.</aside>' % (typed, EP))]
        self.assertEqual(self.run_versions(docs, None, '33')[1]['notes.html'].count('<aside'), 2)

    def test_fb2_note_cited_first_in_a_further_paragraph_of_another_note(self):
        def chapter(k, text, more):
            return ('ch%d.html' % k, text + '<h2>Notes</h2><div class="footnote"><p id="n%d">%d. Note %d.</p><p>More%s.</p></div>' % (k, k, k, more))
        for label in ('<sup>%d</sup>', '[%d]'):
            link = lambda k: '<a type="note" href="ch%d.html#n%d">%s</a>' % (k, k, label % k)
            prose = '<p>Words%s here.</p>'
            for text in (prose % link(2), '<h2>Title %s</h2>' % link(2), '<p>%s Words.</p>' % link(2)):
                docs = [chapter(1, prose % link(1), ', see %s' % link(2)), chapter(2, text, '')]
                for versions in ('33', '233'):
                    with self.subTest(label=label, text=text, versions=versions):
                        results, out = self.run_versions(docs, None, versions)
                        asides = [re.sub(r'<[^>]+>', '', x) for name in ('ch1.html', 'ch2.html')
                                  for x in re.findall(r'<aside .*?</aside>', out[name], re.S)]
                        self.assertEqual(len(asides), 2)
                        self.assertEqual(asides[1], '2. Note 2.More.')
                        if versions == '33' or '<sup>' in label or text.startswith('<p>Words'):
                            self.assertEqual(results[-1], (0, 0))
                            self.assertEqual(asides[0], '1. Note 1.More, see %s.' % re.sub(r'<[^>]+>', '', label % 2))

    def test_contents_entries_that_repeat_the_number_of_fb2_notes(self):
        for heading, entry, dest, want in (
                ('%d.', '%d.', 'n', 3), ('(%d)', '(%d)', 'n', 3), ('[%d]', '[%d]', 'n', 3), ('%d', '%d', 'h', 3),
                ('<a id="a%d"></a>%d', '%d', 'a', 3), ('<span id="a%d">%d</span>', '%d', 'a', 3),
                ('<a id="a%d"></a>%d', 'Chapter %d', 'a', 0), ('%d', 'Chapter %d', 'n', 0), ('%d', 'Chapter %d', 'h', 0)):
            with self.subTest(heading=heading, entry=entry, dest=dest):
                docs = [('text.html', ''.join('<p>Words<a type="note" href="notes.html#n%d"><sup>%d</sup></a> here.</p>' % (k, k)
                                              for k in (1, 2, 3))),
                        ('notes.html', ''.join('<div id="n%d"><h2 id="h%d">%s</h2><p>The note.</p></div>' % (k, k, heading % ((k,) * heading.count('%d')))
                                               for k in (1, 2, 3)))]
                toc = [('Start', 'text.html')] + [(entry % k, 'notes.html#%s%d' % (dest, k)) for k in (1, 2, 3)]
                self.assertEqual(self.run_versions(docs, toc, '33')[0], [(want, want), (0, 0)])

    def test_fb2_note_with_its_id_at_the_heading_stays_whole(self):
        text = ''.join('<p>Words<a type="note" id="b%d" href="notes.html#n%d"><sup>%d</sup></a> here.</p>' % (k, k, k) for k in (1, 2))
        for section in ('<div><h4 id="n%d">%d</h4>', '<div><h4><a id="n%d"></a>%d</h4>', '<div class="s"><h4><a id="n%d">%d</a></h4>',
                        '<div id="s%d"><h4 id="n%d">%d</h4>', '<div><a id="n%d"></a><h4 id="h%d">%d</h4>',
                        '<div><h4 id="h%d"><a id="n%d"></a>%d</h4>', '<div id="n%d"><h4 id="h%d">%d</h4>'):
            notes = ''.join(section % ((k,) * section.count('%d')) + '<p>First.</p><p>Second.</p>%s</div>' for k in (1, 2))
            for back in ('', '<p><a href="text.html#b%d">back</a></p>'):
                docs = [('text.html', text), ('notes.html', notes % ((back % 1, back % 2) if back else ('', '')))]
                for toc in ([('Notes', 'notes.html')], [(str(k), 'notes.html#%s%d' % ('h' if 'h%d' in section else 'n', k)) for k in (1, 2)]):
                    for versions, want in (('33', [(2, 2), (0, 0)]), ('233', [(2, 2), (2, 2), (0, 0)])):
                        with self.subTest(section=section, back=back, toc=toc, versions=versions):
                            results, out = self.run_versions(docs, [('Start', 'text.html')] + toc, versions)
                            self.assertEqual(results, want)
                            asides = re.findall(r'<aside .*?</aside>', out['notes.html'], re.S)
                            self.assertEqual([re.sub(r'<[^>]+>', '', x) for x in asides], ['1. First.Second.', '2. First.Second.'])

    def test_fb2_note_cited_first_in_another_note_links_back_to_the_text(self):
        def chapter(k, note):
            return ('ch%d.html' % k, '<p>Words<a type="note" href="ch%d.html#n%d"><sup>%d</sup></a> here.</p><h2>Notes</h2>'
                                     '%s</div>' % (k, k, k, note))
        see = 'see<a type="note" href="ch2.html#n2"><sup>2</sup></a> there.'
        for start, one, two in itertools.product(
                ('<div class="note" id="n1">', '<div id="n1">'),
                ('<p>1. First, %s</p>' % see, '<h3>1</h3><p>First, %s</p>' % see), ('<p>2. Second.</p>', '<h3>2</h3><p>Second.</p>')):
            for versions, want in (('33', [(3, 2), (0, 0)]), ('233', [(3, 2), (3, 2), (0, 0)])):
                with self.subTest(one=start + one, two=two, versions=versions):
                    results, out = self.run_versions([chapter(1, start + one), chapter(2, '<div class="note" id="n2">' + two)], None, versions)
                    self.assertEqual(results, want)
                    self.assertRegex(out['ch2.html'], r'<a href="(ch2.html)?#[^"]*">2\.?</a>')

    def test_two_way_fb2_note_whose_number_the_contents_titles_is_marked_in_one_run(self):
        text = ''.join('<p>Words<a type="note" %shref="notes.html#n%d"><sup>%d</sup></a> here.</p>' % x
                       for x in (('', 1, 1), ('id="r1" ', 1, 1), ('id="r2" ', 2, 2)))
        for section, dest in (('<div><h2 id="n%d">%d</h2>', 'n1'), ('<div id="n%d"><h2 id="h%d">%d</h2>', 'h1')):
            notes = ''.join((section % ((k,) * section.count('%d'))) + '<p>The note.</p><p><a href="text.html#r%d">back</a></p></div>' % k
                            for k in (1, 2))
            for title, more, want in (('Notes', '</div>', (3, 2)), ('Chapter One', '</div><p>The chapter goes on.</p>', (1, 1)),
                                      ('Chapter One', '<h3>Arrival</h3><p>The chapter goes on.</p></div>', (1, 1))):
                with self.subTest(section=section, more=more):
                    docs = [('text.html', text), ('notes.html', notes.replace('</div>', more, 1))]
                    self.assertEqual(self.run_versions(docs, [('Start', 'text.html'), (title, 'notes.html#' + dest)], '33')[0],
                                     [want, (0, 0)])

    def test_chapter_in_the_contents_linked_as_an_fb2_note_is_left_alone(self):
        link = '<p>Words<a type="note" href="%s"><sup>%d</sup></a> and after.</p>'
        chapter = '<div id="n%d"><h2>%d</h2><p>The chapter opens.</p></div>'
        for name, docs, toc, want in (
                ('a chapter', [('text.html', link % ('ch.html#n1', 1)), ('ch.html', chapter % (1, 1))], ['ch.html'], 0),
                ('a chapter after which the text goes on', [
                    ('text.html', link % ('ch.html#n1', 1)), ('ch.html', chapter % (1, 1) + '<p>More.</p>')], ['ch.html#n1'], 0),
                ('a chapter followed by an image', [
                    ('text.html', link % ('ch.html#n1', 1) + link % ('ch.html#n2', 2)),
                    ('ch.html', chapter % (1, 1) + '<img src="a.png" alt=""/>' + chapter % (2, 2))], ['ch.html#n1'], 1),
                ('two chapters', [('text.html', link % ('ch1.html#n1', 1) + link % ('ch2.html#n2', 2)),
                                  ('ch1.html', chapter % (1, 1)), ('ch2.html', chapter % (2, 2))], ['ch1.html', 'ch2.html'], 0),
                ('a chapter with notes at its end', [
                    ('text.html', link % ('ch.html#n1', 1) + link % ('ch.html#n2', 2)),
                    ('ch.html', chapter % (1, 1) + '<p>More.</p>' + self.FB2_SECTION % (2, 2, '<p>A note.</p>'))], ['ch.html#n1'], 1),
                *(('a chapter with a note after ' + more, [
                    ('text.html', link % ('ch.html#n1', 1) + link % ('ch.html#n2', 2)),
                    ('ch.html', chapter % (1, 1) + more % (self.FB2_SECTION % (2, 2, '<p>A note.</p>')))], ['ch.html#n1'], 1)
                  for more in ('More. %s', '<br/>More. %s', '<div>More. %s</div>')),
                ('a chapter followed by its own footnote', [
                    ('text.html', link % ('ch.html#n1', 1)),
                    ('ch.html', chapter.replace('opens.', 'opens<a id="r" href="#f"><sup>1</sup></a>.') % (1, 1) +
                     '<p id="f"><a href="#r">1</a> A footnote.</p>')], ['ch.html#n1'], 1),
                ('a chapter followed by a footnote of another file', [
                    ('text.html', link % ('ch.html#n1', 1) + '<p>More<a id="r" href="ch.html#f"><sup>1</sup></a> words.</p>'),
                    ('ch.html', chapter % (1, 1) + '<p id="f"><a href="text.html#r">1</a> A footnote.</p>')], ['ch.html#n1'], 1),
                ('a chapter before a chapter that opens with a link to a contents page', [
                    ('toc.html', '<p>Chapter <a id="c2" href="ch2.html#t2">2</a></p>'),
                    ('text.html', link % ('ch1.html#n1', 1) + link % ('ch2.html#n3', 3)), ('ch1.html', chapter % (1, 1)),
                    ('ch2.html', '<p id="t2"><a href="toc.html#c2">2</a> It began.</p>' + self.FB2_SECTION % (3, 3, '<p>A note.</p>'))],
                 ['ch1.html', 'ch2.html'], 1),
                ('a typed chapter followed by a note', [
                    ('text.html', link % ('ch.html#n1', 1) + link % ('ch.html#n2', 2)),
                    ('ch.html', chapter.replace('<div', '<div %s epub:type="chapter"' % EP) % (1, 1) + chapter % (2, 2))], [], 1)):
            with self.subTest(name):
                pairs, _, _ = self.fix(docs, [('Start', 'text.html')] + [('Part %d' % k, d) for k, d in enumerate(toc)])
                self.assertEqual(pairs, want)

    def test_link_typed_as_an_fb2_note_does_not_turn_main_text_linked_both_ways_into_a_note(self):
        for text, other in (
                ('<p>Words <a type="note" id="r" href="notes.html#b">1</a> here.</p>',
                 '<p>Long main text <a id="b" href="text.html#r">1</a> goes on.</p>'),
                ('<p><sup><a type="note" id="r" href="notes.html#b">1</a></sup> Words.</p>',
                 '<p><sup><a type="note" id="b" href="text.html#r">1</a></sup> Long main text.</p>')):
            with self.subTest(other):
                self.assertEqual(self.fix([('text.html', text), ('notes.html', other)])[0], 0)

    def test_link_typed_as_an_fb2_note_keeps_the_notes_other_links_find(self):
        for text, note, want in (
                ('<p>One<a id="r1" href="notes.html#b1">1</a> and.</p><p>Again<a type="note" href="notes.html#n1">1</a> and.</p>',
                 '<p id="n1">1. The note. <a id="b1" href="text.html#r1">back</a></p>', 2),
                ('<p>One<a id="r1" href="notes.html#n1">1</a> and <a type="note" href="notes.html#x">1</a> again.</p>',
                 '<p id="n1"><a id="x"></a>1. The note. <a href="text.html#r1">back</a></p>', 1)):
            with self.subTest(note=note):
                self.assertEqual(self.fix([('text.html', text), ('notes.html', note)])[:2], (want, 1))

    def test_several_links_to_one_fb2_note_are_marked_in_one_run(self):
        note = '<p id="n1">1. The note.</p>'
        for again in ('<p><a type="note" href="notes.html#n1">1</a> Words.</p>', '<p>[<a href="notes.html#n1">1</a>] Words.</p>',
                      '<p>Words <a href="notes.html#n1">1</a> again.</p>'):
            with self.subTest(again=again):
                self.assertEqual(self.fix([('text.html', self.FB2_LINK % '1' + again), ('notes.html', note)])[:2], (2, 1))
        make_epub(self.path('twice.epub'), [('text.html', self.FB2_LINK % '1' * 2), ('notes.html', note)])
        with tempfile.TemporaryDirectory() as tdir:
            self.assertEqual(footnotes.survey(footnotes.open_book(self.path('twice.epub'), tdir), '3')['pairs'], 2)
        inner = note.replace('note.', 'note, see <a type="note" href="#n2">2</a>.') + '<p id="n2">2. Another.</p>'
        self.assertEqual(self.fix([('text.html', self.FB2_LINK % '1'), ('notes.html', inner)])[:2], (1, 1))
        far = '<p>%s</p>' % ('word ' * 1300)
        docs = [('text.html', self.FB2_LINK % '1' + far + self.FB2_LINK.replace('#n1', '#x') % '1'),
                ('notes.html', '<div id="n1"><p id="x">1. The note.</p></div>')]
        self.assertEqual(self.fix(docs)[:2], (1, 1))

    def test_fb2_note_leaves_an_unmarked_chapter_link_to_its_file_alone(self):
        docs = [('toc.html', '<p>Chapter <a id="c1" href="ch1.html#t1">1</a></p><p>Chapter <a id="c2" href="ch2.html#t2">2</a></p>'),
                ('ch1.html', '<p id="t1"><a href="toc.html#c1">1</a> It began.</p><p>Words <a type="note" href="ch2.html#n1">1</a> here.</p>'),
                ('ch2.html', '<p id="t2"><a href="toc.html#c2">2</a> The storm came.</p><h2>Notes</h2><p id="n1">1. The note.</p>')]
        toc = [('Contents', 'toc.html'), ('One', 'ch1.html'), ('Two', 'ch2.html')]
        cases = (('a reference', '', '', 1), ('a reference with an id', 'id="r9" ', '', 1),
                 ('an unmarked citation too', '', '<p>Again <a href="ch2.html#n1">1</a> here.</p>', 2))
        for case, ref_id, more, cited in cases:
            for first, second in (('3', '3'), ('2', '2')) + ((('2', '3'),) if not ref_id else ()):
                with self.subTest(case, first=first, second=second):
                    src, dst, again = (self.path('%s-%s%s-%s.epub' % (case.replace(' ', '-'), first, second, x)) for x in 'abc')
                    make_epub(src, [(n, d.replace('type="note"', ref_id + 'type="note"') + (more if n == 'ch1.html' else ''))
                                    for n, d in docs], toc)
                    self.assertEqual(footnotes.fix_file(src, dst, log=lambda m: None, epub_version=first), (cited, 1))
                    self.assertEqual(footnotes.fix_file(dst, again, log=lambda m: None, epub_version=second),
                                     (cited, 1) if first != second else (0, 0))
                    self.assertIn('<p id="t2">', read_docs(again if first != second else dst)[0]['ch2.html'])

    def test_fb2_note_in_the_contents_leaves_an_unmarked_chapter_link_to_its_file_alone(self):
        docs = [('toc.html', '<p>Chapter <a id="c1" href="ch1.html#t1">1</a></p>'),
                ('text.html', '<p>Words <a type="note" id="r1" href="ch1.html#n1">1</a> here.</p>'),
                ('ch1.html', '<p id="t1"><a href="toc.html#c1">1</a> It began.</p><h2>Notes</h2>'
                             '<p id="n1"><a href="text.html#r1">1</a>. The note.</p>')]
        self.assertEqual(self.fix(docs, [('Contents', 'toc.html'), ('One', 'ch1.html'), ('Note', 'ch1.html#n1')])[0], 0)

    def test_two_way_notes_with_one_link_typed_as_an_fb2_note_are_both_kept(self):
        for name, ref in (('ids like the ones the plugin adds', 'id="fnref-2"'),
                          ('a typed reference', 'id="r2" %s epub:type="noteref"' % EP)):
            with self.subTest(name):
                text = '<p>Words <a id="fnref-1" href="notes.html#n1">1</a> and <a type="note" %s href="notes.html#n2">2</a> here.</p>' % ref
                back = 'fnref-2' if 'fnref' in ref else 'r2'
                notes = '<p id="n1"><a href="text.html#fnref-1">1</a>. One.</p><p id="n2"><a href="text.html#%s">2</a>. Two.</p>' % back
                self.assertEqual(self.fix([('text.html', text), ('notes.html', notes)],
                                          [('Start', 'text.html'), ('Notes', 'notes.html')])[:2], (2, 2))

    def test_fb2_note_reshaped_in_epub2_is_marked_in_epub3(self):
        src, two, three = (self.path(x + '.epub') for x in 'abc')
        make_epub(src, [('text.html', '<p><sup><a type="note" href="notes.html#n1">1</a></sup> Words.</p>'),
                        ('notes.html', '<h1>Notes</h1><p><a id="n1">1</a>. The note.</p>')])
        self.assertEqual(footnotes.fix_file(src, two, log=lambda m: None, epub_version='2'), (1, 1))
        self.assertEqual(footnotes.fix_file(two, three, log=lambda m: None, epub_version='3'), (1, 1))

    def test_fb2_notes_with_links_between_them_are_done_in_one_run(self):
        one, two = self.FB2_LINK % '1', self.FB2_LINK.replace('#n1', '#n2') % '2'
        def cite(k):
            return '<a type="note" href="#n%d">%d</a>' % (k, k)
        for name, text, notes, want, toc in (
                ('notes in a styled div', one + two, '<div class="note" id="n1"><p>1. First, see %s.</p></div>'
                                                     '<div class="note" id="n2"><p>2. Second.</p></div>' % cite(2), (3, 2), None),
                ('plain notes', one + two, '<p id="n1">1. First, see %s.</p><p id="n2">2. Second.</p>' % cite(2), (2, 2), None),
                ('a chain', one, '<p id="n1">1. First, see %s.</p><p id="n2">2. Second, see %s.</p><p id="n3">3. Third.</p>'
                 % (cite(2), cite(3)), (2, 2), None),
                ('a circle', one, '<p id="n1">1. First, see %s.</p><p id="n2">2. Second, see %s.</p>' % (cite(2), cite(1)), (2, 1), None),
                ('a two-way note first', one.replace('<a ', '<a id="r1" ') + two,
                 '<p id="n1">1. First. <a href="text.html#r1">back</a></p><p id="n2">2. Second.</p>', (2, 2),
                 [('Start', 'text.html'), ('Notes', 'notes.html')]),
                ('a paragraph opening with the reference', '<p><a type="note" href="notes.html#n1">1</a> Words.</p>' + one,
                 '<p id="n1">1. First, see %s.</p><p id="n2">2. Second.</p>' % cite(2), (2, 1), None),
                ('a first note cited once, the second at the start of a paragraph',
                 one + '<p><a type="note" href="notes.html#n2">2</a> Words.</p>',
                 '<p id="n1">1. First, see %s.</p><p id="n2">2. Second.</p>' % cite(2), (1, 1),
                 [('Start', 'text.html'), ('Notes', 'notes.html')]),
                ('a two-way note in a styled div', one.replace('<a ', '<a id="r1" ').replace(' type="note"', '') + two,
                 '<div class="footnote" id="n1"><p>1. First. <a href="text.html#r1">back</a></p></div>'
                 '<p id="n2">2. Second, see %s.</p>' % cite(1), (3, 2), None),
                ('a styled div cited from a two-way note', one.replace('<a ', '<a id="r1" ').replace(' type="note"', '') + two,
                 '<p id="n1">1. First, see %s. <a href="text.html#r1">back</a></p><div class="note" id="n2"><p>2. Second.</p></div>'
                 % cite(2), (3, 2), None),
                ('a two-way note first, a reference in a heading',
                 one.replace('<a ', '<a id="r1" ') + '<h2>Title <sup><a type="note" href="notes.html#n2">2</a></sup></h2>',
                 '<p id="n1">1. First. <a href="text.html#r1">back</a></p><p id="n2">2. Second.</p>', (2, 2),
                 [('Start', 'text.html'), ('Notes', 'notes.html')]),
                ('a superscript opening its paragraph', '<p><sup><a type="note" href="notes.html#n1">1</a></sup> Words.</p>' + two,
                 '<h1>Notes</h1><p><a id="n1">1</a>. First, see %s.</p><p id="n2">2. Second.</p>' % cite(2), (2, 2), None)):
            for version in ('3', '2'):
                with self.subTest(name, version=version):
                    src, dst, again = (self.path('%s-%s-%s.epub' % (name.replace(' ', '-'), version, x)) for x in 'abc')
                    make_epub(src, [('text.html', text), ('notes.html', notes)], toc)
                    quiet = {'log': lambda m: None, 'epub_version': version}
                    self.assertEqual(footnotes.fix_file(src, dst, **quiet), want)
                    self.assertEqual(footnotes.fix_file(dst, again, **quiet), (0, 0))

    def test_contents_built_from_plain_marker_links_does_not_hide_the_notes(self):
        # calibre builds a contents from the links of a short HTML document: "[1]" entries point at the notes
        pairs, notes, _ = self.fix([
            ('text.html', '<p>Text<a id="FNanchor_1" href="#Footnote_1">[1]</a> and more<a id="FNanchor_2" '
                          'href="#Footnote_2">[2]</a>.</p><div class="footnotes"><h3>FOOTNOTES:</h3>'
                          '<div><p><a id="Footnote_1" href="#FNanchor_1"><span>[1]</span></a> First note.</p></div>'
                          '<div><p><a id="Footnote_2" href="#FNanchor_2"><span>[2]</span></a> Second note.</p></div></div>'),
        ], [('[1]', 'text.html#Footnote_1'), ('[2]', 'text.html#Footnote_2')])
        self.assertEqual((pairs, notes), (2, 2))

    def test_superscript_reference_in_a_heading_is_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<h2>Title<sup><a id="r1" href="notes.html#n1">[1]</a></sup></h2><p>Text.</p>'),
            ('notes.html', '<p id="n1">A note. <a href="text.html#r1">Back</a></p>'),
        ])
        self.assertEqual(pairs, 1)

    def test_a_book_with_nothing_to_change_is_reported(self):
        text = '<p>Words <a id="r1" href="notes.html#n1">1</a> and <a href="notes.html#n1">1</a>.</p>'
        note = '<p id="n1"><a href="text.html#r1">1</a> The note.</p>'
        typed = [text.replace('<a ', '<a %s epub:type="noteref" ' % EP),
                 '<aside %s epub:type="footnote"%s</aside>' % (EP, note[2:-4])]
        for name, docs, version in (('reshaped in EPUB 2', [text, note], '2'), ('marked in EPUB 2', typed, '3')):
            with self.subTest(name):
                src, again, lines = self.path('a%s.epub' % version), self.path('b%s.epub' % version), []
                make_epub(src, list(zip(('text.html', 'notes.html'), docs)))
                self.assertEqual(footnotes.fix_file(src, again, log=lines.append, epub_version=version), (0, 0))
                self.assertEqual(lines, ['Pop-up Footnotes: found 2 footnote links, 1 notes, nothing to change'])

    def test_a_changed_book_is_not_reported_as_unchanged(self):
        lines = []
        make_epub(self.path('a.epub'), [('text.html', '<p>Words <a id="r1" href="notes.html#n1">1</a>.</p>'),
                                        ('notes.html', '<p id="n1">1. The note. <a href="text.html#r1">back</a></p>')])
        self.assertEqual(footnotes.fix_file(self.path('a.epub'), self.path('b.epub'), log=lines.append, epub_version='3'), (1, 1))
        self.assertEqual(lines, [])

    def test_a_note_lost_in_the_upgrade_to_epub3_is_not_reported(self):
        made, src, lines = self.path('made.epub'), self.path('a.epub'), []
        make_epub(made, [('text.html', '<p>A word<a id="r1" href="note1.html"><sup>1</sup></a> and more.</p>'),
                         ('note1.html', '<div><p><a id="pg9"></a>1 The note. <a href="text.html#r1">Back</a></p></div>')])
        page = ('</navMap><pageList><navLabel><text>Pages</text></navLabel><pageTarget id="p9" type="normal" value="9" playOrder="9">'
                '<navLabel><text>9</text></navLabel><content src="note1.html#pg9"/></pageTarget></pageList>')
        with zipfile.ZipFile(made) as old, zipfile.ZipFile(src, 'w') as new:
            for item in old.infolist():
                data = old.read(item)
                new.writestr(item, data.replace(b'</navMap>', page.encode()) if item.filename == 'toc.ncx' else data)
        self.assertEqual(footnotes.fix_file(src, self.path('b.epub'), log=lines.append, epub_version='3'), (0, 0))
        self.assertEqual(lines, [])

    def test_a_book_without_notes_is_not_reported(self):
        lines = []
        make_epub(self.path('a.epub'), [('text.html', '<p>Words <a href="notes.html#n1">see there</a>.</p>'), ('notes.html', '<p id="n1">More.</p>')])
        self.assertEqual(footnotes.fix_file(self.path('a.epub'), self.path('b.epub'), log=lines.append, epub_version='3'), (0, 0))
        self.assertEqual(lines, [])

    def test_block_holding_several_notes_is_skipped(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>A<a id="r1" href="notes.html#n1">1</a> B<a id="r2" href="notes.html#n2">2</a></p>'),
            ('notes.html', '<div><span id="n1">One. <a href="text.html#r1">^</a></span> '
                           '<span id="n2">Two. <a href="text.html#r2">^</a></span></div>'),
        ])
        self.assertEqual(pairs, 0)

    def test_definition_list_notes_become_one_aside_each(self):
        pairs, notes, dst = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#f1">[1]</a></sup>'
                          ' B<sup><a id="p2" href="notes.html#f2">[2]</a></sup></p>'),
            ('notes.html', '<dl><dt><a id="f1" href="text.html#p1">[1]</a></dt><dd><p>One.</p></dd>'
                           '<dt><a id="f2" href="text.html#p2">[2]</a></dt><dd><p>Two.</p></dd></dl>'),
        ])
        self.assertEqual((pairs, notes), (2, 2))
        docs, _ = read_docs(dst)
        self.assertNotIn('<dl', docs['notes.html'])
        self.assertEqual(count(FOOTNOTE, docs), 2)
        self.assertIn('One.', re.search(r'<aside.*?</aside>', docs['notes.html'], re.S).group(0))

    def test_calibre_fb2_output_with_titled_one_way_links(self):
        pairs, notes, dst = self.fix([
            ('text.html', '<p>Word<a href="n1.html#n_1" title="The note text."><sup>[1]</sup></a>.</p>'),
            ('n1.html', '<h1 id="n_1">1</h1><p>The note text.</p>'),
        ])
        self.assertEqual((pairs, notes), (1, 1))
        docs, _ = read_docs(dst)
        # the number heading is folded into the note as a link back, the shape a Kindle reads cleanly
        self.assertRegex(docs['n1.html'], r'<aside id="n_1" epub:type="footnote"><p><a href="text.html#[^"]+">1</a>\. The note text\.</p>')
        self.assertNotIn('<h1', docs['n1.html'])

    def test_one_way_link_without_matching_title_is_ignored(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Word<a href="n1.html#n_1" title="Something else">[1]</a>.</p>'),
            ('n1.html', '<h1 id="n_1">1</h1><p>The note text.</p>'),
        ])
        self.assertEqual(pairs, 0)


    def test_definition_list_note_with_id_on_the_description(self):
        pairs, notes, dst = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#f1">[1]</a></sup></p>'),
            ('notes.html', '<dl><dt>[1]</dt><dd id="f1"><p>One. <a href="text.html#p1">back</a></p></dd></dl>'),
        ])
        self.assertEqual((pairs, notes), (1, 1))
        docs, _ = read_docs(dst)
        self.assertNotIn('<dl', docs['notes.html'])
        self.assertRegex(docs['notes.html'], r'(?s)<aside[^>]*footnote[^>]*>.*\[1\].*One\.')

    def test_definition_list_keeps_its_own_id(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p><a href="notes.html#notes">Notes</a>. A<sup><a id="p1" href="notes.html#f1">[1]</a></sup></p>'),
            ('notes.html', '<dl id="notes"><dt><a id="f1" href="text.html#p1">[1]</a></dt><dd><p>One.</p></dd></dl>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertRegex(docs['notes.html'], r'<aside[^>]*id="notes"')

    def test_long_definition_list_note_is_skipped(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#f1">1</a></sup></p>'),
            ('notes.html', '<dl><dt><a id="f1" href="text.html#p1">1</a></dt><dd><p>%s</p></dd></dl>' % ('word ' * 1300)),
        ])
        self.assertEqual(pairs, 0)

    def test_word_link_with_a_matching_title_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>See <a href="#rust" title="Rust">Rust</a>.</p><h2 id="rust">Rust</h2><p>Rust is a language.</p>'),
        ])
        self.assertEqual(pairs, 0)

    def test_contents_before_chapters_wrapped_in_divs_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('contents.html', '<p><a id="c1" href="ch1.html#t1">I</a></p>'),
            ('ch1.html', '<div><h2 id="t1"><a href="contents.html#c1">I</a></h2><p>A short poem.</p></div>'),
        ])
        self.assertEqual(pairs, 0)

    def test_back_link_of_an_existing_note_is_not_a_reference(self):
        pairs, _, dst = self.fix([
            ('text.html', '<aside id="n1" epub:type="footnote" xmlns:epub="http://www.idpf.org/2007/ops">'
                          '<p><a id="b1" href="#r1">1</a> An old note.</p></aside>'
                          '<p>Later text<a id="r1" href="#b1">1</a>.</p>'),
        ])
        docs, _ = read_docs(dst) if pairs else ({'text.html': ''}, '')
        self.assertNotRegex(docs['text.html'], r'<a[^>]*id="b1"[^>]*noteref|<a[^>]*noteref[^>]*id="b1"')
        self.assertNotRegex(docs['text.html'], r'<aside[^>]*>(?:(?!</aside>).)*Later text')


    def test_contents_entry_with_a_back_link_in_the_chapter_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('contents.html', '<p><a id="c1" href="ch1.html#t1">1</a></p>'),
            ('ch1.html', '<div><h2 id="t1">1</h2><p>A short poem.</p><p><a href="contents.html#c1">Contents</a></p></div>'),
        ])
        self.assertEqual(pairs, 0)

    def test_figure_link_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>As <a id="r1" href="#fig1">Figure 1</a> shows.</p>'
                          '<div id="fig1"><p>Caption.</p><p><a href="#r1">Back to text</a></p></div>'),
        ])
        self.assertEqual(pairs, 0)

    def test_numbered_heading_inside_a_note_is_its_label(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Body<sup><a id="r" href="notes.html#n">1</a></sup>.</p>'),
            ('notes.html', '<section id="n"><h3><a href="text.html#r">1</a></h3><p>The note.</p></section>'),
        ])
        self.assertEqual(pairs, 1)

    def test_note_id_inside_a_description_takes_the_whole_group(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#f1">[1]</a></sup></p>'),
            ('notes.html', '<dl><dt>[1]</dt><dd><p id="f1">One. <a href="text.html#p1">back</a></p><p>Two.</p></dd></dl>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertNotIn('<dl', docs['notes.html'])
        self.assertRegex(docs['notes.html'], r'(?s)<aside[^>]*footnote[^>]*>.*\[1\].*One\..*Two\..*</aside>')

    def test_grouped_definition_list_is_left_alone(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#f1">[1]</a></sup></p>'),
            ('notes.html', '<dl><div><dt>[1]</dt><dd id="f1"><p>One. <a href="text.html#p1">back</a></p></dd></div></dl>'),
        ])
        self.assertEqual(pairs, 0)

    def test_terms_sharing_a_description_are_left_alone(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#f1">1</a></sup> B<sup><a id="p2" href="notes.html#f2">2</a></sup></p>'),
            ('notes.html', '<dl><dt><a id="f1" href="text.html#p1">1</a></dt><dt><a id="f2" href="text.html#p2">2</a></dt>'
                           '<dd><p>Both.</p></dd></dl>'),
        ])
        self.assertEqual(pairs, 0)

    def test_definition_list_language_and_direction_are_kept(self):
        _, _, dst = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#f1">[1]</a></sup></p>'),
            ('notes.html', '<dl lang="ar" dir="rtl"><dt><a id="f1" href="text.html#p1">[1]</a></dt><dd><p>One.</p></dd></dl>'),
        ])
        docs, _ = read_docs(dst)
        self.assertRegex(docs['notes.html'], r'<aside[^>]*lang="ar"')
        self.assertRegex(docs['notes.html'], r'<aside[^>]*dir="rtl"')

    def test_rejected_reciprocal_link_does_not_fall_back_to_the_title(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Read <a id="c" href="#ch" title="Introduction">1</a> first.</p>'
                          '<section><h2 id="ch"><a href="#c">Introduction</a></h2><p>Introduction text.</p></section>'),
        ])
        self.assertEqual(pairs, 0)

    def test_declared_note_of_any_tag_keeps_its_direction(self):
        pairs, _, dst = self.fix([
            ('text.html', '<div epub:type="footnote" xmlns:epub="http://www.idpf.org/2007/ops">'
                          '<p><a id="b" href="#r">1</a> An old note.</p></div>'
                          '<p>Later text<a id="r" href="#b">1</a>.</p>'),
        ])
        docs, _ = read_docs(dst) if pairs else ({'text.html': ''}, '')
        self.assertNotRegex(docs['text.html'], r'<a[^>]*id="b"[^>]*noteref|<a[^>]*noteref[^>]*id="b"')
        self.assertNotRegex(docs['text.html'], r'<aside[^>]*>(?:(?!</aside>).)*Later text')

    def test_superscript_inside_a_word_is_not_a_marker(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>See <a href="#e" title="Energy">E=mc<sup>2</sup></a>.</p>'
                          '<h2 id="e">Energy</h2><p>Energy can be measured in joules.</p>'),
        ])
        self.assertEqual(pairs, 0)

    def test_table_cell_target_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Value<a id="r" href="#n">1</a>.</p>'
                          '<section><table><tr><td id="n">x <a href="#r">back</a></td></tr></table><p>Other text.</p></section>'),
        ])
        self.assertEqual(pairs, 0)


    def chapters(self, contents):
        docs = [('contents.html', contents)]
        for i in (1, 2):
            docs.append(('ch%d.html' % i, '<section><h2 id="t%d">%d</h2><p>A short poem.</p>'
                                          '<p><a href="contents.html#c%d">Contents</a></p></section>' % (i, i, i)))
        return docs

    def test_row_of_chapter_numbers_is_not_a_note(self):
        for a, b in (('1', '2'), ('a', 'b')):
            pairs, _, _ = self.fix(self.chapters(
                '<p><a id="c1" href="ch1.html#t1">%s</a> <a id="c2" href="ch2.html#t2">%s</a></p>' % (a, b)))
            self.assertEqual(pairs, 0, (a, b))

    def test_reference_in_a_table_cell_with_text_is_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<section><table><tr><td>Revenue<sup><a id="r1" href="notes.html#n1">1</a></sup></td>'
                          '<td>12</td></tr></table></section>'),
            ('notes.html', '<div id="n1"><p>Audited. <a href="text.html#r1">back</a></p></div>'),
        ])
        self.assertEqual(pairs, 1)

    def test_contents_table_is_not_a_note(self):
        pairs, _, _ = self.fix(self.chapters(
            '<table><tr><td><a id="c1" href="ch1.html#t1">1</a></td><td>A poem</td></tr>'
            '<tr><td><a id="c2" href="ch2.html#t2">2</a></td><td>Another</td></tr></table>'))
        self.assertEqual(pairs, 0)

    def test_nested_contents_entry_is_not_a_note(self):
        pairs, _, _ = self.fix(self.chapters(
            '<ul><li><a id="c1" href="ch1.html#t1">1</a><ul><li>Part A</li></ul></li>'
            '<li><a id="c2" href="ch2.html#t2">2</a></li></ul>'))
        self.assertEqual(pairs, 0)

    def test_lowercase_word_link_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>The map is <a id="r1" href="maps.html#m1">here</a> for reference.</p>'),
            ('maps.html', '<div id="m1"><p>Map of the region.</p><p><a href="text.html#r1">Return</a></p></div>'),
        ])
        self.assertEqual(pairs, 0)

    def test_other_marker_shapes_are_notes(self):
        for marker in ('(1)', '¹', 'iv', 'a'):
            pairs, _, _ = self.fix([
                ('text.html', '<p>Body<a id="r1" href="notes.html#n1">%s</a> more.</p>' % marker),
                ('notes.html', '<div id="n1"><p>First note. <a href="text.html#r1">back</a></p></div>'),
            ])
            self.assertEqual(pairs, 1, marker)

    def test_declared_noteref_is_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Body<a id="r1" epub:type="noteref" xmlns:epub="http://www.idpf.org/2007/ops" '
                          'href="notes.html#n1">Note 1</a> more.</p>'),
            ('notes.html', '<div id="n1"><p>First note. <a href="text.html#r1">back</a></p></div>'),
        ])
        self.assertEqual(pairs, 1)

    def test_heading_under_body_with_a_back_link_is_not_a_titled_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Read <a id="r" href="#ch" title="Introduction">1</a> first.</p>'
                          '<h2 id="ch"><a href="#r">Introduction</a></h2><p>Introduction text.</p>'),
        ])
        self.assertEqual(pairs, 0)

    def test_fragment_inside_a_declared_endnote_takes_the_whole_note(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Body<sup><a id="r" href="notes.html#start">1</a></sup>.</p>'),
            ('notes.html', '<section epub:type="endnote" xmlns:epub="http://www.idpf.org/2007/ops">'
                           '<p id="start">First. <a href="text.html#r">back</a></p><p>Second.</p></section>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertRegex(docs['notes.html'], r'(?s)<aside[^>]*footnote[^>]*>.*First\..*Second\..*</aside>')

    def test_paragraph_in_a_table_cell_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Revenue<a id="r" href="#v">1</a> grew.</p>'
                          '<table><tr><td><p id="v">Revenue <a href="#r">back</a></p></td></tr></table>'),
        ])
        self.assertEqual(pairs, 0)


    def test_contents_block_with_a_heading_is_not_a_note(self):
        pairs, _, _ = self.fix(self.chapters(
            '<div><h2>Contents</h2><a id="c1" href="ch1.html#t1">1</a><br/><a id="c2" href="ch2.html#t2">2</a></div>'))
        self.assertEqual(pairs, 0)

    def test_contents_entry_with_a_paragraph_inside_is_not_a_note(self):
        pairs, _, _ = self.fix(self.chapters(
            '<ul><li><a id="c1" href="ch1.html#t1">1</a><p>Part A</p></li>'
            '<li><a id="c2" href="ch2.html#t2">2</a></li></ul>'))
        self.assertEqual(pairs, 0)

    def test_contents_line_with_a_plain_title_is_not_a_note(self):
        docs = self.chapters('<p><a id="c1" href="ch1.html#t1">1.</a> The Arrival</p>'
                             '<p><a id="c2" href="ch2.html#t2">2.</a> The Departure</p>')
        toc = [('Contents', 'contents.html'), ('The Arrival', 'ch1.html#t1'), ('The Departure', 'ch2.html')]
        pairs, _, _ = self.fix(docs, toc)
        self.assertEqual(pairs, 0)

    def test_inline_element_typed_as_a_note_keeps_its_paragraph(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Body<a id="r1" href="notes.html#n1">1</a> more.</p>'),
            ('notes.html', '<p><a id="n1" href="text.html#r1" epub:type="footnote" '
                           'xmlns:epub="http://www.idpf.org/2007/ops">1</a> The note text.</p>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertRegex(docs['notes.html'], r'(?s)<aside[^>]*footnote[^>]*>.*The note text\..*</aside>')
        self.assertNotRegex(docs['notes.html'], r'<p[^>]*>\s*<aside')

    def test_description_typed_as_a_note_is_mapped_to_its_term(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#f1">[1]</a></sup></p>'),
            ('notes.html', '<dl><dt>[1]</dt><dd id="f1" epub:type="endnote" xmlns:epub="http://www.idpf.org/2007/ops">'
                           '<p>One. <a href="text.html#p1">back</a></p></dd></dl>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertNotIn('<dl', docs['notes.html'])

    def test_footnote_on_a_number_in_a_table_cell_is_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<section><p>Results.</p><table><tr><th>Revenue</th>'
                          '<td>1,234<sup><a id="r1" href="notes.html#n1">1</a></sup></td></tr></table></section>'),
            ('notes.html', '<div id="n1"><p>Audited figure. <a href="text.html#r1">back</a></p></div>'),
        ])
        self.assertEqual(pairs, 1)

    def test_long_declared_noteref_is_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Body<a id="r1" epub:type="noteref" xmlns:epub="http://www.idpf.org/2007/ops" '
                          'href="notes.html#n1">Footnote 1</a> more.</p>'),
            ('notes.html', '<div id="n1"><p>First note. <a href="text.html#r1">back</a></p></div>'),
        ])
        self.assertEqual(pairs, 1)


    def test_reference_in_an_epigraph_is_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<div><p>Epigraph text.</p><blockquote><i>Author<a href="n1.html#n_1" title="Source.">'
                          '<sup>[1]</sup></a></i></blockquote></div>'),
            ('n1.html', '<h1 id="n_1">1</h1><p>Source.</p>'),
        ])
        self.assertEqual(pairs, 1)


    def test_contents_entry_for_the_enclosing_section_is_not_a_note(self):
        docs = [('contents.html', '<p><a id="c1" href="ch.html#h">1.</a> The Arrival</p>'),
                ('ch.html', '<section id="chapter"><h2 id="h">The Arrival</h2><p>A short poem.</p>'
                            '<p><a href="contents.html#c1">Contents</a></p></section>')]
        pairs, _, _ = self.fix(docs, [('Contents', 'contents.html'), ('The Arrival', 'ch.html#chapter')])
        self.assertEqual(pairs, 0)

    def test_text_after_a_chapter_does_not_hide_its_start(self):
        docs = [('contents.html', '<p><a id="c1" href="ch1.html#t1">1.</a> The Arrival</p>'),
                ('ch1.html', '<section><h2><span><a id="t1">1</a></span> The Arrival</h2><p>A short poem.</p>'
                             '<p><a href="contents.html#c1">Contents</a></p></section>')]
        pairs, _, _ = self.fix(docs, [('Contents', 'contents.html'), ('The Arrival', 'ch1.html')])
        self.assertEqual(pairs, 0)

    def test_percent_encoded_contents_fragment_matches(self):
        docs = [('contents.html', '<p><a id="c1" href="ch1.html#гл1">1.</a> The Arrival</p>'),
                ('ch1.html', '<p>Intro.</p><section><h2 id="гл1">1</h2><p>A short poem.</p>'
                             '<p><a href="contents.html#c1">Contents</a></p></section>')]
        pairs, _, _ = self.fix(docs, [('Contents', 'contents.html'), ('The Arrival', 'ch1.html#%D0%B3%D0%BB1')])
        self.assertEqual(pairs, 0)

    def test_notes_file_listed_in_the_contents_keeps_its_first_note(self):
        docs = [('text.html', '<p>A<a id="r1" href="notes.html#n1">1</a> and B<a id="r2" href="notes.html#n2">2</a>.</p>'),
                ('notes.html', '<p id="n1"><a href="text.html#r1">1</a> First note.</p>'
                               '<p id="n2"><a href="text.html#r2">2</a> Second note.</p>')]
        pairs, _, _ = self.fix(docs, [('Text', 'text.html'), ('Notes', 'notes.html')])
        self.assertEqual(pairs, 2)

    def test_footnote_on_a_number_in_a_wrapped_cell_or_caption_is_a_note(self):
        for cell in ('<td><p>1,234<sup><a id="r1" href="notes.html#n1">1</a></sup></p></td>',
                     '<td><div>25<sup><a id="r1" href="notes.html#n1">1</a></sup></div></td>'):
            pairs, _, _ = self.fix([
                ('text.html', '<section><p>Results.</p><table><tr><th>Revenue</th>%s</tr></table></section>' % cell),
                ('notes.html', '<div id="n1"><p>Audited figure. <a href="text.html#r1">back</a></p></div>'),
            ])
            self.assertEqual(pairs, 1, cell)
        pairs, _, _ = self.fix([
            ('text.html', '<section><p>Results.</p><table><caption>Population<sup><a id="r1" href="notes.html#n1">1</a>'
                          '</sup></caption><tr><td>25</td></tr></table></section>'),
            ('notes.html', '<div id="n1"><p>Census. <a href="text.html#r1">back</a></p></div>'),
        ])
        self.assertEqual(pairs, 1)

    def test_typed_paragraph_in_a_table_or_list_follows_the_untyped_rules(self):
        ep = 'xmlns:epub="http://www.idpf.org/2007/ops"'
        pairs, _, _ = self.fix([
            ('text.html', '<p>Revenue<a id="r" href="#n">1</a> grew.</p>'
                          '<table><tr><td><p id="n" epub:type="endnote" %s>Revenue <a href="#r">back</a></p></td></tr></table>' % ep),
        ])
        self.assertEqual(pairs, 0)
        pairs, _, dst = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#n">[1]</a></sup></p>'),
            ('notes.html', '<dl><dt>[1]</dt><dd><p id="n" epub:type="endnote" %s>One. <a href="text.html#p1">back</a></p>'
                           '<p>Second para.</p></dd></dl>' % ep),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertNotIn('<dl', docs['notes.html'])
        self.assertRegex(docs['notes.html'], r'(?s)<aside[^>]*footnote[^>]*>.*\[1\].*Second para\..*</aside>')


    def test_chapter_with_text_after_it_listed_whole_is_not_a_note(self):
        docs = [('contents.html', '<p><a id="c1" href="ch1.html#t1">1.</a> The Arrival</p>'),
                ('ch1.html', '<div><section><h2 id="t1">1</h2><p>A short poem about the arrival of spring.</p>'
                             '<p><a href="contents.html#c1">Contents</a></p></section></div>The end.')]
        pairs, _, _ = self.fix(docs, [('Contents', 'contents.html'), ('The Arrival', 'ch1.html')])
        self.assertEqual(pairs, 0)

    def test_converted_definition_list_with_typed_parts_is_stable(self):
        ep = 'xmlns:epub="http://www.idpf.org/2007/ops"'
        _, _, dst = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#f1">[1]</a></sup></p>'),
            ('notes.html', '<dl><dt>[1]</dt><dd id="f1" epub:type="endnote" %s>'
                           '<p epub:type="endnote">One. <a href="text.html#p1">back</a></p></dd></dl>' % ep),
        ])
        again = self.path('again.epub')
        self.assertEqual(footnotes.fix_file(dst, again, log=lambda m: None, epub_version='3'), (0, 0))
        docs, _ = read_docs(dst)
        self.assertEqual(count(r'<aside', docs), 1)

    def test_titled_link_to_a_contents_section_is_not_a_note(self):
        docs = [('contents.html', '<p><a id="c1" href="ch.html#h" title="The Arrival">1.</a> The Arrival</p>'),
                ('ch.html', '<section id="chapter"><h2 id="h">The Arrival</h2><p>The Arrival was late.</p></section>')]
        pairs, _, _ = self.fix(docs, [('Contents', 'contents.html'), ('The Arrival', 'ch.html#chapter')])
        self.assertEqual(pairs, 0)

    def test_declared_footnote_in_a_listed_file_is_a_note(self):
        ep = 'xmlns:epub="http://www.idpf.org/2007/ops"'
        docs = [('text.html', '<p>Body<a id="r" href="notes.html#n">1</a> more.</p>'),
                ('notes.html', '<aside id="n" epub:type="footnote" %s><p><a href="text.html#r">1</a> The note.</p></aside>' % ep)]
        pairs, _, _ = self.fix(docs, [('Text', 'text.html'), ('Notes', 'notes.html')])
        self.assertEqual(pairs, 1)

    def test_typed_aside_inside_a_glossary_definition_is_a_note(self):
        ep = 'xmlns:epub="http://www.idpf.org/2007/ops"'
        pairs, _, _ = self.fix([
            ('text.html', '<h1>Glossary</h1><dl><dt>Term1</dt><dd><p>Definition1<sup><a id="r1" href="#n1">1</a></sup>.</p>'
                          '<aside id="n1" epub:type="footnote" %s><p><a href="#r1">1</a> Note 1.</p></aside></dd>'
                          '<dt>Term2</dt><dd><p>Definition2.</p></dd></dl>' % ep),
        ])
        self.assertEqual(pairs, 1)

    def test_contents_entry_for_a_wrapper_around_the_chapter_is_not_a_note(self):
        docs = [('contents.html', '<p><a id="c1" href="ch.html#h">1.</a> The Arrival</p>'),
                ('ch.html', '<div id="chapter"><section><h2 id="h">The Arrival</h2><p>A short poem.</p>'
                            '<p><a href="contents.html#c1">Contents</a></p></section></div>')]
        pairs, _, _ = self.fix(docs, [('Contents', 'contents.html'), ('The Arrival', 'ch.html#chapter')])
        self.assertEqual(pairs, 0)

    def test_contents_table_with_punctuated_numbers_is_not_a_note(self):
        pairs, _, _ = self.fix(self.chapters(
            '<table><tr><td><p><a id="c1" href="ch1.html#t1">1</a>.</p></td><td><p>A poem</p></td></tr>'
            '<tr><td><a id="c2" href="ch2.html#t2">2</a>.</td><td>Another</td></tr></table>'))
        self.assertEqual(pairs, 0)


    def test_heading_note_stops_at_a_following_section(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Word<a href="n.html#n" title="Note text."><sup>[1]</sup></a>.</p>'),
            ('n.html', '<h1 id="n">1</h1><p>Note text.</p><section id="next"><h1>Appendix</h1><p>Appendix text.</p></section>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertNotRegex(docs['n.html'], r'(?s)<aside.*Appendix.*</aside>')

    def test_plain_type_attributes_in_an_epub_are_not_markup(self):
        # what converting an AZW3 the plugin fixed back to EPUB leaves behind
        pairs, _, dst = self.fix([
            ('text.html', '<p>Body<a id="r1" type="noteref" href="notes.html#n1"><sup>[1]</sup></a> more.</p>'),
            ('notes.html', '<aside id="n1" type="footnote"><p>A note. <a href="text.html#r1">back</a></p></aside>'),
        ])
        self.assertEqual(pairs, 1)
        docs, opf = read_docs(dst)
        self.assertEqual(count(NOTEREF, docs), 1)
        self.assertRegex(opf, r'<package[^>]*version="3.0"')

    def test_plain_note_type_inside_a_converted_list_is_removed(self):
        _, _, dst = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#f1">[1]</a></sup></p>'),
            ('notes.html', '<dl><dt>[1]</dt><dd id="f1" type="endnote"><p>One. <a href="text.html#p1">back</a></p></dd></dl>'),
        ])
        docs, _ = read_docs(dst)
        self.assertNotIn('type="endnote"', docs['notes.html'])

    def test_short_chapter_with_text_after_it_listed_whole_is_not_a_note(self):
        docs = [('contents.html', '<p><a id="c1" href="ch1.html#t1">1.</a> The Arrival</p>'
                                  '<p><a id="c2" href="ch2.html#t2">2.</a> The Departure</p>')]
        for i in (1, 2):
            docs.append(('ch%d.html' % i, '<div><section><h2 id="t%d">%d</h2><p>A short poem.</p>'
                                          '<p><a href="contents.html#c%d">Contents</a></p></section></div>The end.' % (i, i, i)))
        pairs, _, _ = self.fix(docs, [('Contents', 'contents.html'), ('One', 'ch1.html'), ('Two', 'ch2.html')])
        self.assertEqual(pairs, 0)

    def test_long_first_note_in_a_listed_notes_file_is_a_note(self):
        docs = [('text.html', '<p>A<a id="r1" href="notes.html#n1">1</a> and B<a id="r2" href="notes.html#n2">2</a>.</p>'),
                ('notes.html', '<p id="n1"><a href="text.html#r1">1</a> %s</p>'
                               '<p id="n2"><a href="text.html#r2">2</a> Short.</p>' % ('A long note. ' * 40))]
        pairs, _, _ = self.fix(docs, [('Text', 'text.html'), ('Notes', 'notes.html')])
        self.assertEqual(pairs, 2)

    def test_contents_entry_for_the_body_id_is_not_a_note(self):
        docs = [('contents.html', '<p><a id="c1" href="ch.html#h">1.</a> The Arrival</p>'),
                ('ch.html', '<section><h2 id="h">The Arrival</h2><p>A short poem.</p>'
                            '<p><a href="contents.html#c1">Contents</a></p></section>')]
        src, dst = self.path('in.epub'), self.path('out.epub')
        make_epub(src, docs, [('Contents', 'contents.html'), ('The Arrival', 'ch.html#chapter')])
        with zipfile.ZipFile(src) as z:
            files = {n: z.read(n) for n in z.namelist()}
        files['ch.html'] = files['ch.html'].replace(b'<body>', b'<body id="chapter">')
        with zipfile.ZipFile(src, 'w') as z:
            for n, data in files.items():
                z.writestr(n, data, compress_type=zipfile.ZIP_STORED if n == 'mimetype' else zipfile.ZIP_DEFLATED)
        self.assertEqual(footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3'), (0, 0))


    def test_chapter_with_its_own_footnote_listed_whole_stays_a_chapter(self):
        docs = [('contents.html', '<p><a id="c1" href="ch1.html#t1">1.</a> The Arrival</p>'
                                  '<p><a id="c2" href="ch2.html#t2">2.</a> The Departure</p>'),
                ('ch1.html', '<section><h2 id="t1">1</h2><p>%s<a id="r1" href="#n1"><sup>1</sup></a>.</p>'
                             '<p><a href="contents.html#c1">Contents</a></p></section>'
                             '<p id="n1"><a href="#r1">1</a> A note.</p>' % ('Prose. ' * 50)),
                ('ch2.html', '<section><h2 id="t2">2</h2><p>Prose.</p><p><a href="contents.html#c2">Contents</a></p></section>')]
        pairs, _, dst = self.fix(docs, [('Contents', 'contents.html'), ('One', 'ch1.html'), ('Two', 'ch2.html')])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertNotIn('noteref', docs['contents.html'])
        self.assertIn('noteref', docs['ch1.html'])

    def test_heading_note_keeps_a_titled_poem(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Word<a href="n.html#n_1" title="The translation of the verse follows."><sup>[1]</sup></a>.</p>'),
            ('n.html', '<h2 id="n_1">1</h2><p>The translation of the verse follows.</p>'
                       '<blockquote><div><h3>Autumn</h3><p>Leaves fall.</p></div></blockquote><p>Translated by the author.</p>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertRegex(docs['n.html'], r'(?s)<aside[^>]*>.*Autumn.*Translated by the author\..*</aside>')

    def test_plain_types_in_an_epub_still_shape_the_note(self):
        # an AZW3 the plugin fixed, converted back to EPUB: the aside and the long reference keep plain types
        pairs, _, dst = self.fix([
            ('text.html', '<p>A<a id="r1" type="noteref" href="notes.html#n1">Footnote 1</a> more.</p>'),
            ('notes.html', '<aside type="footnote"><div id="n1"><a href="text.html#r1">[1]</a></div>'
                           '<div><p>One.</p></div></aside>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertEqual(count(r'<aside', docs), 1)
        self.assertEqual(count(FOOTNOTE, docs), 1)
        self.assertEqual(count(NOTEREF, docs), 1)

    def test_body_contents_target_ignores_whitespace(self):
        docs = [('text.html', '<p>Read <a href="ch.html#h" title="Arrival at dawn.">1</a> first.</p>'),
                ('ch.html', '<h1 id="h">1</h1><p>Arrival at dawn.</p>')]
        src, dst = self.path('in.epub'), self.path('out.epub')
        make_epub(src, docs, [('Text', 'text.html'), ('Arrival', 'ch.html#chapter')])
        with zipfile.ZipFile(src) as z:
            files = {n: z.read(n) for n in z.namelist()}
        files['ch.html'] = files['ch.html'].replace(b'<body>', b'<body id="chapter">')
        with zipfile.ZipFile(src, 'w') as z:
            for n, data in files.items():
                z.writestr(n, data, compress_type=zipfile.ZIP_STORED if n == 'mimetype' else zipfile.ZIP_DEFLATED)
        self.assertEqual(footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3'), (0, 0))


    def test_large_notes_file_is_fast(self):
        import time
        n = 3000
        refs = ''.join('<p>Text %d<a id="r%d" href="notes.html#n%d">%d</a>.</p>' % (i, i, i, i) for i in range(n))
        notes = '<section>' + ''.join('<p id="n%d"><a href="text.html#r%d">%d</a> %s</p>' % (i, i, i, 'x' * 85)
                                      for i in range(n)) + '</section>'
        start = time.time()
        pairs, _, _ = self.fix([('text.html', refs), ('notes.html', notes)])
        self.assertEqual(pairs, n)
        self.assertLess(time.time() - start, 10)

    def test_anchor_after_text_in_a_chapter_heading(self):
        docs = [('contents.html', '<p><a id="c1" href="ch1.html#h1">1.</a> The Arrival</p>'
                                  '<p><a id="c2" href="ch2.html#h2">2.</a> The Departure</p>')]
        for i in (1, 2):
            docs.append(('ch%d.html' % i, '<section><h1>Chapter <span id="h%d">%d</span></h1><p>A short poem.</p>'
                                          '<p><a href="contents.html#c%d">Contents</a></p></section>' % (i, i, i)))
        pairs, _, _ = self.fix(docs, [('Contents', 'contents.html'), ('One', 'ch1.html'), ('Two', 'ch2.html')])
        self.assertEqual(pairs, 0)

    def test_heading_note_keeps_a_subtitle(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Word<a href="n.html#n_1" title="The first part of the note."><sup>[1]</sup></a>.</p>'),
            ('n.html', '<h1 id="n_1">1</h1><p>The first part of the note.</p><h5 class="subtitle">Second letter</h5>'
                       '<p>Text after the subtitle.</p>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertRegex(docs['n.html'], r'(?s)<aside[^>]*>.*Second letter.*Text after the subtitle\..*</aside>')

    def test_heading_note_stops_at_a_following_titled_block(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Word<a href="n.html#n" title="Note text."><sup>[1]</sup></a>.</p>'),
            ('n.html', '<h2 id="n">1</h2><p>Note text.</p><div id="appendix"><h1>Appendix</h1><p>Reference table.</p></div>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertNotRegex(docs['n.html'], r'(?s)<aside.*Appendix.*</aside>')

    def test_footnote_in_a_navigation_document_with_a_chapter(self):
        src, dst = self.path('in.epub'), self.path('out.epub')
        make_epub(src, [('book.html', '<nav epub:type="toc" xmlns:epub="http://www.idpf.org/2007/ops"><ol><li>'
                                      '<a href="book.html#ch">Chapter</a></li></ol></nav>'
                                      '<h1 id="ch">Chapter</h1><p>Body<a id="r1" href="#n1"><sup>1</sup></a> more.</p>'
                                      '<p id="n1"><a href="#r1">1</a> The note.</p>')], nav='book.html')
        self.assertEqual(footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3')[0], 1)


    def test_heading_note_stops_at_the_next_fb2_body(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Word<a href="n.html#n_1" title="The first note text."><sup>[1]</sup></a>.</p>'),
            ('n.html', '<h1 id="n_1">1</h1><p>The first note text.</p><hr/><h4>comments</h4><p>About the comments.</p>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertNotRegex(docs['n.html'], r'(?s)<aside.*comments.*</aside>')

    def test_calibre_docx_footnotes_are_notes(self):
        notes = ''.join('<dl id="note_%d" class="footnote"><dt>[<a href="text.html#back_note_%d">\u2190%d</a>]</dt>'
                        '<dd><p>Footnote %d text.</p></dd></dl>' % (i, i, i, i) for i in (1, 2))
        pairs, notes_n, dst = self.fix([
            ('text.html', '<p>One<sup><a id="back_note_1" href="notes.html#note_1" class="noteref">1</a></sup> and '
                          'two<sup><a id="back_note_2" href="notes.html#note_2" class="noteref">2</a></sup>.</p>'),
            ('notes.html', notes),
        ])
        self.assertEqual((pairs, notes_n), (2, 2))
        docs, _ = read_docs(dst)
        self.assertNotIn('<dl', docs['notes.html'])
        self.assertRegex(docs['notes.html'], r'<aside[^>]*id="note_1"')

    def test_link_in_a_chapter_navigation_block_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('first.html', '<p>Text.</p><nav><ol><li>Next section <a id="r" href="second.html#scene">2</a></li></ol></nav>'),
            ('second.html', '<p>Intro.</p><div id="scene"><p>The scene. <a href="first.html#r">Back</a></p></div>'),
        ])
        self.assertEqual(pairs, 0)

    def test_large_notes_list_is_fast(self):
        import time
        n = 3000
        refs = ''.join('<p>Text %d<sup><a id="r%d" href="notes.html#n%d">%d</a></sup>.</p>' % (i, i, i, i) for i in range(n))
        notes = '<dl>' + ''.join('<dt><a id="n%d" href="text.html#r%d">%d</a></dt><dd><p>%s</p></dd>' % (i, i, i, 'x' * 85)
                                 for i in range(n)) + '</dl>'
        start = time.time()
        pairs, _, _ = self.fix([('text.html', refs), ('notes.html', notes)])
        self.assertEqual(pairs, n)
        self.assertLess(time.time() - start, 10)


    def test_titled_note_whose_heading_is_in_the_contents_is_a_note(self):
        # calibre's AZW3 output lists every FB2 note heading in the contents by its id
        docs = [('text.html', '<p>Word<a href="n.html#n_1" title="The note text."><sup>[1]</sup></a>.</p>'),
                ('n.html', '<h1 id="n_1">1</h1><p>The note text.</p>')]
        pairs, _, _ = self.fix(docs, [('Text', 'text.html'), ('1', 'n.html#n_1')])
        self.assertEqual(pairs, 1)

    def test_heading_note_stops_at_an_untitled_note(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>One<a href="n.html#n_1" title="First note."><sup>[1]</sup></a> and '
                          'two<a href="n.html#n_2" title="Second note."><sup>[2]</sup></a>.</p>'),
            ('n.html', '<h1 id="n_1">1</h1><p>First note.</p><div><a id="n_2"></a></div><p>Second note.</p>'),
        ])
        docs, _ = read_docs(dst)
        self.assertNotRegex(docs['n.html'], r'(?s)<aside[^>]*n_1[^>]*>(?:(?!</aside>).)*Second note')

    def test_definition_list_visibility_attributes_are_kept(self):
        _, _, dst = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#n">[1]</a></sup></p>'),
            ('notes.html', '<dl id="n" hidden="hidden" style="color: navy"><dt><a href="text.html#p1">[1]</a></dt>'
                           '<dd><p>One.</p></dd></dl>'),
        ])
        docs, _ = read_docs(dst)
        self.assertRegex(docs['notes.html'], r'<aside[^>]*hidden="hidden"')
        self.assertRegex(docs['notes.html'], r'<aside[^>]*style="color: navy"')


    def test_titled_cross_reference_to_a_listed_chapter_is_not_a_note(self):
        # calibre's FB2 conversion titles every link, cross-references included
        for chapter in ('<section id="chapter"><h2 id="h">The Arrival</h2><p>The Arrival was late.</p></section>',
                        '<h2 id="h">The Arrival</h2><p>The Arrival was late.</p>'):
            docs = [('text.html', '<p>See chapter <a href="ch.html#h" title="The Arrival">2</a> for more.</p>'),
                    ('ch.html', chapter)]
            pairs, _, _ = self.fix(docs, [('Text', 'text.html'), ('The Arrival', 'ch.html#h')])
            self.assertEqual(pairs, 0, chapter)

    def test_empty_hidden_attribute_is_kept(self):
        _, _, dst = self.fix([
            ('text.html', '<p>A<sup><a id="p1" href="notes.html#n">[1]</a></sup></p>'),
            ('notes.html', '<dl id="n" hidden=""><dt><a href="text.html#p1">[1]</a></dt><dd><p>One.</p></dd></dl>'),
        ])
        docs, _ = read_docs(dst)
        self.assertRegex(docs['notes.html'], r'<aside[^>]*hidden=""')

    def test_heading_note_keeps_a_titled_subsection_listed_in_the_inline_contents(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p><a href="n.html#TOC_2">Letter</a></p>'
                          '<p>Word<a href="n.html#n_1" title="The first note."><sup>[1]</sup></a>.</p>'),
            ('n.html', '<h2 id="n_1">1</h2><p>The first note.</p><h3><a id="TOC_2"></a>Letter</h3><p>Text of the letter.</p>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertRegex(docs['n.html'], r'(?s)<aside[^>]*>.*Text of the letter\..*</aside>')

    def test_page_list_link_does_not_cut_a_note(self):
        pairs, _, dst = self.fix([
            ('text.html', '<nav epub:type="page-list" xmlns:epub="http://www.idpf.org/2007/ops"><ol><li>'
                          '<a href="n.html#pg12">12</a></li></ol></nav>'
                          '<p>Word<a href="n.html#n_1" title="First para."><sup>[1]</sup></a>.</p>'),
            ('n.html', '<h1 id="n_1">1</h1><p>First para.</p><p>Second <span id="pg12"></span>para.</p><p>Third para.</p>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertRegex(docs['n.html'], r'(?s)<aside[^>]*>.*Third para\..*</aside>')


    def test_titled_cross_reference_to_a_chapter_listed_whole_is_not_a_note(self):
        for chapter in ('<h2 id="ch2">2</h2><p>The train arrived.</p><p>Everyone left.</p>',
                        '<section id="ch2"><h2>2</h2><p>The train arrived.</p></section>',
                        '<p id="ch2">The train arrived.</p><p>Everyone left.</p>'):
            docs = [('text.html', '<p>See chapter <a href="ch.html#ch2" title="The train arrived.">2</a> for more.</p>'),
                    ('ch.html', chapter)]
            pairs, _, _ = self.fix(docs, [('Text', 'text.html'), ('Chapter 2', 'ch.html')])
            self.assertEqual(pairs, 0, chapter)

    def test_marker_titled_inline_contents_entry_does_not_cut_a_note(self):
        pairs, _, dst = self.fix([
            ('text.html', '<ul><li><a href="n.html#TOC_2">1</a></li></ul>'
                          '<p>Word<a href="n.html#n_1" title="The first note."><sup>[1]</sup></a>.</p>'),
            ('n.html', '<h2 id="n_1">1</h2><p>The first note.</p><h3><a id="TOC_2"></a>1</h3><p>Text of the second part.</p>'),
        ])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertRegex(docs['n.html'], r'(?s)<aside[^>]*>.*Text of the second part\..*</aside>')


    def test_titled_cross_reference_to_a_deep_section_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<h1>Part</h1><h2>Chapter</h2><h3>Section</h3><h4>Item 2</h4><p>See item '
                          '<a href="#s3" title="The train arrived.">3</a> below.</p>'
                          '<h4 id="s3">Item 3</h4><p>The train arrived.</p><p>Everyone left.</p>'),
        ])
        self.assertEqual(pairs, 0)

    def test_superscript_reference_on_a_number_is_a_note(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>One<a href="n.html#n_1" title="The first note."><sup>[1]</sup></a>.</p>'
                          '<p>1914<a href="n.html#n_2" title="The second note."><sup>[2]</sup></a></p>'),
            ('n.html', '<h1 id="n_1">1</h1><p>The first note.</p><div><a id="n_2"></a></div><p>The second note.</p>'),
        ])
        docs, _ = read_docs(dst)
        self.assertNotRegex(docs['n.html'], r'(?s)<aside[^>]*n_1[^>]*>(?:(?!</aside>).)*second note')

    def test_two_way_superscript_on_a_bare_number_is_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>1914<sup><a id="r1" href="notes.html#n1">1</a></sup></p>'),
            ('notes.html', '<div id="n1"><p>The year. <a href="text.html#r1">back</a></p></div>'),
        ])
        self.assertEqual(pairs, 1)

    def test_large_index_block_is_fast(self):
        import time
        n = 3000
        index = '<div>' + ''.join('Topic %d, <a href="text.html#p%d">%d</a><br/>' % (i, i, i) for i in range(n)) + '</div>'
        text = ''.join('<p id="p%d">Paragraph %d.</p>' % (i, i) for i in range(n))
        start = time.time()
        self.fix([('text.html', text), ('index.html', index)])
        self.assertLess(time.time() - start, 10)


    def test_doubly_superscript_fb2_note_is_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Word<a href="n.html#n_1" title="The note text."><sup><sup>[1]</sup></sup></a>.</p>'),
            ('n.html', '<h1 id="n_1">1</h1><p>The note text.</p>'),
        ])
        self.assertEqual(pairs, 1)

    def test_superscript_around_a_titled_link_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>See item <sup><a href="#s3" title="The bus left.">3</a></sup>.</p>'
                          '<h4 id="s3">Item 3</h4><p>The bus left.</p><p>Everyone stayed.</p>'),
        ])
        self.assertEqual(pairs, 0)


    def test_notes_sharing_one_long_block_are_fast(self):
        import time
        n = 2000
        refs = ''.join('<p>Text %d<a id="r%d" href="notes.html#n%d">%d</a>.</p>' % (i, i, i, i) for i in range(n))
        notes = '<div>' + ''.join('<span id="n%d"><a href="text.html#r%d">%d</a> %s</span><br/>' % (i, i, i, 'x' * 40)
                                  for i in range(n)) + '</div>'
        start = time.time()
        pairs, _, _ = self.fix([('text.html', refs), ('notes.html', notes)])
        self.assertEqual(pairs, 0)
        self.assertLess(time.time() - start, 10)

    def test_marker_split_across_superscripts_is_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Body<a id="r1" href="notes.html#n1"><sup>[</sup><sup>*</sup><sup>]</sup></a> more.</p>'),
            ('notes.html', '<div id="n1"><p>A note. <a href="text.html#r1">back</a></p></div>'),
        ])
        self.assertEqual(pairs, 1)


    def test_index_entry_into_a_page_anchor_inside_a_note_keeps_the_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>A<a id="r1" href="notes.html#n1">1</a> and B<a id="r2" href="notes.html#n2">2</a>.</p>'),
            ('notes.html', '<p id="n1"><a href="text.html#r1">1</a> First note that runs <span id="page_233"></span>over a page.</p>'
                           '<p id="n2"><a href="text.html#r2">2</a> Second note.</p>'),
            ('index.html', '<p>Smith, John, <a href="notes.html#page_233">233</a></p>'),
        ])
        self.assertEqual(pairs, 2)

    def test_note_with_a_nested_note_keeps_its_pop_up(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>A<a id="r1" href="notes.html#n1">1</a> and B<a id="r2" href="notes.html#n2">2</a>.</p>'),
            ('notes.html', '<p id="n1"><a href="text.html#r1">1</a> Author note<a id="r3" href="#n3">*</a>.</p>'
                           '<p id="n2"><a href="text.html#r2">2</a> Second note.</p>'
                           '<p id="n3">Translator: see <a href="#r3">*</a> above.</p>'),
        ])
        docs, _ = read_docs(dst)
        self.assertRegex(docs['notes.html'], r'<aside[^>]*id="n1"')

    def test_marker_split_across_indented_superscripts_is_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Body<a id="r1" href="notes.html#n1">\n    <sup>[</sup>\n    <sup>*</sup>\n    '
                          '<sup>]</sup>\n    </a> more.</p>'),
            ('notes.html', '<div id="n1"><p>A note. <a href="text.html#r1">back</a></p></div>'),
        ])
        self.assertEqual(pairs, 1)


    def test_reference_id_on_a_wrapper_or_a_preceding_anchor(self):
        # calibre's MOBI 6 input: <sup><small id><a></a></small></sup>, or <a id></a><a href>[3]</a>
        pairs, _, _ = self.fix([
            ('text.html', '<p>Body<sup><small id="f1"><a href="notes.html#n1"><span>1</span></a></small></sup> and '
                          'plain<a id="f2"></a><a href="notes.html#n2">[2]</a>.</p>'),
            ('notes.html', '<p id="n1"><a href="text.html#f1">1</a> First note.</p>'
                           '<p id="n2"><a href="text.html#f2">2</a> Second note.</p>'),
        ])
        self.assertEqual(pairs, 2)

    def test_contents_built_from_the_footnote_links_is_ignored(self):
        # calibre's Word input without heading styles lists each footnote link in the contents
        notes = ''.join('<dl id="note_%d" class="footnote"><dt>[<a href="text.html#back_note_%d">\u2190%d</a>]</dt>'
                        '<dd><p>Footnote %d text.</p></dd></dl>' % (i, i, i, i) for i in (1, 2))
        docs = [('text.html', '<p>One<sup><a id="back_note_1" href="n1.html#note_1">1</a></sup> and '
                              'two<sup><a id="back_note_2" href="n2.html#note_2">2</a></sup>.</p>'),
                ('n1.html', notes.split('</dl>')[0] + '</dl>'), ('n2.html', notes.split('</dl>')[1] + '</dl>')]
        pairs, _, _ = self.fix(docs, [('Unknown', 'text.html'), ('1', 'n1.html#note_1'), ('2', 'n2.html')])
        self.assertEqual(pairs, 2)


    def test_chapter_titled_with_a_number_keeps_its_contents_protection(self):
        docs = [('contents.html', '<p><a id="c1" href="ch1.html#t1">1.</a> The Arrival</p>'
                                  '<p><a id="c2" href="ch2.html#t2">2.</a> The Departure</p>')]
        for i in (1, 2):
            docs.append(('ch%d.html' % i, '<div><h2 id="t%d">%d</h2><p>A short poem.</p>'
                                          '<p><a href="contents.html#c%d">Contents</a></p></div>' % (i, i, i)))
        for toc in ([('1.', 'ch1.html#t1'), ('2.', 'ch2.html#t2')], [('1.', 'ch1.html'), ('2.', 'ch2.html')]):
            pairs, _, _ = self.fix(docs, [('Contents', 'contents.html')] + toc)
            self.assertEqual(pairs, 0, toc)

    def test_chapter_with_its_own_superscript_footnote_stays_a_chapter(self):
        docs = [('contents.html', '<p><a id="c1" href="ch1.html#t1">1.</a> The Arrival</p>'
                                  '<p><a id="c2" href="ch2.html#t2">2.</a> The Departure</p>'),
                ('ch1.html', '<div><h2 id="t1">1</h2><p>A poem<sup><a id="r1" href="#n1">1</a></sup>.</p>'
                             '<p><a href="contents.html#c1">Contents</a></p></div><p id="n1"><a href="#r1">1</a> Its note.</p>'),
                ('ch2.html', '<div><h2 id="t2">2</h2><p>A poem.</p><p><a href="contents.html#c2">Contents</a></p></div>')]
        pairs, _, dst = self.fix(docs, [('Contents', 'contents.html'), ('1', 'ch1.html'), ('2', 'ch2.html')])
        self.assertEqual(pairs, 1)
        docs, _ = read_docs(dst)
        self.assertNotIn('noteref', docs['contents.html'])

    def test_empty_anchor_before_a_superscript_wrapper(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Body<a id="back"></a><sup><a href="notes.html#n">1</a></sup> more.</p>'),
            ('notes.html', '<p id="n"><a href="text.html#back">1</a> The note.</p>'),
        ])
        self.assertEqual(pairs, 1)


    def test_endnote_back_links_do_not_unprotect_numbered_chapters(self):
        docs = [('contents.html', '<p><a id="c1" href="ch1.html#t1">1</a> Poem one</p>'
                                  '<p><a id="c2" href="ch2.html#t2">2</a> Poem two</p>')]
        for i in (1, 2):
            docs.append(('ch%d.html' % i, '<div class="poem"><h2 id="t%d">%d</h2><p>A poem<sup><a id="r%d" '
                                          'href="notes.html#n%d">%d</a></sup>.</p><p><a href="contents.html#c%d">Contents</a></p>'
                                          '</div>' % (i, i, i, i, i, i)))
        docs.append(('notes.html', ''.join('<p id="n%d"><sup><a href="ch%d.html#r%d">%d</a></sup> Note %d.</p>'
                                           % (i, i, i, i, i) for i in (1, 2))))
        pairs, _, dst = self.fix(docs, [('Contents', 'contents.html'), ('1', 'ch1.html'), ('2', 'ch2.html'), ('Notes', 'notes.html')])
        out, _ = read_docs(dst)
        self.assertNotIn('noteref', out['contents.html'])
        self.assertNotIn('<aside', out['ch1.html'] + out['ch2.html'])
        self.assertEqual(count(FOOTNOTE, out), 2)

    def test_single_file_with_a_link_built_contents_gets_its_notes(self):
        docs = [('text.html', '<p>Claim<sup><a id="fnref1" href="#fn1">1</a></sup> and more<sup><a id="fnref2" href="#fn2">2</a></sup>.</p>'
                              '<ol><li id="fn1">First note. <a href="#fnref1">\u21a9</a></li>'
                              '<li id="fn2">Second note. <a href="#fnref2">\u21a9</a></li></ol>')]
        pairs, _, _ = self.fix(docs, [('1', 'text.html#fn1'), ('2', 'text.html#fn2')])
        self.assertEqual(pairs, 2)


    def test_endnotes_before_their_chapters_in_reading_order(self):
        # calibre's HTML input follows links, so the notes file can come before later chapters
        pairs, _, _ = self.fix([
            ('ch1.html', '<p>One<sup><a id="r1" href="notes.html#n1">1</a></sup>.</p>'),
            ('notes.html', '<p id="n1"><sup><a href="ch1.html#r1">1</a></sup> Note one.</p>'
                           '<p id="n2"><sup><a href="ch2.html#r2">2</a></sup> Note two.</p>'),
            ('ch2.html', '<p>Two<sup><a id="r2" href="notes.html#n2">2</a></sup>.</p>'),
        ])
        self.assertEqual(pairs, 2)


    def endnotes_book(self, back, ref_target='n'):
        """ch1, notes, ch2 in reading order, as calibre's HTML input can arrange them."""
        docs = [('ch1.html', '<p>A poem with words<sup><a id="r1" href="notes.html#%s1">1</a></sup>.</p>' % ref_target)]
        docs.append(('notes.html', ''.join(back % {'i': i} for i in (1, 2))))
        docs.append(('ch2.html', '<p>Another poem<sup><a id="r2" href="notes.html#%s2">2</a></sup>.</p>' % ref_target))
        pairs, _, dst = self.fix(docs)
        return pairs, read_docs(dst)[0] if pairs else {}

    def test_plain_back_link_before_the_chapter_is_not_the_reference(self):
        pairs, docs = self.endnotes_book('<p><a id="n%(i)d" href="ch%(i)d.html#r%(i)d">%(i)d</a>. Note %(i)d.</p>')
        self.assertEqual(pairs, 2)
        self.assertNotIn('<aside', docs['ch1.html'] + docs['ch2.html'])

    def test_superscript_label_back_link_before_the_chapter_is_not_the_reference(self):
        pairs, docs = self.endnotes_book('<p id="n%(i)d"><sup><a id="b%(i)d" href="ch%(i)d.html#r%(i)d">%(i)d</a></sup> Note %(i)d.</p>',
                                         ref_target='b')
        self.assertEqual(pairs, 2)
        self.assertNotIn('<aside', docs['ch1.html'] + docs['ch2.html'])

    def test_back_link_to_a_whole_paragraph_is_not_a_reference(self):
        pairs, _, dst = self.fix([
            ('chapter.html', '<p>Intro.</p><p id="p">Chapter prose<sup><a href="notes.html#n">1</a></sup> and more.</p>'),
            ('notes.html', '<p><a id="n" href="chapter.html#p">1</a> The note.</p>'),
        ], [('Chapter', 'chapter.html')])
        docs = read_docs(dst)[0] if pairs else {'chapter.html': ''}
        self.assertNotIn('<aside', docs['chapter.html'])

    def test_back_link_with_an_id_before_the_chapter(self):
        pairs, _, _ = self.fix([
            ('notes.html', '<h1>Notes</h1><p id="nn">The note. <a id="n" href="chapter.html#r">Back</a></p>'),
            ('chapter.html', '<p>Text<sup><a id="r" href="notes.html#n">1</a></sup> more.</p>'),
        ], [('Chapter', 'chapter.html')])
        self.assertEqual(pairs, 1)

    def test_endnote_back_link_to_a_poem_start_keeps_its_protection(self):
        docs = [('contents.html', '<p><a id="c1" href="ch1.html#t1">1</a> Poem one</p><p><a id="c2" href="ch2.html#t2">2</a> Poem two</p>')]
        for i in (1, 2):
            docs.append(('ch%d.html' % i, '<div class="poem"><h2 id="t%d">%d</h2><p>A poem<sup><a id="r%d" href="notes.html#n%d">%d</a>'
                                          '</sup>.</p><p><a href="contents.html#c%d">Contents</a></p></div>' % (i, i, i, i, i, i)))
        docs.append(('notes.html', ''.join('<p id="n%d"><sup><a href="ch%d.html#t%d">%d</a></sup> Note %d.</p>' % (i, i, i, i, i)
                                           for i in (1, 2))))
        pairs, _, dst = self.fix(docs, [('Contents', 'contents.html'), ('1', 'ch1.html'), ('2', 'ch2.html'), ('Notes', 'notes.html')])
        out = read_docs(dst)[0] if pairs else {'ch1.html': '', 'ch2.html': '', 'contents.html': ''}
        self.assertNotIn('<aside', out['ch1.html'] + out['ch2.html'])
        self.assertNotIn('noteref', out['contents.html'])


    def test_css_styled_reference_with_a_superscript_label(self):
        ep = 'xmlns:epub="http://www.idpf.org/2007/ops"'
        for ref in ('<a id="r1" class="fn" href="notes.html#f1">1</a>',
                    '<a id="r1" class="fn" epub:type="noteref" %s href="notes.html#f1">1</a>' % ep):
            pairs, _, dst = self.fix([
                ('ch1.html', '<h2>1</h2><p>A short poem, number 1, with words.%s</p>' % ref),
                ('notes.html', '<h1>Notes</h1><p><sup><a id="f1" href="ch1.html#r1">1</a></sup> Note on poem 1.</p>'),
            ], [('One', 'ch1.html#x')])
            docs = read_docs(dst)[0]
            self.assertNotIn('<aside', docs['ch1.html'], ref)
            self.assertIn('<aside', docs['notes.html'], ref)

    def test_plain_reference_with_a_superscript_label_and_no_back_id(self):
        pairs, _, _ = self.fix([
            ('ch1.html', '<p>Text<a id="r1" href="notes.html#n1">[1]</a> more.</p>'),
            ('notes.html', '<h1>Notes</h1><p id="n1"><sup><a href="ch1.html#r1">1</a></sup> Note.</p>'),
        ], [('One', 'ch1.html#x')])
        self.assertEqual(pairs, 1)

    def test_trailing_note_link_to_a_poem_start_keeps_its_protection(self):
        ep = 'xmlns:epub="http://www.idpf.org/2007/ops"'
        for note in ('<aside epub:type="footnote" %s><p>A note about the first poem. <sup><a href="ch1.html#t1">1</a></sup></p></aside>' % ep,
                     '<p id="n1">A note about the first poem. <sup><a href="ch1.html#t1">1</a></sup></p>'):
            docs = [('contents.html', '<p><a id="c1" href="ch1.html#t1">1</a> Poem one</p>'),
                    ('ch1.html', '<div class="poem"><h2 id="t1">1</h2><p>Verse.</p><p><a href="contents.html#c1">Contents</a></p></div>'),
                    ('notes.html', note)]
            src, dst = self.path('in.epub'), self.path('out.epub')
            make_epub(src, docs, [('Contents', 'contents.html'), ('1', 'ch1.html'), ('Notes', 'notes.html')])
            footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3')
            if os.path.exists(dst):
                out = read_docs(dst)[0]
                self.assertNotIn('noteref', out['contents.html'], note)
                self.assertNotIn('<aside', out['ch1.html'], note)
                os.remove(dst)

    def test_plain_back_link_with_an_id_and_a_plain_reference(self):
        pairs, _, _ = self.fix([
            ('notes.html', '<h1>Notes</h1><p id="nn">The note. <a id="n" href="chapter.html#r">Back</a></p>'),
            ('chapter.html', '<p>Text<a id="r" href="notes.html#n">[1]</a> more.</p>'),
        ], [('Chapter', 'chapter.html')])
        self.assertEqual(pairs, 1)

    def test_image_before_a_reference_is_content(self):
        docs = [('text.html', '<p><img src="plate.jpg" alt="Plate"/><sup><a id="r" href="notes.html#n">1</a></sup></p>'),
                ('notes.html', '<h1>Credits</h1><p id="n"><a href="text.html#r">1</a> Photo credit.</p>')]
        pairs, _, _ = self.fix(docs, [('Text', 'text.html'), ('1', 'notes.html#n')])
        self.assertEqual(pairs, 1)

    def test_comment_before_prose_does_not_make_a_label(self):
        pairs, _, dst = self.fix([
            ('ch1.html', '<h1>One</h1><p>Opening.</p><p><!-- p. 12 -->Chapter prose<sup><a id="r1" href="notes.html#f1">1</a>'
                         '</sup> more.</p>'),
            ('notes.html', '<h1>Notes</h1><p>The note text. <sup><a id="f1" href="ch1.html#r1">1</a></sup></p>'),
        ])
        docs = read_docs(dst)[0] if pairs else {'ch1.html': ''}
        self.assertNotIn('<aside', docs['ch1.html'])


    def test_declared_noteref_decides_a_symmetric_pair(self):
        ep = 'xmlns:epub="http://www.idpf.org/2007/ops"'
        pairs, _, dst = self.fix([
            ('notes.html', '<h1>Notes</h1><p>The note text <a id="f1" href="ch.html#r1">[1]</a> here.</p>'),
            ('ch.html', '<p>Text <a id="r1" epub:type="noteref" %s href="notes.html#f1">[1]</a> more.</p>' % ep),
        ], [('Chapter', 'ch.html')])
        docs = read_docs(dst)[0] if pairs else {'ch.html': '', 'notes.html': ''}
        self.assertNotIn('<aside', docs['ch.html'])
        self.assertIn('<aside', docs['notes.html'])


    def test_poem_with_its_id_on_the_wrapper_keeps_its_protection(self):
        docs = [('contents.html', '<p><a id="c1" href="ch1.html#t1">1</a> Poem one</p>'),
                ('ch1.html', '<div class="poem" id="t1"><h2>1</h2><p>Verse.</p><p><a href="contents.html#c1">Contents</a></p></div>'),
                ('notes.html', '<p id="n1">A note about the first poem. <sup><a href="ch1.html#t1">1</a></sup></p>')]
        src, dst = self.path('in.epub'), self.path('out.epub')
        make_epub(src, docs, [('Contents', 'contents.html'), ('1', 'ch1.html'), ('Notes', 'notes.html')])
        footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3')
        if os.path.exists(dst):
            out = read_docs(dst)[0]
            self.assertNotIn('noteref', out['contents.html'])
            self.assertNotIn('<aside', out['ch1.html'])

    def test_figure_does_not_make_its_section_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<section><h2>Intro</h2><p>See Figure <a id="ref" href="#plate">1</a> for detail.</p></section>'
                          '<section id="analysis"><h2 id="h">Analysis</h2><p>Prose before.</p>'
                          '<figure id="plate"><img src="p.jpg" alt=""/><figcaption>A plate. <a href="#ref">Back</a></figcaption></figure>'
                          '<p>Prose after.</p></section>'),
        ], [('Analysis', 'text.html#h')])
        self.assertEqual(pairs, 0)

    def test_word_reference_opening_its_paragraph_is_a_note(self):
        notes = ''.join('<dl id="note_%d" class="footnote"><dt>[<a href="text.html#back_note_%d">\u2190%d</a>]</dt>'
                        '<dd><p>Footnote %d text.</p></dd></dl>' % (i, i, i, i) for i in (1, 2))
        docs = [('text.html', '<p><sup><a id="back_note_1" href="notes.html#note_1">1</a></sup> opens the paragraph.</p>'
                              '<p>Inside prose<sup><a id="back_note_2" href="notes.html#note_2">2</a></sup>.</p>'),
                ('notes.html', notes)]
        pairs, _, _ = self.fix(docs, [('Unknown', 'text.html'), ('1', 'notes.html#note_1'), ('2', 'notes.html#note_2')])
        self.assertEqual(pairs, 2)

    def test_label_id_in_a_list_item_takes_the_whole_item(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Text<sup><a id="r" href="notes.html#n">1</a></sup> more.</p>'),
            ('notes.html', '<ol><li><p><a id="n" href="text.html#r">1</a> First paragraph.</p><p>Second paragraph.</p></li></ol>'),
        ])
        self.assertEqual(pairs, 1)
        docs = read_docs(dst)[0]
        self.assertRegex(docs['notes.html'], r'(?s)<li[^>]*footnote[^>]*>.*Second paragraph\..*</li>')

    def test_note_ids_on_headings_with_a_link_built_contents(self):
        docs = [('index.html', '<p>Claim<sup><a id="r1" href="notes.html#fn1">1</a></sup> and more<sup><a id="r2" '
                               'href="notes.html#fn2">2</a></sup>.</p>'),
                ('notes.html', ''.join('<div class="fn"><h4 id="fn%d"><a href="index.html#r%d">%d</a></h4><p>Note %d.</p></div>'
                                       % (i, i, i, i) for i in (1, 2)))]
        pairs, _, _ = self.fix(docs, [('Text', 'index.html'), ('1', 'notes.html'), ('2', 'notes.html#fn2')])
        self.assertEqual(pairs, 2)

    def test_superscript_back_arrow_does_not_outrank_a_plain_reference(self):
        pairs, _, _ = self.fix([
            ('ch1.html', '<p>Text<a id="r1" href="notes.html#n1">[1]</a> more.</p>'),
            ('notes.html', '<h1>Notes</h1><p id="n1">Note. <a href="ch1.html#r1"><sup>\u21a9</sup></a></p>'),
        ], [('One', 'ch1.html#x')])
        self.assertEqual(pairs, 1)


    def test_name_anchor_references_with_a_link_built_contents(self):
        docs = [('index.html', '<h1>An essay</h1><p>Claim<a id="r1" href="#f1"><sup>1</sup></a> and more'
                               '<a id="r2" href="#f2"><sup>2</sup></a>.</p>'
                               '<p><a id="f1" href="#r1">1</a>. The first footnote.</p>'
                               '<p><a id="f2" href="#r2">2</a>. The second footnote.</p>')]
        pairs, _, _ = self.fix(docs, [('1', 'index.html#f1'), ('2', 'index.html#f2')])
        self.assertEqual(pairs, 2)

    def test_contents_with_numbers_after_the_titles_protects_the_poems(self):
        docs = [('contents.html', '<p>Poem one <a id="c1" href="ch1.html#t1">1</a></p>')]
        for chapter in ('<div class="poem"><h2 id="t1">1</h2><p>Verse.</p><p><a href="contents.html#c1">Contents</a></p></div>',
                        '<div class="poem" id="t1"><h2>1</h2><p>Verse.</p><p><a href="contents.html#c1">Contents</a></p></div>'):
            book = docs + [('ch1.html', chapter),
                           ('notes.html', '<p>A note about the first poem. <sup><a href="ch1.html#t1">1</a></sup></p>')]
            src, dst = self.path('in.epub'), self.path('out.epub')
            make_epub(src, book, [('Contents', 'contents.html'), ('1', 'ch1.html'), ('Notes', 'notes.html')])
            footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3')
            if os.path.exists(dst):
                out = read_docs(dst)[0]
                self.assertNotIn('<aside', out['ch1.html'], chapter)
                os.remove(dst)

    def test_numbered_section_with_a_figure_is_not_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<section><h2>Intro</h2><p>See Figure <a id="ref" href="#plate">1</a> for detail.</p></section>'
                          '<section id="analysis"><h2 id="h">2</h2><p>Prose before.</p>'
                          '<figure id="plate"><img src="p.jpg" alt=""/><figcaption>A plate. <a href="#ref">Back</a></figcaption></figure>'
                          '<p>Prose after.</p></section>'),
        ], [('2', 'text.html#h')])
        self.assertEqual(pairs, 0)

    def test_opening_plain_reference_to_a_declared_note(self):
        ep = 'xmlns:epub="http://www.idpf.org/2007/ops"'
        pairs, _, _ = self.fix([
            ('text.html', '<p><a id="r" href="notes.html#n">[1]</a> Opening words of a paragraph.</p>'),
            ('notes.html', '<aside id="n" epub:type="footnote" %s><p><a href="text.html#r">1</a> The note.</p></aside>' % ep),
        ])
        self.assertEqual(pairs, 1)

    def test_empty_anchor_before_a_numbered_label_heading(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Body<sup><a id="r" href="notes.html#n">1</a></sup>.</p>'),
            ('notes.html', '<section><a id="n"></a><h3><a href="text.html#r">1</a></h3><p>The note.</p></section>'),
        ])
        self.assertEqual(pairs, 1)


    def test_calibre_generated_contents_page_does_not_protect_note_entries(self):
        notes = ''.join('<dl id="note_%d" class="footnote"><dt>[<a href="text.html#back_note_%d">\u2190%d</a>]</dt>'
                        '<dd><p>Footnote %d text.</p></dd></dl>' % (i, i, i, i) for i in (1, 2))
        docs = [('text.html', '<p>One<sup><a id="back_note_1" href="notes.html#note_1">1</a></sup> and '
                              'two<sup><a id="back_note_2" href="notes.html#note_2">2</a></sup>.</p>'),
                ('notes.html', notes),
                ('toc.html', '<ul><li><a href="notes.html#note_1">1</a></li><li><a href="notes.html#note_2">2</a></li></ul>')]
        src, dst = self.path('in.epub'), self.path('out.epub')
        make_epub(src, docs, [('Text', 'text.html'), ('1', 'notes.html#note_1'), ('2', 'notes.html#note_2')])
        with zipfile.ZipFile(src) as z:
            files = {n: z.read(n) for n in z.namelist()}
        files['toc.html'] = files['toc.html'].replace(b'<body>', b'<body id="calibre_generated_inline_toc">')
        with zipfile.ZipFile(src, 'w') as z:
            for n, data in files.items():
                z.writestr(n, data, compress_type=zipfile.ZIP_STORED if n == 'mimetype' else zipfile.ZIP_DEFLATED)
        self.assertEqual(footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3')[0], 2)

    def test_note_with_a_table_inside_is_a_note(self):
        pairs, _, _ = self.fix([
            ('text.html', '<p>Body<sup><a id="r" href="notes.html#n">1</a></sup>.</p>'),
            ('notes.html', '<section id="n"><h3><a href="text.html#r">1</a></h3><p>The note.</p>'
                           '<table><tr><td>1914</td><td>12</td></tr></table></section>'),
        ])
        self.assertEqual(pairs, 1)


    # A Kindle ignores footnote markup in sideloaded books and shows a note from its target up to the next link,
    # so notes are reshaped the way Amazon's guidelines show them: the number first, as the link back.

    def tidy(self, notes_html, text_html=None):
        text_html = text_html or '<p>Body<sup><a id="r1" href="notes.html#n1">[1]</a></sup> and more<sup><a id="r2" href="notes.html#n2">[2]</a></sup>.</p>'
        pairs, _, dst = self.fix([('text.html', text_html), ('notes.html', notes_html)])
        return pairs, (read_docs(dst)[0]['notes.html'] if pairs else '')

    def test_number_heading_and_word_back_link_become_a_leading_number_link(self):
        pairs, notes = self.tidy('<h1>1</h1><div id="n1"><p>First note.</p><p><a href="text.html#r1">Вернуться</a></p></div>'
                                 '<h1>2</h1><div id="n2"><p>Second note.</p><p><a href="text.html#r2">Back</a></p></div>')
        self.assertEqual(pairs, 2)
        self.assertNotIn('<h1', notes)
        self.assertNotIn('Вернуться', notes)
        self.assertNotIn('Back', notes)
        self.assertRegex(notes, r'<aside[^>]*id="n1"[^>]*><p><a href="text.html#r1">1</a>\. First note\.</p></aside>')

    def test_heading_ids_survive_as_anchors(self):
        _, notes = self.tidy('<h1 id="toc1"><a id="toc1b"></a>1</h1><div id="n1"><p>First note. <a href="text.html#r1">^</a></p></div>'
                             '<h1>2</h1><div id="n2"><p>Second note. <a href="text.html#r2">^</a></p></div>')
        self.assertIn('id="toc1"', notes)
        self.assertIn('id="toc1b"', notes)

    def test_inline_back_link_at_the_end_is_dropped(self):
        _, notes = self.tidy('<div id="n1"><p>First note (нем.)<a href="text.html#r1">Вернуться</a></p></div>'
                             '<div id="n2"><p>Second note.<a href="text.html#r2">Вернуться</a></p></div>')
        self.assertNotIn('Вернуться', notes)
        self.assertIn('First note (нем.)', notes)

    def test_number_label_is_kept_and_a_second_run_changes_nothing(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Body<sup><a id="r1" href="notes.html#n1">1</a></sup>.</p>'),
            ('notes.html', '<div id="n1"><p><a href="text.html#r1">1</a>. The note.</p></div>'),
        ])
        self.assertEqual(pairs, 1)
        self.assertIn('<a href="text.html#r1">1</a>. The note.', read_docs(dst)[0]['notes.html'])
        again = self.path('again.epub')
        self.assertEqual(footnotes.fix_file(dst, again, log=lambda m: None, epub_version='3'), (0, 0))

    def test_reference_without_an_id_gets_one_for_the_number_link(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Word<a href="n1.html#n_1" title="The note text."><sup>[1]</sup></a>.</p>'),
            ('n1.html', '<h1 id="n_1">1</h1><p>The note text.</p>'),
        ])
        docs = read_docs(dst)[0]
        rid = re.search(r'<a [^>]*id="([^"]+)"[^>]*noteref|<a [^>]*noteref[^>]*id="([^"]+)"', docs['text.html'])
        self.assertIsNotNone(rid)
        self.assertIn('href="text.html#%s"' % (rid.group(1) or rid.group(2)), docs['n1.html'])

    def test_second_paragraph_of_a_note_stays_in_the_note(self):
        _, notes = self.tidy('<h1>1</h1><div id="n1"><p>First paragraph.</p><p>Second paragraph.</p>'
                             '<p><a href="text.html#r1">Back</a></p></div>'
                             '<h1>2</h1><div id="n2"><p>Other.</p><p><a href="text.html#r2">Back</a></p></div>')
        self.assertRegex(notes, r'(?s)<aside[^>]*id="n1"[^>]*>.*First paragraph\..*Second paragraph\..*</aside>')

    def test_book_marked_by_an_earlier_version_is_tidied(self):
        ep = 'xmlns:epub="http://www.idpf.org/2007/ops"'
        pairs, notes = self.tidy('<h1>1</h1><aside id="n1" epub:type="footnote" %s><p>First.</p><p><a href="text.html#r1">Back</a></p></aside>'
                                 '<h1>2</h1><aside id="n2" epub:type="footnote" %s><p>Second.</p><p><a href="text.html#r2">Back</a></p></aside>' % (ep, ep),
                                 '<p>Body<sup><a id="r1" epub:type="noteref" %s href="notes.html#n1">[1]</a></sup> and '
                                 'more<sup><a id="r2" epub:type="noteref" %s href="notes.html#n2">[2]</a></sup>.</p>' % (ep, ep))
        self.assertEqual(pairs, 2)
        self.assertNotIn('Back', notes)
        self.assertNotIn('<h1', notes)


    def tidy_twice(self, docs, toc=None):
        """Fix the book, check a second run changes nothing, and return the first run's pairs and documents."""
        pairs, _, dst = self.fix(docs, toc)
        again = self.path('again.epub')
        if pairs:
            self.assertEqual(footnotes.fix_file(dst, again, log=lambda m: None, epub_version='3'), (0, 0))
        return pairs, (read_docs(dst)[0] if pairs else {})

    def test_back_link_that_carries_the_note_id_keeps_the_id(self):
        pairs, docs = self.tidy_twice([
            ('chapter.html', '<p>Text<sup><a id="r" href="notes.html#n">1</a></sup> more.</p>'),
            ('notes.html', '<h1>Notes</h1><p id="nn">The note. <a id="n" href="chapter.html#r">Back</a></p>'),
        ], [('Chapter', 'chapter.html')])
        self.assertEqual(pairs, 1)
        self.assertIn('id="n"', docs['notes.html'])
        self.assertNotIn('Back', docs['notes.html'])

    def test_word_label_with_an_arrow_stays_the_label(self):
        notes = ''.join('<dl id="note_%d" class="footnote"><dt>[<a href="text.html#back_note_%d">\u2190%d</a>]</dt>'
                        '<dd><p>Footnote %d text.</p></dd></dl>' % (i, i, i, i) for i in (1, 2))
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>One<sup><a id="back_note_1" href="notes.html#note_1">1</a></sup> and '
                          'two<sup><a id="back_note_2" href="notes.html#note_2">2</a></sup>.</p>'),
            ('notes.html', notes)])
        self.assertEqual(pairs, 2)
        self.assertIn('\u21901</a>]', docs['notes.html'])
        self.assertNotIn('[]', docs['notes.html'])

    def test_generated_reference_ids_are_unique(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>A<a href="a.html#n" title="Ibid."><sup>[1]</sup></a> and B<a href="b.html#n" title="Ibid."><sup>[2]</sup></a>.</p>'),
            ('a.html', '<h1 id="n">1</h1><p>Ibid.</p>'), ('b.html', '<h1 id="n">2</h1><p>Ibid.</p>'),
        ])
        ids = re.findall(r' id="([^"]+)"', docs['text.html'])
        self.assertEqual(len(ids), len(set(ids)))

    def test_back_link_inside_the_text_is_kept(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>Body<sup><a id="r1" href="notes.html#n1">1</a></sup>.</p>'),
            ('notes.html', '<div id="n1"><p>See <a href="text.html#r1">the original passage</a> for the full quotation.</p></div>'),
        ])
        self.assertIn('the original passage', docs['notes.html'])

    def test_image_beside_a_back_link_is_kept(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>Body<sup><a id="r1" href="notes.html#n1">1</a></sup>.</p>'),
            ('notes.html', '<div id="n1"><p>Signed:</p><p><img src="s.png" alt="Signature"/><a href="text.html#r1">Back</a></p></div>'),
        ])
        self.assertIn('<img', docs['notes.html'])

    def test_text_directly_in_the_note_gets_the_number_first(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>Body<sup><a id="r" href="notes.html#n">1</a></sup>.</p>'),
            ('notes.html', '<div id="n">First sentence.<p>Second sentence. <a href="text.html#r">Back</a></p></div>'),
        ])
        self.assertRegex(docs['notes.html'], r'<aside[^>]*><a href="text.html#r">1</a>\. First sentence\.')

    def test_note_opening_with_a_citation_link_gets_the_number_first(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>Body<sup><a id="r1" href="notes.html#n1">1</a></sup>.</p>'),
            ('notes.html', '<div id="n1"><p><a href="http://archive.example/cat">Archive catalogue</a>, item 4. '
                           '<a href="text.html#r1">Back</a></p></div>'),
        ])
        self.assertRegex(docs['notes.html'], r'<a href="text.html#r1">1</a>[^<]*<a href="http://archive.example/cat">')

    def test_number_heading_opening_the_note_is_folded(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>A<sup><a id="r1" href="notes.html#n1">1</a></sup> and B<sup><a id="r2" href="notes.html#n2">2</a></sup>.</p>'),
            ('notes.html', '<div id="n1"><h3>1</h3><p>One. <a href="text.html#r1">Back</a></p></div>'
                           '<div id="n2"><h3>2</h3><p>Two. <a href="text.html#r2">Back</a></p></div>'),
        ])
        self.assertNotIn('<h3', docs['notes.html'])
        self.assertEqual(docs['notes.html'].count('>1</a>'), 1)

    def test_word_label_from_the_reference_is_stable(self):
        for marker in ('A', 'Footnote 1'):
            ep = 'xmlns:epub="http://www.idpf.org/2007/ops"'
            pairs, docs = self.tidy_twice([
                ('text.html', '<p>Body<sup><a id="r1" epub:type="noteref" %s href="notes.html#n1">%s</a></sup>.</p>' % (ep, marker)),
                ('notes.html', '<div id="n1"><p>One. <a href="text.html#r1">Back</a></p></div>'),
            ])
            self.assertNotIn('. .', docs['notes.html'], marker)

    def test_plain_number_at_the_start_is_linked_not_repeated(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>Body<sup><a id="r1" href="notes.html#n1">1</a></sup>.</p>'),
            ('notes.html', '<p id="n1">1. One. <a href="text.html#r1">Back</a></p>'),
        ])
        self.assertRegex(docs['notes.html'], r'<a href="text.html#r1">1\.</a> One\.')
        self.assertNotIn('1. 1.', docs['notes.html'])


    def test_note_that_is_only_its_back_link_keeps_its_text(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>Body<sup><a id="r1" href="notes.html#n1">1</a></sup>.</p>'),
            ('notes.html', '<div id="n1"><p><a href="text.html#r1">1. The whole note text.</a></p></div>'),
        ])
        self.assertEqual(pairs, 1)
        self.assertIn('The whole note text.', docs['notes.html'])

    def test_number_link_at_the_end_moves_to_the_start(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>Body<sup><a id="r1" href="notes.html#n1">[1]</a></sup>.</p>'),
            ('notes.html', '<div id="n1"><p>One.</p><p><a href="text.html#r1">[1]</a></p></div>'),
        ])
        self.assertRegex(docs['notes.html'], r'<aside[^>]*><p><a href="text.html#r1">1</a>\. One\.</p></aside>')

    def test_text_after_an_empty_anchor_gets_the_number_first(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>Body<sup><a id="r1" href="notes.html#n1">1</a></sup>.</p>'),
            ('notes.html', '<div id="n1"><p><a id="x"></a>One. <a href="text.html#r1">Back</a></p></div>'),
        ])
        self.assertRegex(docs['notes.html'], r'<a id="x"\s*/?>(</a>)?<a href="text.html#r1">1</a>\. One\.')


    def aside_texts(self, doc):
        from lxml import etree
        return [footnotes.norm(footnotes.text_of(x)) for x in etree.fromstring(doc.encode()).findall('.//{*}aside')]

    def test_chapter_with_a_number_heading_is_not_a_note(self):
        story = ('<section %s id="s"><h1 id="h">1</h1><p>First line of the story.</p>'
                 '<p>Second paragraph. <a href="text.html#r">Back</a></p></section>')
        text = ('text.html', '<p>See chapter <a id="r" href="story.html#s">1</a> for more.</p>')
        for name, attrs, toc in [
                ('typed and listed', EP + ' epub:type="chapter"', [('Chapter One', 'story.html#h')]),
                ('typed', EP + ' epub:type="chapter"', None),
                ('listed by its heading', '', [('Chapter One', 'story.html#h')])]:
            with self.subTest(name=name):
                self.assertEqual(self.fix([text, ('story.html', story % attrs)], toc)[:2], (0, 0))

    def test_section_the_book_types_is_not_a_note(self):
        for name, href, tag, attrs in [
                ('whole file', 'ch.html', 'section', EP + ' epub:type="chapter"'),
                ('role', 'ch.html#c', 'section', 'role="doc-chapter" id="c"'),
                ('appendix', 'ch.html#c', 'div', EP + ' epub:type="appendix" id="c"')]:
            with self.subTest(name=name):
                docs = [('text.html', '<p>See <a id="r" href="%s"><sup>1</sup></a> there.</p>' % href),
                        ('ch.html', '<%s %s><p>Chapter prose here. <a href="text.html#r">Back</a></p></%s>' % (tag, attrs, tag))]
                self.assertEqual(self.fix(docs)[:2], (0, 0))

    def test_whole_file_link_to_a_body_typed_as_a_chapter_is_not_a_note(self):
        docs = [('text.html', '<p>See chapter <a id="r" href="ch.html"><sup>1</sup></a> there.</p>'),
                ('ch.html', '<p>Chapter prose here. <a href="text.html#r">Back</a></p>')]
        plain, src, dst = self.path('plain.epub'), self.path('typed.epub'), self.path('typed-out.epub')
        make_epub(plain, docs)
        with zipfile.ZipFile(plain) as old, zipfile.ZipFile(src, 'w') as new:
            for item in old.infolist():
                data = old.read(item.filename)
                if item.filename == 'ch.html':
                    data = data.replace(b'<body>', ('<body %s epub:type="chapter">' % EP).encode())
                new.writestr(item, data)
        self.assertEqual(footnotes.fix_file(plain, self.path('plain-out.epub'), log=lambda m: None, epub_version='3'), (1, 1))
        self.assertEqual(footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3'), (0, 0))

    def test_note_container_with_a_number_heading_listed_by_number_is_a_note(self):
        docs = [('text.html', '<p>Body<sup><a id="r" href="notes.html#n">1</a></sup> text.</p>'),
                ('notes.html', '<div id="n"><h3 id="h">1</h3><p>The note text.</p><p><a href="text.html#r">Back</a></p></div>')]
        self.assertEqual(self.fix(docs, [('Start', 'text.html'), ('1', 'notes.html#h')])[:2], (1, 1))

    def test_declared_back_link_is_not_a_reference(self):
        docs = [('text.html', '<p>Introduction.</p><p><a id="r" href="notes.html#n"><sup>1</sup></a> The chapter opens '
                              'with these words.</p>'),
                ('notes.html', '<p class="footnote">This is a footnote. <a id="n" role="doc-backlink" href="text.html#r">1</a></p>')]
        pairs, notes, dst = self.fix(docs)
        self.assertEqual((pairs, notes), (1, 1))
        out = read_docs(dst)[0]
        self.assertNotIn('<aside', out['text.html'])
        self.assertRegex(out['text.html'], r'<a [^>]*id="r"[^>]*epub:type="noteref"|<a [^>]*epub:type="noteref"[^>]*id="r"')
        self.assertNotIn('noteref', out['notes.html'])
        self.assertEqual(self.aside_texts(out['notes.html']), ['1. This is a footnote.'])

    def test_declared_reference_without_words_around_it_is_marked(self):
        note = ('<aside class="footnote" id="n" role="doc-footnote"><span class="label">[<a role="doc-backlink" '
                'href="#r">1</a>]</span><p>The note text here.</p></aside>')
        ref = '<a href="#n" id="r" role="doc-noteref">[1]</a>'
        for name, body in [('cell', '<table><tr><td><p><a href="http://example.org/">decimal</a> %s</p></td></tr></table>'),
                           ('linked word', '<p><a href="http://example.org/">decimal</a> %s</p>'),
                           ('alone', '<p>%s</p>')]:
            with self.subTest(name):
                docs = [('text.html', '<p>Some ordinary prose before.</p>' + body % ref + '<p>More prose after.</p>' + note)]
                pairs, notes, dst = self.fix(docs)
                self.assertEqual((pairs, notes), (1, 1))
                out = read_docs(dst)[0]['text.html']
                self.assertRegex(out, r'<a [^>]*id="r"[^>]*epub:type="noteref"|<a [^>]*epub:type="noteref"[^>]*id="r"')
                self.assertEqual(out.count('epub:type="footnote"'), 1)

    def test_reference_without_words_around_it_needs_both_ends_declared(self):
        aside = '<aside id="n" role="doc-footnote"><p>The note text here.</p></aside>'
        for name, ref, note in [
                ('note not declared', '<a href="#n" id="r" role="doc-noteref">[1]</a>', '<p id="n">1 The note text here.</p>'),
                ('reference not declared', '<a href="#n" id="r">[1]</a>', aside),
                ('a phrase, not a label', '<a href="#n" id="r" role="doc-noteref">French accents</a>', aside)]:
            with self.subTest(name):
                docs = [('text.html', '<p>Some ordinary prose before.</p><p>%s</p><p>More prose after.</p>%s' % (ref, note))]
                self.assertEqual(self.fix(docs)[:2], (0, 0))

    def test_note_opening_with_its_mark_in_a_link_to_the_text_gets_no_second_mark(self):
        for mark, opener in [('\u2020', '<span class="notemark">\u2020</span> 1:3'), ('1', '1'), ('[2]', '2. 1:3'), ('a', '[a]')]:
            for version in ('3', '2'):
                with self.subTest(mark=mark, version=version):
                    # (a long verse: the reference comes well after the place the note links back to, and long
                    # text follows the raised reference)
                    docs = [('text.html', '<p><span id="v3">3 </span>The verse %s<sup><a href="#n" %s epub:type="noteref">%s</a></sup> '
                                          'goes on %s.</p><aside %s epub:type="footnote" id="n"><p><a href="#v3">%s</a> '
                                          '<span>The note.</span></p></aside>'
                                          % ('runs long. ' * 250, EP, mark, 'with more words ' * 300, EP, opener))]
                    src, dst = self.path('in.epub'), self.path('marked-%s-%d.epub' % (version, len(opener)))
                    make_epub(src, docs)
                    footnotes.fix_file(src, dst, log=lambda m: None, epub_version=version)
                    out = read_docs(dst)[0]['text.html'] if os.path.exists(dst) else XHTML % docs[0][1]
                    note = re.sub(r'<[^>]+>', '', out[out.index('<aside'):out.index('</aside>')])
                    self.assertEqual(' '.join(note.split()), re.sub(r'<[^>]+>', '', opener) + ' The note.')

    def test_note_opening_with_its_mark_in_a_link_elsewhere_in_the_text_still_gets_its_number(self):
        # the link reads like the note's mark but leads to the bibliography, or to a place far before the reference
        ref = '<p>Body<a id="r" href="#n" %s epub:type="noteref">[1]</a> text goes on.</p>' % EP
        note = '<aside %s epub:type="footnote" id="n"><p><a href="#bib1">[1]</a> provides the source.</p></aside>' % EP
        for name, body in [('after the reference', ref + note + '<p id="bib1">[1] A. Author, A Book.</p>'),
                           ('an earlier anchor with the same name', '<p><a name="bib1"/>Words.</p>' + ref + note +
                            '<p id="bib1">[1] A. Author, A Book.</p>'),
                           ('far before it', '<p id="bib1">[1] A. Author, A Book.</p><p>%s</p>' % ('Long prose. ' * 500) + ref + note)]:
            with self.subTest(name):
                pairs, notes, dst = self.fix([('text.html', body)])
                self.assertEqual((pairs, notes), (1, 1))
                self.assertEqual(self.aside_texts(read_docs(dst)[0]['text.html']), ['1. [1] provides the source.'])

    def test_note_opening_with_a_link_that_is_not_its_mark_still_gets_its_number(self):
        for name, opener in [('another document', '<a href="other.html#x">1 Corinthians</a> says so.'),
                             ('another label', '<a href="text.html#top">12</a> is not this note\'s number.'),
                             ('a word', '<a href="text.html#top">1st</a> of all, a note.')]:
            with self.subTest(name):
                docs = [('text.html', '<p id="top">Body<a href="notes.html#n" %s epub:type="noteref">1</a> text goes on.</p>' % EP),
                        ('other.html', '<p id="x">Another chapter.</p>'),
                        ('notes.html', '<aside %s epub:type="footnote" id="n"><p>%s</p></aside>' % (EP, opener))]
                pairs, notes, dst = self.fix(docs)
                self.assertEqual((pairs, notes), (1, 1))
                self.assertEqual(self.aside_texts(read_docs(dst)[0]['notes.html']), ['1. ' + re.sub(r'<[^>]+>', '', opener)])

    WRAPPED_TEXT = ('text.html', '<p>A line of the poem<a id="r1" class="fnanchor" href="notes.html#n1">[1]</a> and another'
                                 '<a id="r2" class="fnanchor" href="notes.html#n2">[2]</a> in running text.</p>')

    def wrapped(self, first, second='<div class="footnote"><p><a id="n2"/><a href="text.html#r2">[2]</a> The second note.</p></div>',
                version='3'):
        docs = [self.WRAPPED_TEXT, ('notes.html', first + second)]
        src, dst = self.path('in.epub'), self.path('wrapped-%s-%d.epub' % (version, len(self._testMethodName + first)))
        make_epub(src, docs)
        counts = footnotes.fix_file(src, dst, log=lambda m: None, epub_version=version)
        if version == '3':
            self.check_invariants(docs, dst)
        return counts, read_docs(dst if os.path.exists(dst) else src)[0]['notes.html']

    def test_note_wrapper_with_several_blocks_is_one_note(self):
        first = ('<div class="footnote"><p><a id="n1"/><a href="text.html#r1">[1]</a> Byron supplies the omission, and writes:</p>'
                 '<blockquote><div><p>"Do not omit words."</p></div></blockquote><!-- a comment --><p>In the MS. the line ran:</p>'
                 '<div class="poem"><span>"To send his soul."</span></div><hr/><p>The last remark.</p></div>')
        counts, out = self.wrapped(first)
        self.assertEqual(counts, (2, 2))
        self.assertEqual(self.aside_texts(out), ['[1] Byron supplies the omission, and writes:"Do not omit words."In the MS. the '
                                                 'line ran:"To send his soul."The last remark.', '[2] The second note.'])
        from lxml import etree
        wrapper = etree.fromstring(out.encode()).find('.//{*}div[@class="footnote"]')
        self.assertEqual([footnotes.local(x) for x in wrapper if isinstance(x.tag, str)], ['aside'])
        # without footnote markup the paragraphs stay as they are, and a second run changes nothing
        counts, out = self.wrapped(first, version='2')
        self.assertNotIn('<aside', out)
        self.assertIn('<blockquote><div><p>"Do not omit words."</p></div></blockquote>', out)

    def test_note_cut_short_by_an_earlier_version_is_completed(self):
        first = ('<div class="footnote"><aside %s epub:type="footnote" id="n1"><a href="text.html#r1">[1]</a> He writes:</aside>'
                 '<blockquote><p>"Do not omit words."</p></blockquote><p>The last remark.</p></div>' % EP)
        counts, out = self.wrapped(first)
        self.assertEqual(self.aside_texts(out), ['[1] He writes:"Do not omit words."The last remark.', '[2] The second note.'])

    def test_wrapper_that_is_not_one_note_keeps_its_paragraphs_apart(self):
        cut = ['[1] The first note.', '[2] The second note.']
        second = '<p><a id="n2"/><a href="text.html#r2">[2]</a> The second note.</p>'
        counts, out = self.wrapped('<div class="footnote"><p><a id="n1"/><a href="text.html#r1">[1]</a> The first note.</p>%s</div>'
                                   % second, second='')
        self.assertEqual((counts, self.aside_texts(out)), ((2, 2), cut))
        for name, first in [
                ('a heading', '<div class="footnote"><p><a id="n1"/><a href="text.html#r1">[1]</a> The first note.</p>'
                              '<h3>Appendix</h3><p>Its prose.</p></div>'),
                ('not a note wrapper', '<div class="chapter"><p><a id="n1"/><a href="text.html#r1">[1]</a> The first note.</p>'
                                       '<p>Ordinary prose of the chapter.</p></div>'),
                ('words before the note', '<div class="footnote"><p>Skip notes</p><p><a id="n1"/><a href="text.html#r1">[1]</a> '
                                          'The first note.</p><p>More prose.</p></div>'),
                ('loose text', '<div class="footnote"><p><a id="n1"/><a href="text.html#r1">[1]</a> The first note.</p>'
                               'Loose words.<p>More prose.</p></div>'),
                ('too long', '<div class="footnote"><p><a id="n1"/><a href="text.html#r1">[1]</a> The first note.</p>'
                             '<p>%s</p></div>' % ('Very long prose. ' * 400))]:
            with self.subTest(name):
                counts, out = self.wrapped(first)
                self.assertEqual(counts, (2, 2))
                self.assertEqual(self.aside_texts(out), cut)

    def test_reference_to_a_list_term_with_an_arrow_label_opens_the_whole_note(self):
        # calibre's ODT conversion: the reference points at the <dt>, whose link back reads "\u21901"
        docs = [('text.html', '<p>Some text<sup><a href="notes.html#footnote-1" class="citation" id="citation-1">1</a> </sup> '
                              'goes on.</p>'),
                ('notes.html', '<h1>Notes</h1><dl><dt id="footnote-1">[<a href="text.html#citation-1">\u21901</a> ] </dt>'
                               '<dd><p>The point of this rule.</p><pre>B. Russell</pre></dd></dl>')]
        pairs, notes, dst = self.fix(docs)
        self.assertEqual((pairs, notes), (1, 1))
        out = read_docs(dst)[0]
        self.assertIn('href="notes.html#footnote-1-whole-note"', out['text.html'])
        self.assertRegex(out['notes.html'], r'<aside[^>]*id="footnote-1-whole-note"')
        self.assertIn('id="footnote-1"', out['notes.html'])  # the link in the contents, if any, still lands

    def test_note_opening_with_a_link_into_the_text_keeps_its_number_and_way_back(self):
        # "1 Corinthians" is a cross-reference that happens to start with the note's number, and the note has a link back
        for name, text, note in [
                ('two files', '<h2 id="cor">1 Corinthians</h2><p>Body<a id="r1" href="notes.html#n1"><sup>1</sup></a> goes on.</p>',
                 ('notes.html', '<div id="n1"><p><a href="text.html#cor">1 Corinthians</a> 13:4 is cited. '
                                '<a href="text.html#r1">Back</a></p></div>')),
                ('no link back', '<h2 id="cor">1 Corinthians</h2><p>Body<a href="notes.html#n1" %s epub:type="noteref">1</a> goes '
                                 'on.</p>' % EP,
                 ('notes.html', '<aside %s epub:type="footnote" id="n1"><p><a href="text.html#cor">1 Corinthians</a> 13:4 is '
                                'cited.</p></aside>' % EP))]:
            with self.subTest(name):
                pairs, notes, dst = self.fix([('text.html', text), note])
                self.assertEqual((pairs, notes), (1, 1))
                out = read_docs(dst)[0]['notes.html']
                self.assertEqual(self.aside_texts(out), ['1. 1 Corinthians 13:4 is cited.'])
                self.assertRegex(out, r'<a href="text.html#(r1|fnref-n1)">1</a>\. <a href="text.html#cor">')

    def test_second_note_in_a_wrapper_is_not_taken_for_the_rest_of_the_first(self):
        table = '<table><tr><td><a id="r2" href="notes.html#n2">[2]</a></td></tr></table>'
        for name, text, second, cut in [
                ('capital letter label', '<p>One<a id="r1" href="notes.html#n1">[1]</a> and two<a id="r2" href="notes.html#n2">[A]</a> '
                                         'in prose.</p>',
                 '<p><a id="n2"/><a href="text.html#r2">[A]</a> The translator\'s note.</p>',
                 ['[1] The first note.', "[A] The translator's note."]),  # (a note of its own: its label is repeated)
                ('cited from a table cell', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>' + table,
                 '<p><a id="n2"/><a href="text.html#r2">[2]</a> The second note.</p>', ['[1] The first note.']),
                ('not cited', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<p class="footnote">2 A separate note nobody cites.</p>', ['[1] The first note.']),
                ('typed note deeper', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p><table><tr><td>'
                                      '<a href="notes.html#n2" role="doc-noteref">[2]</a></td></tr></table>',
                 '<div><aside role="doc-footnote" id="n2"><p>[2] The second note.</p></aside></div>',
                 ['[1] The first note.', '[2] The second note.']),
                ('typed section deeper', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<div><section role="doc-appendix"><p>An appendix.</p></section></div>', ['[1] The first note.']),
                ('unlinked capital label', '<p>One<a id="r1" href="notes.html#n1">[1]</a> and two<a id="r2" href="notes.html#n2">[A]'
                                           '</a> in prose.</p>',
                 '<p class="footnote" id="n2">[A] The second note.</p>', ['[1] The first note.']),
                ('unlinked bracketed number', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<p>(2) Another note nobody cites.</p>', ['[1] The first note.']),
                ('unlinked label of a number and a letter', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<p class="footnote">[2a] Second note.</p>', ['[1] The first note.']),
                ('paragraph typed as a heading', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<p role="heading" aria-level="2">Appendix</p><p>Ordinary prose.</p>', ['[1] The first note.']),
                ('bridgehead', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<p %s epub:type="bridgehead">Appendix</p><p>Ordinary prose.</p>' % EP, ['[1] The first note.']),
                ('label with spaces in its brackets', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<p>[ 2 ] The second note.</p>', ['[1] The first note.']),
                ('a paragraph that cites the note', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<p>Some words<a id="r1b" href="notes.html#n1">[1]</a> and more text.</p>', ['[1] The first note.']),
                ('superscript digit label', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<p>\u00b2 Another note.</p>', ['[1] The first note.']),
                ('label with a colon', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<p>2: Another note.</p>', ['[1] The first note.']),
                ('label before a line break', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<p>2.<br/>Another note.</p>', ['[1] The first note.']),
                ('second note inside a later block', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<div><p>Continuation.</p><p>[2] Second note.</p></div>', ['[1] The first note.']),
                ('chapter label in bold', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<p><b>CHAPTER 2</b></p><p>More prose.</p>', ['[1] The first note.']),
                ('capital letter and a full stop', '<p>One<a id="r1" href="notes.html#n1">[1]</a> and two<a id="r2" '
                                                   'href="notes.html#n2">A</a> in prose.</p>',
                 '<p id="n2" class="footnote">A. Second note. <a href="text.html#r2">Back</a></p>', ['[1] The first note.']),
                ('capital letter and a colon', '<p>One<a id="r1" href="notes.html#n1">[1]</a> and two<a id="r2" '
                                               'href="notes.html#n2">A</a> in prose.</p>',
                 '<p id="n2" class="footnote">A: Second note. <a href="text.html#r2">Back</a></p>', ['[1] The first note.']),
                ('raised label inside a later block', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<div><p>More.</p><p class="footnote"><sup>2</sup>Second note.</p></div>', ['[1] The first note.']),
                ('a table that cites the note one way', '<p>One<a id="r1" href="notes.html#n1">[1]</a> in prose.</p>',
                 '<table><tr><td>Population</td><td><a href="notes.html#n1">1</a></td></tr></table>', ['[1] The first note.'])]:
            with self.subTest(name):
                docs = [('text.html', text),
                        ('notes.html', '<div class="footnote"><p><a id="n1"/><a href="text.html#r1">[1]</a> The first note.</p>'
                                       '%s</div>' % second)]
                pairs, notes, dst = self.fix(docs)
                self.assertEqual(self.aside_texts(read_docs(dst)[0]['notes.html']), cut)

    def test_numbered_note_after_a_dagger_note_in_one_wrapper_stays_apart(self):
        for second in ('1. A separate note nobody cites.', '\u00b2 Another note.', '2: Another note.', '2.<br/>Another note.'):
            with self.subTest(second):
                docs = [('text.html', '<p>One<a id="r1" href="notes.html#n1"><sup>\u2020</sup></a> in prose.</p>'),
                        ('notes.html', '<div class="footnote"><p><a id="n1"/><a href="text.html#r1">\u2020</a> The first note.</p>'
                                       '<p>%s</p></div>' % second)]
                pairs, notes, dst = self.fix(docs)
                self.assertEqual(self.aside_texts(read_docs(dst)[0]['notes.html']), ['\u2020 The first note.'])

    def test_table_that_cites_the_note_stays_outside_its_wrapper_note(self):
        docs = [('text.html', '<div class="footnote"><aside id="n" role="doc-footnote"><p>My note. <a href="#r" role="doc-backlink">'
                              'Back</a></p></aside><table><tr><td>Population</td><td><a role="doc-noteref" id="r" href="#n">1</a>'
                              '</td></tr></table></div>')]
        pairs, notes, dst = self.fix(docs)
        out = read_docs(dst)[0]['text.html']
        self.assertNotIn('Population', ''.join(self.aside_texts(out)))

    def test_wrapper_holding_a_bare_link_back_is_left_as_it_was(self):
        for version in ('3', '2'):
            for last in ('<a href="text.html#r1">Back</a>', '<p><a href="text.html#r1">Back</a></p>'):
                with self.subTest(version=version, last=last):
                    counts, out = self.wrapped('<div class="footnote"><p><a id="n1"/><a href="text.html#r1">[1]</a> The first '
                                               'note.</p><blockquote><p>A quotation.</p></blockquote>%s</div>' % last, version=version)
                    # the quotation and the link back stay where they were, outside the note
                    self.assertIn('<blockquote><p>A quotation.</p></blockquote>' + last.replace('<a ', '<a ').split('>Back')[0][:3], out)
                    self.assertIn('>Back</a>', out)
                    if version == '3':
                        self.assertEqual(self.aside_texts(out)[0], '[1] The first note.')

    def test_wrapped_note_is_whole_after_one_run(self):
        for name, first in [
                ('note in a div', '<div class="footnote"><div id="n1"><a href="text.html#r1">[1]</a> The first note.</div>'
                                  '<blockquote><p>A quotation.</p></blockquote></div>'),
                ('number heading first', '<div class="footnote"><h3>1</h3><p><a id="n1"/><a href="text.html#r1">[1]</a> The first '
                                         'note.</p><blockquote><p>A quotation.</p></blockquote></div>'),
                ('note in a section', '<div class="footnote"><section id="n1"><a href="text.html#r1">[1]</a> The first note.'
                                      '</section><blockquote><p>A quotation.</p></blockquote></div>'),
                ('note in a typed section', '<div class="footnote"><section role="doc-footnote" id="n1"><p><a href="text.html#r1">'
                                            '[1]</a> The first note.</p></section><blockquote><p>A quotation.</p></blockquote></div>')]:
            with self.subTest(name):
                counts, out = self.wrapped(first)  # (the helper checks that a second run changes nothing)
                self.assertEqual(self.aside_texts(out)[0], '[1] The first note.A quotation.')
        # paragraphs the note's own style already joins to it, then a quotation: all of it on the first run
        counts, out = self.wrapped('<div class="footnote"><p class="footnote"><a id="n1"/><a href="text.html#r1">[1]</a> The first '
                                   'note.</p><p class="footnote">Q: Did you go?</p><p class="footnote">A: I did.</p>'
                                   '<blockquote><p>A quotation.</p></blockquote></div>')
        self.assertEqual(self.aside_texts(out)[0], '[1] The first note.Q: Did you go?A: I did.A quotation.')

    def test_heading_note_in_a_wrapper_is_whole_after_one_run(self):
        counts, out = self.wrapped('<div class="footnote"><h3 id="n1"><a href="text.html#r1">[1]</a></h3><p>The first note.</p>'
                                   '<blockquote><p>A quotation.</p></blockquote></div>')  # (checks the second run too)
        self.assertEqual(counts, (2, 2))
        self.assertEqual(self.aside_texts(out)[0], '1. The first note.A quotation.')

    def test_own_mark_check_survives_deep_nesting(self):
        deep = '<div>' * 1200 + 'abc' + '</div>' * 1200
        docs = [('text.html', '<p><span id="v3">3 </span>The verse</p>%s<p>goes on<a href="#n" %s epub:type="noteref">\u2020</a> '
                              'here.</p><aside %s epub:type="footnote" id="n"><p><a href="#v3">\u2020 1:3</a> The note.</p></aside>'
                              % (deep, EP, EP))]
        src, dst = self.path('in.epub'), self.path('deep.epub')
        make_epub(src, docs)
        footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3')  # (no RecursionError)

    def test_own_mark_check_reads_past_comments_and_processing_instructions(self):
        note = '<aside %s epub:type="footnote" id="n"><p><a href="#v3">\u2020 1:3</a> The note.</p></aside>' % EP
        ref = '<a href="#n" %s epub:type="noteref">\u2020</a>' % EP
        for name, text in [('comment between paragraphs', '<p><span id="v3">3 </span>The verse</p><!-- page 2 --><p>goes on%s here.</p>'),
                           ('instruction between paragraphs', '<p><span id="v3">3 </span>The verse</p><?pagebreak 2?><p>goes on%s here.</p>'),
                           ('comment in the line', '<p><span id="v3">3 </span>The verse<!--hello--> goes on%s here.</p>'),
                           ('comment right after the anchor', '<p><span id="v3">3 </span><!--x-->The verse goes on%s here.</p>'),
                           ('comment inside the anchor', '<p><span id="v3">3 <!--x--></span>The verse goes on%s here.</p>')]:
            for version in ('3', '2'):
                with self.subTest(name, version=version):
                    src, dst = self.path('in.epub'), self.path('comment-%s-%d.epub' % (version, len(name)))
                    make_epub(src, [('text.html', text % ref + note)])
                    # the note is recognised as opening with its own mark: nothing to add, the book stays as it is
                    self.assertEqual(footnotes.fix_file(src, dst, log=lambda m: None, epub_version=version), (0, 0))

    def test_text_after_a_comment_counts_towards_the_distance(self):
        # a long comment tail between the place linked back to and the reference: too far to be the note's own mark
        docs = [('text.html', '<p><span id="v3">3 </span>The verse<!--x-->%s</p><p>goes on<a href="#n" %s epub:type="noteref">\u2020'
                              '</a> here.</p><aside %s epub:type="footnote" id="n"><p><a href="#v3">\u2020 1:3</a> The note.</p>'
                              '</aside>' % ('Long prose. ' * 500, EP, EP))]
        pairs, notes, dst = self.fix(docs)
        self.assertEqual(self.aside_texts(read_docs(dst)[0]['text.html']), ['\u2020. \u2020 1:3 The note.'])

    def test_malformed_fragment_in_a_note_opening_link_does_not_stop_the_book(self):
        docs = [('text.html', '<p>Body<a id="r" href="#n" %s epub:type="noteref">1</a> text goes on.</p>'
                              '<aside %s epub:type="footnote" id="n"><p><a href="#bad%%00">Source</a> of the note.</p></aside>' % (EP, EP))]
        self.assertEqual(self.fix(docs)[:2], (1, 1))

    def test_wrapper_that_is_a_chapter_keeps_its_prose_out_of_the_note(self):
        text = ('chapter.html', '<p>Words before <a id="r" href="notes.html#n"><sup>1</sup></a> and after.</p>')
        rest = '<p id="n"><a href="chapter.html#r">1</a> First note.</p><p class="body">Next chapter, first paragraph.</p>'
        for name, notes, toc in [
                ('wrapper typed as a chapter', '<div class="note" %s epub:type="chapter"><h2 id="c9">9</h2>%s</div>' % (EP, rest), None),
                ('heading the contents lists under a title', '<div class="note"><h2 id="c9">9</h2>%s</div>' % rest,
                 [('Start', 'chapter.html'), ('Chapter Nine', 'notes.html#c9')]),
                ('wrapper the contents lists', '<div class="note" id="c9"><h2>9</h2>%s</div>' % rest,
                 [('Start', 'chapter.html'), ('Chapter Nine', 'notes.html#c9')]),
                ('heading typed as a chapter', '<div class="note"><h2 %s epub:type="chapter">9</h2>%s</div>' % (EP, rest), None),
                ('typed heading with the note\'s number', '<div class="note"><h2 %s epub:type="chapter">1</h2>%s</div>' % (EP, rest),
                 None),
                ('heading with a chapter role and the note\'s number', '<div class="note"><h2 role="doc-chapter">1</h2>%s</div>'
                                                                        % rest, None)]:
            with self.subTest(name):
                pairs, notes_n, dst = self.fix([text, ('notes.html', notes)], toc)  # (checks the second run too)
                out = read_docs(dst)[0]['notes.html']
                self.assertEqual(self.aside_texts(out), ['1 First note.'])
                self.assertIn('<h2', out)

    def test_later_block_cited_from_a_table_is_another_note(self):
        text = '<p>Words before <a id="r" href="notes.html#n"><sup>1</sup></a> and after.</p>'
        first = '<p id="n"><a href="chapter.html#r">1</a> First note.</p>'
        back, declared = '<a href="chapter.html#r2">Back</a>', '<a role="doc-backlink" href="chapter.html#r2">Back</a>'
        table = '<table><tr><th>Revenue</th>%s</tr></table>'
        for name, cite, second in [
                # the label points at the later block itself
                ('block', table % '<th><a id="r2" href="notes.html#n2">2</a></th>',
                 '<p class="footnote" id="n2">Includes foreign sales. %s</p>' % back),
                # ... at an empty anchor in it, and the block links back to the label
                ('anchor and a way back', table % '<th><a id="r2" href="notes.html#n2">2</a></th>',
                 '<p class="footnote"><a id="n2"/>Includes foreign sales. %s</p>' % back),
                # ... with spaces inside the label's brackets
                ('spaced label', table % '<th><a id="r2" href="notes.html#n2">[ 2 ]</a></th>',
                 '<p class="footnote"><a id="n2"/>Includes foreign sales. %s</p>' % back),
                # ... the way back leads to the table cell that holds only the label
                ('back to the cell', table % '<td id="r2"><a href="notes.html#n2">2</a></td>',
                 '<p class="footnote"><a id="n2"/>Includes foreign sales. %s</p>' % back),
                # words cite the later block, and the book declares its way back to them
                ('phrase and a declared way back', '<p>For more, see <a id="r2" href="notes.html#n2">the other note</a>.</p>',
                 '<p class="footnote" id="n2">Includes foreign sales. %s</p>' % declared)]:
            with self.subTest(name):
                docs = [('chapter.html', text + cite), ('notes.html', '<div class="footnote">%s%s</div>' % (first, second))]
                pairs, notes, dst = self.fix(docs)
                self.assertEqual(self.aside_texts(read_docs(dst)[0]['notes.html']), ['1 First note.'])

    def test_later_block_with_a_declared_way_back_to_another_document_is_another_note(self):
        # both references have the id "r", each in its own chapter
        docs = [('chapter.html', '<p>Words before <a id="r" href="notes.html#n"><sup>1</sup></a> and after.</p>'),
                ('chapter2.html', '<p>For more, see <a id="r" href="notes.html#n2">the other note</a>.</p>'),
                ('notes.html', '<div class="footnote"><p id="n"><a href="chapter.html#r">1</a> First note.</p>'
                               '<p class="footnote" id="n2">Includes foreign sales. <a role="doc-backlink" href="chapter2.html#r">'
                               'Back</a></p></div>')]
        pairs, notes, dst = self.fix(docs)
        self.assertEqual(self.aside_texts(read_docs(dst)[0]['notes.html']), ['1 First note.'])

    def test_same_file_name_in_two_folders_is_two_documents_for_a_way_back(self):
        docs = [('part1/text.html', '<p>Words before <a id="r" href="../notes.html#n"><sup>1</sup></a> and after.</p>'),
                ('part2/text.html', '<p>For more, see <a id="r" href="../notes.html#n2">the other note</a>.</p>'),
                ('notes.html', '<div class="footnote"><p id="n"><a href="part1/text.html#r">1</a> First note.</p>'
                               '<p class="footnote" id="n2">Includes foreign sales. <a role="doc-backlink" href="part2/text.html#r">'
                               'Back</a></p></div>')]
        pairs, notes, dst = self.fix(docs, [('Start', 'part1/text.html')])
        self.assertEqual(self.aside_texts(read_docs(dst)[0]['notes.html']), ['1 First note.'])

    def test_block_joined_to_a_note_that_opens_with_bare_text_keeps_its_words(self):
        # a typed note with no link back that opens with an empty anchor or a comment, then its words
        for name, target, opening in [('empty anchor', 'fn1', '<a id="fn1"/>'), ('comment', 'n', '<!--x-->'), ('nothing', 'n', '')]:
            with self.subTest(name):
                docs = [('chapter.html', '<p>Words before <a id="r" role="doc-noteref" href="notes.html#%s">[1]</a> and after.</p>'
                                         % target),
                        ('notes.html', '<div class="footnote"><aside id="n" role="doc-footnote">%sHe writes:</aside><p>His final '
                                       'words were <a href="chapter.html#r">\u201cNever again.\u201d</a></p></div>' % opening)]
                pairs, notes, dst = self.fix(docs)
                self.assertIn('\u201cNever again.\u201d', ''.join(self.aside_texts(read_docs(dst)[0]['notes.html'])))

    def test_block_joined_to_a_note_an_earlier_version_cut_keeps_its_words(self):
        last = '<p>His final words were <a href="text.html#r1">\u201cNever again.\u201d</a></p>'
        for name, opening in [('aside with bare text', '<aside %s epub:type="footnote" id="n1"><a href="text.html#r1">[1]</a> '
                                                       'He writes:</aside>' % EP),
                              ('aside holding a paragraph', '<aside %s epub:type="footnote" id="n1"><p><a href="text.html#r1">[1]'
                                                            '</a> He writes:</p></aside>' % EP),
                              ('section', '<section id="n1"><a href="text.html#r1">[1]</a> He writes:</section>')]:
            with self.subTest(name):
                counts, out = self.wrapped('<div class="footnote">%s%s</div>' % (opening, last))
                self.assertIn('\u201cNever again.\u201d', self.aside_texts(out)[0])

    def test_link_back_to_a_standalone_label_is_kept_when_the_text_cites_the_note_too(self):
        docs = [('chapter.html', '<p>A<a id="r" role="doc-noteref" href="notes.html#n">[1]</a> in prose.</p><table><tr><td>'
                                 '<a id="s" role="doc-noteref" href="notes.html#n">[1]</a></td></tr></table>'),
                ('notes.html', '<aside id="n" role="doc-footnote"><p><a href="chapter.html#r">1</a> First note. See '
                               '<a href="chapter.html#s">Chapter 3, p. 27</a>.</p></aside>')]
        for version in ('3', '2'):
            with self.subTest(version=version):
                src, dst = self.path('in.epub'), self.path('mixed-%s.epub' % version)
                make_epub(src, docs)
                footnotes.fix_file(src, dst, log=lambda m: None, epub_version=version)
                out = read_docs(dst if os.path.exists(dst) else src)[0]['notes.html']
                self.assertIn('See <a href="chapter.html#s">Chapter 3, p. 27</a>.', out)

    def test_links_back_in_blocks_joined_to_a_wrapped_note_are_left_alone(self):
        back = '<a href="text.html#r1">%s</a>'
        for version in ('3', '2'):
            for last in ['<p>His final words were ' + back % '\u201cNever again.\u201d' + '</p>',
                         '<p>Compare ' + back % 'John 1:3\u20135' + '.</p>',
                         '<p>See ' + back % 'p. 27' + '.</p>',
                         '<p>Il a r\u00e9pondu ' + back % '\u00ab Plus jamais. \u00bb' + '</p>',
                         '<p><!--start-->My conclusion is ' + back % 'the opposite' + '.</p>',
                         '<p><a id="claim">My conclusion is</a> ' + back % 'the opposite' + '.</p>',
                         '<blockquote><p>A quotation.</p></blockquote><p>' + back % 'Back' + '</p>']:
                with self.subTest(version=version, last=last):
                    counts, out = self.wrapped('<div class="footnote"><p><a id="n1"/><a href="text.html#r1">[1]</a> The first '
                                               'note.</p>%s</div>' % last, version=version)
                    # the joined block is byte for byte what the book had: its words and its link
                    self.assertIn(last.replace('<!--start-->', '<!--start-->'), out.replace('<a id="claim">', '<a id="claim">'))
        # the first block of a wrapped note still gives up a link back at its end, as any note does
        counts, out = self.wrapped('<div class="footnote"><p><a id="n1"/><a href="text.html#r1">[1]</a> The first note. '
                                   '<a href="text.html#r1">Back</a></p></div>')
        self.assertNotIn('Back', out)

    def test_note_cited_only_by_a_standalone_label_is_marked_and_left_as_it_is(self):
        docs = [('chapter.html', '<table><tr><td><a id="r" role="doc-noteref" href="notes.html#n">[1]</a></td></tr></table>'),
                ('notes.html', '<aside id="n" role="doc-footnote"><p>See <a href="chapter.html#r">Chapter 3, p. 27</a>.</p></aside>')]
        pairs, notes, dst = self.fix(docs)
        self.assertEqual((pairs, notes), (1, 1))
        out = read_docs(dst)[0]
        self.assertIn('epub:type="noteref"', out['chapter.html'])
        # the note is marked and otherwise left as the book has it: no number added, no link removed
        self.assertIn('<p>See <a href="chapter.html#r">Chapter 3, p. 27</a>.</p>', out['notes.html'])
        self.assertEqual(self.aside_texts(out['notes.html']), ['See Chapter 3, p. 27.'])

    def test_note_opening_with_a_bibliography_link_still_gets_its_number(self):
        for typed in ('role="doc-biblioref"', '%s epub:type="biblioref"' % EP, ''):  # (last: only the entry is typed)
            with self.subTest(typed):
                docs = [('chapter.html', '<section role="doc-bibliography"><h2>References</h2><ol><li role="doc-biblioentry">'
                                         '<span id="b1">Smith</span>. A Book.</li></ol></section><p>This claim<a id="r" role="doc-noteref" href="#n">[1]</a> '
                                         'needs a source.</p><aside id="n" role="doc-footnote"><p><a %s href="#b1">[1]</a> provides '
                                         'the source.</p></aside>' % typed)]
                pairs, notes, dst = self.fix(docs)
                self.assertEqual(self.aside_texts(read_docs(dst)[0]['chapter.html']), ['1. [1] provides the source.'])

    def test_standalone_reference_to_another_place_in_a_note_does_not_undo_the_note(self):
        back = '<a id="old" role="doc-backlink" href="chapter.html#r">1</a>'
        for name, prose, alone, opening in [('label inside the note', 'n', 'old', back), ('swapped', 'old', 'n', back),
                                            ('empty anchor', 'n', 'old', '<a id="old"></a>' + back.replace(' id="old"', '')),
                                            ('empty anchor, swapped', 'old', 'n', '<a id="old"></a>' + back.replace(' id="old"', ''))]:
            with self.subTest(name):
                docs = [('chapter.html', '<p>A<a id="r" role="doc-noteref" href="notes.html#%s">[1]</a>.</p><table><tr><th>Revenue'
                                         '</th><th><a id="s" role="doc-noteref" href="notes.html#%s">[1]</a></th></tr></table>'
                                         % (prose, alone)),
                        ('notes.html', '<aside id="n" role="doc-footnote">%s First note.</aside>' % opening)]
                pairs, notes, dst = self.fix(docs)  # (checks that a second run changes nothing)
                self.assertEqual(notes, 1)
                self.assertRegex(read_docs(dst)[0]['chapter.html'], r'<a id="r"[^>]*epub:type="noteref"')

    def test_standalone_reference_to_the_empty_anchor_opening_a_note_is_marked_at_once(self):
        docs = [('text.html', '<p>A<a id="r" role="doc-noteref" href="#label">[1]</a> in prose.</p><table><tr><td>'
                              '<a id="s" role="doc-noteref" href="#label">[1]</a></td></tr></table>'
                              '<aside role="doc-footnote"><p><a id="label"/><a role="doc-backlink" href="#r">1</a> First note.</p></aside>')]
        pairs, notes, dst = self.fix(docs)  # (checks that a second run changes nothing)
        self.assertEqual((pairs, notes), (2, 1))
        self.assertEqual(read_docs(dst)[0]['text.html'].count('epub:type="noteref"'), 2)

    def test_page_break_an_index_points_at_does_not_cut_a_wrapped_note(self):
        docs = [('text.html', '<p>A line<a id="r1" class="fnanchor" href="notes.html#n1">[1]</a> in running text.</p>'
                              '<table><tr><td>Byron</td><td><a href="notes.html#page_233">233</a></td></tr></table>'),
                ('notes.html', '<div class="footnote"><p><a id="n1"/><a href="text.html#r1">[1]</a> The first note.</p>'
                               '<blockquote><p>A quotation.</p></blockquote><div role="doc-pagebreak" id="page_233" '
                               'aria-label="233"/><p>The closing remark.</p></div>')]
        pairs, notes, dst = self.fix(docs)
        self.assertEqual(self.aside_texts(read_docs(dst)[0]['notes.html']), ['[1] The first note.A quotation.The closing remark.'])

    def test_row_of_links_back_is_removed_and_linked_words_after_plain_text_stay(self):
        def note(last):
            docs = [('text.html', '<p>One<a id="r1" href="notes.html#n"><sup>1</sup></a> and again'
                                  '<a id="r2" href="notes.html#n"><sup>1</sup></a> in prose.</p>'),
                    ('notes.html', '<div id="n"><p>The note text.</p><p>%s</p></div>' % last)]
            pairs, notes, dst = self.fix(docs)
            return self.aside_texts(read_docs(dst)[0]['notes.html'])[0]
        self.assertNotIn('Back to', note('<a href="text.html#r1">Back to chapter 1</a>, <a href="text.html#r2">Back to chapter 2</a>.'))
        for before in ('My conclusion is ', '<!--start-->My conclusion is ', '<a id="claim">My conclusion is</a> ',
                       '<span>My conclusion</span> is ', 'As <a href="http://example.org/">Smith</a> says, it is '):
            with self.subTest(before):
                self.assertIn('the opposite.', note(before + '<a href="text.html#r1">the opposite</a>.'))

    def test_note_opening_with_a_link_to_a_block_before_its_reference_still_gets_its_number(self):
        docs = [('text.html', '<p id="eq1">Equation 1. a+b=2.</p><p>See the proof <a id="r" href="#n" role="doc-noteref">[1]</a>.</p>'
                              '<aside role="doc-footnote" id="n"><p><a href="#eq1">[1]</a> gives the result.</p></aside>')]
        pairs, notes, dst = self.fix(docs)
        self.assertEqual(self.aside_texts(read_docs(dst)[0]['text.html']), ['1. [1] gives the result.'])

    def test_wrapped_note_opening_with_a_number_heading_is_tidied_the_same_on_every_run(self):
        for name, first, kept in [
                # the note's own paragraph, after the heading tidy_note folds: its link back goes, as in any note
                ('own paragraph', '<div class="footnote"><div id="n1"><h3>1</h3><p>First note text here. '
                                  '<a href="text.html#r1">Back</a></p></div></div>', None),
                ('own paragraph, bracketed heading', '<div class="footnote"><aside %s epub:type="footnote" id="n1"><h4>[1]</h4><p>First '
                                                     'note text here. <a href="text.html#r1">Back</a></p></aside></div>' % EP, None),
                # a heading that is not the note's number is not folded: the paragraph after it is a later block
                ('heading with a colon', '<div class="footnote"><div id="n1"><h3>1:</h3><p>First note text here. '
                                         '<a href="text.html#r1">Back</a></p></div></div>', 'Back'),
                # the heading, then the note's own paragraph, then a joined one: that one keeps its link
                ('own paragraph and a joined one', '<div class="footnote"><div id="n1"><h3>1</h3><p>First note text here.</p></div>'
                                                   '<p>His final words were <a href="text.html#r1">\u201cNever again.\u201d</a></p></div>',
                 '\u201cNever again.\u201d')]:
            with self.subTest(name):
                counts, out = self.wrapped(first)  # (the helper checks that a second run changes nothing)
                if kept:
                    self.assertIn(kept, out)
                else:
                    self.assertNotIn('Back', out)

    def test_wrapped_note_with_a_label_of_letters_and_digits_is_tidied_the_same_on_every_run(self):
        for label in ('1a', 'A1', 'xl', '1'):
            with self.subTest(label):
                docs = [('chapter.html', '<p>Words before <a id="r1" role="doc-noteref" href="notes.html#n1">[%s]</a> and after.</p>'
                                         % label),
                        ('notes.html', '<div class="footnote"><div id="n1"><h3>[%s]</h3><p>First note text here. '
                                       '<a href="chapter.html#r1">Back</a></p></div></div>' % label)]
                pairs, notes, dst = self.fix(docs)  # (checks that a second run changes nothing)
                self.assertNotIn('Back', read_docs(dst)[0]['notes.html'])

    def test_paragraph_holding_only_the_label_opens_a_wrapped_note(self):
        # Project Gutenberg, verse notes: the label has a paragraph to itself, the verse follows
        counts, out = self.wrapped('<div class="footnote"><p><a id="n1"/><a href="text.html#r1">[1]</a></p>'
                                   '<div class="poem"><span>A line of verse.</span></div><p>And prose.</p></div>')
        self.assertEqual(self.aside_texts(out)[0], '[1]A line of verse.And prose.')

    def test_note_container_holding_only_a_label_is_stable_across_runs(self):
        last = '<p>His final words were <a href="chapter.html#r">\u201cNever again.\u201d</a></p>'
        linked = '<h3><a href="chapter.html#r"><sup>%s</sup></a></h3>'
        for name, label, inner, joined in [
                # nothing but labels: the paragraph after the container stays outside it, on every run
                ('bare spaced label', '1', '[ 1 ]', False), ('bare label with a colon', '1', '1:', False),
                ('heading with a colon', '1', '<h3>1:</h3>', False), ('heading', '1', '<h3>1</h3>', False),
                ('superscript digit heading', '1', '<h3>\u00b9</h3>', False), ('roman heading', 'iii', '<h3>iii</h3>', False),
                ('long roman heading', 'viii', '<h3>viii</h3>', False), ('empty heading', '1', '<h3></h3>', False),
                ('linked label of a number and a letter', '1a', linked % '1a', False),
                ('linked label of a range', '12a\u2013b', linked % '12a\u2013b', False),
                ('linked label with a hyphen', '12a-b', linked % '12a-b', False),
                ('linked label with a slash', 'A1/B1', linked % 'A1/B1', False),
                ('linked label with a full stop inside', 'A1.2', linked % 'A1.2', False),
                ('label split by formatting', '12a\u2013b', linked % '12a\u2013<i>b</i>', False),
                ('label of two formatted parts', 'A1/B1', linked % '<i>A1</i>/<i>B1</i>', False),
                ('label printed with spaces', 'A1/B1', linked % 'A1 / B1', False),
                ('symbols against the heading', '1', '***<h3>1</h3>***', False),
                ('two numbers in one paragraph', '7', '<h3>7</h3><p>12 345.</p>', False),
                ('label and an arrow back', '1', '1 <a href="chapter.html#r">\u21a9</a>', False),
                ('heading and a paragraph of digits', '1', '<h3>1</h3><p>1945.</p>', False),
                ('digits in two paragraphs', '7', '<h3>7</h3><p>12</p><p>345.</p>', False),
                ('label parts in brackets', 'A1/B1', linked % '[A1]/[B1]', False),
                ('word label with its parts in brackets', 'ABC/DEF', linked % '[ABC]/[DEF]', False),
                ('word range with its parts in brackets', 'abc\u2013def', linked % '[abc]\u2013[def]', False),
                # labels that read as words: taken out as the citation prints them, however formatted
                ('roman numeral past thirty-nine', 'xli', linked % 'xli', False),
                ('word label split by formatting', 'abc\u2013def', linked % 'abc\u2013<i>def</i>', False),
                ('word label with a full stop inside', 'abc.def', linked % 'abc.def', False),
                ('short parts in two blocks', '1', '<h3>1</h3><p>ab</p><p>cd</p>', False),
                ('split word label, then a year', 'abc\u2013def', linked % 'abc\u2013<i>def</i>' + '<p>1945.</p>', False),
                ('word label with a full stop, then a year', 'abc.def', linked % 'abc.def' + '<p>1945.</p>', False),
                ('range with parts in brackets', '12a\u2013b', linked % '[12a]\u2013[b]', False),
                # too little to be plainly the note's text: left as it is, on every run
                ('locator only', '1', 'pp. 123\u2013145', False), ('one word and a number', '12', 'Id. at 123.', False),
                # a note of its own words: the paragraph after it joins it on the first run
                ('one word', '1', 'Compare:', True), ('a sentence', '1', 'He writes of the war:', True)]:
            with self.subTest(name):
                docs = [('chapter.html', '<p>Words before <a id="r" role="doc-noteref" href="notes.html#n">[%s]</a> and after.</p>'
                                         % label),
                        ('notes.html', '<div class="footnote"><aside id="n" role="doc-footnote">%s</aside>%s</div>' % (inner, last))]
                pairs, notes, dst = self.fix(docs)  # (checks that a second run changes nothing)
                self.assertEqual((pairs, notes), (1, 1))
                out = read_docs(dst)[0]['notes.html']
                self.assertIn('\u201cNever again.\u201d', out)
                self.assertEqual('Never again' in ''.join(self.aside_texts(out)), joined)

    def test_container_cited_by_two_overlapping_labels_takes_nothing_from_its_wrapper(self):
        docs = [('chapter.html', '<p>Words before <a id="r" href="notes.html#n"><sup>A1</sup></a> and after'
                                 '<a id="s" href="notes.html#n"><sup>A1a</sup></a> again.</p>'),
                ('notes.html', '<div class="footnote"><div id="n"><a href="chapter.html#r">A1</a> <a href="chapter.html#s">A1a</a>'
                               '</div><p>His final words were <a href="chapter.html#r">\u201cNever again.\u201d</a></p></div>')]
        src, dst, again = self.path('in.epub'), self.path('overlap.epub'), self.path('overlap-2.epub')
        make_epub(src, docs)
        footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3')
        out = read_docs(dst if os.path.exists(dst) else src)[0]['notes.html']
        self.assertIn('\u201cNever again.\u201d', out)
        self.assertNotIn('Never again', ''.join(self.aside_texts(out)))
        if os.path.exists(dst):
            self.assertEqual(footnotes.fix_file(dst, again, log=lambda m: None, epub_version='3'), (0, 0))

    def test_wrapped_note_with_an_image_for_its_label_is_tidied_the_same_on_every_run(self):
        for heading in ('<h3></h3>', '<h3> </h3>'):
            with self.subTest(heading):
                docs = [('chapter.html', '<p>Words before <a id="r" role="doc-noteref" href="notes.html#n"><img src="d.png" alt="*"/>'
                                         '</a> and after.</p>'),
                        ('notes.html', '<div class="footnote"><div id="n" role="doc-footnote">%s<p>Note text here. '
                                       '<a href="chapter.html#r">Back</a></p></div></div>' % heading)]
                pairs, notes, dst = self.fix(docs)  # (checks that a second run changes nothing)

    def test_note_that_is_only_its_number_takes_nothing_from_its_wrapper(self):
        docs = [('chapter.html', '<p>Words before <a id="r" role="doc-noteref" href="notes.html#n">[1]</a> and after.</p>'),
                ('notes.html', '<div class="footnote"><aside id="n" role="doc-footnote"><h3>1</h3></aside><p>His final words were '
                               '<a href="chapter.html#r">\u201cNever again.\u201d</a></p></div>')]
        src, dst, again = self.path('in.epub'), self.path('label-only.epub'), self.path('label-only-2.epub')
        make_epub(src, docs)
        footnotes.fix_file(src, dst, log=lambda m: None, epub_version='3')
        out = read_docs(dst if os.path.exists(dst) else src)[0]['notes.html']
        self.assertIn('<p>His final words were <a href="chapter.html#r">\u201cNever again.\u201d</a></p>', out)
        if os.path.exists(dst):
            self.assertEqual(footnotes.fix_file(dst, again, log=lambda m: None, epub_version='3'), (0, 0))

    def test_link_kept_beside_a_removed_link_back_keeps_its_holder(self):
        docs = [('chapter.html', '<p>A<a id="r" role="doc-noteref" href="notes.html#n">[1]</a> in prose.</p><table><tr><td>'
                                 '<a id="s" role="doc-noteref" href="notes.html#n">[1]</a></td></tr></table>'),
                ('notes.html', '<aside id="n" role="doc-footnote"><p><a href="chapter.html#r">1</a> First note. <span>'
                               '<a href="chapter.html#r">\u21a9</a> <a href="chapter.html#s">\u21a9</a></span></p></aside>')]
        pairs, notes, dst = self.fix(docs)
        out = read_docs(dst)[0]['notes.html']
        self.assertIn('<a href="chapter.html#s">\u21a9</a>', out)
        self.assertNotIn('<a href="chapter.html#r">\u21a9</a>', out)

    def test_number_stays_outside_a_hidden_opening_link(self):
        from lxml import etree
        for hide in ('style="display:none"', 'style="color: red; DISPLAY : none;"', 'style="visibility:hidden"', 'hidden="hidden"'):
            for version in ('3', '2'):
                with self.subTest(hide=hide, version=version):
                    docs = [('text.html', '<p>Body <a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                            ('notes.html', '<p class="footnote"><a id="n" href="text.html#r" %s></a><sup>1</sup> The note.</p>' % hide)]
                    src, dst = self.path('in.epub'), self.path('hidden-%s-%d.epub' % (version, len(hide)))
                    make_epub(src, docs)
                    pairs, _ = footnotes.fix_file(src, dst, log=lambda m: None, epub_version=version)
                    if version == '2':
                        self.assertEqual(pairs, 0)  # the note already opens with its link back
                        continue
                    self.assertEqual(pairs, 1)
                    out = read_docs(dst)[0]
                    sup, = etree.fromstring(out['notes.html'].encode()).findall('.//{*}sup')
                    self.assertNotEqual(footnotes.local(sup.getparent()), 'a')
                    self.assertIn('href="notes.html#n"', out['text.html'])

    def test_note_inside_a_list_item_does_not_take_the_item(self):
        docs = [('text.html', '<p>Body<a id="r" href="#n"><sup>1</sup></a>.</p><ol><li>Important list entry.'
                              '<p id="n" class="footnote"><a href="#r">1</a> Just the note.</p>'
                              '<p>Paragraph two of list text.</p></li></ol>')]
        pairs, _, dst = self.fix(docs)
        self.assertEqual(pairs, 1)
        out = read_docs(dst)[0]['text.html']
        self.assertEqual(self.aside_texts(out), ['1 Just the note.'])
        self.assertRegex(out, r'<li>Important list entry\.<aside')

    def test_first_paragraph_label_still_makes_the_list_item_the_note(self):
        for label, item in [
                ('1', '<p id="n"><a href="text.html#r">1</a> The note.</p><p>Its second paragraph.</p>'),
                ('1', '[1] <p id="n">The note.</p><p>Its second paragraph. <a href="text.html#r">Back</a></p>'),
                ('1', '<!-- note --> 1. <p id="n">The note.</p><p>Its second paragraph. <a href="text.html#r">Back</a></p>'),
                ('\u0430', '\u0430) <p id="n">The note.</p><p>Its second paragraph. <a href="text.html#r">Back</a></p>'),
                ('XL', '[XL] <p id="n">The note.</p><p>Its second paragraph. <a href="text.html#r">Back</a></p>'),
                ('12345', '12345. <p id="n">The note.</p><p>Its second paragraph. <a href="text.html#r">Back</a></p>'),
                ('1.2', '1.2 <p id="n">The note.</p><p>Its second paragraph. <a href="text.html#r">Back</a></p>'),
                ('1', 'Note 1. <p id="n">The note.</p><p>Its second paragraph. <a href="text.html#r">Back</a></p>'),
                ('5', 'No. 5 <p id="n">The note.</p><p>Its second paragraph. <a href="text.html#r">Back</a></p>')]:
            with self.subTest(item=item):
                docs = [('text.html', '<p>Body<a id="r" href="notes.html#n"><sup>%s</sup></a>.</p>' % label),
                        ('notes.html', '<ul><li>%s</li></ul>' % item)]
                pairs, _, dst = self.fix(docs)
                self.assertEqual(pairs, 1)
                self.assertRegex(read_docs(dst)[0]['notes.html'],
                                 r'(?s)<li[^>]*epub:type="footnote"[^>]*>.*second paragraph\.\s*</p></li>')

    def test_linked_words_inside_a_sentence_stay_in_the_note(self):
        for note, want in [
                ('<a href="#r">1</a> My conclusion is <a href="#r">the opposite</a>.', '1 My conclusion is the opposite.'),
                ('<a href="#r">1</a> As argued, <a id="back" href="#r">see above</a>!', '1 As argued, see above!'),
                ('<a href="#r">1</a> He called it <i><a href="#r">the turn</a></i>.', '1 He called it the turn.'),
                ('<a href="#r">1</a> He called it <a href="#r">the turn</a><span>.</span>', '1 He called it the turn.'),
                ('<a href="#r">1</a> Il affirme <a href="#r">le contraire</a>\u202f!', '1 Il affirme le contraire !'),
                ('<a href="#r">1</a> \u4ed6\u8bf4 <a href="#r">\u76f8\u53cd</a>\u3002', '1 \u4ed6\u8bf4 \u76f8\u53cd\u3002')]:
            with self.subTest(note=note):
                docs = [('text.html', '<p>Body<a id="r" href="#n"><sup>1</sup></a>.</p><p id="n">%s</p>' % note)]
                pairs, _, dst = self.fix(docs)
                self.assertEqual(pairs, 1)
                out = read_docs(dst)[0]['text.html']
                self.assertEqual(self.aside_texts(out), [want])
                self.assertEqual(out.split('<aside', 1)[1].count('href='), 1)
                self.assertEqual('id="back"' in note, 'id="back"' in out)

    def test_back_link_after_the_note_text_is_still_dropped(self):
        for note in ('See Smith 1990 <a href="#r">Back</a>', 'See Smith 1990. <a href="#r">Return to the text</a>.',
                     'See Smith 1990 [<a href="#r">back</a>].', 'See Smith 1990, <a href="#r">\u21a9</a>.',
                     'See Smith 1990<br/><a href="#r">Back</a>.', 'See Smith 1990 <span><a href="#r">Back</a></span>',
                     'See Smith 1990 <a href="#r">[back]</a>.'):
            with self.subTest(note=note):
                docs = [('text.html', '<p>Body<a id="r" href="#n"><sup>1</sup></a>.</p><p id="n">%s</p>' % note)]
                pairs, _, dst = self.fix(docs)
                self.assertEqual(pairs, 1)
                text, = self.aside_texts(read_docs(dst)[0]['text.html'])
                self.assertRegex(text, r'^1\. See Smith 1990\W*$')

    def test_note_that_is_a_label_and_one_link_back_keeps_its_words(self):
        for label, printed in [('A', 'A'), ('iv', 'iv'), ('\u00b9', '\u00b9'), ('1', '1'), ('a.', 'a.'),
                               ('1', '\u00b9'), ('iv', 'IV'), ('2', '[2]'), ('XL', 'XL'), ('\u0430', '\u0430')]:
            for link in ('<a href="text.html#r">Ibid., p. 12.</a>', '(<a href="text.html#r">Ibid., p. 12</a>).'):
                with self.subTest(label=label, printed=printed, link=link):
                    docs = [('text.html', '<p>Body <a id="r" href="notes.html#n"><sup>%s</sup></a>.</p>' % label),
                            ('notes.html', '<p class="footnote" id="n"><sup>%s</sup> %s</p>' % (printed, link))]
                    pairs, _, dst = self.fix(docs)
                    self.assertEqual(pairs, 1)
                    text, = self.aside_texts(read_docs(dst)[0]['notes.html'])
                    self.assertIn('Ibid., p. 12', text)

    def test_fb2_note_headings_with_unusual_labels_are_still_folded(self):
        for one, two in [('\u0430', '\u0431'), ('****', '*****'), ('1.1', '1.2'), ('1', '2')]:
            with self.subTest(label=one):
                docs = [('text.html', '<p>Word<a href="n.html#n_1" title="First note text."><sup>%s</sup></a> and '
                                      '<a href="n.html#n_2" title="Second note text."><sup>%s</sup></a>.</p>' % (one, two)),
                        ('n.html', '<h2 id="n_1"><a id="TOC_x"></a>%s</h2><p>First note text.</p>'
                                   '<h2 id="n_2"><a id="TOC_y"></a>%s</h2><p>Second note text.</p>' % (one, two))]
                pairs, _, dst = self.fix(docs, [('Start', 'text.html'), (one, 'n.html#TOC_x'), (two, 'n.html#TOC_y')])
                self.assertEqual(pairs, 2)
                self.assertNotIn('<h2', read_docs(dst)[0]['n.html'])

    def test_chapter_heading_before_a_note_stays_a_heading(self):
        note = '<p id="n" class="footnote"><a href="#r">1</a> Note.</p>'
        for name, body, toc in [
                ('titled in the contents', '<h2 id="ch1">1</h2>' + note + '<p>The chapter begins here.</p>',
                 [('Chapter 1', 'text.html#ch1')]),
                ('titled, and the prose cites a note',
                 '<h2 id="ch1">1</h2>' + note + '<p>The chapter begins here<a id="r2" href="#n2"><sup>2</sup></a>.</p>'
                 '<p>Second note. <a id="n2" href="#r2">Back</a></p>', [('Chapter 1', 'text.html#ch1')]),
                ('opening a typed chapter', '<section %s id="ch" epub:type="chapter"><h2 id="h">1</h2>' % EP + note +
                 '<p>The chapter begins here.</p></section>', [('Chapter 1', 'text.html#ch')]),
                ('opening a typed chapter the contents lists by number',
                 '<section id="ch" role="doc-chapter"><h2 id="h">1</h2>' + note + '<p>The chapter begins here.</p></section>',
                 [('1', 'text.html#h')])]:
            with self.subTest(name=name):
                docs = [('text.html', '<p>Text<a id="r" href="#n"><sup>1</sup></a>.</p>' + body)]
                pairs, _, dst = self.fix(docs, [('Start', 'text.html')] + toc)
                self.assertEqual(pairs, 2 if 'n2' in body else 1)
                out = read_docs(dst)[0]['text.html']
                self.assertRegex(out, r'<h2 id="(ch1|h)">1</h2>')
                self.assertEqual(self.aside_texts(out)[0], '1 Note.')

    def test_number_heading_listed_by_number_is_folded_whatever_follows(self):
        # a heading the contents lists as "1" reads the same for a chapter and for a note; what follows the note
        # cannot settle it, since tidying the next note changes that
        for name, after in [('prose', '<p>The chapter begins here.</p>'),
                            ('a note that ends with a link back', '<p>Second note. <a id="n2" href="#r2">Back</a></p>')]:
            with self.subTest(name=name):
                docs = [('text.html', '<p>Text<a id="r" href="#n"><sup>1</sup></a> and<a id="r2" href="#n2"><sup>2</sup></a>.</p>'
                                      '<h2 id="ch1">1</h2><p id="n" class="footnote"><a href="#r">1</a> Note.</p>' + after)]
                pairs, _, dst = self.fix(docs, [('Start', 'text.html'), ('1', 'text.html#ch1')])
                out = read_docs(dst)[0]['text.html']
                self.assertNotIn('<h2', out)
                self.assertIn('id="ch1"', out)

    def test_number_headings_listed_in_the_contents_are_still_folded(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Body<sup><a id="r1" href="notes.html#n1">1</a></sup> and more'
                          '<sup><a id="r2" href="notes.html#n2">2</a></sup>.</p>'),
            ('notes.html', '<h2 id="h1">1</h2><div id="n1"><p>First note.</p><p><a href="text.html#r1">Back</a></p></div>'
                           '<h2 id="h2">2</h2><div id="n2"><p>Second note.</p><p><a href="text.html#r2">Back</a></p></div>')],
            [('Start', 'text.html'), ('1', 'notes.html#h1'), ('2', 'notes.html#h2')])
        self.assertEqual(pairs, 2)
        out = read_docs(dst)[0]['notes.html']
        self.assertNotIn('<h2', out)
        self.assertIn('id="h1"', out)

    def test_number_heading_before_the_first_of_several_notes_is_still_folded(self):
        pairs, _, dst = self.fix([
            ('text.html', '<p>Body<sup><a id="r1" href="notes.html#n1">1</a></sup> and more'
                          '<sup><a id="r2" href="notes.html#n2">2</a></sup>.</p>'),
            ('notes.html', '<h2 id="h1">1</h2><p id="n1"><a href="text.html#r1">1</a> First note.</p>'
                           '<p id="n2"><a href="text.html#r2">2</a> Second note.</p>')],
            [('Start', 'text.html'), ('1', 'notes.html#h1')])
        self.assertEqual(pairs, 2)
        out = read_docs(dst)[0]['notes.html']
        self.assertNotIn('<h2', out)
        self.assertIn('id="h1"', out)

    def test_number_link_returns_where_the_removed_back_link_pointed(self):
        for label in ('A', '1:', '1'):
            with self.subTest(label=label):
                docs = [('text.html', '<p>Earlier <a href="notes.html#n"><sup>%s</sup></a>. Confirmed '
                                      '<a id="r" href="notes.html#n"><sup>%s</sup></a>.</p>' % (label, label)),
                        ('notes.html', '<p class="footnote" id="n">Note text. <a href="text.html#r">Back</a></p>')]
                pairs, notes, dst = self.fix(docs)
                self.assertEqual((pairs, notes), (2, 1))
                out = read_docs(dst)[0]
                self.assertEqual(count(NOTEREF, {'t': out['text.html']}), 2)
                self.assertRegex(out['notes.html'], r'<a href="text.html#r">')
                self.assertNotIn('fnref', out['text.html'] + out['notes.html'])

    def test_number_link_returns_where_a_kept_back_link_points(self):
        docs = [('text.html', '<p>Earlier <a href="notes.html#n"><sup>1</sup></a>. Confirmed '
                              '<a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                ('notes.html', '<p class="footnote" id="n">Note text, compare <a href="text.html#r">the passage quoted '
                               'in the second chapter</a> above.</p>')]
        pairs, notes, dst = self.fix(docs)
        self.assertEqual((pairs, notes), (2, 1))
        out = read_docs(dst)[0]
        self.assertRegex(out['notes.html'], r'<a href="text.html#r">1</a>')
        self.assertNotIn('fnref', out['text.html'] + out['notes.html'])

    def test_number_link_takes_its_label_from_the_citation_it_returns_to(self):
        docs = [('text.html', '<p>First <sup><a id="r1" href="#n"><img src="star.png" alt=""/></a></sup> and second '
                              '<a id="r2" href="#n"><sup>1</sup></a>.</p>'
                              '<p id="n"><sup>1</sup> Compare <a href="#r1">the first example given in the text</a> above. '
                              '<a href="#r2">Back</a></p>')]
        pairs, notes, dst = self.fix(docs)  # check_invariants: the second run changes nothing
        self.assertEqual(notes, 1)
        self.assertRegex(read_docs(dst)[0]['text.html'], r'<a href="(text\.html)?#r2"><sup>1</sup></a> Compare')

    def test_printed_label_is_reused_when_citations_print_different_labels(self):
        for second in ('\u00b9', '2'):
            with self.subTest(second=second):
                docs = [('text.html', '<p>First <a id="r1" role="doc-noteref" href="#n"><sup>1</sup></a> and second '
                                      '<a id="r2" role="doc-noteref" href="#n">%s</a>.</p>'
                                      '<p role="doc-footnote" id="n">1. Shared note. <a href="#r2">Back</a></p>' % second)]
                pairs, notes, dst = self.fix(docs)
                self.assertEqual((pairs, notes), (2, 1))
                self.assertEqual(self.aside_texts(read_docs(dst)[0]['text.html']), ['1. Shared note.'])

    def test_number_link_returns_where_a_folded_heading_pointed(self):
        docs = [('text.html', '<p>Earlier <a href="#n"><sup>1</sup></a>. Confirmed <a id="r" href="#n"><sup>1</sup></a>.</p>'
                              '<section id="n"><h3><a href="#r">1</a></h3><p>The note.</p></section>')]
        pairs, notes, dst = self.fix(docs)
        self.assertEqual((pairs, notes), (2, 1))
        out = read_docs(dst)[0]['text.html']
        self.assertRegex(out, r'<a href="(text\.html)?#r">1</a>')
        self.assertNotIn('fnref', out)

    def test_short_note_text_is_not_taken_for_a_label(self):
        for text in ('p. 4', 'v. 12', 'c. 1900'):
            with self.subTest(text=text):
                docs = [('text.html', '<p>Body<a id="r" href="notes.html#n"><sup>1</sup></a>.</p>'),
                        ('notes.html', '<p id="n" class="footnote"><a href="text.html#r">1</a> %s <a href="text.html#r">Back</a></p>' % text)]
                pairs, _, dst = self.fix(docs)
                self.assertEqual(pairs, 1)
                self.assertEqual(self.aside_texts(read_docs(dst)[0]['notes.html']), ['1 ' + text])

    def test_raised_number_running_into_a_word_continues_a_lettered_note(self):
        docs = [('text.html', '<p>Body <a id="r" href="notes.html#n"><sup>a</sup></a>.</p>'),
                ('notes.html', '<p class="footnote"><a id="n" href="text.html#r">a</a> Carbon isotopes.</p>'
                               '<p class="footnote"><sup>14</sup>C is radioactive.</p>')]
        _, _, dst = self.fix(docs)
        text, = self.aside_texts(read_docs(dst)[0]['notes.html'])
        self.assertIn('radioactive', text)

    def test_plain_operator_before_a_removed_back_link_is_kept(self):
        for sign in '=+%':
            with self.subTest(sign=sign):
                docs = [('text.html', '<p>Body<sup><a id="r" href="notes.html#n">1</a></sup> text.</p>'),
                        ('notes.html', '<div id="n"><p>The sign is</p><p>%s <a href="text.html#r">Back</a></p></div>' % sign)]
                pairs, _, dst = self.fix(docs)
                self.assertEqual(pairs, 1)
                out = read_docs(dst)[0]['notes.html']
                self.assertIn(sign, re.sub(r'<[^>]+>', '', out.split('<body', 1)[1]))
                self.assertNotIn('Back', out)

    def one_note(self, note, text='<p>Body<sup><a id="r1" href="notes.html#n1">1</a></sup>.</p>'):
        return self.tidy_twice([('text.html', text), ('notes.html', note)])

    def test_note_cited_twice_gets_one_number_link(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>A<sup><a id="r1" href="notes.html#n1">1</a></sup> and again<sup><a id="r1b" href="notes.html#n1">1</a></sup>.</p>'),
            ('notes.html', '<div id="n1"><p>The note. <a href="text.html#r1">Back</a> <a href="text.html#r1b">Back</a></p></div>'),
        ])
        self.assertEqual(len(re.findall(r'<a href="text.html#r1b?">', docs['notes.html'])), 1)
        self.assertNotIn('Back', docs['notes.html'])

    def test_number_goes_before_nested_formatting(self):
        _, docs = self.one_note('<p id="n1"><b><i>Ibid.</i></b>, p. 23. <a href="text.html#r1">Back</a></p>')
        self.assertIn('<a href="text.html#r1">1</a>. <b><i>Ibid.</i></b>, p. 23.', docs['notes.html'])

    def test_note_after_a_target_anchor_that_is_only_its_link_keeps_its_text(self):
        _, docs = self.one_note('<p id="n1"><a id="x1"></a><a href="text.html#r1">1. Ibid., p. 23.</a></p>')
        self.assertIn('1. Ibid., p. 23.', docs['notes.html'])

    def test_heading_id_anchor_does_not_expose_the_note_link(self):
        _, docs = self.one_note('<h3 id="h1">1</h3><div id="n1"><p><a href="text.html#r1">Ibid., p. 23.</a></p></div>')
        self.assertIn('Ibid., p. 23.', docs['notes.html'])
        self.assertIn('id="h1"', docs['notes.html'])

    def test_number_never_goes_inside_another_link(self):
        _, docs = self.one_note('<div id="n1"><p><a href="http://archive.example/cat"><i>Archive catalogue</i></a>, item 4.</p>'
                                '<p><a href="text.html#r1">Back</a></p></div>')
        self.assertIn('<p><a href="text.html#r1">1</a>. <a href="http://archive.example/cat"><i>', docs['notes.html'])

    def test_number_goes_before_an_opening_image(self):
        _, docs = self.one_note('<p id="n1"><img src="s.png" alt="x"/> Caption text. <a href="text.html#r1">Back</a></p>')
        self.assertRegex(docs['notes.html'], r'<a href="text.html#r1">1</a>\. <img')

    def test_ids_of_removed_links_stay_before_the_note_text(self):
        pairs, docs = self.tidy_twice([
            ('chapter.html', '<p>Text<sup><a id="r" href="notes.html#n">1</a></sup> more.</p>'),
            ('notes.html', '<h1>Notes</h1><p id="nn">The note. <a id="n" href="chapter.html#r">Back</a></p>'),
        ], [('Chapter', 'chapter.html')])
        self.assertRegex(docs['notes.html'], r'<a id="n"\s*/?>(</a>)?<a href="chapter.html#r">1</a>\. The note\.')

    def test_back_link_after_a_note_without_a_full_stop_goes(self):
        for note in ('<div id="n1"><p>\u0421\u043c. \u0441. 45</p>\n<p><a href="text.html#r1">\u0412\u0435\u0440\u043d\u0443\u0442\u044c\u0441\u044f</a></p></div>',
                     '<p id="n1">Good morning <a href="text.html#r1">Back</a></p>',
                     '<p id="n1">Good morning <a href="text.html#r1">\u21a9</a></p>'):
            _, docs = self.one_note(note)
            self.assertEqual(docs['notes.html'].count('href="text.html#r1"'), 1, note)

    def test_text_after_a_comment_is_kept(self):
        _, docs = self.one_note('<div id="n1"><p>First line.</p><p><!--editor-->Second line. <a href="text.html#r1">Back</a></p></div>')
        self.assertIn('Second line.', docs['notes.html'])

    def test_other_number_headings_stay(self):
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>A<sup><a id="r1" href="notes.html#n1">1</a></sup> and B<sup><a id="r2" href="notes.html#n2">2</a></sup>.</p>'),
            ('notes.html', '<h2 id="ch3">3</h2><h3>1</h3><div id="n1"><p>One. <a href="text.html#r1">Back</a></p></div>'
                           '<h3>2</h3><div id="n2"><h4>2</h4><p>Two. <a href="text.html#r2">Back</a></p></div>'),
        ])
        self.assertIn('<h2 id="ch3">3</h2>', docs['notes.html'])
        self.assertNotIn('<h3', docs['notes.html'])
        self.assertNotIn('<h4', docs['notes.html'])

    def test_plain_number_needs_a_word_boundary_and_keeps_its_space(self):
        _, docs = self.one_note('<p id="n1">1 First definition. <a href="text.html#r1">Back</a></p>')
        self.assertIn('<a href="text.html#r1">1</a> First definition.', docs['notes.html'])
        _, docs = self.one_note('<p id="n1">1914 was the year. <a href="text.html#r1">Back</a></p>')
        self.assertIn('<a href="text.html#r1">1</a>. 1914 was the year.', docs['notes.html'])

    def test_several_back_links_go_in_one_run(self):
        _, docs = self.one_note('<p id="n1">The note. <a id="b1" href="text.html#r1">\u2191</a> <a id="b2" href="text.html#r1">Back</a></p>')
        self.assertNotIn('Back', docs['notes.html'])
        self.assertNotIn('\u2191', docs['notes.html'])
        self.assertEqual(docs['notes.html'].count('id="b1"'), 1)
        self.assertEqual(docs['notes.html'].count('id="b2"'), 1)

    def test_shared_holder_ids_are_not_duplicated(self):
        _, docs = self.one_note('<div id="n1"><p>The note.</p><p><a id="bk1" href="text.html#r1">\u21a9</a> '
                                '<a id="bk1b" href="text.html#r1">\u21a9</a></p></div>')
        self.assertEqual(docs['notes.html'].count('id="bk1"'), 1)
        self.assertEqual(docs['notes.html'].count('id="bk1b"'), 1)


    def test_back_link_after_an_image_that_holds_all_the_words_stays(self):
        _, docs = self.one_note('<p id="n1"><img src="s.png" alt=""/><a href="text.html#r1">Ibid.</a></p>')
        self.assertIn('Ibid.', docs['notes.html'])

    def test_number_goes_before_the_first_words_between_anchors(self):
        _, docs = self.one_note('<p id="n1"><a id="x"></a>One. <a id="y"></a>Two. <a href="text.html#r1">Back</a></p>')
        self.assertRegex(docs['notes.html'], r'<a href="text.html#r1">1</a>\. One\. <a id="y"')


    def test_label_wrapped_in_bracket_spans_is_the_opening_link(self):
        ep = 'xmlns:epub="http://www.idpf.org/2007/ops"'
        pairs, docs = self.tidy_twice([
            ('text.html', '<p>Text<a href="notes.html#fn1" id="fnref1" epub:type="noteref" %s>[1]</a>.</p>' % ep),
            ('notes.html', '<aside id="fn1" epub:type="footnote" %s><span class="label"><span>[</span>'
                           '<a href="text.html#fnref1">1</a><span>]</span></span><p>The note.</p></aside>' % ep),
        ])
        self.assertEqual(pairs, 0)  # already in the shape a Kindle reads


    def test_note_shape_grid(self):
        """Every combination of how a note opens and ends, with one or two references, comes out with the note's
        own words inside it, its number link first, no back link left, and a stable second run."""
        from lxml import etree
        openings = {
            'plain': ('', '<p>{w} rest{dot}{end}</p>'),
            'anchor': ('', '<p><a id="t{i}"></a>{w} rest{dot}{end}</p>'),
            'image': ('', '<p><img src="i.png" alt=""/> {w} rest{dot}{end}</p>'),
            'citation': ('', '<p><a href="http://x.example/{i}"><i>{w}</i></a>, rest{dot}{end}</p>'),
            'only-citation': ('', '<p><a href="http://x.example/{i}">{w} 2001</a>{dot}{end}</p>'),
            'only-url': ('', '<p><a href="https://example.com/{w}">https://example.com/{w}</a>{end}</p>'),
            'number-then-link': ('', '<p>{i}. <a href="http://x.example/{i}">{w}, p. 23</a>{dot}{end}</p>'),
            'inline': ('', '<p><b><i>{w}</i></b>, rest{dot}{end}</p>'),
            'number': ('', '<p>{i}. {w} rest{dot}{end}</p>'),
            'heading-before': ('<h3>{i}</h3>', '<p>{w} rest{dot}{end}</p>'),
            'heading-inside': ('', '<h3>{i}</h3><p>{w} rest{dot}{end}</p>'),
            'label': ('', '<p><a href="text.html#r{i}">{i}</a>. {w} rest{dot}{end}</p>'),
        }
        back = '<a href="text.html#r{i}">%s</a>'
        endings = {
            'own-para': ('', '<p>%s</p>' % (back % 'Back')),
            'own-para-ru': ('', '\n<p>%s</p>' % (back % '\u0412\u0435\u0440\u043d\u0443\u0442\u044c\u0441\u044f')),
            'inline': (' ' + back % 'Back', ''),
            'arrow': (' ' + back % '\u21a9', ''),
            'two': (' ' + back % '\u2191' + ' ' + back % 'Back', ''),
        }
        for (oname, (before, body)), (ename, (inline, after)), dot, cited in itertools.product(
                openings.items(), endings.items(), ('.', ''), (1, 2)):
            with self.subTest(opening=oname, ending=ename, dot=dot, cited=cited):
                notes, refs = '', []
                for i in (1, 2):
                    w = 'Sentinel%s' % 'xy'[i - 1]
                    notes += before.format(i=i) + '<div id="n%d">' % i + body.format(i=i, w=w, dot=dot, end=inline.format(i=i)) \
                        + after.format(i=i) + '</div>'
                    refs.append('<sup><a id="r%d" href="notes.html#n%d">%d</a></sup>' % (i, i, i))
                    if cited == 2:
                        refs.append(' again<sup><a id="r%db" href="notes.html#n%d">%d</a></sup>' % (i, i, i))
                pairs, _, dst = self.fix([('text.html', '<p>Text%s.</p>' % ' and '.join(refs)), ('notes.html', notes)])
                self.assertGreater(pairs, 0)
                root = etree.fromstring(read_docs(dst)[0]['notes.html'].encode('utf-8'))
                for i, w in ((1, 'Sentinelx'), (2, 'Sentinely')):
                    note = next(x for x in root.iter() if x.get('id') == 'n%d' % i)
                    text = ''.join(note.itertext())
                    self.assertIn(w, text)
                    self.assertNotIn('Sentinel' + 'yx'[i - 1], text)
                    self.assertNotIn('Back', text)
                    self.assertNotRegex(text, '[\u21a9\u2191\u0412]')
                    first = footnotes.opening_link(note)
                    self.assertIsNotNone(first, 'note %d does not open with a link' % i)
                    self.assertTrue(first.get('href').startswith('text.html#r%d' % i))


    def test_plain_number_label_does_not_count_as_note_text(self):
        for note in ('<p id="n1">1. <a href="text.html#r1">Ibid., p. 23.</a></p>',
                     '<p id="n1">[1] <a href="text.html#r1">See p. 4.</a></p>',
                     '<p id="n1"><sup>1</sup> <a href="text.html#r1">Ibid., p. 23.</a></p>'):
            _, docs = self.one_note(note)
            self.assertRegex(docs['notes.html'], r'Ibid\.|See p\. 4\.', note)


class CommandLine(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = footnotes.main(list(args))
        return status, out.getvalue()

    def book(self, rel, docs):
        path = os.path.join(self.tmp.name, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        make_epub(path, docs)
        return path

    def test_fix_without_notes_exits_non_zero_and_writes_nothing(self):
        src = self.book('plain.epub', [('text.html', '<p>No notes.</p>')])
        dst = os.path.join(self.tmp.name, 'fixed.epub')
        status, _ = self.run_main('fix', src, dst)
        self.assertEqual(status, 3)
        self.assertFalse(os.path.exists(dst))

    def test_messages_do_not_mix_with_the_json(self):
        src = self.book('in.epub', TWO_WAY)
        dst, err = os.path.join(self.tmp.name, 'fixed.epub'), io.StringIO()
        self.run_main('--epub-version', '3', 'fix', src, dst)
        for command in ('fix', dst, dst + '.again.epub'), ('fixall', self.tmp.name, dst):
            with self.subTest(command[0]), contextlib.redirect_stderr(err):
                self.assertEqual(json.loads(self.run_main('--epub-version', '3', *command)[1])['pairs'], 0)
        self.assertEqual(err.getvalue().count('nothing to change\n'), 2)

    def test_fix_refuses_to_overwrite(self):
        src = self.book('book.epub', TWO_WAY)
        dst = self.book('fixed.epub', [('text.html', '<p>Old.</p>')])
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.run_main('fix', src, dst), (2, ''))

    def test_version_override_for_fix_fixall_and_survey(self):
        src = self.book('in.epub', TWO_WAY)
        for version, saved in [('2', '3'), ('3', '2')]:
            with self.subTest(version=version), patch('calibre.ebooks.conversion.config.load_defaults',
                                                     return_value={'epub_version': saved}):
                directory = os.path.join(self.tmp.name, version)
                os.mkdir(directory)
                dst = os.path.join(directory, 'fixed.epub')
                self.assertEqual(self.run_main('--epub-version', version, 'fix', src, dst)[0], 0)
                self.assertEqual(self.run_main('fixall', directory, src, '--epub-version', version)[0], 0)
                for path in (dst, os.path.join(directory, 'in.epub')):
                    docs, opf = read_docs(path)
                    self.assertRegex(opf, r'<package[^>]*version="%s[.]0"' % version)
                    self.assertEqual(count(NOTEREF, docs), 2 if version == '3' else 0)
                status, output = self.run_main('survey', '--epub-version', version, dst)
                self.assertEqual(status, 0)
                self.assertEqual(json.loads(output)['todo'], 0)
                if version == '2':
                    status, output = self.run_main('survey', dst)
                    self.assertEqual(status, 0)
                    self.assertEqual(json.loads(output)['todo'], 2)

    def test_fixall_keeps_books_with_the_same_name_apart(self):
        a = self.book('a/Collected.epub', TWO_WAY)
        b = self.book('b/Collected.epub', TWO_WAY)
        out = os.path.join(self.tmp.name, 'out')
        os.mkdir(out)
        status, _ = self.run_main('fixall', out, a, b)
        self.assertEqual(status, 0)
        self.assertEqual(sorted(os.listdir(out)), ['Collected-2.epub', 'Collected.epub'])

    def test_fixall_reports_failed_writes_in_its_exit_status(self):
        a = self.book('a.epub', TWO_WAY)
        status, _ = self.run_main('fixall', os.path.join(self.tmp.name, 'missing'), a)
        self.assertEqual(status, 1)


    def test_wrong_argument_counts_print_usage(self):
        for args in (['fix', 'one.epub'], ['fix'], ['fixall'], ['fixall', 'out'], ['survey']):
            status, out = self.run_main(*args)
            self.assertEqual(status, 2, args)
            self.assertIn('usage', out)


if __name__ == '__main__':
    loader = unittest.defaultTestLoader
    suite = unittest.TestSuite([loader.loadTestsFromTestCase(Footnotes), loader.loadTestsFromTestCase(CommandLine)])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    sys.exit(0 if result.wasSuccessful() else 1)
