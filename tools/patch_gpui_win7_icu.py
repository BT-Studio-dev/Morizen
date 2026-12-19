#!/usr/bin/env python3
"""Remove gpui 0.2.2's single icuuc.dll import (Globalization::u_strlen).

In zed-industries/zed commit 08d95ad9d3 (gpui 0.2.2),
src/platform/windows/destination_list.rs calls u_strlen only to find the NUL
terminator of a UTF-16 buffer returned by IShellLinkW::GetDescription.
Replacing that with pure Rust removes the static icuuc.dll dependency.

Note: this fixes only icuuc.dll. gpui 0.2.2 still uses other Windows 8+/10+
APIs (DirectComposition, IDXGIFactory6, IDWriteFactory5, shcore.dll,
GetDpiForWindow) that must also be ported before a GPUI app runs on Windows 7.
"""

import sys
from pathlib import Path

OLD_IMPORT = "        Globalization::u_strlen,\n"
OLD_CALL = "            let len = unsafe { u_strlen(buffer.as_ptr()) };\n            String::from_utf16_lossy(&buffer[..len as usize])"
NEW_CALL = "            let len = buffer.iter().position(|&unit| unit == 0).unwrap_or(buffer.len());\n            String::from_utf16_lossy(&buffer[..len])"


def patch_text(source: str) -> str:
    if OLD_IMPORT not in source:
        raise ValueError("expected Globalization::u_strlen import not found")
    if source.count(OLD_IMPORT) != 1:
        raise ValueError("expected exactly one Globalization::u_strlen import")
    if OLD_CALL not in source:
        raise ValueError("expected u_strlen(buffer.as_ptr()) call not found")
    if source.count(OLD_CALL) != 1:
        raise ValueError("expected exactly one u_strlen(buffer.as_ptr()) call")
    return source.replace(OLD_IMPORT, "", 1).replace(OLD_CALL, NEW_CALL, 1)


def main() -> None:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} path/to/destination_list.rs", file=sys.stderr)
        sys.exit(2)
    path = Path(sys.argv[1])
    original = path.read_text(encoding="utf-8")
    if "u_strlen" not in original and "position(|&unit| unit == 0)" in original:
        print(f"{path}: already patched")
        return
    updated = patch_text(original)
    path.write_text(updated, encoding="utf-8")
    print(f"{path}: removed icuuc.dll u_strlen import")


if __name__ == "__main__":
    main()
