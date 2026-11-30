#pragma once

#include <filesystem>
#include <memory>
#include <string>
#include <string_view>
#include <vector>

#include <windows.h>
#include <wrl/client.h>

#include <WebView2.h>

#include "InputBridge.h"

namespace cloudshell
{

struct ShellOptions
{
    std::wstring url;
    std::wstring title;
    int width = 1280;
    int height = 720;
    std::filesystem::path user_data_dir;
    std::filesystem::path log_file;
    std::vector<std::wstring> extra_scripts;
    bool devtools = false;
    int debug_port = 0;
    bool disable_webgl2 = false;
    bool hide_floating_ball = false;
};

// All logic runs on the main UI thread: Win32 messages, WebView2 callbacks, and WinEvent foreground hooks
class ShellWindow
{
public:
    static constexpr const wchar_t* kWindowClassName = L"Azp.CloudShell";
    // Hot-toggle floating ball & latency badge auto-hide on a running shell (wParam != 0 enables)
    static constexpr UINT kMsgSetHideFloatingBall = WM_APP + 1;

    explicit ShellWindow(ShellOptions options);
    ~ShellWindow();

    ShellWindow(const ShellWindow&) = delete;
    ShellWindow& operator=(const ShellWindow&) = delete;

    bool Create();
    int Run();

private:
    static LRESULT CALLBACK windowProc(HWND hwnd, UINT msg, WPARAM wparam, LPARAM lparam);
    LRESULT handleMessage(UINT msg, WPARAM wparam, LPARAM lparam);

    void applyFixedClientSize(UINT dpi, const POINT* origin);

    // Log error and close window with non-zero exit code
    void fail(std::string_view what, HRESULT hr);

    void initWebView();
    void onEnvironmentCreated(HRESULT result, ICoreWebView2Environment* environment);
    void onControllerCreated(HRESULT result, ICoreWebView2Controller* controller);
    void applySettings();
    void injectScripts();
    void subscribeEvents();

    static void CALLBACK onForegroundChanged(HWINEVENTHOOK hook, DWORD event, HWND hwnd, LONG id_object, LONG id_child, DWORD thread, DWORD time);
    void updateForeground(HWND foreground);

private:
    ShellOptions options_;
    std::string initial_url_utf8_;
    HWND hwnd_ = nullptr;
    HWINEVENTHOOK foreground_hook_ = nullptr;
    std::unique_ptr<InputBridge> input_;

    Microsoft::WRL::ComPtr<ICoreWebView2Environment> environment_;
    Microsoft::WRL::ComPtr<ICoreWebView2Controller> controller_;
    Microsoft::WRL::ComPtr<ICoreWebView2> webview_;
    UINT32 browser_pid_ = 0;
    int exit_code_ = 0;
};

} // namespace cloudshell
