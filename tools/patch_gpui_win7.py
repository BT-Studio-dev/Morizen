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
    src = replace_exact(
        src,
        "        let disable_direct_composition = std::env::var(DISABLE_DIRECT_COMPOSITION)\n"
        '            .is_ok_and(|value| value == "true" || value == "1");\n',
        "        let disable_direct_composition = !std::env::var(DISABLE_DIRECT_COMPOSITION)\n"
        '            .is_ok_and(|value| value == "false" || value == "0");\n',
        "platform default disable_direct_composition",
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
        "        Direct3D::{\n"
        "            D3D_DRIVER_TYPE_UNKNOWN, D3D_FEATURE_LEVEL, D3D_FEATURE_LEVEL_10_1,\n"
        "            D3D_FEATURE_LEVEL_11_0, D3D_FEATURE_LEVEL_11_1,\n"
        "        },\n",
        "        Direct3D::{\n"
        "            D3D_DRIVER_TYPE_UNKNOWN, D3D_DRIVER_TYPE_WARP, D3D_FEATURE_LEVEL,\n"
        "            D3D_FEATURE_LEVEL_10_1, D3D_FEATURE_LEVEL_11_0, D3D_FEATURE_LEVEL_11_1,\n"
        "        },\n",
        "directx_devices warp import",
    )
    src = replace_exact(
        src,
        "            CreateDXGIFactory2, DXGI_CREATE_FACTORY_DEBUG, DXGI_CREATE_FACTORY_FLAGS,\n"
        "            IDXGIAdapter1, IDXGIFactory6,\n",
        "            CreateDXGIFactory1, DXGI_CREATE_FACTORY_DEBUG, DXGI_CREATE_FACTORY_FLAGS,\n"
        "            IDXGIAdapter, IDXGIAdapter1, IDXGIDevice, IDXGIFactory1, IDXGIFactory6,\n",
        "directx_devices import",
    )
    src = replace_exact(
        src,
        "        let adapter =\n"
        '            get_adapter(&dxgi_factory, debug_layer_available).context("Getting DXGI adapter")?;\n'
        "        let (device, device_context) = {\n"
        "            let mut context: Option<ID3D11DeviceContext> = None;\n"
        "            let mut feature_level = D3D_FEATURE_LEVEL::default();\n"
        "            let device = get_device(\n"
        "                &adapter,\n"
        "                Some(&mut context),\n"
        "                Some(&mut feature_level),\n"
        "                debug_layer_available,\n"
        "            )\n"
        '            .context("Creating Direct3D device")?;\n',
        "        let force_warp = std::env::var(\"GPUI_FORCE_WARP\")\n"
        "            .is_ok_and(|v| v == \"1\" || v == \"true\");\n"
        "        let (adapter, device, device_context, feature_level) = if force_warp {\n"
        "            create_warp_device(debug_layer_available).context(\"Creating WARP Direct3D device\")?\n"
        "        } else {\n"
        "            match get_adapter(&dxgi_factory, debug_layer_available) {\n"
        "                Ok(adapter) => {\n"
        "                    let mut context: Option<ID3D11DeviceContext> = None;\n"
        "                    let mut feature_level = D3D_FEATURE_LEVEL::default();\n"
        "                    match get_device(\n"
        "                        &adapter,\n"
        "                        Some(&mut context),\n"
        "                        Some(&mut feature_level),\n"
        "                        debug_layer_available,\n"
        "                    ) {\n"
        "                        Ok(device) => (adapter, device, context.unwrap(), feature_level),\n"
        "                        Err(err) => {\n"
        "                            log::warn!(\"Hardware D3D11 device failed ({err:#}); falling back to WARP\");\n"
        "                            create_warp_device(debug_layer_available)\n"
        "                                .context(\"Creating WARP Direct3D device\")?\n"
        "                        }\n"
        "                    }\n"
        "                }\n"
        "                Err(err) => {\n"
        "                    log::warn!(\"No compatible hardware DXGI adapter ({err:#}); falling back to WARP\");\n"
        "                    create_warp_device(debug_layer_available)\n"
        "                        .context(\"Creating WARP Direct3D device\")?\n"
        "                }\n"
        "            }\n"
        "        };\n"
        "        let (device, device_context) = {\n",
        "directx_devices warp fallback",
    )
    src = replace_exact(
        src,
        "            (device, context.unwrap())\n        };",
        "            (device, device_context)\n        };",
        "directx_devices device tuple",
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
    src = replace_exact(
        src,
        "    unsafe {\n"
        "        D3D11CreateDevice(\n"
        "            adapter,\n"
        "            D3D_DRIVER_TYPE_UNKNOWN,\n"
        "            HMODULE::default(),\n"
        "            device_flags,\n"
        "            // 4x MSAA is required for Direct3D Feature Level 10.1 or better\n"
        "            Some(&[\n"
        "                D3D_FEATURE_LEVEL_11_1,\n"
        "                D3D_FEATURE_LEVEL_11_0,\n"
        "                D3D_FEATURE_LEVEL_10_1,\n"
        "            ]),\n"
        "            D3D11_SDK_VERSION,\n"
        "            Some(&mut device),\n"
        "            feature_level,\n"
        "            context,\n"
        "        )?;\n"
        "    }",
        "    let levels_11_1 = [\n"
        "        D3D_FEATURE_LEVEL_11_1,\n"
        "        D3D_FEATURE_LEVEL_11_0,\n"
        "        D3D_FEATURE_LEVEL_10_1,\n"
        "    ];\n"
        "    let levels_11_0 = [D3D_FEATURE_LEVEL_11_0, D3D_FEATURE_LEVEL_10_1];\n"
        "    let mut last_err = None;\n"
        "    for levels in [&levels_11_1[..], &levels_11_0[..]] {\n"
        "        let res = unsafe {\n"
        "            D3D11CreateDevice(\n"
        "                adapter,\n"
        "                D3D_DRIVER_TYPE_UNKNOWN,\n"
        "                HMODULE::default(),\n"
        "                device_flags,\n"
        "                Some(levels),\n"
        "                D3D11_SDK_VERSION,\n"
        "                Some(&mut device),\n"
        "                feature_level,\n"
        "                context,\n"
        "            )\n"
        "        };\n"
        "        match res {\n"
        "            Ok(()) => {\n"
        "                last_err = None;\n"
        "                break;\n"
        "            }\n"
        "            Err(err) => {\n"
        "                device = None;\n"
        "                last_err = Some(err);\n"
        "            }\n"
        "        }\n"
        "    }\n"
        "    if let Some(err) = last_err {\n"
        "        return Err(err.into());\n"
        "    }",
        "directx_devices retry without 11_1",
    )
    src += """
fn create_warp_device(
    debug_layer_available: bool,
) -> Result<(IDXGIAdapter1, ID3D11Device, ID3D11DeviceContext, D3D_FEATURE_LEVEL)> {
    let mut device: Option<ID3D11Device> = None;
    let mut context: Option<ID3D11DeviceContext> = None;
    let mut feature_level = D3D_FEATURE_LEVEL::default();
    let device_flags = if debug_layer_available {
        D3D11_CREATE_DEVICE_BGRA_SUPPORT | D3D11_CREATE_DEVICE_DEBUG
    } else {
        D3D11_CREATE_DEVICE_BGRA_SUPPORT
    };
    let levels_11_1 = [
        D3D_FEATURE_LEVEL_11_1,
        D3D_FEATURE_LEVEL_11_0,
        D3D_FEATURE_LEVEL_10_1,
    ];
    let levels_11_0 = [D3D_FEATURE_LEVEL_11_0, D3D_FEATURE_LEVEL_10_1];
    let mut last_err = None;
    for levels in [&levels_11_1[..], &levels_11_0[..]] {
        let res = unsafe {
            D3D11CreateDevice(
                None::<&IDXGIAdapter>,
                D3D_DRIVER_TYPE_WARP,
                HMODULE::default(),
                device_flags,
                Some(levels),
                D3D11_SDK_VERSION,
                Some(&mut device),
                Some(&mut feature_level),
                Some(&mut context),
            )
        };
        match res {
            Ok(()) => {
                last_err = None;
                break;
            }
            Err(err) => {
                device = None;
                context = None;
                last_err = Some(err);
            }
        }
    }
    if let Some(err) = last_err {
        return Err(err.into());
    }
    let device = device.context("WARP D3D11CreateDevice returned no device")?;
    let context = context.context("WARP D3D11CreateDevice returned no context")?;
    let dxgi_device: IDXGIDevice = device.cast().context("Casting WARP device to IDXGIDevice")?;
    let adapter: IDXGIAdapter1 = unsafe { dxgi_device.GetAdapter()? }.cast()?;
    Ok((adapter, device, context, feature_level))
}
"""
    return src


def patch_directx_renderer(src: str) -> str:
    src = replace_exact(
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
    src = replace_exact(
        src,
        "    let desc = DXGI_SWAP_CHAIN_DESC1 {\n"
        "        Width: width,\n"
        "        Height: height,\n"
        "        Format: RENDER_TARGET_FORMAT,\n"
        "        Stereo: false.into(),\n"
        "        SampleDesc: DXGI_SAMPLE_DESC {\n"
        "            Count: 1,\n"
        "            Quality: 0,\n"
        "        },\n"
        "        BufferUsage: DXGI_USAGE_RENDER_TARGET_OUTPUT,\n"
        "        BufferCount: BUFFER_COUNT as u32,\n"
        "        Scaling: DXGI_SCALING_NONE,\n"
        "        SwapEffect: DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL,\n"
        "        AlphaMode: DXGI_ALPHA_MODE_IGNORE,\n"
        "        Flags: 0,\n"
        "    };\n"
        "    let swap_chain =\n"
        "        unsafe { dxgi_factory.CreateSwapChainForHwnd(device, hwnd, &desc, None, None) }?;\n"
        "    unsafe { dxgi_factory.MakeWindowAssociation(hwnd, DXGI_MWA_NO_ALT_ENTER) }?;\n"
        "    Ok(swap_chain)",
        "    let candidates = [\n"
        "        (\n"
        "            \"flip_sequential\",\n"
        "            DXGI_SCALING_NONE,\n"
        "            DXGI_SWAP_EFFECT_FLIP_SEQUENTIAL,\n"
        "            DXGI_ALPHA_MODE_IGNORE,\n"
        "            BUFFER_COUNT as u32,\n"
        "        ),\n"
        "        (\n"
        "            \"discard_stretch\",\n"
        "            DXGI_SCALING_STRETCH,\n"
        "            DXGI_SWAP_EFFECT_DISCARD,\n"
        "            DXGI_ALPHA_MODE_UNSPECIFIED,\n"
        "            2u32,\n"
        "        ),\n"
        "        (\n"
        "            \"sequential_stretch\",\n"
        "            DXGI_SCALING_STRETCH,\n"
        "            DXGI_SWAP_EFFECT_SEQUENTIAL,\n"
        "            DXGI_ALPHA_MODE_UNSPECIFIED,\n"
        "            2u32,\n"
        "        ),\n"
        "    ];\n"
        "    let mut last_err = None;\n"
        "    let mut chosen = None;\n"
        "    for (label, scaling, swap_effect, alpha_mode, buffer_count) in candidates {\n"
        "        let desc = DXGI_SWAP_CHAIN_DESC1 {\n"
        "            Width: width,\n"
        "            Height: height,\n"
        "            Format: RENDER_TARGET_FORMAT,\n"
        "            Stereo: false.into(),\n"
        "            SampleDesc: DXGI_SAMPLE_DESC {\n"
        "                Count: 1,\n"
        "                Quality: 0,\n"
        "            },\n"
        "            BufferUsage: DXGI_USAGE_RENDER_TARGET_OUTPUT,\n"
        "            BufferCount: buffer_count,\n"
        "            Scaling: scaling,\n"
        "            SwapEffect: swap_effect,\n"
        "            AlphaMode: alpha_mode,\n"
        "            Flags: 0,\n"
        "        };\n"
        "        match unsafe { dxgi_factory.CreateSwapChainForHwnd(device, hwnd, &desc, None, None) } {\n"
        "            Ok(sc) => {\n"
        "                log::info!(\"Created swap chain using {label}\");\n"
        "                chosen = Some(sc);\n"
        "                break;\n"
        "            }\n"
        "            Err(err) => {\n"
        "                log::warn!(\"CreateSwapChainForHwnd({label}) failed: {err:?}\");\n"
        "                last_err = Some(err);\n"
        "            }\n"
        "        }\n"
        "    }\n"
        "    let swap_chain = match chosen {\n"
        "        Some(sc) => sc,\n"
        "        None => return Err(last_err.unwrap().into()),\n"
        "    };\n"
        "    let _ = unsafe { dxgi_factory.MakeWindowAssociation(hwnd, DXGI_MWA_NO_ALT_ENTER) };\n"
        "    Ok(swap_chain)",
        "directx_renderer swapchain fallback",
    )
    src = replace_exact(
        src,
        "                .ResizeBuffers(\n"
        "                    BUFFER_COUNT as u32,\n",
        "                .ResizeBuffers(\n"
        "                    0,\n",
        "directx_renderer ResizeBuffers preserve count",
    )
    return src


DISPATCHER_RS = r"""use std::{
    cmp::Reverse,
    collections::{BinaryHeap, VecDeque},
    sync::{Arc, Condvar, Mutex, OnceLock},
    thread::{ThreadId, current},
    time::{Duration, Instant},
};

use async_task::Runnable;
use flume::Sender;
use util::ResultExt;
use windows::Win32::{
    Foundation::{LPARAM, WPARAM},
    UI::WindowsAndMessaging::PostMessageW,
};

use crate::{
    HWND, PlatformDispatcher, SafeHwnd, TaskLabel, WM_GPUI_TASK_DISPATCHED_ON_MAIN_THREAD,
};

struct TimerEntry(Instant, u64, Runnable);

impl PartialEq for TimerEntry {
    fn eq(&self, other: &Self) -> bool {
        self.0 == other.0 && self.1 == other.1
    }
}

impl Eq for TimerEntry {}

impl PartialOrd for TimerEntry {
    fn partial_cmp(&self, other: &Self) -> Option<std::cmp::Ordering> {
        Some(self.cmp(other))
    }
}

impl Ord for TimerEntry {
    fn cmp(&self, other: &Self) -> std::cmp::Ordering {
        (self.0, self.1).cmp(&(other.0, other.1))
    }
}

type PoolState = Arc<(Mutex<VecDeque<Runnable>>, Condvar)>;
type TimerState = Arc<(Mutex<(BinaryHeap<Reverse<TimerEntry>>, u64)>, Condvar)>;

fn worker_pool() -> &'static PoolState {
    static POOL: OnceLock<PoolState> = OnceLock::new();
    POOL.get_or_init(|| {
        let state: PoolState = Arc::new((Mutex::new(VecDeque::<Runnable>::new()), Condvar::new()));
        let count = std::thread::available_parallelism()
            .map(|n| n.get().clamp(2, 8))
            .unwrap_or(4);
        for i in 0..count {
            let s = state.clone();
            let _ = std::thread::Builder::new()
                .name(format!("gpui-win7-worker-{i}"))
                .spawn(move || loop {
                    let task = {
                        let (lock, cv) = &*s;
                        let mut queue = lock.lock().unwrap_or_else(|e| e.into_inner());
                        while queue.is_empty() {
                            queue = cv.wait(queue).unwrap_or_else(|e| e.into_inner());
                        }
                        queue.pop_front()
                    };
                    if let Some(runnable) = task {
                        runnable.run();
                    }
                });
        }
        state
    })
}

fn push_worker(runnable: Runnable) {
    let (lock, cv) = &**worker_pool();
    let mut queue = lock.lock().unwrap_or_else(|e| e.into_inner());
    queue.push_back(runnable);
    cv.notify_one();
}

fn timer_queue() -> &'static TimerState {
    static TIMERS: OnceLock<TimerState> = OnceLock::new();
    TIMERS.get_or_init(|| {
        let state: TimerState = Arc::new((
            Mutex::new((BinaryHeap::<Reverse<TimerEntry>>::new(), 0u64)),
            Condvar::new(),
        ));
        let s = state.clone();
        let _ = std::thread::Builder::new()
            .name("gpui-win7-timer".to_string())
            .spawn(move || loop {
                let due = {
                    let (lock, cv) = &*s;
                    let mut guard = lock.lock().unwrap_or_else(|e| e.into_inner());
                    loop {
                        let next_deadline = guard.0.peek().map(|entry| entry.0.0);
                        match next_deadline {
                            None => {
                                guard = cv.wait(guard).unwrap_or_else(|e| e.into_inner());
                            }
                            Some(deadline) => {
                                let now = Instant::now();
                                if now >= deadline {
                                    break guard.0.pop().map(|entry| entry.0.2);
                                }
                                guard = cv
                                    .wait_timeout(guard, deadline - now)
                                    .unwrap_or_else(|e| e.into_inner())
                                    .0;
                            }
                        }
                    }
                };
                if let Some(runnable) = due {
                    push_worker(runnable);
                }
            });
        state
    })
}

pub(crate) struct WindowsDispatcher {
    main_sender: Sender<Runnable>,
    main_thread_id: ThreadId,
    platform_window_handle: SafeHwnd,
    validation_number: usize,
}

impl WindowsDispatcher {
    pub(crate) fn new(
        main_sender: Sender<Runnable>,
        platform_window_handle: HWND,
        validation_number: usize,
    ) -> Self {
        let main_thread_id = current().id();
        let platform_window_handle = platform_window_handle.into();

        WindowsDispatcher {
            main_sender,
            main_thread_id,
            platform_window_handle,
            validation_number,
        }
    }

    fn dispatch_on_threadpool(&self, runnable: Runnable) {
        push_worker(runnable);
    }

    fn dispatch_on_threadpool_after(&self, runnable: Runnable, duration: Duration) {
        let (lock, cv) = &**timer_queue();
        let mut guard = lock.lock().unwrap_or_else(|e| e.into_inner());
        let seq = guard.1;
        guard.1 = seq.wrapping_add(1);
        guard.0.push(Reverse(TimerEntry(Instant::now() + duration, seq, runnable)));
        cv.notify_one();
    }
}

impl PlatformDispatcher for WindowsDispatcher {
    fn is_main_thread(&self) -> bool {
        current().id() == self.main_thread_id
    }

    fn dispatch(&self, runnable: Runnable, label: Option<TaskLabel>) {
        self.dispatch_on_threadpool(runnable);
        if let Some(label) = label {
            log::debug!("TaskLabel: {label:?}");
        }
    }

    fn dispatch_on_main_thread(&self, runnable: Runnable) {
        match self.main_sender.send(runnable) {
            Ok(_) => unsafe {
                PostMessageW(
                    Some(self.platform_window_handle.as_raw()),
                    WM_GPUI_TASK_DISPATCHED_ON_MAIN_THREAD,
                    WPARAM(self.validation_number),
                    LPARAM(0),
                )
                .log_err();
            },
            Err(runnable) => {
                // NOTE: Runnable may wrap a Future that is !Send.
                //
                // This is usually safe because we only poll it on the main thread.
                // However if the send fails, we know that:
                // 1. main_receiver has been dropped (which implies the app is shutting down)
                // 2. we are on a background thread.
                // It is not safe to drop something !Send on the wrong thread, and
                // the app will exit soon anyway, so we must forget the runnable.
                std::mem::forget(runnable);
            }
        }
    }

    fn dispatch_after(&self, duration: Duration, runnable: Runnable) {
        self.dispatch_on_threadpool_after(runnable, duration);
    }
}
"""


def patch_dispatcher(src: str) -> str:
    if "ThreadPoolTimer::CreateTimer" not in src:
        raise ValueError("dispatcher.rs: unexpected contents (missing ThreadPoolTimer::CreateTimer)")
    return DISPATCHER_RS


def patch_trace(root: Path) -> None:
    """Instrument gpui's Windows startup path to append flushed breadcrumbs to win7-trace.log."""
    util = root / "util.rs"
    util_src = util.read_text(encoding="utf-8")
    if "fn win7_trace(" not in util_src:
        util.write_text(
            util_src
            + """
pub(crate) fn win7_trace(msg: &str) {
    use std::io::Write;
    let path = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.join("win7-trace.log")))
        .unwrap_or_else(|| std::path::PathBuf::from("win7-trace.log"));
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(path) {
        let _ = writeln!(f, "{msg}");
        let _ = f.flush();
    }
}
""",
            encoding="utf-8",
        )
        print("util.rs: trace helper added")

    plat = root / "platform.rs"
    p = plat.read_text(encoding="utf-8")
    if 'win7_trace("platform: start")' not in p:
        p = replace_exact(
            p,
            "    pub(crate) fn new() -> Result<Self> {\n"
            "        unsafe {\n"
            '            OleInitialize(None).context("unable to initialize Windows OLE")?;\n'
            "        }\n",
            "    pub(crate) fn new() -> Result<Self> {\n"
            '        super::win7_trace("platform: start");\n'
            "        let _ = std::panic::take_hook();\n"
            "        std::panic::set_hook(Box::new(|info| {\n"
            '            let bt = std::backtrace::Backtrace::force_capture();\n'
            '            super::win7_trace(&format!("PANIC: {info}\\n{bt}"));\n'
            "        }));\n"
            '        super::win7_trace("platform: before OleInitialize");\n'
            "        unsafe {\n"
            '            OleInitialize(None).context("unable to initialize Windows OLE")?;\n'
            "        }\n"
            '        super::win7_trace("platform: after OleInitialize / before DirectXDevices::new");\n',
            "platform trace OleInitialize",
        )
        p = replace_exact(
            p,
            "        let text_system = Arc::new(\n"
            "            DirectWriteTextSystem::new(&directx_devices)\n",
            '        super::win7_trace("platform: after DirectXDevices::new / before DirectWriteTextSystem::new");\n'
            "        let text_system = Arc::new(\n"
            "            DirectWriteTextSystem::new(&directx_devices)\n",
            "platform trace DirectWrite",
        )
        p = replace_exact(
            p,
            "        register_platform_window_class();\n",
            '        super::win7_trace("platform: after DirectWriteTextSystem::new / before CreateWindowExW");\n'
            "        register_platform_window_class();\n",
            "platform trace CreateWindowExW",
        )
        p = replace_exact(
            p,
            "        let drop_target_helper: IDropTargetHelper = unsafe {\n",
            '        super::win7_trace("platform: after CreateWindowExW / before CoCreateInstance(DragDropHelper)");\n'
            "        let drop_target_helper: IDropTargetHelper = unsafe {\n",
            "platform trace CoCreateInstance",
        )
        p = replace_exact(
            p,
            "        let windows_version = WindowsVersion::new().context(\"Error retrieve windows version\")?;\n",
            '        super::win7_trace("platform: after CoCreateInstance / before WindowsVersion::new");\n'
            "        let windows_version = WindowsVersion::new().context(\"Error retrieve windows version\")?;\n"
            '        super::win7_trace("platform: ok");\n',
            "platform trace WindowsVersion",
        )
        plat.write_text(p, encoding="utf-8")
        print("platform.rs: traced")

    dx = root / "directx_devices.rs"
    d = dx.read_text(encoding="utf-8")
    if 'win7_trace("dx: get_dxgi_factory start")' not in d:
        d = replace_exact(
            d,
            "        let dxgi_factory =\n"
            '            get_dxgi_factory(debug_layer_available).context("Creating DXGI factory")?;\n',
            '        super::win7_trace("dx: get_dxgi_factory start");\n'
            "        let dxgi_factory =\n"
            '            get_dxgi_factory(debug_layer_available).context("Creating DXGI factory")?;\n'
            '        super::win7_trace("dx: get_dxgi_factory ok / before get_adapter");\n',
            "dx trace factory",
        )
        d = replace_exact(
            d,
            "        let force_warp = std::env::var(\"GPUI_FORCE_WARP\")\n",
            '        super::win7_trace("dx: checking adapters / force_warp");\n'
            "        let force_warp = std::env::var(\"GPUI_FORCE_WARP\")\n",
            "dx trace adapter",
        )
        d = replace_exact(
            d,
            "                    log::warn!(\"No compatible hardware DXGI adapter ({err:#}); falling back to WARP\");\n",
            '                    super::win7_trace(&format!("dx: hardware adapter failed: {err:#}; trying WARP"));\n'
            "                    log::warn!(\"No compatible hardware DXGI adapter ({err:#}); falling back to WARP\");\n",
            "dx trace warp fallback",
        )
        d = replace_exact(
            d,
            "                            log::warn!(\"Hardware D3D11 device failed ({err:#}); falling back to WARP\");\n",
            '                            super::win7_trace(&format!("dx: hardware device failed: {err:#}; trying WARP"));\n'
            "                            log::warn!(\"Hardware D3D11 device failed ({err:#}); falling back to WARP\");\n",
            "dx trace hw device fallback",
        )
        d = replace_exact(
            d,
            "            D3D11CreateDevice(\n"
            "                adapter,\n",
            '            super::win7_trace(&format!("dx: before D3D11CreateDevice levels={}", levels.len()));\n'
            "            D3D11CreateDevice(\n"
            "                adapter,\n",
            "dx trace D3D11CreateDevice",
        )
        d = replace_exact(
            d,
            "            Err(err) => {\n"
            "                device = None;\n"
            "                last_err = Some(err);\n"
            "            }\n",
            "            Err(err) => {\n"
            '                super::win7_trace(&format!("dx: D3D11CreateDevice err: {err:?}"));\n'
            "                device = None;\n"
            "                last_err = Some(err);\n"
            "            }\n",
            "dx trace D3D11CreateDevice err",
        )
        d = replace_exact(
            d,
            "            Err(err) => {\n"
            "                device = None;\n"
            "                context = None;\n"
            "                last_err = Some(err);\n"
            "            }\n",
            "            Err(err) => {\n"
            '                super::win7_trace(&format!("dx: WARP D3D11CreateDevice err: {err:?}"));\n'
            "                device = None;\n"
            "                context = None;\n"
            "                last_err = Some(err);\n"
            "            }\n",
            "dx trace WARP err",
        )
        d = replace_exact(
            d,
            "    let device = device.unwrap();\n",
            '    super::win7_trace("dx: after D3D11CreateDevice ok");\n'
            "    let device = device.unwrap();\n",
            "dx trace D3D11CreateDevice ok",
        )
        dx.write_text(d, encoding="utf-8")
        print("directx_devices.rs: traced")

    dw = root / "direct_write.rs"
    w = dw.read_text(encoding="utf-8")
    if 'win7_trace("dwrite: start' not in w:
        w = replace_exact(
            w,
            "            let factory: IDWriteFactory5 = DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED)?;\n",
            '            super::win7_trace("dwrite: start / before DWriteCreateFactory(IDWriteFactory5)");\n'
            "            let factory: IDWriteFactory5 = DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED)?;\n"
            '            super::win7_trace("dwrite: DWriteCreateFactory ok / before CreateInMemoryFontFileLoader");\n',
            "dwrite trace factory",
        )
        w = replace_exact(
            w,
            "            let builder = factory.CreateFontSetBuilder()?;\n",
            '            super::win7_trace("dwrite: in_memory_loader ok / before CreateFontSetBuilder");\n'
            "            let builder = factory.CreateFontSetBuilder()?;\n"
            '            super::win7_trace("dwrite: CreateFontSetBuilder ok / before GPUState::new");\n',
            "dwrite trace builder",
        )
        w = replace_exact(
            w,
            "            let gpu_state = GPUState::new(directx_devices)?;\n",
            "            let gpu_state = GPUState::new(directx_devices)?;\n"
            '            super::win7_trace("dwrite: GPUState::new ok");\n',
            "dwrite trace gpu_state",
        )
        dw.write_text(w, encoding="utf-8")
        print("direct_write.rs: traced")

    dr = root / "directx_renderer.rs"
    r = dr.read_text(encoding="utf-8")
    if 'win7_trace("dcomp: LoadLibraryA")' not in r:
        r = replace_exact(
            r,
            '    let dcomp = unsafe { LoadLibraryA(s!("dcomp.dll")) }\n',
            '    super::win7_trace("dcomp: LoadLibraryA");\n'
            '    let dcomp = unsafe { LoadLibraryA(s!("dcomp.dll")) }\n',
            "dr trace dcomp",
        )
        r = replace_exact(
            r,
            "    Ok(unsafe { IDCompositionDevice::from_raw(out) })\n",
            '    super::win7_trace("dcomp: DCompositionCreateDevice ok");\n'
            "    Ok(unsafe { IDCompositionDevice::from_raw(out) })\n",
            "dr trace dcomp ok",
        )
        r = replace_exact(
            r,
            "                log::info!(\"Created swap chain using {label}\");\n",
            '                super::win7_trace(&format!("swapchain: ok using {label}"));\n'
            "                log::info!(\"Created swap chain using {label}\");\n",
            "dr trace swapchain ok",
        )
        r = replace_exact(
            r,
            "                log::warn!(\"CreateSwapChainForHwnd({label}) failed: {err:?}\");\n",
            '                super::win7_trace(&format!("swapchain: {label} failed: {err:?}"));\n'
            "                log::warn!(\"CreateSwapChainForHwnd({label}) failed: {err:?}\");\n",
            "dr trace swapchain fail",
        )
        r = replace_exact(
            r,
            "        let globals = DirectXGlobalElements::new(&devices.device)\n",
            '        super::win7_trace("renderer: resources ok / creating globals");\n'
            "        let globals = DirectXGlobalElements::new(&devices.device)\n",
            "dr trace globals",
        )
        r = replace_exact(
            r,
            "        let pipelines = DirectXRenderPipelines::new(&devices.device)\n",
            '        super::win7_trace("renderer: globals ok / creating pipelines");\n'
            "        let pipelines = DirectXRenderPipelines::new(&devices.device)\n",
            "dr trace pipelines",
        )
        r = replace_exact(
            r,
            "        Ok(DirectXRenderer {\n",
            '        super::win7_trace("renderer: pipelines ok / returning DirectXRenderer");\n'
            "        Ok(DirectXRenderer {\n",
            "dr trace renderer ok",
        )
        dr.write_text(r, encoding="utf-8")
        print("directx_renderer.rs: traced")


def main() -> None:
    args = sys.argv[1:]
    trace = False
    if "--trace" in args:
        trace = True
        args.remove("--trace")
    if len(args) != 1:
        print(f"usage: {sys.argv[0]} [--trace] path/to/gpui-0.2.2/src/platform/windows", file=sys.stderr)
        sys.exit(2)
    root = Path(args[0])
    patch_file(root / "destination_list.rs", "position(|&unit| unit == 0)", patch_destination_list)
    patch_file(root / "util.rs", "fn win7_dpi_for_window(", patch_util)
    patch_file(root / "platform.rs", "Avoid WinRT UISettings for Windows 7", patch_platform)
    patch_file(root / "display.rs", "super::win7_dpi_for_monitor", patch_display)
    patch_file(root / "window.rs", "win7_dpi_for_window(hwnd)", patch_window)
    patch_file(root / "events.rs", "win7_system_metrics_for_dpi", patch_events)
    patch_file(root / "directx_devices.rs", "CreateDxgiFactory2Fn", patch_directx_devices)
    patch_file(root / "directx_renderer.rs", "DCompCreateFn", patch_directx_renderer)
    patch_file(root / "dispatcher.rs", "gpui-win7-worker-", patch_dispatcher)
    if trace:
        patch_trace(root)


if __name__ == "__main__":
    main()
