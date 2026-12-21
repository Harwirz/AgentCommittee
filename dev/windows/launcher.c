/* Launch the adjacent Windows runtime without cmd.exe, PATH lookup or a console. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>
#include <strsafe.h>

#define CAPACITY 32768
static wchar_t root[CAPACITY], program[CAPACITY], command[CAPACITY];

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR args, int show) {
    (void)instance;
    (void)previous;
    (void)show;
    const BOOL check = wcscmp(args, L"--launcher-check") == 0;
    DWORD length = GetModuleFileNameW(NULL, root, CAPACITY);
    if (!length || length >= CAPACITY) goto failed;
    wchar_t *slash = wcsrchr(root, L'\\');
    if (!slash) goto failed;
    slash[1] = L'\0';
    if (FAILED(StringCchPrintfW(program, CAPACITY, L"%lsruntime\\AgentCommittee.exe", root)) ||
        FAILED(StringCchPrintfW(command, CAPACITY, L"\"%ls\" %ls", program,
                                check ? L"--launcher-check" : L"open"))) goto failed;

    STARTUPINFOW startup = {0};
    PROCESS_INFORMATION child = {0};
    startup.cb = sizeof(startup);
    if (!CreateProcessW(program, command, NULL, NULL, FALSE, CREATE_NO_WINDOW,
                        NULL, root, &startup, &child)) goto failed;
    CloseHandle(child.hThread);
    DWORD status = 0;
    if (check && (WaitForSingleObject(child.hProcess, 60000) != WAIT_OBJECT_0 ||
                  !GetExitCodeProcess(child.hProcess, &status))) status = 1;
    CloseHandle(child.hProcess);
    return (int)status;
failed:
    if (!check) MessageBoxW(NULL,
        L"无法打开 Agent Committee。请将整个压缩包解压到本地文件夹，保留 runtime 和 plugins 后重试。",
        L"Agent Committee", MB_ICONERROR | MB_OK);
    return 1;
}
