import importlib.util
import struct
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


check_win7 = load_module("check_win7_imports", "tools/check_win7_imports.py")
patch_icu = load_module("patch_gpui_win7_icu", "tools/patch_gpui_win7_icu.py")


def build_synthetic_pe64(imports: dict[str, list[str]], subsystem: tuple[int, int] = (6, 1)) -> bytes:
    """Build a minimal PE32+ byte buffer containing an import table."""
    pe_off = 0x80
    opt_off = pe_off + 24
    opt_size = 240
    sec_off = opt_off + opt_size
    sec_rva = 0x1000
    sec_raw = 0x400

    # Assemble import section contents at sec_rva.
    # Layout: descriptors (20 bytes each + null terminator), thunk arrays, hint/name + DLL strings.
    num_dlls = len(imports)
    desc_size = (num_dlls + 1) * 20
    cursor = desc_size
    thunk_rvas = {}
    name_blobs = bytearray()

    # Reserve space for thunk tables first (8 bytes per entry + null terminator).
    for dll, syms in imports.items():
        thunk_rvas[dll] = sec_rva + cursor
        cursor += (len(syms) + 1) * 8

    # Build hint/name entries and DLL name strings starting at cursor.
    desc_bytes = bytearray()
    thunk_bytes = bytearray()

    def add_blob(raw: bytes) -> int:
        rva = sec_rva + cursor + len(name_blobs)
        name_blobs.extend(raw)
        if len(name_blobs) % 2:
            name_blobs.append(0)
        return rva

    for dll, syms in imports.items():
        dll_rva = add_blob(dll.encode("ascii") + b"\0")
        desc_bytes.extend(struct.pack("<IIIII", thunk_rvas[dll], 0, 0, dll_rva, thunk_rvas[dll]))
        for sym in syms:
            hint_rva = add_blob(b"\0\0" + sym.encode("ascii") + b"\0")
            thunk_bytes.extend(struct.pack("<Q", hint_rva))
        thunk_bytes.extend(struct.pack("<Q", 0))
    desc_bytes.extend(b"\0" * 20)

    rdata = bytes(desc_bytes) + bytes(thunk_bytes) + bytes(name_blobs)

    buf = bytearray(sec_raw + len(rdata))
    buf[:2] = b"MZ"
    struct.pack_into("<I", buf, 0x3C, pe_off)
    buf[pe_off:pe_off + 4] = b"PE\0\0"
    struct.pack_into("<H12xH", buf, pe_off + 6, 1, opt_size)
    struct.pack_into("<H", buf, opt_off, 0x20B)  # PE32+
    struct.pack_into(
        "<HHHHHH",
        buf,
        opt_off + 40,
        subsystem[0],
        subsystem[1],
        0,
        0,
        subsystem[0],
        subsystem[1],
    )
    # Import directory (index 1) sits at optional + 112 + 8.
    struct.pack_into("<II", buf, opt_off + 112 + 8, sec_rva, desc_size)
    buf[sec_off:sec_off + 8] = b".rdata\0\0"
    struct.pack_into("<IIII", buf, sec_off + 8, len(rdata), sec_rva, len(rdata), sec_raw)
    buf[sec_raw:sec_raw + len(rdata)] = rdata
    return bytes(buf)


class Win7ImportAuditTests(unittest.TestCase):
    def test_clean_win7_binary_has_no_blockers(self):
        pe = build_synthetic_pe64(
            {
                "kernel32.dll": ["GetSystemTimeAsFileTime", "ExitProcess"],
                "ole32.dll": ["CoInitializeEx"],
                "d3dcompiler_47.dll": ["D3DCompile"],
            },
            subsystem=(6, 1),
        )
        report = check_win7.analyze_win7(pe)
        self.assertTrue(report["win7_loadable_static"])
        self.assertEqual(report["blockers"], [])
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("d3dcompiler_47.dll", report["warnings"][0])

    def test_flags_win8_win10_dlls_symbols_and_subsystem(self):
        pe = build_synthetic_pe64(
            {
                "kernel32.dll": ["GetSystemTimePreciseAsFileTime"],
                "icuuc.dll": ["u_strlen"],
                "dcomp.dll": ["DCompositionCreateDevice"],
                "shcore.dll": ["GetDpiForMonitor"],
                "combase.dll": ["RoOriginateErrorW"],
            },
            subsystem=(6, 2),
        )
        report = check_win7.analyze_win7(pe)
        self.assertFalse(report["win7_loadable_static"])
        joined = "\n".join(report["blockers"])
        self.assertIn("subsystem version 6.2", joined)
        self.assertIn("GetSystemTimePreciseAsFileTime", joined)
        self.assertIn("icuuc.dll!u_strlen", joined)
        self.assertIn("dcomp.dll!DCompositionCreateDevice", joined)
        self.assertIn("shcore.dll!GetDpiForMonitor", joined)
        self.assertIn("combase.dll!RoOriginateErrorW", joined)

    def test_patch_gpui_win7_icu_removes_only_u_strlen(self):
        sample = (
            "use windows::{\n"
            "    Win32::{\n"
            "        Foundation::PROPERTYKEY,\n"
            "        Globalization::u_strlen,\n"
            "        System::Com::CLSCTX_INPROC_SERVER,\n"
            "    },\n"
            "};\n"
            "fn demo() {\n"
            "            let mut buffer = [0u16; INFOTIPSIZE as usize];\n"
            "            unsafe { shell_link.GetDescription(&mut buffer)? };\n"
            "            let len = unsafe { u_strlen(buffer.as_ptr()) };\n"
            "            String::from_utf16_lossy(&buffer[..len as usize])\n"
            "}\n"
        )
        patched = patch_icu.patch_text(sample)
        self.assertNotIn("u_strlen", patched)
        self.assertNotIn("Globalization", patched)
        self.assertIn("position(|&unit| unit == 0)", patched)
        self.assertIn("String::from_utf16_lossy(&buffer[..len])", patched)


if __name__ == "__main__":
    unittest.main()
