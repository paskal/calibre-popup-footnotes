# Copyright (C) 2026 Dmitry Verkhoturov
# SPDX-License-Identifier: GPL-3.0-only
from calibre.customize import FileTypePlugin


class PopupFootnotes(FileTypePlugin):
    name = 'Pop-up Footnotes'
    description = ('Prepares pop-up footnotes when adding or converting EPUB and AZW3 books. '
                   'EPUB 2 books keep their version and receive linked note numbers. EPUB 3 and AZW3 '
                   'also receive footnote markup. If pop-ups do not work on your reader, open '
                   'Preferences → Output options → EPUB output, set "EPUB version" to 3, then convert '
                   'the book to EPUB again.')
    supported_platforms = ['windows', 'osx', 'linux']
    author = 'Dmitry Verkhoturov'
    version = (1, 3, 1)
    minimum_calibre_version = (7, 0, 0)
    file_types = {'epub', 'azw3'}
    on_import = True
    on_postprocess = True

    def run(self, path_to_ebook):
        import os

        from calibre_plugins.popup_footnotes.footnotes import fix_file
        out = self.temporary_file(os.path.splitext(path_to_ebook)[1].lower()).name
        pairs, notes = fix_file(path_to_ebook, out)
        if not pairs:
            return path_to_ebook
        print('Pop-up Footnotes: processed %d footnote links, %d notes in %s' % (pairs, notes, path_to_ebook))
        return out
