#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "beautifulsoup4",
#     "tinycss2",
# ]
# ///
"""Convert generated FreeBSD documentation HTML into offline EPUB 3 books."""

import argparse
import hashlib
import json
import posixpath
import re
import shutil
import subprocess
import tarfile
import tempfile
import xml.etree.ElementTree as element_tree
import zipfile
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urljoin, urlsplit
from urllib.request import Request, urlopen

import tinycss2
from bs4 import BeautifulSoup


DOWNLOAD_BASE_URL = 'https://download.freebsd.org/doc/en/books/'

APPROVED_BOOKS = {
    'accessibility': ('Alfonso S. Siciliano', '2025 The FreeBSD Foundation'),
    'arch-handbook': (
        'The FreeBSD Documentation Project',
        '2000-2006, 2012-2023 The FreeBSD Documentation Project',
    ),
    'developers-handbook': (
        'The FreeBSD Documentation Project',
        '1995-2026 The FreeBSD Documentation Project',
    ),
    'fdp-primer': ('The FreeBSD Documentation Project', '1998-2026 The FreeBSD Documentation Project'),
    'handbook': ('The FreeBSD Documentation Project', '1995-2026 The FreeBSD Documentation Project'),
    'porters-handbook': (
        'The FreeBSD Documentation Project',
        '2000-2026 The FreeBSD Documentation Project',
    ),
    'faq': ('The FreeBSD Documentation Project', '1995-2026 The FreeBSD Documentation Project'),
    'dev-model': ('Niklas Saers', '2002-2005 Niklas Saers'),
}

DOCUMENTATION_LICENSE = """Copyright 1994-2026 The FreeBSD Project.

Redistribution and use in source (AsciiDoc) and 'compiled' forms (HTML, PDF,
EPUB and so forth) with or without modification, are permitted provided that
the following conditions are met:

1. Redistributions of source code (AsciiDoc) must retain the above copyright
   notice, this list of conditions and the following disclaimer as the first
   lines of this file unmodified.

2. Redistributions in compiled form (converted to PDF, EPUB and other formats)
   must reproduce the above copyright notice, this list of conditions and the
   following disclaimer in the documentation and/or other materials provided
   with the distribution.

THIS DOCUMENTATION IS PROVIDED BY THE FREEBSD DOCUMENTATION PROJECT "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE FREEBSD DOCUMENTATION PROJECT BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
DOCUMENTATION, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""

PROJECT_MODEL_LICENSE = """Copyright (c) 2002-2005 Niklas Saers
All rights reserved.

Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions
are met:
1. Redistributions of source code must retain the above copyright
notice, this list of conditions and the following disclaimer.
2. Redistributions in binary form must reproduce the above copyright
notice, this list of conditions and the following disclaimer in the
documentation and/or other materials provided with the distribution.

THIS SOFTWARE IS PROVIDED BY THE AUTHOR AND CONTRIBUTORS ``AS IS'' AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE DISCLAIMED.
IN NO EVENT SHALL THE AUTHOR OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS
OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT
LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY
OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF
SUCH DAMAGE.
"""

DEFAULT_PALETTE = {
    'pre-background-color': '#F4F4F4',
    'pre-font-color': '#444',
    'links-color': '#0645AD',
    'table-header-background-color': '#F1F3F1',
    'table-header-font-color': '#444',
    'lines-color': '#DDD',
    'admonition-font-color': '#444',
    'admonition-links-color': '#0645AD',
    'example-block-color': '#F1BB16',
    'example-block-background-color': '#FEF8E7',
    'example-block-font-color': '#444',
}
for kind, foreground, background in [
    ('note', '#19407C', '#EAF1FB'),
    ('tip', '#43B929', '#EDFAEA'),
    ('warning', '#BF6900', '#FFF4E6'),
    ('important', '#BF0000', '#FFE6E6'),
    ('caution', '#BF3400', '#FFECE6'),
]:
    DEFAULT_PALETTE[f'admonition-{kind}-color'] = foreground
    DEFAULT_PALETTE[f'admonition-{kind}-background-color'] = background


def parse_html(path):
    return BeautifulSoup(path.read_text(encoding='utf-8'), 'html.parser')


def build_stylesheet(public_root):
    """Retain the light palette and syntax highlighting without website layout rules."""
    palette = dict(DEFAULT_PALETTE)
    root_colors = {}
    light_colors = {}
    syntax_rules = []
    for stylesheet_path in sorted((public_root / 'styles').glob('main*.css')):
        for rule in tinycss2.parse_stylesheet(
            stylesheet_path.read_text(encoding='utf-8'),
            skip_comments=True,
            skip_whitespace=True,
        ):
            if rule.type != 'qualified-rule':
                continue
            selector = tinycss2.serialize(rule.prelude).strip()
            declarations = tinycss2.parse_declaration_list(
                rule.content,
                skip_comments=True,
                skip_whitespace=True,
            )
            for declaration in declarations:
                if declaration.type == 'declaration' and declaration.name.startswith('--'):
                    if selector == '.theme-light':
                        light_colors[declaration.name[2:]] = tinycss2.serialize(declaration.value).strip()
                    elif selector == ':root':
                        root_colors[declaration.name[2:]] = tinycss2.serialize(declaration.value).strip()
            if re.search('\\.(?:highlight|rouge|pygments|hljs|chroma)(?:\\b|[-_])', selector):
                syntax_rules.append((selector, declarations))
    root_colors.update(light_colors)
    palette.update({color_name: color_value for color_name, color_value in root_colors.items() if re.fullmatch(
        '#[0-9a-fA-F]{3,8}',
        color_value,
    )})

    def palette_color(color_name):
        return palette[color_name]
    stylesheet = f'''body {{ line-height: 1.45; }}
a {{ color: {palette_color('links-color')}; }}
h1,h2,h3,h4,h5,h6 {{ page-break-after: avoid; line-height: 1.2; }}
pre,code,kbd,samp {{ font-family: monospace; }}
pre {{ background-color: {palette_color('pre-background-color')}; color: {palette_color('pre-font-color')}; padding: 0.7em; white-space: pre-wrap; overflow-wrap: break-word; font-size: 0.88em; }}
code {{ background-color: {palette_color('pre-background-color')}; color: {palette_color('pre-font-color')}; padding: 0.1em 0.2em; }}
pre code {{ background-color: transparent; color: inherit; padding: 0; font-size: inherit; }}
pre {{ line-height: 1.4; border-radius: 0.25em; margin: 0.75em 0; word-wrap: break-word; }}
.filename {{ font-weight: bold; }}
.copyright,.legalnotice {{ font-size: 0.9em; }}
.listingblock,.literalblock {{ margin: 0.75em 0; }}
.colist td {{ border: 0; }}
.halign-center {{ text-align: center; }}
.halign-right {{ text-align: right; }}
.valign-middle {{ vertical-align: middle; }}
.valign-bottom {{ vertical-align: bottom; }}
img,svg {{ max-width: 100%; height: auto; }}
table {{ border-collapse: collapse; max-width: 100%; margin: 0.7em 0; }}
th,td {{ border: 1px solid {palette_color('lines-color')}; padding: 0.35em; vertical-align: top; }}
th {{ background-color: {palette_color('table-header-background-color')}; color: {palette_color('table-header-font-color')}; }}
.admonitionblock {{ margin: 1em 0; padding: 0.65em; color: {palette_color('admonition-font-color')}; }}
.admonitionblock a {{ color: {palette_color('admonition-links-color')}; }}
.admonitionblock table,.admonitionblock td,.admonitionblock th {{ border: 0; }}
.exampleblock {{ background-color: {palette_color('example-block-background-color')}; color: {palette_color('example-block-font-color')}; border-left: 0.3em solid {palette_color('example-block-color')}; padding: 0.7em; margin: 1em 0; }}
.title,.caption {{ font-weight: bold; }}
.footnote,.footnotes {{ font-size: 0.9em; }}
'''
    for kind in ('note', 'tip', 'warning', 'important', 'caution'):
        foreground, background = (
            palette_color(f'admonition-{kind}-color'),
            palette_color(f'admonition-{kind}-background-color'),
        )
        stylesheet += f'.admonitionblock.{kind} {{ background-color: {background}; border-left: 0.3em solid {foreground}; }}\n'
        stylesheet += f'.admonitionblock.{kind} .admonition-label {{ color: {foreground}; }}\n'
    for selector, declarations in syntax_rules:
        if not re.fullmatch('[\\w\\s.,#>+~*:-]+', selector):
            continue
        properties = []
        for declaration in declarations:
            if declaration.type != 'declaration' or declaration.lower_name not in {
                'color',
                'background-color',
                'font-weight',
                'font-style',
                'text-decoration',
            }:
                continue
            value = tinycss2.serialize(declaration.value).strip()
            value = re.sub('var\\(--([\\w-]+)\\)', lambda match: palette.get(match[1], match[0]), value)
            if 'var(' not in value and 'url(' not in value:
                properties.append(f'{declaration.lower_name}: {value};')
        if properties:
            stylesheet += selector + ' {' + ' '.join(properties) + '}\n'
    return stylesheet


def normalize_admonitions(book_document):
    """Replace web-only icons and layout tables with readable text."""
    for block in book_document.select('.admonitionblock'):
        kind = next((identifier for identifier in (
            'note',
            'tip',
            'warning',
            'important',
            'caution',
        ) if identifier in block.get('class', [])), None)
        if not kind:
            continue
        table = block.find('table', recursive=False)
        cell = table.select_one('td.content') if table else None
        if cell:
            for child in list(cell.contents):
                block.append(child.extract())
            table.decompose()
        label = book_document.new_tag('p', attrs={'class': 'title admonition-label'})
        label.string = kind.title()
        block.insert(0, label)
    for element in book_document.select('i.fa, span.fa'):
        element.decompose()
    for element in book_document.select('i.conum[data-value]'):
        sibling = element.find_next_sibling()
        value = element['data-value']
        if sibling and sibling.name == 'b' and (sibling.get_text(strip=True) in {value, '(' + value + ')'}):
            element.decompose()
        else:
            element.replace_with(book_document.new_string('(' + value + ')'))
    for element in book_document.select('a.anchor'):
        if not element.get_text(strip=True) and (not element.get('id')):
            element.decompose()


def resolve_local_path(original_url, source_path, public_root):
    parsed_url = urlsplit(original_url)
    if parsed_url.scheme or parsed_url.netloc:
        return None
    resolved_path = public_root / unquote(parsed_url.path.lstrip('/')) if parsed_url.path.startswith('/') else source_path.parent / unquote(parsed_url.path)
    resolved_path = resolved_path.resolve() if parsed_url.path else source_path
    if not resolved_path.is_relative_to(public_root):
        return None
    if resolved_path.is_dir():
        resolved_path = resolved_path / 'index.html'
    return resolved_path



def rewrite_book_links(book_document, source_path, public_root, title_tag):
    """Convert chapter links to local anchors when the target exists in the book."""
    anchor_ids = {element['id'] for element in book_document.select('[id]')}
    headings = {re.sub(
        '\\s+',
        ' ',
        element.get_text(' ', strip=True),
    ).casefold(): element['id'] for element in book_document.select('h1[id],h2[id],h3[id],h4[id],h5[id]')}
    book_directory = book_location(source_path)[0]
    book_slug = book_directory.name
    if book_slug not in APPROVED_BOOKS:
        raise ValueError('Book not on allowlist')
    chapter_cache = {}

    def resolve_online_url(resolved_path, original_url):
        parsed_url = urlsplit(original_url)
        if resolved_path is not None:
            return 'https://docs.freebsd.org/' + quote(
                resolved_path.relative_to(public_root).as_posix(),
                safe='/',
            ) + ('?' + parsed_url.query if parsed_url.query else '') + ('#' + parsed_url.fragment if parsed_url.fragment else '')
        return urljoin(
            'https://docs.freebsd.org/' + source_path.relative_to(public_root).as_posix(),
            original_url,
        )
    for link in book_document.select('a[href]'):
        original_url = link['href']
        parsed_url = urlsplit(original_url)
        if parsed_url.scheme not in ('', 'http', 'https', 'mailto'):
            del link['href']
            continue
        if parsed_url.netloc and (not parsed_url.scheme):
            link['href'] = 'https:' + original_url
            continue
        if parsed_url.scheme:
            continue
        resolved_path = resolve_local_path(original_url, source_path, public_root)
        fragment = unquote(parsed_url.fragment)
        if resolved_path is not None and resolved_path.is_relative_to(book_directory) and (fragment in anchor_ids):
            link['href'] = '#' + quote(fragment, safe='-_.:')
            continue
        if resolved_path == source_path and (not fragment):
            link['href'] = '#' + quote(title_tag.get('id') or 'top' if title_tag else 'top')
            continue
        if resolved_path and resolved_path.is_relative_to(book_directory) and (resolved_path.suffix == '.html') and resolved_path.is_file() and (not fragment):
            if resolved_path not in chapter_cache:
                chapter = parse_html(resolved_path)
                candidates = chapter.select('.book-content [id], main .book h1[id]')
                matching_id = next((candidate['id'] for candidate in candidates if candidate['id'] in anchor_ids), None)
                if not matching_id:
                    chapter_heading = chapter.select_one('main .book h1')
                    if chapter_heading:
                        matching_id = headings.get(chapter_heading.get_text(' ', strip=True).casefold())
                chapter_cache[resolved_path] = matching_id
            matching_id = chapter_cache[resolved_path]
            if matching_id:
                link['href'] = '#' + quote(matching_id, safe='-_.:')
                continue
        link['href'] = resolve_online_url(resolved_path, original_url)
    return book_slug


def copy_image_assets(book_document, source_path, public_root, working_directory):
    """Copy referenced local images using stable, collision-resistant filenames."""
    missing_images = []
    assets_directory = working_directory / 'assets'
    assets_directory.mkdir()
    for image in book_document.select('img[src]'):
        original_url = image['src']
        resolved_path = resolve_local_path(original_url, source_path, public_root)
        if resolved_path and resolved_path.is_file():
            name = hashlib.sha256(resolved_path.relative_to(public_root).as_posix().encode()).hexdigest()[:12] + '-' + resolved_path.name
            shutil.copyfile(resolved_path, assets_directory / name)
            image['src'] = 'assets/' + quote(name)
        elif not original_url.startswith('data:'):
            missing_images.append(original_url)
            image.replace_with(book_document.new_string('[Image: ' + image.get('alt', original_url) + ']'))
        if image.parent:
            for attribute in ('srcset', 'loading', 'width', 'height'):
                image.attrs.pop(attribute, None)
    return missing_images


def sanitize_book_markup(book_document):
    """Retain semantic styling and remove website-only event handlers."""
    for element in book_document.find_all(True):
        for attribute in list(element.attrs):
            if attribute.startswith('on'):
                element.attrs.pop(attribute, None)
        if 'style' in element.attrs:
            retained_styles = []
            for declaration in tinycss2.parse_declaration_list(
                element['style'],
                skip_comments=True,
                skip_whitespace=True,
            ):
                if declaration.type == 'declaration' and declaration.lower_name in {
                    'color',
                    'background-color',
                    'font-weight',
                    'font-style',
                    'text-decoration',
                    'text-align',
                    'vertical-align',
                    'white-space',
                }:
                    value = tinycss2.serialize(declaration.value).strip()
                    if 'var(' not in value and 'url(' not in value:
                        retained_styles.append(f'{declaration.lower_name}: {value};')
                elif declaration.type == 'declaration' and declaration.lower_name == 'width' and (element.name in {'col', 'table'}):
                    value = tinycss2.serialize(declaration.value).strip()
                    if re.fullmatch('(?:100|[0-9]{1,2})(?:\\.[0-9]+)?%', value):
                        retained_styles.append(f'width: {value};')
            if retained_styles:
                element['style'] = ' '.join(retained_styles)
            else:
                del element['style']
    if not book_document.select_one('#top'):
        top_anchor = book_document.new_tag('a', id='top')
        book_document.body.insert(0, top_anchor)


def validate_book_content(book_document, original_code, original_counts, missing_images):
    """Reject missing images, changed code text, and invalid local anchors."""
    anchor_counts = Counter(element['id'] for element in book_document.select('[id]'))
    broken_anchors = [link['href'] for link in book_document.select('a[href]') if link['href'].startswith('#') and link['href'] != '#' and (unquote(link['href'][1:]) not in anchor_counts)]
    duplicate_anchors = [identifier for identifier, count in anchor_counts.items() if count > 1]
    if broken_anchors or duplicate_anchors:
        raise ValueError(f'Anchor validation failed: broken={broken_anchors[:20]}, duplicates={duplicate_anchors[:20]}')
    processed = book_document.select_one('.book-content')
    if original_code != [element.get_text() for element in processed.select('pre')]:
        raise ValueError('Code text or whitespace changed during preprocessing')
    for selector, expected in original_counts.items():
        actual = len(processed.select(selector))
        if actual != expected:
            raise ValueError(f'Content count changed for {selector}: {expected} -> {actual}; missing images: {missing_images[:10]}')
    if missing_images:
        raise ValueError(f'Missing/nonlocal images: {missing_images[:20]}')
    print('Validation passed: code text, structure counts, images and local anchors')
    print(f"Prepared: {len(anchor_counts)} IDs, {len(book_document.select('pre'))} code blocks, {len(book_document.select('.admonitionblock'))} admonitions; {len(broken_anchors)} broken anchors")


def append_distribution_notices(book_document, book_slug):
    """Include upstream notices and the unofficial-edition disclaimer."""
    section = book_document.new_tag('section', id='distribution-notices')
    heading = book_document.new_tag('h2')
    heading.string = 'Copyright and distribution notices'
    section.append(heading)
    author, copyright_notice = APPROVED_BOOKS[book_slug]
    for value in (
        f'Author: {author}',
        f'Copyright: {copyright_notice}',
        f'Original documentation: https://docs.freebsd.org/en/books/{book_slug}/',
        'Unofficial EPUB edition. Converted from upstream HTML; formatting and navigation adapted. Not affiliated with or endorsed by the FreeBSD Project or Foundation.',
    ):
        element = book_document.new_tag('p')
        element.string = value
        section.append(element)
    for license_text in [
        DOCUMENTATION_LICENSE,
        PROJECT_MODEL_LICENSE,
    ] if book_slug == 'dev-model' else [DOCUMENTATION_LICENSE]:
        for paragraph in license_text.strip().split('\n\n'):
            element = book_document.new_tag('p')
            element.string = paragraph
            section.append(element)
    book_document.body.append(section)
    for link in book_document.select('a[href]'):
        if 'design-44bsd' in unquote(link['href']).casefold():
            link.unwrap()


def prepare_book(source_path, public_root, working_directory):
    """Prepare a standalone HTML book and its assets for Calibre."""
    source_document = parse_html(source_path)
    original_content = source_document.select_one('.book-content')
    book_wrapper = source_document.select_one('main .book')
    if original_content is None or book_wrapper is None:
        raise ValueError(f'Unrecognized FreeBSD book structure: {source_path}')
    original_code = [element.get_text() for element in original_content.select('pre')]
    original_counts = {selector: len(original_content.select(selector)) for selector in (
        'pre.highlight',
        '.admonitionblock',
        'table.tableblock',
        'img',
        'h1',
        'h2',
        'h3',
        'h4',
        '.footnote',
    )}
    title_tag = book_wrapper.find('h1', recursive=False) or source_document.title
    title = title_tag.get_text(' ', strip=True).split(' | FreeBSD Documentation Portal')[0]
    language = source_path.relative_to(public_root).parts[0]
    book_document = BeautifulSoup(
        '<html><head><meta charset="utf-8"><link rel="stylesheet" href="book.css"></head><body></body></html>',
        'html.parser',
    )
    book_document.html['lang'] = language
    book_document.head.append(book_document.new_tag('title'))
    book_document.title.string = title
    for child in list(book_wrapper.children):
        if child is original_content:
            break
        if getattr(child, 'name', None) not in {'h1', 'div', 'section', 'p'}:
            continue
        classes = set(child.get('class', []))
        if classes & {'book-menu-mobile', 'toc-mobile', 'buttons'}:
            continue
        if child.find('a', href='../') and len(child.get_text(strip=True)) < 100:
            continue
        book_document.body.append(child.extract())
    book_document.body.append(original_content.extract())
    revision = book_wrapper.select_one('.last-modified')
    if revision:
        book_document.body.append(revision.extract())
    for element in book_document.body.select('script, style, link, input, button, form, iframe, .copy-clipboard, .copy-button, .clipboard, .book-menu-mobile, .toc-mobile'):
        if element.parent is not None:
            element.decompose()
    normalize_admonitions(book_document)
    book_slug = rewrite_book_links(book_document, source_path, public_root, title_tag)
    missing_images = copy_image_assets(book_document, source_path, public_root, working_directory)
    sanitize_book_markup(book_document)
    validate_book_content(book_document, original_code, original_counts, missing_images)
    append_distribution_notices(book_document, book_slug)
    (working_directory / 'book.css').write_text(build_stylesheet(public_root), encoding='utf-8')
    (working_directory / 'index.html').write_text(str(book_document), encoding='utf-8')
    return title, language


def normalize_table_columns(document_data):
    """Wrap direct XHTML table columns without changing their attributes."""
    from xml.dom import Node, minidom

    xhtml_namespace = 'http://www.w3.org/1999/xhtml'
    document = minidom.parseString(document_data)
    changed = False
    for table in document.getElementsByTagNameNS(xhtml_namespace, 'table'):
        column_group = None
        for child in list(table.childNodes):
            if child.nodeType != Node.ELEMENT_NODE:
                continue
            if child.namespaceURI != xhtml_namespace or child.localName != 'col':
                column_group = None
                continue
            if column_group is None:
                qualified_name = f'{table.prefix}:colgroup' if table.prefix else 'colgroup'
                column_group = document.createElementNS(xhtml_namespace, qualified_name)
                table.insertBefore(column_group, child)
            column_group.appendChild(child)
            changed = True
    return document.toxml(encoding='utf-8') if changed else document_data


def normalize_epub_tables(path):
    """Repair Calibre table markup in every XHTML manifest document."""
    temporary_path = path.with_name(path.name + '.tables.tmp')
    try:
        with zipfile.ZipFile(path) as original_archive:
            container = element_tree.fromstring(original_archive.read('META-INF/container.xml'))
            package_path = container.find('.//{*}rootfile').get('full-path')
            package = element_tree.fromstring(original_archive.read(package_path))
            manifest = package.find('{http://www.idpf.org/2007/opf}manifest')
            document_paths = {
                posixpath.normpath(posixpath.join(posixpath.dirname(package_path), unquote(item.get('href'))))
                for item in manifest if item.get('media-type') == 'application/xhtml+xml'
            }
            changes = {}
            for document_path in document_paths:
                original_data = original_archive.read(document_path)
                normalized_data = normalize_table_columns(original_data)
                if normalized_data != original_data:
                    changes[document_path] = normalized_data
            if not changes:
                return
            with zipfile.ZipFile(temporary_path, 'w') as updated_archive:
                updated_archive.comment = original_archive.comment
                for member_info in original_archive.infolist():
                    member_data = changes.get(member_info.filename)
                    if member_data is None:
                        member_data = original_archive.read(member_info.filename)
                    updated_archive.writestr(member_info, member_data)
        with zipfile.ZipFile(temporary_path) as validated_archive:
            if validated_archive.testzip() is not None:
                raise ValueError('EPUB ZIP integrity check failed')
        temporary_path.replace(path)
        print(f'Normalized table columns in {len(changes)} XHTML documents', flush=True)
    finally:
        temporary_path.unlink(missing_ok=True)


def add_inline_toc(path):
    """Make Calibre's EPUB 3 navigation document visible after the cover."""
    package_namespace = 'http://www.idpf.org/2007/opf'
    xhtml_namespace = 'http://www.w3.org/1999/xhtml'
    epub_namespace = 'http://www.idpf.org/2007/ops'
    def package_tag(name):
        return f'{{{package_namespace}}}{name}'

    with zipfile.ZipFile(path) as original_archive:
        container = element_tree.fromstring(original_archive.read('META-INF/container.xml'))
        package_path = container.find('.//{*}rootfile').get('full-path')
        package = element_tree.fromstring(original_archive.read(package_path))
        manifest = package.find(package_tag('manifest'))
        spine = package.find(package_tag('spine'))
        navigation_item = next((item for item in manifest if 'nav' in item.get('properties', '').split()))
        navigation_id = navigation_item.get('id')
        if any((item.get('idref') == navigation_id for item in spine)):
            return
        navigation_path = posixpath.normpath(posixpath.join(
            posixpath.dirname(package_path),
            unquote(navigation_item.get('href')),
        ))
        document = element_tree.fromstring(original_archive.read(navigation_path))
        contents_navigation = next((element for element in document.iter(f'{{{xhtml_namespace}}}nav') if 'toc' in element.get(
            f'{{{epub_namespace}}}type',
            '',
        ).split()))
        if not any((element.tag in {f'{{{xhtml_namespace}}}h{item}' for item in range(1, 7)} for element in contents_navigation)):
            heading = element_tree.Element(f'{{{xhtml_namespace}}}h1')
            heading.text = 'Table of Contents'
            contents_navigation.insert(0, heading)
        first_spine_item = next(iter(spine), None)
        items = {item.get('id'): item for item in manifest}
        has_cover = first_spine_item is not None and posixpath.basename(items[first_spine_item.get('idref')].get('href', '')) == 'titlepage.xhtml'
        spine.insert(
            1 if has_cover else 0,
            element_tree.Element(package_tag('itemref'), {'idref': navigation_id}),
        )
        element_tree.register_namespace('', package_namespace)
        element_tree.register_namespace('dc', 'http://purl.org/dc/elements/1.1/')
        package_data = element_tree.tostring(package, encoding='utf-8', xml_declaration=True)
        element_tree.register_namespace('', xhtml_namespace)
        element_tree.register_namespace('epub', epub_namespace)
        navigation_data = element_tree.tostring(document, encoding='utf-8', xml_declaration=True)
        changes = {package_path: package_data, navigation_path: navigation_data}
        temporary_path = path.with_name(path.name + '.toc.tmp')
        try:
            with zipfile.ZipFile(temporary_path, 'w') as updated_archive:
                for member_info in original_archive.infolist():
                    updated_archive.writestr(
                        member_info,
                        changes.get(member_info.filename, original_archive.read(member_info.filename)),
                    )
            with zipfile.ZipFile(temporary_path) as validated_archive:
                if validated_archive.testzip() is not None:
                    raise ValueError('EPUB ZIP integrity check failed')
        except BaseException:
            temporary_path.unlink(missing_ok=True)
            raise
    temporary_path.replace(path)


def fetch_url(request_url, headers=None):
    return urlopen(
        Request(request_url, headers={'User-Agent': 'FreeBSD-EPUB-Generator/6', **(headers or {})}),
        timeout=90,
    )


def discover_books():
    with fetch_url(DOWNLOAD_BASE_URL) as response:
        directory_listing = BeautifulSoup(response.read(), 'html.parser')
    book_slugs = sorted({link['href'].rstrip('/') for link in directory_listing.select('a[href]') if re.fullmatch(
        '[a-z0-9][a-z0-9-]*/',
        link['href'],
    )})
    if not book_slugs:
        raise ValueError('No book directories found on official server')
    return sorted(set(book_slugs) & APPROVED_BOOKS.keys())


def download_archive(book_slug, cache_directory, offline=False):
    if book_slug not in APPROVED_BOOKS:
        raise ValueError('Book not on allowlist')
    archive = cache_directory / f'{book_slug}_en.tar.gz'
    metadata_path = archive.with_suffix('.json')
    if offline:
        if not archive.is_file():
            raise ValueError(f'Archive not cached: {archive}')
        return archive
    headers = {}
    if archive.is_file() and metadata_path.is_file():
        previous_metadata = json.loads(metadata_path.read_text())
        for field_name, header in [('etag', 'If-None-Match'), ('modified', 'If-Modified-Since')]:
            if previous_metadata.get(field_name):
                headers[header] = previous_metadata[field_name]
    request_url = urljoin(DOWNLOAD_BASE_URL, f'{book_slug}/{archive.name}')
    temporary_archive = archive.with_suffix('.part')
    try:
        try:
            response = fetch_url(request_url, headers)
        except HTTPError as error:
            if error.code == 304 and archive.is_file():
                print(f'Cached: {book_slug}', flush=True)
                return archive
            raise
        with response, temporary_archive.open('wb') as stream:
            shutil.copyfileobj(response, stream)
            metadata = {
                'etag': response.headers.get('ETag'),
                'modified': response.headers.get('Last-Modified'),
            }
            content_length = response.headers.get('Content-Length')
        if content_length and temporary_archive.stat().st_size != int(content_length):
            raise ValueError('Incomplete download')
        with tarfile.open(temporary_archive, 'r:gz') as tar_archive:
            if not tar_archive.getmembers():
                raise ValueError('Empty archive')
        temporary_archive.replace(archive)
        metadata_path.write_text(json.dumps(metadata), encoding='utf-8')
        print(f'Downloaded: {archive.name}', flush=True)
        return archive
    finally:
        temporary_archive.unlink(missing_ok=True)


def extract_archive(archive, destination_directory):
    """Extract regular files and directories without allowing path traversal or links."""
    with tarfile.open(archive, 'r:gz') as tar_archive:
        for item in tar_archive:
            target = (destination_directory / item.name).resolve()
            if not target.is_relative_to(destination_directory.resolve()) or item.name.startswith('/'):
                raise ValueError(f'Unsafe archive path: {item.name}')
            if item.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif item.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar_archive.extractfile(item) as source_stream, target.open('wb') as destination_stream:
                    shutil.copyfileobj(source_stream, destination_stream)
            else:
                raise ValueError(f'Unsupported archive member: {item.name}')


def book_location(path):
    directory = path.parent.parent if path.parent.name == 'book' else path.parent
    if directory.parent.name != 'books':
        return None
    public_root = directory.parent.parent.parent
    if not (public_root / 'styles').is_dir():
        return None
    return directory, public_root


def find_books(source):
    """Prefer the complete book view over individual chapter pages."""
    paths = [source] if source.is_file() else sorted(source.rglob('index.html'))
    selected_books = {}
    for path in paths:
        location = book_location(path)
        if location is None:
            continue
        directory, public_root = location
        if directory.name not in APPROVED_BOOKS:
            continue
        full_book_path = directory / 'book' / 'index.html'
        candidate = full_book_path if full_book_path.is_file() else directory / 'index.html'
        if candidate.is_file():
            selected_books[directory] = (candidate, public_root)
    return [selected_books[directory_key] for directory_key in sorted(selected_books)]


def sanitize_filename(title):
    return re.sub('[<>:"/\\\\|?*\\x00-\\x1f]', ' - ', title).strip(' .') or 'FreeBSD Book'


def hash_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def hash_prepared_content(working_directory):
    """Hash normalized paths and file contents, independent of archive metadata."""
    digest = hashlib.sha256()
    for prepared_file in sorted(working_directory.rglob('*')):
        if prepared_file.is_file():
            digest.update(prepared_file.relative_to(working_directory).as_posix().encode() + b'\x00' + bytes.fromhex(hash_file(prepared_file)))
    return digest.hexdigest()


def convert_book(source_path, public_root, arguments):
    """Convert a prepared book and replace the previous EPUB only after success."""
    output_directory = arguments.output_dir.resolve()
    with tempfile.TemporaryDirectory(prefix='freebsd-epub-') as temporary_directory:
        working_directory = Path(temporary_directory).resolve()
        title, language = prepare_book(source_path, public_root, working_directory)
        book_slug = book_location(source_path)[0].name
        source_hash = hash_prepared_content(working_directory)
        cover_hash = hash_file(arguments.cover) if arguments.cover else ''
        fingerprint = hashlib.sha256(
            (source_hash + hash_file(Path(__file__)) + cover_hash).encode()
        ).hexdigest()
        book_filename = sanitize_filename(title)
        arguments.records[book_slug] = {
            'title': title,
            'filename': book_filename + '.epub',
            'source_sha256': source_hash,
            'author': APPROVED_BOOKS[book_slug][0],
            'cover_sha256': cover_hash or None,
        }
        destination = output_directory / (book_filename + ('.prepared' if arguments.prepare_only else '.epub'))
        log_path = output_directory / (book_filename + '.log')
        state_path = output_directory / '.state' / (book_filename + '.json')
        if destination.exists() and not arguments.force and not arguments.prepare_only:
            if state_path.exists() and json.loads(state_path.read_text()).get('fingerprint') == fingerprint:
                if arguments.epubcheck and not arguments.prepare_only:
                    subprocess.run(['epubcheck', str(destination)], check=True)
                print(f'SKIP unchanged: {destination.name}')
                return
        print(f'\n{title}', flush=True)
        if arguments.prepare_only:
            if destination.exists():
                shutil.rmtree(destination)
            shutil.copytree(working_directory, destination)
            return
        temporary_epub = working_directory / 'result.epub'
        prepared_document = parse_html(working_directory / 'index.html')
        book_content = prepared_document.select_one('.book-content')
        chapter_level = next((heading_level for heading_level in (2, 3, 4, 1) if book_content.select(f'h{heading_level}')), 2)
        command = [
            'ebook-convert',
            str(working_directory / 'index.html'),
            str(temporary_epub),
            '--epub-version',
            '3',
            '--disable-font-rescaling',
            '--title',
            title,
            '--authors',
            APPROVED_BOOKS[book_slug][0],
            '--language',
            language,
            '--chapter',
            f'//h:h{chapter_level}',
            '--level1-toc',
            f'//h:h{chapter_level}',
            '--level2-toc',
            f'//h:h{min(chapter_level + 1, 6)}',
            '--level3-toc',
            f'//h:h{min(chapter_level + 2, 6)}',
            '--chapter-mark',
            'pagebreak',
            '--output-profile',
            'tablet',
        ]
        if arguments.cover:
            command += ['--cover', str(arguments.cover.resolve())]
        with log_path.open('w', encoding='utf-8') as stream:
            subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, check=True)
        add_inline_toc(temporary_epub)
        normalize_epub_tables(temporary_epub)
        if arguments.epubcheck:
            subprocess.run(['epubcheck', str(temporary_epub)], check=True)
        pending_epub = destination.with_suffix('.epub.part')
        try:
            shutil.copyfile(temporary_epub, pending_epub)
            pending_epub.replace(destination)
        finally:
            pending_epub.unlink(missing_ok=True)
        state_path.parent.mkdir(exist_ok=True)
        temporary_state = state_path.with_suffix('.tmp')
        temporary_state.write_text(
            json.dumps({'fingerprint': fingerprint}), encoding='utf-8'
        )
        temporary_state.replace(state_path)
        print(f'Saved {destination}; log: {log_path}', flush=True)


def main():
    parser = argparse.ArgumentParser(description='Download and convert official FreeBSD books to EPUB 3.')
    parser.add_argument(
        'source',
        nargs='?',
        type=Path,
        help='optional local HTML directory or .tar.gz; omit to download official books',
    )
    parser.add_argument(
        '-o',
        '--output-dir',
        type=Path,
        default=Path(__file__).resolve().parent / 'FreeBSD-EPUBS',
    )
    parser.add_argument('--cache-dir', type=Path, default=Path.home() / '.cache/freebsd-epub')
    parser.add_argument('--book', action='append', help='select a book slug; repeat for multiple')
    parser.add_argument('--offline', action='store_true', help='use cached archives without network')
    parser.add_argument('--list', action='store_true', help='list official book slugs without converting')
    parser.add_argument('--cover', type=Path, help='cover image for a single selected book')
    parser.add_argument('--force', action='store_true', help='reconvert even if unchanged')
    parser.add_argument('--prepare-only', action='store_true', help='save cleaned HTML instead of EPUB')
    parser.add_argument('--epubcheck', action='store_true', help='require EPUBCheck before saving')
    arguments = parser.parse_args()
    arguments.records = {}
    if arguments.epubcheck and (not shutil.which('epubcheck')):
        parser.error('epubcheck not found')
    if arguments.book and (not set(arguments.book) <= APPROVED_BOOKS.keys()):
        parser.error('Requested book is not on the allowlist')
    cache_directory = arguments.cache_dir.resolve()
    cache_directory.mkdir(parents=True, exist_ok=True)
    if arguments.source and (not arguments.source.exists()):
        parser.error('source does not exist')
    if arguments.source and (arguments.offline or arguments.list):
        parser.error('local source cannot be combined with --offline or --list')
    if not arguments.list and (not arguments.prepare_only) and (not shutil.which('ebook-convert')):
        parser.error('ebook-convert not found; install Calibre')
    if arguments.cover and (not arguments.cover.is_file()):
        parser.error('cover not found')
    arguments.output_dir.mkdir(parents=True, exist_ok=True)
    failed_books = []
    successful_books = []

    def run_archive(archive, book_slug):
        with tempfile.TemporaryDirectory(prefix='freebsd-src-') as temporary_path:
            public_root = Path(temporary_path).resolve()
            extract_archive(archive, public_root)
            jobs = find_books(public_root)
            if arguments.book:
                jobs = [book_job for book_job in jobs if book_location(book_job[0])[0].name in arguments.book]
            if not jobs:
                raise ValueError('No approved generated FreeBSD book HTML found')
            if book_slug in APPROVED_BOOKS and {book_location(book_job[0])[0].name for book_job in jobs} != {book_slug}:
                raise ValueError('Unexpected archive book identity')
            if arguments.cover and len(jobs) != 1:
                raise ValueError('Cover requires a single book')
            for path, public_root in jobs:
                convert_book(path, public_root, arguments)

    def attempt(label, operation):
        try:
            operation()
            successful_books.append(label)
        except Exception as error:
            failed_books.append(label)
            print(f'FAILED {label}: {error}', flush=True)
    if arguments.source:
        source = arguments.source.resolve()
        if source.name.endswith('.tar.gz'):
            attempt(source.name, lambda: run_archive(source, source.name))
        else:
            jobs = find_books(source)
            if arguments.book:
                jobs = [book_job for book_job in jobs if book_location(book_job[0])[0].name in arguments.book]
            if not jobs:
                parser.error('no generated FreeBSD book HTML found')
            if arguments.cover and len(jobs) != 1:
                parser.error('--cover requires one book')
            for path, public_root in jobs:
                attempt(book_location(path)[0].name, lambda: convert_book(path, public_root, arguments))
    else:
        try:
            book_slugs = sorted((archive_path.name.removesuffix('_en.tar.gz') for archive_path in cache_directory.glob('*_en.tar.gz'))) if arguments.offline else discover_books()
        except (OSError, ValueError) as error:
            parser.error(str(error))
        book_slugs = sorted(set(book_slugs) & APPROVED_BOOKS.keys())
        if not arguments.book and (not arguments.offline) and (set(book_slugs) != APPROVED_BOOKS.keys()):
            parser.error('Approved books missing from server listing')
        if arguments.book:
            unknown_books = set(arguments.book) - set(book_slugs)
            if unknown_books:
                parser.error(f'Unknown or uncached books: {sorted(unknown_books)}')
            book_slugs = [book_slug for book_slug in book_slugs if book_slug in arguments.book]
        if arguments.list:
            print('\n'.join(book_slugs))
            return 0
        if not book_slugs:
            parser.error('No books available')
        if arguments.cover and len(book_slugs) != 1:
            parser.error('--cover requires one selected book')
        for book_slug in book_slugs:
            attempt(
                book_slug,
                lambda: run_archive(download_archive(book_slug, cache_directory, arguments.offline), book_slug),
            )
    print(f'\nCompleted: {len(successful_books)}; failed: {len(failed_books)}')
    if failed_books:
        print('Failed books: ' + ', '.join(failed_books))
    elif not arguments.prepare_only:
        manifest = {'schema': 1, 'converter_sha256': hash_file(Path(__file__)), 'books': arguments.records}
        manifest_path = arguments.output_dir / 'manifest.json'
        if set(arguments.records) == APPROVED_BOOKS.keys():
            temporary_path = manifest_path.with_suffix('.tmp')
            temporary_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + '\n')
            temporary_path.replace(manifest_path)
        else:
            print('Partial selection: full collection manifest not updated')
    return int(bool(failed_books))

if __name__ == '__main__':
    raise SystemExit(main())
