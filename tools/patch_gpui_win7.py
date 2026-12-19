#!/usr/bin/env python3
"""Patch gpui 0.2.2's Windows backend to remove static Win8+/Win10+ imports.

Targets the exact source of zed-industries/zed commit 08d95ad9d3 (gpui 0.2.2):
  - destination_list.rs: replace Globalization::u_strlen (icuuc.dll) with Rust
  - util.rs: add runtime-resolved DPI / metrics helpers with Win7 fallbacks, and
    drop WinRT UISettings from system_appearance()
  - platform.rs: drop WinRT UISettings from should_auto_hide_scrollbars()
  - display.rs: call win7_dpi_for_monitor instead of static shcore GetDpiForMonitor
  - window.rs: call win7_dpi_for_window instead of static user32 GetDpiForWindow
  - events.rs: call win7_dpi_for_window / win7_system_metrics_for_dpi
  - directx_devices.rs: load CreateDXGIFactory2 dynamically, fallback to CreateDXGIFactory1
  - directx_renderer.rs: load DCompositionCreateDevice dynamically from dcomp.dll

Note: runtime graphics compatibility on stock Windows 7 without VxKex still
requires DXGI 1.1 bitblt swap-chain and DirectWrite 1.0 fallbacks; this patch
removes the static load-time Win8+/10+ imports so the loader does not abort
before main (and helps Windows 7 + VxKex run cleanly).
"""

import sys
from pathlib import Path

WIN7_HELPERS = """
pub(crate) fn win7_dpi_for_window(hwnd: HWND) -> u32 {
    use windows::Win32::Graphics::Gdi::{GetDC, GetDeviceCaps, LOGPIXELSX, ReleaseDC};
    use windows::Win32::System::LibraryLoader::{GetModuleHandleA, GetProcAddress};
    use windows::Win32::UI::WindowsAndMessaging::USER_DEFAULT_SCREEN_DPI;
    use windows::core::s;

    static FN: OnceLock<Option<usize>> = OnceLock::new();
    let ptr = *FN.get_or_init(|| unsafe {
        let user32 = GetModuleHandleA(s!("user32.dll")).ok()?;
        let proc = GetProcAddress(user32, s!("GetDpiForWindow"))?;
        Some(proc as usize)
    });
    if let Some(addr) = ptr {
        let dpi = unsafe {
            let f: unsafe extern "system" fn(HWND) -> u32 = std::mem::transmute(addr);
            f(hwnd)
        };
        if dpi > 0 {
            return dpi;
        }
    }
    unsafe {
        let hdc = GetDC(Some(hwnd));
        if !hdc.is_invalid() {
            let dpi = GetDeviceCaps(Some(hdc), LOGPIXELSX);
            let _ = ReleaseDC(Some(hwnd), hdc);
            if dpi > 0 {
                return dpi as u32;
            }
        }
    }
    USER_DEFAULT_SCREEN_DPI
}

pub(crate) fn win7_system_metrics_for_dpi(index: SYSTEM_METRICS_INDEX, dpi: u32) -> i32 {
    use windows::Win32::System::LibraryLoader::{GetModuleHandleA, GetProcAddress};
    use windows::core::s;

    static FN: OnceLock<Option<usize>> = OnceLock::new();
    let ptr = *FN.get_or_init(|| unsafe {
        let user32 = GetModuleHandleA(s!("user32.dll")).ok()?;
        let proc = GetProcAddress(user32, s!("GetSystemMetricsForDpi"))?;
        Some(proc as usize)
    });
    if let Some(addr) = ptr {
        return unsafe {
            let f: unsafe extern "system" fn(SYSTEM_METRICS_INDEX, u32) -> i32 =
                std::mem::transmute(addr);
            f(index, dpi)
        };
    }
    unsafe { GetSystemMetrics(index) }
}

pub(crate) fn win7_dpi_for_monitor(monitor: windows::Win32::Graphics::Gdi::HMONITOR) -> u32 {
    use windows::Win32::Graphics::Gdi::{GetDC, GetDeviceCaps, HMONITOR, LOGPIXELSX, ReleaseDC};
    use windows::Win32::System::LibraryLoader::GetProcAddress;
    use windows::Win32::UI::WindowsAndMessaging::USER_DEFAULT_SCREEN_DPI;
    use windows::core::{HRESULT, s};

    static FN: OnceLock<Option<usize>> = OnceLock::new();
    let ptr = *FN.get_or_init(|| unsafe {
        let shcore = LoadLibraryA(s!("shcore.dll")).ok()?;
        let proc = GetProcAddress(shcore, s!("GetDpiForMonitor"))?;
        Some(proc as usize)
    });
    if let Some(addr) = ptr {
        let mut dpi_x = 0u32;
        let mut dpi_y = 0u32;
        // MDT_EFFECTIVE_DPI == 0
        let hr = unsafe {
            let f: unsafe extern "system" fn(HMONITOR, i32, *mut u32, *mut u32) -> HRESULT =
                std::mem::transmute(addr);
            f(monitor, 0, &mut dpi_x, &mut dpi_y)
        };
        if hr.is_ok() && dpi_x > 0 {
            return dpi_x;
        }
    }
    unsafe {
        let hdc = GetDC(None);
        if !hdc.is_invalid() {
            let dpi = GetDeviceCaps(Some(hdc), LOGPIXELSX);
            let _ = ReleaseDC(None, hdc);
            if dpi > 0 {
                return dpi as u32;
            }
        }
    }
    USER_DEFAULT_SCREEN_DPI
}
"""


def replace_exact(source: str, old: str, new: str, label: str, expected: int = 1) -> str:
    count = source.count(old)
    if count != expected:
        raise ValueError(f"{label}: expected {expected} match(es), found {count}")
    return source.replace(old, new)


def patch_file(path: Path, marker: str, transform) -> None:
    original = path.read_text(encoding="utf-8")
    if marker in original:
        print(f"{path.name}: already patched")
        return
    updated = transform(original)
    path.write_text(updated, encoding="utf-8")
    print(f"{path.name}: patched")


def patch_destination_list(src: str) -> str:
    src = replace_exact(src, "        Globalization::u_strlen,\n", "", "destination_list import")
    src = replace_exact(
        src,
        "            let len = unsafe { u_strlen(buffer.as_ptr()) };\n"
        "            String::from_utf16_lossy(&buffer[..len as usize])",
        "            let len = buffer.iter().position(|&unit| unit == 0).unwrap_or(buffer.len());\n"
        "            String::from_utf16_lossy(&buffer[..len])",
        "destination_list call",
    )
    return src


def patch_util(src: str) -> str:
    src = replace_exact(
        src,
        "    UI::{\n"
        "        Color,\n"
        "        ViewManagement::{UIColorType, UISettings},\n"
        "    },\n",
        "    UI::Color,\n",
        "util UISettings import",
    )
    src = replace_exact(
        src,
        "pub(crate) fn system_appearance() -> Result<WindowAppearance> {\n"
        "    let ui_settings = UISettings::new()?;\n"
        "    let foreground_color = ui_settings.GetColorValue(UIColorType::Foreground)?;\n"
        "    // If the foreground is light, then is_color_light will evaluate to true,\n"
        "    // meaning Dark mode is enabled.\n"
        "    if is_color_light(&foreground_color) {\n"
        "        Ok(WindowAppearance::Dark)\n"
        "    } else {\n"
        "        Ok(WindowAppearance::Light)\n"
        "    }\n"
        "}\n",
        "pub(crate) fn system_appearance() -> Result<WindowAppearance> {\n"
        "    Ok(WindowAppearance::Dark)\n"
        "}\n",
        "util system_appearance",
    )
    src = replace_exact(
        src,
        "#[inline(always)]\nfn is_color_light(",
        "#[allow(dead_code)]\n#[inline(always)]\nfn is_color_light(",
        "util is_color_light allow",
    )
    return src + "\n" + WIN7_HELPERS


def patch_platform(src: str) -> str:
    src = replace_exact(
        src,
        "    UI::ViewManagement::UISettings,\n",
        "",
        "platform UISettings import",
    )
    src = replace_exact(
        src,
        "fn should_auto_hide_scrollbars() -> Result<bool> {\n"
        "    let ui_settings = UISettings::new()?;\n"
        "    Ok(ui_settings.AutoHideScrollBars()?)\n"
        "}",
        "fn should_auto_hide_scrollbars() -> Result<bool> {\n"
        "    // Avoid WinRT UISettings for Windows 7 compatibility.\n"
        "    Ok(false)\n"
        "}",
        "platform should_auto_hide_scrollbars",
    )
    return src


def patch_display(src: str) -> str:
    src = replace_exact(
        src,
        "            HiDpi::{GetDpiForMonitor, MDT_EFFECTIVE_DPI},\n",
        "",
        "display GetDpiForMonitor import",
    )
    src = replace_exact(
        src,
        "fn get_scale_factor_for_monitor(monitor: HMONITOR) -> Result<f32> {\n"
        "    let mut dpi_x = 0;\n"
        "    let mut dpi_y = 0;\n"
        "    unsafe { GetDpiForMonitor(monitor, MDT_EFFECTIVE_DPI, &mut dpi_x, &mut dpi_y) }?;\n"
        "    assert_eq!(dpi_x, dpi_y);\n"
        "    Ok(dpi_x as f32 / USER_DEFAULT_SCREEN_DPI as f32)\n"
        "}",
        "fn get_scale_factor_for_monitor(monitor: HMONITOR) -> Result<f32> {\n"
        "    let dpi_x = super::win7_dpi_for_monitor(monitor);\n"
        "    Ok(dpi_x as f32 / USER_DEFAULT_SCREEN_DPI as f32)\n"
        "}",
        "display get_scale_factor_for_monitor",
    )
    return src


def patch_window(src: str) -> str:
    return replace_exact(
        src,
        "unsafe { GetDpiForWindow(hwnd) }",
        "win7_dpi_for_window(hwnd)",
        "window GetDpiForWindow",
    )


def patch_events(src: str) -> str:
    src = replace_exact(
        src,
        "unsafe { GetDpiForWindow(handle) }",
        "win7_dpi_for_window(handle)",
        "events GetDpiForWindow",
        expected=2,
    )
    src = replace_exact(
        src,
        "unsafe { GetSystemMetricsForDpi(SM_CYFRAME, dpi) }",
        "win7_system_metrics_for_dpi(SM_CYFRAME, dpi)",
        "events SM_CYFRAME",
    )
    src = replace_exact(
        src,
        "unsafe { GetSystemMetricsForDpi(SM_CXSIZEFRAME, dpi) }",
        "win7_system_metrics_for_dpi(SM_CXSIZEFRAME, dpi)",
        "events SM_CXSIZEFRAME",
    )
    src = replace_exact(
        src,
        "unsafe { GetSystemMetricsForDpi(SM_CXPADDEDBORDER, dpi) }",
        "win7_system_metrics_for_dpi(SM_CXPADDEDBORDER, dpi)",
        "events SM_CXPADDEDBORDER",
    )
    return src


def patch_directx_devices(src: str) -> str:
    src = replace_exact(
        src,
        "            CreateDXGIFactory2, DXGI_CREATE_FACTORY_DEBUG, DXGI_CREATE_FACTORY_FLAGS,\n"
        "            IDXGIAdapter1, IDXGIFactory6,\n",
        "            CreateDXGIFactory1, DXGI_CREATE_FACTORY_DEBUG, DXGI_CREATE_FACTORY_FLAGS,\n"
        "            IDXGIAdapter1, IDXGIFactory1, IDXGIFactory6,\n",
        "directx_devices import",
    )
    src = replace_exact(
        src,
        "    unsafe { Ok(CreateDXGIFactory2(factory_flag)?) }",
        "    use windows::Win32::System::LibraryLoader::{GetProcAddress, LoadLibraryA};\n"
        "    use windows::core::{GUID, HRESULT, s};\n"
        "    if let Ok(dxgi) = unsafe { LoadLibraryA(s!(\"dxgi.dll\")) } {\n"
        "        if let Some(proc) = unsafe { GetProcAddress(dxgi, s!(\"CreateDXGIFactory2\")) } {\n"
        "            type CreateDxgiFactory2Fn = unsafe extern \"system\" fn(\n"
        "                u32,\n"
        "                *const GUID,\n"
        "                *mut *mut core::ffi::c_void,\n"
        "            ) -> HRESULT;\n"
        "            let mut out = core::ptr::null_mut();\n"
        "            let hr = unsafe {\n"
        "                let f: CreateDxgiFactory2Fn = core::mem::transmute(proc);\n"
        "                f(factory_flag.0, &IDXGIFactory6::IID, &mut out)\n"
        "            };\n"
        "            if hr.is_ok() && !out.is_null() {\n"
        "                return Ok(unsafe { IDXGIFactory6::from_raw(out) });\n"
        "            }\n"
        "        }\n"
        "    }\n"
        "    let factory: IDXGIFactory1 = unsafe { CreateDXGIFactory1()? };\n"
        "    Ok(factory.cast()?)",
        "directx_devices CreateDXGIFactory2",
    )
    return src


def patch_directx_renderer(src: str) -> str:
    return replace_exact(
        src,
        "fn get_comp_device(dxgi_device: &IDXGIDevice) -> Result<IDCompositionDevice> {\n"
        "    Ok(unsafe { DCompositionCreateDevice(dxgi_device)? })\n"
        "}",
        "fn get_comp_device(dxgi_device: &IDXGIDevice) -> Result<IDCompositionDevice> {\n"
        "    use windows::Win32::System::LibraryLoader::{GetProcAddress, LoadLibraryA};\n"
        "    use windows::core::{GUID, HRESULT, s};\n"
        "    let dcomp = unsafe { LoadLibraryA(s!(\"dcomp.dll\")) }\n"
        "        .context(\"dcomp.dll is unavailable (Windows 8+ or VxKex required)\")?;\n"
        "    let proc = unsafe { GetProcAddress(dcomp, s!(\"DCompositionCreateDevice\")) }\n"
        "        .context(\"DCompositionCreateDevice not found in dcomp.dll\")?;\n"
        "    type DCompCreateFn = unsafe extern \"system\" fn(\n"
        "        *mut core::ffi::c_void,\n"
        "        *const GUID,\n"
        "        *mut *mut core::ffi::c_void,\n"
        "    ) -> HRESULT;\n"
        "    let mut out = core::ptr::null_mut();\n"
        "    let hr = unsafe {\n"
        "        let f: DCompCreateFn = core::mem::transmute(proc);\n"
        "        f(dxgi_device.as_raw(), &IDCompositionDevice::IID, &mut out)\n"
        "    };\n"
        "    hr.ok()?;\n"
        "    if out.is_null() {\n"
        "        anyhow::bail!(\"DCompositionCreateDevice returned null\");\n"
        "    }\n"
        "    Ok(unsafe { IDCompositionDevice::from_raw(out) })\n"
        "}",
        "directx_renderer DCompositionCreateDevice",
    )


def main() -> None:
    if len(sys.argv) != 2:
        print(f"usage: {sys.argv[0]} path/to/gpui-0.2.2/src/platform/windows", file=sys.stderr)
        sys.exit(2)
    root = Path(sys.argv[1])
    patch_file(root / "destination_list.rs", "position(|&unit| unit == 0)", patch_destination_list)
    patch_file(root / "util.rs", "fn win7_dpi_for_window(", patch_util)
    patch_file(root / "platform.rs", "Avoid WinRT UISettings for Windows 7", patch_platform)
    patch_file(root / "display.rs", "super::win7_dpi_for_monitor", patch_display)
    patch_file(root / "window.rs", "win7_dpi_for_window(hwnd)", patch_window)
    patch_file(root / "events.rs", "win7_system_metrics_for_dpi", patch_events)
    patch_file(root / "directx_devices.rs", "CreateDxgiFactory2Fn", patch_directx_devices)
    patch_file(root / "directx_renderer.rs", "DCompCreateFn", patch_directx_renderer)


if __name__ == "__main__":
    main()
