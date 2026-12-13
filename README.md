# DocBind (FreeBSD EBook Generator)

Generate unofficial EPUB 3 editions of FreeBSD documentation from the [official HTML archives](https://download.freebsd.org/doc/en/books/). Preserves code, syntax highlighting, images, admonitions and tables of contents.

## Requirements

- Python 3.10 or later
- [uv](https://docs.astral.sh/uv/)
- [Calibre](https://calibre-ebook.com/) (`ebook-convert` on `PATH`)
- [EPUBCheck](https://github.com/w3c/epubcheck) (optional for local use, required for releases)

Python dependencies are declared in `main.py` and installed automatically by uv.

## Usage

```sh
uv run main.py
```

EPUBs and conversion logs are saved to `FreeBSD-EPUBS/` next to the script. Downloaded archives are cached in `~/.cache/freebsd-epub/`. Unchanged books are skipped.

| Command | Description |
| --- | --- |
| `uv run main.py --help` | Show available arguments. |
| `uv run main.py --list` | List available book identifiers. |
| `uv run main.py --book handbook` | Convert a selected book. Repeat `--book` to select multiple books. |
| `uv run main.py --offline` | Convert cached archives without accessing the server. |
| `uv run main.py --offline --list` | List cached books. |
| `uv run main.py --force` | Rebuild books even if unchanged. |
| `uv run main.py --epubcheck` | Validate EPUBs before saving or when skipping an existing book. |
| `uv run main.py --prepare-only` | Save cleaned HTML and assets instead of EPUBs. |
| `uv run main.py --output-dir ./books` | Set the output directory. Short option: `-o`. |
| `uv run main.py --cache-dir ./cache` | Set the archive cache directory. |
| `uv run main.py --book handbook --cover cover.png` | Use a custom cover for one book. |
| `uv run main.py ./handbook_en.tar.gz` | Convert a local HTML archive. |
| `uv run main.py ./extracted` | Convert books from a local extracted directory. |
| `uv run main.py ./extracted/public/en/books/handbook/book/index.html` | Convert a generated book HTML file. |

## Supported books

- FreeBSD Accessibility Handbook (`accessibility`)
- FreeBSD Architecture Handbook (`arch-handbook`)
- FreeBSD Developers' Handbook (`developers-handbook`)
- FreeBSD Documentation Project Primer for New Contributors (`fdp-primer`)
- FreeBSD Handbook (`handbook`)
- FreeBSD Porter's Handbook (`porters-handbook`)
- Frequently Asked Questions for FreeBSD (`faq`)
- A project model for the FreeBSD Project (`dev-model`)

Only allowlisted books are downloaded or converted.

## Releases

GitHub Actions runs weekly on NIX actions and can also be triggered manually. A release is created only when the collection manifest changes and the current UTC date has no existing release tag. Releases use `vYYYY.MM.DD` (UTC) and include individual EPUBs, a complete ZIP, checksums and notices.

`uv run release.py` is intended for CI and requires EPUBCheck, the GitHub CLI, `GH_TOKEN`, `GITHUB_REPOSITORY`, `GITHUB_SHA` and a complete generated collection. Releases are published automatically and marked Latest. Set `PUBLISH_RELEASE=false` in the workflow to use drafts instead. Release notes list changed books and generator updates. Review chapter and asset licenses before enabling the public workflow.

## Notices

- This project is independent of and not endorsed by the FreeBSD Project or Foundation.
- The documentation retains its original copyright and applicable licenses. See [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt) and the notices embedded in each EPUB.
- The generator's license does not replace the licenses of upstream documentation.

## License

The source code of this project is licensed under the BSD-2-Clause license.
Generated EPUBs remain subject to their respective upstream licenses. See [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt) for details.
