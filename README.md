# wpressarc

Convert ai1wm wpress archives to and from tar archives.

## Description

This script converts between the wpress archive format and the tar
archive format. It is intended to be used as a filter, so it reads from
standard input and writes to standard output.

The wpress archive format is a simple format for storing files in a
directory structure, used by the
[All-in-One WP Migration plugin](https://wordpress.org/plugins/all-in-one-wp-migration/).

## Requirements

`wpressarc` is a single Python script that uses only the standard
library, so the only requirement is Python 3.7 or newer. No additional
packages need to be installed.

To use it without Nix, download the script, make it executable, and put
it somewhere in your `PATH`:

    curl -LO https://raw.githubusercontent.com/kugland/wpressarc/master/wpressarc
    chmod +x wpressarc
    install -m755 wpressarc ~/.local/bin/

## Usage

```
wpressarc --from-tar | --to-tar [OPTIONS] [FILE ...] < INPUT
```

Run `wpressarc --help` for the full list of options.

## Running with Nix

If you have [Nix](https://nixos.org/) with flakes enabled, you can run
`wpressarc` directly from this repository without installing it:

    nix run github:kugland/wpressarc -- --to-tar < wordpress.wpress > wordpress.tar

Everything after `--` is passed to `wpressarc` as arguments.

To install it into your user profile:

    nix profile install github:kugland/wpressarc

## Examples

For example, to convert a tar archive to a wpress archive:

    wpressarc --from-tar < wordpress.tar > wordpress.wpress

To convert a wpress archive to a tar archive:

    wpressarc --to-tar < wordpress.wpress > wordpress.tar

To extract a wpress archive:

    wpressarc --to-tar < wordpress.wpress | tar -xvf -

To list the contents of a wpress archive:

    wpressarc --to-tar < wordpress.wpress | tar -tvf -

To extract only files matching a pattern from an archive (wpress or tar):

    wpressarc --to-tar '*.sql' < wordpress.wpress | tar -xvf -

## Notes

wpress archives store only file names, sizes, modification times and
contents. Converting to tar gives every entry the permissions and
ownership set by the options (`root:root`, `0644`/`0755` by default), and
converting from tar skips symlinks, hard links and special files with a
warning.

## License

This script is licensed under the MIT license. See the
[LICENSE](./LICENSE) file for details.
