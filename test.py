from __future__ import annotations

import contextlib
import functools
import hashlib
import io
import os
import subprocess
import sys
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
sys.modules["wpressarc"] = wpressarc  # dataclasses resolve annotations via sys.modules
spec.loader.exec_module(wpressarc)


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

    def test_negative_or_malformed_size(self):
        for size in (str(-wpressarc.HEADER.size).encode(), b"-5", b"+5", b"1_0"):
            raw = wpressarc.HEADER.pack(b"x", size, b"0", b".") + wpressarc.EOF_BLOCK
            for argv in (["-t", "nomatch"], ["-t"]):
                with self.subTest(size=size, argv=argv):
                    code, _, err = run(argv, raw)
                    self.assertEqual(code, 1)
                    self.assertIn("invalid header", err)

    def test_name_too_long(self):
        code, _, err = run(["-f"], make_tar({"a" * 300: b"x"}))
        self.assertEqual(code, 1)
        self.assertIn("name field too long", err)
        self.assertIn("a" * 300, err)


GOLDEN_HEADER = "a2f29ff31bc22f8ab56c032dda5f5dbac253929ab903cfddd5e632861a59a15e"


class TestEntryIO(unittest.TestCase):
    def test_header_golden(self):
        buf = io.BytesIO()
        wpressarc.write_entry(buf, wpressarc.Entry("path/name", 123, 456), io.BytesIO())
        self.assertEqual(hashlib.sha256(buf.getvalue()).hexdigest(), GOLDEN_HEADER)

    def test_write_read(self):
        entry = wpressarc.Entry("uploads/test.jpg", 7, 456)
        buf = io.BytesIO()
        wpressarc.write_entry(buf, entry, io.BytesIO(b"content"))
        buf.write(wpressarc.EOF_BLOCK)
        buf.seek(0)
        self.assertEqual(wpressarc.read_entry(buf), entry)
        self.assertEqual(buf.read(7), b"content")
        self.assertIsNone(wpressarc.read_entry(buf))

    def test_read_eof_block(self):
        self.assertIsNone(wpressarc.read_entry(io.BytesIO(wpressarc.EOF_BLOCK)))


class TestSkip(unittest.TestCase):
    def test_skip_seekable(self):
        f = io.BytesIO(b"abcdef")
        wpressarc.skip(f, 4)
        self.assertEqual(f.read(), b"ef")

    def test_skip_non_seekable(self):
        f = NonSeekable(b"abcdef")
        wpressarc.skip(f, 4)
        self.assertEqual(f.read(), b"ef")

    def test_skip_short_non_seekable(self):
        with self.assertRaises(wpressarc.FormatError):
            wpressarc.skip(NonSeekable(b"ab"), 4)


def kinds(data):
    return [(m.name, m.type, m.mode) for m in read_tar(data)]


class TestNames(unittest.TestCase):
    def setUp(self):
        self.wp = assets_wpress()

    def test_normalize(self):
        self.assertEqual(wpressarc.normalize("./a/b"), "a/b")
        self.assertEqual(wpressarc.normalize("/./a"), "a")
        self.assertEqual(wpressarc.normalize("a/../b"), "a/../b")

    def test_pattern_matches_tar_listing_name(self):
        self.assertEqual(names(run(["-t", "database.sql"], self.wp)[1]), ["database.sql"])

    def test_dot_slash_pattern_still_matches(self):
        self.assertEqual(names(run(["-t", "./database.sql"], self.wp)[1]), ["database.sql"])
        self.assertEqual(
            names(run(["-t", "./uploads/*"], self.wp)[1]), ["uploads", "uploads/test.jpg"]
        )

    def test_all_ancestors_emitted(self):
        wp = run(["-f"], make_tar({"a/b/c.txt": b"abc"}))[1]
        self.assertEqual(
            kinds(run(["-t", "--dmode", "700"], wp)[1]),
            [
                ("a", tarfile.DIRTYPE, 0o700),
                ("a/b", tarfile.DIRTYPE, 0o700),
                ("a/b/c.txt", tarfile.REGTYPE, 0o644),
            ],
        )

    def test_directory_emitted_once(self):
        wp = run(["-f"], make_tar({"a/x": b"1", "b/y": b"2", "a/z": b"3"}))[1]
        self.assertEqual(names(run(["-t"], wp)[1]), ["a", "a/x", "b", "b/y", "a/z"])

    def test_root_file_stored_with_dot_path(self):
        buf = io.BytesIO()
        wpressarc.write_entry(buf, wpressarc.Entry("database.sql", 0, 0), io.BytesIO())
        fields = wpressarc.HEADER.unpack(buf.getvalue()[: wpressarc.HEADER.size])
        self.assertEqual(fields[3].rstrip(b"\0"), b".")


class TestTarAttrs(unittest.TestCase):
    def test_tarinfo_file_and_dir(self):
        attrs = wpressarc.TarAttrs(mode=0o600, uid=1, gid=2, owner="o", group="g")
        f = attrs.tarinfo("x", is_dir=False, size=3, mtime=5)
        self.assertEqual(
            (f.name, f.type, f.mode, f.size, f.mtime, f.uid, f.gid, f.uname, f.gname),
            ("x", tarfile.REGTYPE, 0o600, 3, 5, 1, 2, "o", "g"),
        )
        d = attrs.tarinfo("x/", is_dir=True)
        self.assertEqual((d.type, d.mode, d.size), (tarfile.DIRTYPE, 0o755, 0))

    def test_to_tar_library_defaults(self):
        out = io.BytesIO()
        wpressarc.to_tar(io.BytesIO(assets_wpress()), out)
        members = read_tar(out.getvalue())
        self.assertEqual(len(members), 4)
        self.assertTrue(all((m.uname, m.gname, m.uid, m.gid) == ("root", "root", 0, 0) for m in members))


class TestCLIErrors(unittest.TestCase):
    def setUp(self):
        self.wp = assets_wpress()

    def test_from_tar_rejects_dmode(self):
        code, _, err = run(["-f", "--dmode", "700"], assets_tar())
        self.assertEqual(code, 2)
        self.assertIn("--dmode", err)

    def test_from_tar_rejects_every_attr(self):
        for opt in ["--mode=600", "--dmode=700", "--uid=1", "--gid=1", "--owner=x", "--group=x"]:
            with self.subTest(opt=opt):
                self.assertEqual(run(["-f", opt], assets_tar())[0], 2)

    def test_invalid_values_are_usage_errors(self):
        for argv in (["-t", "--mode", "999"], ["-t", "--dmode=8"], ["-t", "--uid=-1"], ["-t", "--gid=x"]):
            with self.subTest(argv=argv):
                code, _, err = run(argv, self.wp)
                self.assertEqual(code, 2)
                self.assertNotIn("Traceback", err)
        self.assertIn("invalid octal_mode value", run(["-t", "--mode", "999"], self.wp)[2])

    def test_mode_masks_special_bits(self):
        self.assertEqual(read_tar(run(["-t", "--mode=4755", "*.sql"], self.wp)[1])[0].mode, 0o755)

    def test_direction_required_and_exclusive(self):
        self.assertEqual(run([])[0], 2)
        self.assertEqual(run(["-t", "-f"])[0], 2)


class TestCompressedInput(unittest.TestCase):
    def test_gzip_seekable_and_piped(self):
        files = {"a.txt": b"hello", "d/b.txt": b"world"}
        expected = run(["-f"], make_tar(files))[1]
        gz = make_tar(files, compression="gz")
        for seekable in (True, False):
            with self.subTest(seekable=seekable):
                self.assertEqual(run(["-f"], gz, seekable=seekable)[:2], (0, expected))

    def test_non_tar_input(self):
        for seekable in (True, False):
            with self.subTest(seekable=seekable):
                code, _, err = run(["-f"], b"not a tar archive\n" * 64, seekable=seekable)
                self.assertEqual(code, 1)
                self.assertIn("wpressarc: error:", err)


def ti(name, type=tarfile.REGTYPE, size=0, linkname="", mtime=0):
    tarinfo = tarfile.TarInfo(name)
    tarinfo.type, tarinfo.size, tarinfo.linkname, tarinfo.mtime = type, size, linkname, mtime
    return tarinfo


class TestTarMemberTypes(unittest.TestCase):
    def test_aregtype_kept(self):
        tar = build_tar([(ti("old.txt", tarfile.AREGTYPE, 3), b"abc")], fmt=tarfile.USTAR_FORMAT)
        self.assertEqual(names(run(["-t"], run(["-f"], tar)[1])[1]), ["old.txt"])

    def test_links_and_specials_skipped_with_warning(self):
        tar = build_tar([
            (ti("f", size=1), b"x"),
            (ti("s", tarfile.SYMTYPE, linkname="f"), None),
            (ti("h", tarfile.LNKTYPE, linkname="f"), None),
            (ti("p", tarfile.FIFOTYPE), None),
        ])
        code, out, err = run(["-f"], tar)
        self.assertEqual(code, 0)
        self.assertEqual(names(run(["-t"], out)[1]), ["f"])
        for line in ("skipping s: symlink", "skipping h: hard link", "skipping p: FIFO"):
            self.assertIn("wpressarc: " + line + " cannot be stored in wpress", err)

    def test_directories_skipped_silently(self):
        tar = build_tar([(ti("d/", tarfile.DIRTYPE), None), (ti("d/f", size=1), b"x")])
        self.assertEqual(run(["-f"], tar)[2], "")

    def test_non_utf8_name_is_an_error(self):
        tar = build_tar([(ti("caf\udce9.txt", size=1), b"x")], fmt=tarfile.GNU_FORMAT)
        code, _, err = run(["-f"], tar)
        self.assertEqual(code, 1)
        self.assertIn("file name is not valid UTF-8", err)

    def test_fractional_mtime(self):
        out = run(["-f"], build_tar([(ti("f", size=1, mtime=1.75), b"x")]))[1]
        self.assertEqual(wpressarc.read_entry(io.BytesIO(out)), wpressarc.Entry("f", 1, 1))


class TestToTarMatrix(unittest.TestCase):
    def setUp(self):
        self.wp = assets_wpress()

    def test_list_all(self):
        self.assertEqual(
            sorted(names(run(["-t"], self.wp)[1])),
            ["database.sql", "package.json", "uploads", "uploads/test.jpg"],
        )

    def test_patterns_seekable_and_piped(self):
        for seekable in (True, False):
            with self.subTest(seekable=seekable):
                out = run(["-t", "*.sql", "*.json"], self.wp, seekable=seekable)[1]
                self.assertEqual(sorted(names(out)), ["database.sql", "package.json"])

    def test_attribute_options(self):
        self.assertEqual(read_tar(run(["-t", "--mode=000", "*.sql"], self.wp)[1])[0].mode, 0)
        dirs = [m for m in read_tar(run(["-t", "--dmode=000"], self.wp)[1]) if m.isdir()]
        self.assertEqual([(m.name, m.mode) for m in dirs], [("uploads", 0)])
        argv = ["-t", "--owner=owner", "--group=group", "--uid=1234", "--gid=5678", "*.sql"]
        m = read_tar(run(argv, self.wp)[1])[0]
        self.assertEqual((m.uname, m.gname, m.uid, m.gid), ("owner", "group", 1234, 5678))


class BrokenPipeOnFlush(io.BytesIO):
    def flush(self):
        raise BrokenPipeError(32, "Broken pipe")


class TestClosedStdout(unittest.TestCase):
    def test_flush_error_is_reported(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = wpressarc.main(["-t"], io.BytesIO(assets_wpress()), BrokenPipeOnFlush())
        self.assertEqual(code, 1)
        self.assertIn("wpressarc: error:", err.getvalue())

    def test_closed_pipe_gives_one_line_error(self):
        r, w = os.pipe()
        os.close(r)  # every write to w now fails with EPIPE
        try:
            proc = subprocess.run(
                [sys.executable, str(ROOT / "wpressarc"), "-t"],
                input=assets_wpress(), stdout=w, stderr=subprocess.PIPE,
            )
        finally:
            os.close(w)
        stderr = proc.stderr.decode()
        self.assertEqual(proc.returncode, 1, stderr)
        self.assertEqual(stderr.count("\n"), 1, stderr)
        self.assertTrue(stderr.startswith("wpressarc: error:"), stderr)


if __name__ == "__main__":
    unittest.main()
