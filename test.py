from __future__ import annotations

import contextlib
import functools
import hashlib
import argparse
import io
import tarfile
import unittest
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path

ROOT = Path(__file__).resolve().parent

spec = spec_from_loader("wpressarc", SourceFileLoader("wpressarc", str(ROOT / "wpressarc")))
if spec is None:
    raise ImportError("Unable to load wpressarc")
wpressarc = module_from_spec(spec)
if spec.loader is None:
    raise ImportError("Unable to load wpressarc")
spec.loader.exec_module(wpressarc)

EntryHeader = wpressarc.EntryHeader
Archive = wpressarc.Archive

GOLDEN_WPRESS = "dc4f6551d51f47a78998bb44bf2d69235ab36bdb60085f6110d89e1cb059c670"
ASSETS = ["database.sql", "package.json", "uploads/test.jpg"]


class NonSeekable(io.BytesIO):
    """A byte stream that behaves like a pipe."""

    def seekable(self):
        return False

    def seek(self, *args):
        raise io.UnsupportedOperation("seek")


def run(argv, data=b"", *, seekable=True):
    """Run wpressarc's main() in-process; return (exit code, stdout, stderr)."""
    stdin = io.BytesIO(data) if seekable else NonSeekable(data)
    stdout = io.BytesIO()
    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        try:
            code = wpressarc.main(argv, stdin, stdout)
        except SystemExit as e:
            code = e.code
    return code, stdout.getvalue(), stderr.getvalue()


def build_tar(members, *, fmt=tarfile.PAX_FORMAT, compression=""):
    """Build a tar archive from (TarInfo, data or None) pairs."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:" + compression, format=fmt) as tar:
        for tarinfo, data in members:
            tar.addfile(tarinfo, None if data is None else io.BytesIO(data))
    return buf.getvalue()


def make_tar(files, *, mtime=315532800, compression=""):
    """Build a tar archive of regular files, in dict order, names verbatim."""
    members = []
    for name, data in files.items():
        tarinfo = tarfile.TarInfo(name)
        tarinfo.size = len(data)
        tarinfo.mtime = mtime
        members.append((tarinfo, data))
    return build_tar(members, compression=compression)


def assets_tar():
    """The test_assets tar used by the golden hash (./-prefixed, 1980 mtime)."""
    return make_tar({"./" + n: (ROOT / "test_assets" / n).read_bytes() for n in ASSETS})


@functools.lru_cache(maxsize=None)
def assets_wpress():
    return run(["-f"], assets_tar())[1]


def read_tar(data):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        return tar.getmembers()


def names(data):
    return [m.name for m in read_tar(data)]


class TestMain(unittest.TestCase):
    def test_golden_wpress(self):
        code, wp, _ = run(["-f"], assets_tar())
        self.assertEqual(code, 0)
        self.assertEqual(hashlib.sha256(wp).hexdigest(), GOLDEN_WPRESS)

    def test_round_trip(self):
        wp = assets_wpress()
        code, tar, _ = run(["-t"], wp)
        self.assertEqual(code, 0)
        self.assertEqual(run(["-f"], tar)[1], wp)

    def test_help_returns_zero(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run(["-h"])[0], 0)

    def test_from_tar_as_library(self):
        out = io.BytesIO()
        wpressarc.from_tar(io.BytesIO(assets_tar()), out, ["*.sql"])
        self.assertEqual(names(run(["-t"], out.getvalue())[1]), ["database.sql"])


class TestCorruptInput(unittest.TestCase):
    def assertFails(self, data, *, seekable=True, contains="wpressarc: error:"):
        code, _, err = run(["-t"], data, seekable=seekable)
        self.assertEqual(code, 1)
        self.assertIn(contains, err)

    def setUp(self):
        self.wp = assets_wpress()
        self.boundary = wpressarc.HEADER.size + len((ROOT / "test_assets" / "database.sql").read_bytes())

    def test_truncated_at_entry_boundary(self):
        self.assertFails(self.wp[: self.boundary], contains="truncated")

    def test_truncated_mid_header(self):
        self.assertFails(self.wp[: self.boundary + 100])

    def test_truncated_mid_content(self):
        for seekable in (True, False):
            with self.subTest(seekable=seekable):
                self.assertFails(self.wp[: wpressarc.HEADER.size + 1], seekable=seekable)

    def test_empty_input(self):
        self.assertFails(b"", contains="truncated")

    def test_non_utf8_name(self):
        self.assertFails(wpressarc.HEADER.pack(b"\xff", b"0", b"0", b".") + wpressarc.EOF_BLOCK)

    def test_non_numeric_size(self):
        self.assertFails(wpressarc.HEADER.pack(b"x", b"abc", b"0", b".") + wpressarc.EOF_BLOCK)

    def test_name_too_long(self):
        code, _, err = run(["-f"], make_tar({"a" * 300: b"x"}))
        self.assertEqual(code, 1)
        self.assertIn("name field too long", err)
        self.assertIn("a" * 300, err)


class TestEntryHeader(unittest.TestCase):
    def test_write_read(self):
        """Test writing and reading a header."""
        header = EntryHeader("path", "name", 123, 456)
        buf = io.BytesIO()
        header.write_header(buf)
        buf.seek(0)
        sha256 = hashlib.sha256()
        sha256.update(buf.read())
        self.assertEqual(
            sha256.hexdigest(),
            "a2f29ff31bc22f8ab56c032dda5f5dbac253929ab903cfddd5e632861a59a15e",
        )
        buf.seek(0)
        header2 = EntryHeader.read_header(buf)
        self.assertIsNotNone(header2)
        if header2 is not None:
            self.assertEqual(header.path, header2.path)
            self.assertEqual(header.name, header2.name)
            self.assertEqual(header.size, header2.size)
            self.assertEqual(header.mtime, header2.mtime)

    def test_write_read_empty(self):
        """Test writing and reading an empty header."""
        buf = io.BytesIO()
        buf.write(b"\0" * wpressarc.HEADER.size)
        buf.seek(0)
        header2 = EntryHeader.read_header(buf)
        self.assertIsNone(header2)

    def test_from_tarinfo(self):
        """Test converting a TarInfo object to a header."""
        tarinfo = tarfile.TarInfo()
        tarinfo.name = "path/name"
        tarinfo.size = 123
        tarinfo.mtime = 456
        tarinfo.type = tarfile.REGTYPE
        header = EntryHeader.from_tarinfo(tarinfo)
        self.assertIsNotNone(header)
        if header is not None:
            self.assertEqual(header.path, "path")
            self.assertEqual(header.name, "name")
            self.assertEqual(header.size, 123)
            self.assertEqual(header.mtime, 456)

    def test_from_tarinfo_dotdir(self):
        """Test converting a TarInfo object to a header."""
        tarinfo = tarfile.TarInfo()
        tarinfo.name = "name"
        tarinfo.size = 123
        tarinfo.mtime = 456
        tarinfo.type = tarfile.REGTYPE
        header = EntryHeader.from_tarinfo(tarinfo)
        self.assertIsNotNone(header)
        if header is not None:
            self.assertEqual(header.path, ".")
            self.assertEqual(header.name, "name")
            self.assertEqual(header.size, 123)
            self.assertEqual(header.mtime, 456)

    def test_from_tarinfo_dir(self):
        """Test converting a TarInfo object to a header."""
        tarinfo = tarfile.TarInfo()
        tarinfo.name = "path/name"
        tarinfo.size = 123
        tarinfo.mtime = 456
        tarinfo.type = tarfile.DIRTYPE
        header = EntryHeader.from_tarinfo(tarinfo)
        self.assertIsNone(header)

    def test_to_tarinfo(self):
        """Test converting a header to a TarInfo object."""
        header = EntryHeader("path", "name", 123, 456)
        tarinfo = header.to_tarinfo(
            argparse.Namespace(
                mode=0o755, uid=234, gid=567, owner="owner", group="group"
            )
        )
        self.assertEqual(tarinfo.name, "path/name")
        self.assertEqual(tarinfo.size, 123)
        self.assertEqual(tarinfo.mtime, 456)
        self.assertEqual(tarinfo.type, tarfile.REGTYPE)
        self.assertEqual(tarinfo.mode, 0o755)
        self.assertEqual(tarinfo.uid, 234)
        self.assertEqual(tarinfo.gid, 567)
        self.assertEqual(tarinfo.uname, "owner")
        self.assertEqual(tarinfo.gname, "group")


class TestArchive(unittest.TestCase):
    def test_read_write(self):
        """Test reading a WordPress archive."""
        file = io.BytesIO()
        archive = Archive(file)
        entry = EntryHeader("path", "name", 7, 456)
        archive.write(entry, io.BytesIO(b"content"))
        archive.finalize()
        archive.file.seek(0)
        entry2 = archive.next_entry()
        self.assertIsNotNone(entry2)
        if entry2 is not None:
            self.assertEqual(entry.path, entry2.path)
            self.assertEqual(entry.name, entry2.name)
            self.assertEqual(entry.size, entry2.size)
            self.assertEqual(entry.mtime, entry2.mtime)
            buf = archive.file.read(entry2.size)
            self.assertEqual(buf, b"content")
        entry2 = archive.next_entry()
        self.assertIsNone(entry2)


if __name__ == "__main__":
    unittest.main()
