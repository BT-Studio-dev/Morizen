#!/usr/bin/env python3
"""Audit a Windows PE32/PE32+ binary for Windows 7 SP1 load-time blockers.

Unlike tools/check_imports.py (which checks DLL names against a Windows 10/11
allowlist), this inspects both imported/delay-imported DLL names AND imported
function symbols, plus the PE subsystem version header.
"""

import argparse
import json
import struct
import sys
from pathlib import Path

# DLLs introduced in Windows 8, 8.1, or 10 (absent on Windows 7 SP1).
WIN7_FORBIDDEN_DLLS = {
    "api-ms-win-core-synch-l1-2-0.dll": "Windows 8+ (WaitOnAddress / WakeByAddress*)",
    "bcryptprimitives.dll": "Windows 8+ (ProcessPrng; Rust 1.78+ std)",
    "combase.dll": "Windows 8+ (WinRT / COM base; Win7 uses ole32.dll)",
    "d3d12.dll": "Windows 10+ (Direct3D 12)",
    "dcomp.dll": "Windows 8+ (DirectComposition)",
    "icu.dll": "Windows 10 1903+ (combined ICU)",
    "icudt.dll": "Windows 10 1703+ (ICU data)",
    "icuin.dll": "Windows 10 1703+ (ICU i18n)",
    "icuuc.dll": "Windows 10 1703+ (ICU common)",
    "msvcp140.dll": "Dynamic VC++ runtime (requires redistributable)",
    "shcore.dll": "Windows 8.1+ (per-monitor DPI scaling)",
    "ucrtbase.dll": "Dynamic UCRT (not on stock Win7; use +crt-static)",
    "vcruntime140.dll": "Dynamic VC++ runtime (use +crt-static)",
    "vcruntime140_1.dll": "Dynamic VC++ runtime (use +crt-static)",
    "xinput1_4.dll": "Windows 8+ (XInput 1.4)",
}

# Prefixes for API-set DLLs that are missing on stock Windows 7 SP1.
WIN7_FORBIDDEN_PREFIXES = (
    ("api-ms-win-core-winrt-", "Windows 8+ (WinRT runtime)"),
    ("api-ms-win-crt-", "Dynamic UCRT (not on stock Win7; use +crt-static)"),
    ("api-ms-win-shcore-", "Windows 8.1+ (shcore scaling/path)"),
)

# DLLs absent on stock Windows 7 SP1 unless bundled app-local or installed via KB.
WIN7_WARNING_DLLS = {
    "d3dcompiler_47.dll": "Not in stock Win7 SP1; ship app-local or require KB2670838/KB4019990",
}

# Specific entry points added in Windows 8, 8.1, or 10 (by lowercase DLL name).
WIN7_FORBIDDEN_SYMBOLS = {
    "kernel32.dll": {
        "CreateFile2": "Windows 8+ (std)",
        "GetCurrentPackageFullName": "Windows 8+ (packaged apps)",
        "GetSystemTimePreciseAsFileTime": "Windows 8+ (Rust 1.78+ std)",
        "GetTempPath2W": "Windows 10 20348+ (std)",
        "WaitOnAddress": "Windows 8+",
        "WakeByAddressAll": "Windows 8+",
        "WakeByAddressSingle": "Windows 8+",
    },
    "user32.dll": {
        "AdjustWindowRectExForDpi": "Windows 10 1607+",
        "EnableNonClientDpiScaling": "Windows 10 1607+",
        "GetDpiForSystem": "Windows 10 1607+",
        "GetDpiForWindow": "Windows 10 1607+",
        "GetPointerType": "Windows 8+",
        "GetSystemMetricsForDpi": "Windows 10 1607+",
        "RegisterSuspendResumeNotification": "Windows 8+",
        "SetProcessDpiAwarenessContext": "Windows 10 1607+",
        "UnregisterSuspendResumeNotification": "Windows 8+",
    },
    "ole32.dll": {
        "CoCreateFreeThreadedMarshaler": "Check Win7 export; combase redirect needed",
        "CoIncrementMTAUsage": "Windows 8+",
    },
    "dxgi.dll": {
        "CreateDXGIFactory2": "Windows 8.1+",
        "DXGIGetDebugInterface1": "Windows 8.1+",
    },
    "dcomp.dll": {
        "DCompositionCreateDevice": "Windows 8+",
    },
    "shcore.dll": {
        "GetDpiForMonitor": "Windows 8.1+",
        "SetProcessDpiAwareness": "Windows 8.1+",
    },
    "icuuc.dll": {
        "u_strlen": "Windows 10 1703+",
    },
    "bcryptprimitives.dll": {
        "ProcessPrng": "Windows 8+",
    },
    "combase.dll": {
        "RoGetActivationFactory": "Windows 8+",
        "RoInitialize": "Windows 8+",
        "RoOriginateErrorW": "Windows 8+ (pass --cfg windows_slim_errors)",
        "WindowsCreateStringReference": "Windows 8+",
    },
}


def read_pe_imports(data: bytes) -> dict:
    """Parse PE32/PE32+ headers, imports, and delay-imports."""
    if data[:2] != b"MZ" or len(data) < 0x40:
        raise ValueError("not a PE file")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe:pe + 4] != b"PE\0\0":
        raise ValueError("missing PE signature")
    sections_count, optional_size = struct.unpack_from("<H12xH", data, pe + 6)
    optional = pe + 24
    magic = struct.unpack_from("<H", data, optional)[0]
    if magic == 0x20B:
        is_pe64 = True
        directories = optional + 112
    elif magic == 0x10B:
        is_pe64 = False
        directories = optional + 96
    else:
        raise ValueError(f"unsupported PE optional header magic {magic:#x}")

    os_major, os_minor, _, _, sub_major, sub_minor = struct.unpack_from(
        "<HHHHHH", data, optional + 40
    )
    sections = [
        struct.unpack_from("<8xIIII", data, optional + optional_size + 40 * i)
        for i in range(sections_count)
    ]

    def offset(rva: int) -> int:
        for size, address, raw_size, raw in sections:
            if address <= rva < address + max(size, raw_size):
                return rva - address + raw
        raise ValueError(f"RVA {rva:#x} outside every section")

    def cstr(rva: int) -> str:
        start = offset(rva)
        return data[start:data.index(b"\0", start)].decode("ascii", "replace")

    def read_thunks(rva: int) -> list[str]:
        if not rva:
            return []
        symbols: list[str] = []
        at = offset(rva)
        ord_flag = (1 << 63) if is_pe64 else (1 << 31)
        fmt, step = ("<Q", 8) if is_pe64 else ("<I", 4)
        while at + step <= len(data):
            val = struct.unpack_from(fmt, data, at)[0]
            at += step
            if val == 0:
                break
            if val & ord_flag:
                symbols.append(f"#{val & 0xFFFF}")
            else:
                hint_off = offset(val) + 2
                symbols.append(
                    data[hint_off:data.index(b"\0", hint_off)].decode("ascii", "replace")
                )
        return symbols

    def read_table(dir_index: int, delay: bool) -> dict[str, list[str]]:
        rva = struct.unpack_from("<I", data, directories + 8 * dir_index)[0]
        if not rva:
            return {}
        found: dict[str, list[str]] = {}
        at = offset(rva)
        size = 32 if delay else 20
        while at + size <= len(data):
            raw_desc = data[at:at + size]
            if not any(raw_desc):
                break
            if delay:
                _, name_rva, _, iat_rva, ilt_rva, _, _, _ = struct.unpack_from("<IIIIIIII", raw_desc)
            else:
                ilt_rva, _, _, name_rva, iat_rva = struct.unpack_from("<IIIII", raw_desc)
            dll = cstr(name_rva)
            found.setdefault(dll, []).extend(read_thunks(ilt_rva or iat_rva))
            at += size
        return found

    return {
        "pe_type": "PE32+" if is_pe64 else "PE32",
        "os_version": f"{os_major}.{os_minor}",
        "subsystem_version": f"{sub_major}.{sub_minor}",
        "imports": read_table(1, delay=False),
        "delay_imports": read_table(13, delay=True),
    }


def analyze_win7(data: bytes) -> dict:
    """Return a structured Windows 7 SP1 compatibility report for a PE binary."""
    parsed = read_pe_imports(data)
    all_imports: dict[str, list[str]] = {}
    for table in (parsed["imports"], parsed["delay_imports"]):
        for dll, syms in table.items():
            all_imports.setdefault(dll, []).extend(syms)

    blockers: list[str] = []
    warnings: list[str] = []

    sub_major, sub_minor = (int(x) for x in parsed["subsystem_version"].split("."))
    if (sub_major, sub_minor) > (6, 1):
        blockers.append(
            f"subsystem version {parsed['subsystem_version']} exceeds Windows 7 (6.1)"
        )

    for dll in sorted(all_imports, key=str.lower):
        low = dll.lower()
        syms = sorted(set(all_imports[dll]))
        if low in WIN7_FORBIDDEN_DLLS:
            blockers.append(f"DLL {dll}: {WIN7_FORBIDDEN_DLLS[low]}")
        else:
            for prefix, reason in WIN7_FORBIDDEN_PREFIXES:
                if low.startswith(prefix):
                    blockers.append(f"DLL {dll}: {reason}")
                    break
        if low in WIN7_WARNING_DLLS:
            warnings.append(f"DLL {dll}: {WIN7_WARNING_DLLS[low]}")
        bad_syms = WIN7_FORBIDDEN_SYMBOLS.get(low, {})
        for sym in syms:
            if sym in bad_syms:
                blockers.append(f"Symbol {dll}!{sym}: {bad_syms[sym]}")

    return {
        "pe_type": parsed["pe_type"],
        "os_version": parsed["os_version"],
        "subsystem_version": parsed["subsystem_version"],
        "dlls": {k: sorted(set(v)) for k, v in sorted(all_imports.items(), key=lambda x: x[0].lower())},
        "blockers": blockers,
        "warnings": warnings,
        "win7_loadable_static": not blockers,
    }


def format_report(path: str, report: dict) -> str:
    lines = [
        f"Windows 7 SP1 static import audit: {path}",
        f"  Format: {report['pe_type']}  OS header: {report['os_version']}  Subsystem: {report['subsystem_version']}",
        f"  Imported DLLs ({len(report['dlls'])}): {', '.join(report['dlls'])}",
    ]
    if report["blockers"]:
        lines.append(f"  Blockers ({len(report['blockers'])}):")
        lines.extend(f"    - {b}" for b in report["blockers"])
    else:
        lines.append("  Blockers: none detected by static allow/deny rules")
    if report["warnings"]:
        lines.append(f"  Warnings ({len(report['warnings'])}):")
        lines.extend(f"    - {w}" for w in report["warnings"])
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("binary")
    parser.add_argument("--json", dest="json_out", help="write full JSON report to this path")
    parser.add_argument("--text", dest="text_out", help="write text report to this path")
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="exit 0 even when Windows 7 blockers are found",
    )
    args = parser.parse_args()

    data = Path(args.binary).read_bytes()
    report = analyze_win7(data)
    text = format_report(args.binary, report)
    print(text)

    if args.text_out:
        Path(args.text_out).write_text(text + "\n", encoding="utf-8")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if not args.report_only and report["blockers"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
