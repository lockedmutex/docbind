#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Publish a complete EPUB collection when its manifest changes."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path


PROJECT_DIRECTORY = Path(__file__).resolve().parent
OUTPUT_DIRECTORY = PROJECT_DIRECTORY / 'FreeBSD-EPUBS'
EXPECTED_BOOKS = {
    'accessibility',
    'arch-handbook',
    'developers-handbook',
    'fdp-primer',
    'handbook',
    'porters-handbook',
    'faq',
    'dev-model',
}
VERSION_PATTERN = re.compile(r'v\d{4}\.\d{2}\.\d{2}\.\d+')


def run_github_cli(*arguments):
    return subprocess.check_output(['gh', *arguments], text=True).strip()


def list_repository_releases(repository):
    pages = json.loads(
        run_github_cli(
            'api', '--paginate', '--slurp',
            f'repos/{repository}/releases?per_page=100',
        )
    )
    return [release for page in pages for release in page]


def has_complete_collection(release):
    filenames = {
        asset['name'] for asset in release.get('assets', [])
        if asset.get('state') == 'uploaded'
    }
    required_files = {
        'manifest.json', 'THIRD_PARTY_NOTICES.txt', 'FreeBSD-EPUBS.zip', 'SHA256SUMS'
    }
    epub_count = sum(filename.endswith('.epub') for filename in filenames)
    return required_files <= filenames and epub_count == len(EXPECTED_BOOKS)


def find_previous_release(releases, publish_publicly):
    eligible_tags = [
        release['tag_name']
        for release in releases
        if not release['prerelease']
        and (not release['draft'] or not publish_publicly)
        and VERSION_PATTERN.fullmatch(release['tag_name'])
        and has_complete_collection(release)
    ]
    return max(
        eligible_tags,
        key=lambda version: tuple(map(int, version[1:].split('.'))),
        default=None,
    )


def calculate_next_tag(repository, releases):
    """Allocate a UTC calendar version without reusing a tag or draft release."""
    prefix = datetime.now(timezone.utc).strftime('v%Y.%m.%d.')
    repository_tags = run_github_cli(
        'api', '--paginate', f'repos/{repository}/tags?per_page=100',
        '--jq', '.[].name',
    ).splitlines()
    occupied_tags = set(repository_tags)
    occupied_tags.update(release['tag_name'] for release in releases)
    revision = max(
        (
            int(version[len(prefix):])
            for version in occupied_tags
            if version.startswith(prefix) and version[len(prefix):].isdigit()
        ),
        default=-1,
    ) + 1
    return f'{prefix}{revision}'


def collect_release_assets(manifest, staging_directory):
    """Validate the allowlisted EPUBs and package them with notices and checksums."""
    assets = []
    filenames = set()
    failed_books = []
    for record in manifest['books'].values():
        filename = record['filename']
        if Path(filename).name != filename or not filename.endswith('.epub'):
            raise ValueError(f'Invalid EPUB filename: {filename}')
        if filename in filenames:
            raise ValueError(f'Duplicate EPUB filename: {filename}')
        filenames.add(filename)
        epub_path = OUTPUT_DIRECTORY / filename
        if not epub_path.is_file():
            raise FileNotFoundError(epub_path)
        print(f'Validating: {filename}', flush=True)
        result = subprocess.run(['epubcheck', str(epub_path)], check=False)
        if result.returncode != 0:
            failed_books.append(f'{filename} (exit {result.returncode})')
        else:
            assets.append(epub_path)

    if failed_books:
        raise ValueError('EPUBCheck failed for: ' + '; '.join(failed_books))

    assets.extend([
        OUTPUT_DIRECTORY / 'manifest.json',
        PROJECT_DIRECTORY / 'THIRD_PARTY_NOTICES.txt',
    ])
    bundle_path = staging_directory / 'FreeBSD-EPUBS.zip'
    with zipfile.ZipFile(bundle_path, 'w', zipfile.ZIP_DEFLATED) as archive:
        for asset in assets:
            archive.write(asset, asset.name)
    assets.append(bundle_path)

    checksum_path = staging_directory / 'SHA256SUMS'
    checksum_path.write_text(
        ''.join(f'{hash_file(asset)}  {asset.name}\n' for asset in assets),
        encoding='utf-8',
    )
    assets.append(checksum_path)
    return assets


def hash_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def build_release_notes(manifest, previous_manifest):
    """Summarize changes in the prepared book collection."""
    current_books = manifest['books']
    previous_books = previous_manifest['books'] if previous_manifest else {}
    lines = ['## Changes', '']
    if previous_manifest is None:
        lines.append('Initial EPUB collection (8 books).')
    else:
        for book_slug, book_record in sorted(current_books.items()):
            previous_record = previous_books.get(book_slug)
            if previous_record is None:
                lines.append(f"- Added {book_record['title']}.")
            elif book_record != previous_record:
                lines.append(f"- Updated {book_record['title']}.")
        for book_slug in sorted(previous_books.keys() - current_books.keys()):
            lines.append(f"- Removed {previous_books[book_slug]['title']}.")
        if manifest.get('converter_sha256') != previous_manifest.get('converter_sha256'):
            lines.append('- Updated the EPUB generator.')
        if len(lines) == 2:
            lines.append('- Updated collection metadata.')
    lines.extend(['', 'Unofficial EPUB editions. See bundled copyright and license notices.'])
    return '\n'.join(lines)


def main():
    repository = os.environ['GITHUB_REPOSITORY']
    commit_sha = os.environ['GITHUB_SHA']
    publish_publicly = os.environ.get('PUBLISH_RELEASE', 'true') == 'true'

    manifest_path = OUTPUT_DIRECTORY / 'manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if set(manifest['books']) != EXPECTED_BOOKS:
        raise ValueError('Incomplete or unapproved collection')

    releases = list_repository_releases(repository)
    previous_tag = find_previous_release(releases, publish_publicly)

    with tempfile.TemporaryDirectory(prefix='freebsd-release-') as temporary_directory:
        staging_directory = Path(temporary_directory)
        previous_manifest = None
        if previous_tag:
            run_github_cli(
                'release', 'download', previous_tag,
                '--repo', repository,
                '--pattern', 'manifest.json',
                '--dir', str(staging_directory),
            )
            previous_manifest = json.loads(
                (staging_directory / 'manifest.json').read_text(encoding='utf-8')
            )
            if previous_manifest == manifest:
                print(f'No changes since {previous_tag}')
                return

        assets = collect_release_assets(manifest, staging_directory)
        version = calculate_next_tag(repository, releases)
        run_github_cli(
            'release', 'create', version,
            '--repo', repository,
            '--draft',
            '--target', commit_sha,
            '--title', version,
            '--notes', build_release_notes(manifest, previous_manifest),
            *(str(asset) for asset in assets),
        )
        if publish_publicly:
            run_github_cli(
                'release', 'edit', version,
                '--repo', repository,
                '--draft=false', '--latest',
            )
        print(f'Created {version} ({"public" if publish_publicly else "draft"})')


if __name__ == '__main__':
    main()
