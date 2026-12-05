#include "scda_hooks.h"
#include "scda_gameplay.h"
#include "voice_audio.h"

#include <windows.h>

#include <MinHook.h>

#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cwchar>

static_assert(sizeof(void*) == 4, "scda_hooks targets 32-bit splintercell3.exe.");

void ScdaLogMsg(const char* fmt, ...) {
    // Forwarded through internal logger set in InstallScdaHooks.
    extern void ScdaLogInternal(const char* fmt, va_list ap);
    va_list ap;
    va_start(ap, fmt);
    ScdaLogInternal(fmt, ap);
    va_end(ap);
}

void ScdaEmitTestJsonl(const char* event_name, const char* extra_fields);
void ScdaSetGameHwnd(void* hwnd);
extern volatile BYTE g_vk_state[256];  // dllmain.cpp — DirectInput virtual keyboard
static void ScdaPostVirtualKey(unsigned dik, bool down);

static void TestTapKey(unsigned dik, unsigned ms = 80) {
    if (dik < 256) {
        InterlockedExchange8(reinterpret_cast<volatile CHAR*>(&g_vk_state[dik]), 0x80);
        ScdaPostVirtualKey(dik, true);
        Sleep(ms > 500 ? 500 : ms);
        InterlockedExchange8(reinterpret_cast<volatile CHAR*>(&g_vk_state[dik]), 0);
        ScdaPostVirtualKey(dik, false);
        Sleep(ms > 500 ? 500 : ms);
    }
}
bool ScdaConsumeCapturePath(wchar_t* out_path, size_t max_chars);

namespace {

using FStrAssignFn = void(__fastcall*)(void* fstr, void* edx, const wchar_t* s);
using ConfigGetStringFn = int(__fastcall*)(void* self, void* edx, const wchar_t* section, const wchar_t* key,
                                         void* outFStr, const wchar_t* filename);
using ConfigGetStringBufFn = int(__fastcall*)(void* self, void* edx, const wchar_t* section, const wchar_t* key,
                                            wchar_t* value, int size, const wchar_t* filename);
using AppLocalizeFn = const wchar_t*(__cdecl*)(const wchar_t* section, const wchar_t* key, const wchar_t* package,
                                               const wchar_t* lang_ext, int b_optional, int arg6);
using StaticLoadObjectFn = void*(__cdecl*)(void* cls, void* outer, const wchar_t* name, const wchar_t* filename,
                                           DWORD flags, void* sandbox);
using OpenSndFileFn = HANDLE(__stdcall*)(const char* path);
using CreateFileAFn = HANDLE(WINAPI*)(LPCSTR, DWORD, DWORD, LPSECURITY_ATTRIBUTES, DWORD, DWORD, HANDLE);
using CreateFileWFn = HANDLE(WINAPI*)(LPCWSTR, DWORD, DWORD, LPSECURITY_ATTRIBUTES, DWORD, DWORD, HANDLE);
using BarkFArrayCopyFn = void*(__fastcall*)(void* self, void* edx, const void* src);
using BarkFillSoundsFn = void(__fastcall*)(void* self, void* edx, void* bark_req, void* bark_event);
using DareLogErrorFn = void(__stdcall*)(int code, const char* msg);
using ZoneGetAmbientNoiseFn = float(__fastcall*)(void* zone, void* edx);
using InteractGetDescFn = void*(__fastcall*)(void* self, void* edx, void* out_fstr);

constexpr uintptr_t kRvaFStrAssign = 0x7A00u;
constexpr uintptr_t kRvaNullHashNode = 0x82C0u;
constexpr uintptr_t kRvaNullHashNext = 0x82C5u;
constexpr uintptr_t kRvaNullHashEmpty = 0x8311u;
constexpr uintptr_t kRvaConfigGetString = 0x22620u;
constexpr uintptr_t kRvaConfigGetStringBuf = 0x23F30u;
constexpr uintptr_t kRvaMeshUpdate = 0x3BC20u;
constexpr uintptr_t kRvaPlayAnimCore = 0x158010u;
constexpr uintptr_t kRvaAnimLookup = 0x15B470u;
constexpr uintptr_t kRvaAnimBlend = 0x15C380u;
constexpr uintptr_t kRvaDyingAnim = 0x2DFA34u;
constexpr uintptr_t kRvaDyingSkip = 0x2DFA8Eu;
constexpr uintptr_t kRvaAppLocalize = 0x3CC4B0u;
constexpr uintptr_t kRvaStaticLoadObject = 0x3E3750u;
constexpr uintptr_t kRvaOpenSndFile = 0x794580u;
// sub_10941aa0. Fault 0x41b81 is `mov eax,[edi+1C0h]` with edi = [mesh+0x518]
// and mesh = [this+0x3F8]. The read is not null-checked.
constexpr uintptr_t kRvaBoneTrace = 0x41AA0u;
// ENavMesh::FindPath (0x10a5e5d0) and sibling ENavMesh methods called via [pawn+0x518].
constexpr uintptr_t kRvaNavMeshFindPath = 0x15E5D0u;
constexpr uintptr_t kRvaNavMesh9710 = 0x159710u;
constexpr uintptr_t kRvaNavMesh8900 = 0x158900u;
constexpr uintptr_t kRvaNavMesh8A50 = 0x158A50u;
constexpr uintptr_t kRvaNavMeshA160 = 0x15A160u;
constexpr uintptr_t kRvaNavMeshB510 = 0x15B510u;
// sub_1103cb70 loads the Dare maps bigfile once. which==0 is MAPS.SM0,
// which!=0 is MAPS.LM0. The loaded flags sit beside the 12-byte headers.
constexpr uintptr_t kRvaDareLoadMaps = 0x73CB70u;
constexpr uintptr_t kRvaDareFlagSm0 = 0xA2B860u;
constexpr uintptr_t kRvaDareFlagLm0 = 0xA2B864u;
constexpr uintptr_t kRvaDareHdrSm0 = 0xA2B868u;
constexpr uintptr_t kRvaDareHdrLm0 = 0xA2B874u;
// sub_10c1f060: FArray::operator= (4-byte elements) used by UEBarkManager::FillSounds.
// sub_10c1f3f0: UEBarkManager::FillSounds indexes FBarkEvent.Banks[0..8] by EPawn.BarkBank (+0x99C).
constexpr uintptr_t kRvaBarkFArrayCopy = 0x31F060u;
constexpr uintptr_t kRvaBarkFillSounds = 0x31F3F0u;
constexpr uintptr_t kRvaSafeLoadError = 0x3CB9D0u;
constexpr uintptr_t kRvaAppGetVarArgs = 0x3CADA0u;
constexpr uintptr_t kRvaGErrorHist = 0x9D5158u;
constexpr uintptr_t kRvaDareLogError = 0x73C7D0u;
constexpr uintptr_t kRvaDarePlayResource = 0x7499F0u;
constexpr uintptr_t kRvaZoneGetAmbientNoise = 0x8FC90u;
constexpr uintptr_t kRvaInteractGetDesc = 0x9E610u;
constexpr uintptr_t kRvaFNameNames = 0xA0DFC0u;

uintptr_t g_exe_base = 0;
ScdaLogFn g_log_fn = nullptr;
wchar_t g_active_scda_map[64]{};
wchar_t g_snd_reported_map[64]{};
volatile LONG g_mission_loaded = 0;
// Depth of an in-progress EchelonPattern.Vmenu load. Nested object loads must
// not retarget MAPS/STREAM onto the SCDA banks.
thread_local int g_vmenu_load_depth = 0;

// Pattern-table lookups in exe (EchelonPattern subsystem):
//   0x4044B0: reads this->0x7C[idx*32+0x14]  (fault site 0x4044C1)
//   0x404380: reads this->0x88[idx*36+0x1C]  (fault site 0x404396)
// On reconstructed cut maps (scda_ice_c/ice_d/kin_f) the engine wires the class
// instance to tables that don't match the level data, so indexed reads fault.
// Heal each function to its own "not found" epilogue (return 0) — the same
// tolerant behavior the game had when the class failed to load outright.
void ScdaLog(const char* fmt, ...);
void EmitTestJsonl(const char* event_name, const char* extra_fields);
struct PatternHealSite {
    uintptr_t func_start;
    uintptr_t func_end;   // exclusive
    uintptr_t epilogue;   // safe "return 0" epilogue with matching stack unwinding
    bool zero_eax;        // epilogue computes eax itself when false
};

constexpr PatternHealSite kPatternHealSites[] = {
    {0x4044B0u, 0x404508u, 0x404501u, true},   // pop edi/esi/ebx, ret 4; needs eax=0
    {0x404380u, 0x4044AAu, 0x4044A1u, false},  // pop edi/esi/ebp, xor eax, pop ebx, ret 4
};
volatile LONG g_pattern_heal_count = 0;

LONG __stdcall ScdaVehHealPatternTable(EXCEPTION_POINTERS* ep) {
    if (!ep || !ep->ExceptionRecord || !ep->ContextRecord) {
        return EXCEPTION_CONTINUE_SEARCH;
    }
    if (ep->ExceptionRecord->ExceptionCode != EXCEPTION_ACCESS_VIOLATION) {
        return EXCEPTION_CONTINUE_SEARCH;
    }
    if (g_exe_base == 0) {
        return EXCEPTION_CONTINUE_SEARCH;
    }
    const uintptr_t eip = ep->ContextRecord->Eip;
    const uintptr_t esp = ep->ContextRecord->Esp;
    if (eip < g_exe_base || eip >= g_exe_base + 0x02000000u) {
        if (esp >= 0x10000u && esp < 0x7FFF0000u && !IsBadReadPtr(reinterpret_cast<const void*>(esp), 4)) {
            const uintptr_t ret_addr = *reinterpret_cast<const uintptr_t*>(esp);
            if (ret_addr == g_exe_base + 0x417FA2u) {
                ep->ContextRecord->Esp = esp + 0x20u;
                ep->ContextRecord->Eip = ret_addr;
                const LONG n = InterlockedIncrement(&g_pattern_heal_count);
                if (n <= 10) {
                    ScdaLog("scda_veheal audio_notify_call eip=0x%08lX healed=%ld",
                            static_cast<unsigned long>(eip), static_cast<long>(n));
                }
                return EXCEPTION_CONTINUE_EXECUTION;
            }
            if (ret_addr == g_exe_base + 0x1A3F22u) {
                ep->ContextRecord->Esp = esp + 0x08u;
                ep->ContextRecord->Eip = ret_addr;
                const LONG n = InterlockedIncrement(&g_pattern_heal_count);
                if (n <= 10) {
                    ScdaLog("scda_veheal teardown_call eip=0x%08lX healed=%ld",
                            static_cast<unsigned long>(eip), static_cast<long>(n));
                }
                return EXCEPTION_CONTINUE_EXECUTION;
            }
        }
        return EXCEPTION_CONTINUE_SEARCH;
    }
    const uintptr_t rva = eip - g_exe_base;
    if (rva == 0x417F80u) {
        ep->ContextRecord->Esp = esp + 0x04u;
        ep->ContextRecord->Eip = g_exe_base + 0x417FA2u;
        const LONG n = InterlockedIncrement(&g_pattern_heal_count);
        if (n <= 10) {
            ScdaLog("scda_veheal audio_notify rva=0x%08lX healed=%ld",
                    static_cast<unsigned long>(rva), static_cast<long>(n));
        }
        return EXCEPTION_CONTINUE_EXECUTION;
    }
    if (rva == 0x417F9Cu) {
        ep->ContextRecord->Esp = esp + 0x1Cu;
        ep->ContextRecord->Eip = g_exe_base + 0x417FA2u;
        const LONG n = InterlockedIncrement(&g_pattern_heal_count);
        if (n <= 10) {
            ScdaLog("scda_veheal audio_notify rva=0x%08lX healed=%ld",
                    static_cast<unsigned long>(rva), static_cast<long>(n));
        }
        return EXCEPTION_CONTINUE_EXECUTION;
    }
    if (rva == 0x1A3F0Eu || rva == 0x1A3F1Bu) {
        ep->ContextRecord->Eip = g_exe_base + 0x1A3F22u;
        const LONG n = InterlockedIncrement(&g_pattern_heal_count);
        if (n <= 10) {
            ScdaLog("scda_veheal teardown rva=0x%08lX healed=%ld",
                    static_cast<unsigned long>(rva), static_cast<long>(n));
        }
        return EXCEPTION_CONTINUE_EXECUTION;
    }
    if (rva == 0x1A3F1Fu) {
        ep->ContextRecord->Esp = esp + 0x04u;
        ep->ContextRecord->Eip = g_exe_base + 0x1A3F22u;
        const LONG n = InterlockedIncrement(&g_pattern_heal_count);
        if (n <= 10) {
            ScdaLog("scda_veheal teardown rva=0x%08lX healed=%ld",
                    static_cast<unsigned long>(rva), static_cast<long>(n));
        }
        return EXCEPTION_CONTINUE_EXECUTION;
    }
    for (const PatternHealSite& site : kPatternHealSites) {
        if (rva < site.func_start || rva >= site.func_end) {
            continue;
        }
        if (site.zero_eax) {
            ep->ContextRecord->Eax = 0;
        }
        ep->ContextRecord->Eip = g_exe_base + site.epilogue;
        const LONG n = InterlockedIncrement(&g_pattern_heal_count);
        if (n <= 10) {
            ScdaLog("scda_veheal pattern_lookup rva=0x%08lX healed=%ld",
                    static_cast<unsigned long>(rva), static_cast<long>(n));
            EmitTestJsonl("scda_veheal", nullptr);
        }
        return EXCEPTION_CONTINUE_EXECUTION;
    }
    return EXCEPTION_CONTINUE_SEARCH;
}

ConfigGetStringFn g_orig_config_get_string = nullptr;
ConfigGetStringBufFn g_orig_config_get_string_buf = nullptr;
AppLocalizeFn g_orig_app_localize = nullptr;
StaticLoadObjectFn g_orig_static_load_object = nullptr;
OpenSndFileFn g_orig_open_snd_file = nullptr;
CreateFileAFn g_orig_create_file_a = nullptr;
CreateFileWFn g_orig_create_file_w = nullptr;
BarkFArrayCopyFn g_orig_bark_farray_copy = nullptr;
BarkFillSoundsFn g_orig_bark_fill_sounds = nullptr;
void* g_orig_safe_load_error = nullptr;
DareLogErrorFn g_orig_dare_log_error = nullptr;
void* g_orig_dare_play_resource = nullptr;
ZoneGetAmbientNoiseFn g_orig_zone_get_ambient_noise = nullptr;
InteractGetDescFn g_orig_interact_get_desc = nullptr;

void* g_orig_anim_lookup = nullptr;
void* g_orig_play_anim = nullptr;
void* g_orig_bone_trace = nullptr;
thread_local int g_in_bone_bind = 0;
void* g_orig_anim_blend = nullptr;
void* g_orig_mesh_update = nullptr;
void* g_orig_dying_anim = nullptr;
uintptr_t g_dying_skip = 0;
uintptr_t g_hash_next = 0;
uintptr_t g_hash_empty = 0;
volatile LONG g_game_hwnd_raw = 0;
wchar_t g_test_capture_path[MAX_PATH]{};
volatile LONG g_test_capture_pending = 0;

void ScdaLog(const char* fmt, ...) {
    if (!g_log_fn) {
        return;
    }
    char buf[512]{};
    va_list ap;
    va_start(ap, fmt);
    _vsnprintf_s(buf, sizeof(buf), _TRUNCATE, fmt, ap);
    va_end(ap);
    g_log_fn(buf);
}

bool IsTestMode() {
    static int s_tm = -1;
    if (s_tm < 0) {
        char buf[8]{};
        s_tm = (GetEnvironmentVariableA("SCCT_TEST_MODE", buf, sizeof(buf)) == 1 && buf[0] == '1') ? 1 : 0;
    }
    return s_tm == 1;
}

bool IsScdaOnlyDareMode() {
    // Unset and "scda_only" both keep the Dare redirect on scda_* maps only.
    // The real launcher does not set the variable; tests set scda_only.
    // Any other explicit value turns the redirect off.
    static int s_mode = -1;
    if (s_mode < 0) {
        char buf[32]{};
        const DWORD n = GetEnvironmentVariableA("SCCT_DARE_REDIRECT_MODE", buf, sizeof(buf));
        s_mode = (n == 0 || _stricmp(buf, "scda_only") == 0) ? 1 : 0;
    }
    return s_mode == 1;
}

void EmitTestJsonl(const char* event_name, const char* extra_fields) {
    if (!IsTestMode()) return;
    static CRITICAL_SECTION s_cs;
    static LONG s_cs_init = 0;
    static HANDLE s_file = INVALID_HANDLE_VALUE;
    static uint64_t s_t0 = 0;
    if (InterlockedCompareExchange(&s_cs_init, 1, 0) == 0) {
        InitializeCriticalSection(&s_cs);
        s_t0 = GetTickCount64();
        wchar_t path[MAX_PATH]{};
        DWORD n = GetEnvironmentVariableW(L"SCCT_TEST_JSONL", path, MAX_PATH);
        if (n == 0 || n >= MAX_PATH) {
            wchar_t tmp[MAX_PATH]{};
            GetTempPathW(MAX_PATH, tmp);
            _snwprintf_s(path, MAX_PATH, _TRUNCATE, L"%lsscct_test_%lu.jsonl", tmp, GetCurrentProcessId());
        }
        s_file = CreateFileW(path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr,
                             OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, nullptr);
        InterlockedExchange(&s_cs_init, 2);
    }
    while (s_cs_init != 2) Sleep(0);
    if (s_file == INVALID_HANDLE_VALUE) return;

    char line[1024]{};
    const uint64_t ts = GetTickCount64() - s_t0;
    int len = 0;
    if (extra_fields && extra_fields[0] != '\0') {
        len = std::snprintf(line, sizeof(line), "{\"ts_ms\":%llu,\"pid\":%lu,\"event\":\"%s\",%s}\n",
                            static_cast<unsigned long long>(ts), GetCurrentProcessId(), event_name, extra_fields);
    } else {
        len = std::snprintf(line, sizeof(line), "{\"ts_ms\":%llu,\"pid\":%lu,\"event\":\"%s\"}\n",
                            static_cast<unsigned long long>(ts), GetCurrentProcessId(), event_name);
    }
    if (len > 0) {
        EnterCriticalSection(&s_cs);
        DWORD written = 0;
        WriteFile(s_file, line, static_cast<DWORD>(len), &written, nullptr);
        LeaveCriticalSection(&s_cs);
    }
}

void WcsToUtf8(const wchar_t* ws, char* out, size_t out_sz) {
    if (!out || out_sz == 0) {
        return;
    }
    out[0] = '\0';
    if (ws) {
        WideCharToMultiByte(CP_UTF8, 0, ws, -1, out, static_cast<int>(out_sz - 1), nullptr, nullptr);
    }
}

const wchar_t* GetExeDir() {
    static wchar_t s_exe_dir[MAX_PATH]{};
    static LONG s_init = 0;
    if (s_init == 2) {
        return s_exe_dir;
    }
    if (InterlockedCompareExchange(&s_init, 1, 0) == 0) {
        wchar_t buf[MAX_PATH]{};
        GetModuleFileNameW(nullptr, buf, MAX_PATH);
        wchar_t* slash = std::wcsrchr(buf, L'\\');
        if (slash) {
            slash[1] = L'\0';
        }
        wcscpy_s(s_exe_dir, MAX_PATH, buf);
        InterlockedExchange(&s_init, 2);
    } else {
        while (s_init != 2) {
            Sleep(0);
        }
    }
    return s_exe_dir;
}

void TrackActiveScdaMapFromWide(const wchar_t* path) {
    if (!path) {
        return;
    }
    const wchar_t* bs = std::wcsrchr(path, L'\\');
    const wchar_t* fs = std::wcsrchr(path, L'/');
    const wchar_t* base = path;
    if (bs && (!fs || bs > fs)) {
        base = bs + 1;
    } else if (fs) {
        base = fs + 1;
    }
    size_t blen = std::wcslen(base);
    if (blen <= 4 || _wcsicmp(base + blen - 4, L".scl") != 0) {
        return;
    }
    if (_wcsnicmp(base, L"scda_", 5) != 0) {
        if (_wcsicmp(base, L"Entry.scl") == 0 || _wcsnicmp(base, L"Menu", 4) == 0) {
            InterlockedExchange(&g_mission_loaded, 0);
        }
        if (g_active_scda_map[0] != L'\0' &&
            _wcsicmp(base, L"Entry.scl") != 0 &&
            GetFileAttributesW(path) != INVALID_FILE_ATTRIBUTES) {
            g_active_scda_map[0] = L'\0';
            g_snd_reported_map[0] = L'\0';
            ScdaLog("scda_active_map=<none>");
            OnScdaMapLoaded(g_active_scda_map);
        }
        return;
    }
    size_t len = blen - 4;
    if (len > 0 && len < _countof(g_active_scda_map)) {
        if (_wcsnicmp(g_active_scda_map, base, len) == 0 && g_active_scda_map[len] == L'\0') {
            return;
        }
        if (GetFileAttributesW(path) == INVALID_FILE_ATTRIBUTES) {
            return;
        }
        wcsncpy_s(g_active_scda_map, _countof(g_active_scda_map), base, len);
        g_active_scda_map[len] = L'\0';
        char map_u8[64];
        WcsToUtf8(g_active_scda_map, map_u8, sizeof(map_u8));
        ScdaLog("scda_active_map=%s", map_u8);
        OnScdaMapLoaded(g_active_scda_map);
    }
}

void TrackActiveScdaMapFromAnsi(const char* path) {
    if (!path) {
        return;
    }
    const char* bs = std::strrchr(path, '\\');
    const char* fs = std::strrchr(path, '/');
    const char* base = (!bs || (fs && fs > bs)) ? (fs ? fs + 1 : path) : (bs + 1);
    size_t blen = std::strlen(base);
    if (blen <= 4 || _stricmp(base + blen - 4, ".scl") != 0) {
        return;
    }
    wchar_t wpath[MAX_PATH]{};
    MultiByteToWideChar(CP_ACP, 0, path, -1, wpath, _countof(wpath));
    TrackActiveScdaMapFromWide(wpath);
}

// ---------------------------------------------------------------------------
// 1. Loose MapRotation.ini & .int localization fallback
// ---------------------------------------------------------------------------

bool IsMapRotationFilename(const wchar_t* filename) {
    return filename && (_wcsicmp(filename, L"MapRotation") == 0 || _wcsicmp(filename, L"MapRotation.ini") == 0);
}

bool LookupLooseMapRotation(const wchar_t* section, const wchar_t* key, wchar_t* out_buf, size_t out_cap) {
    if (!section || !key || !out_buf || out_cap == 0) {
        return false;
    }
    const wchar_t* exe_dir = GetExeDir();
    wchar_t maprot_ini[MAX_PATH]{};
    _snwprintf_s(maprot_ini, MAX_PATH, _TRUNCATE, L"%lsMapRotation.ini", exe_dir);
    if (GetPrivateProfileStringW(section, key, L"", out_buf, static_cast<DWORD>(out_cap), maprot_ini) > 0) {
        return true;
    }
    if (_wcsicmp(section, L"MAPS") == 0 && _wcsnicmp(key, L"MissionCoop[", 12) == 0) {
        const int idx = _wtoi(key + 12);
        if (idx >= 7) {
            wchar_t pattern[MAX_PATH]{};
            _snwprintf_s(pattern, MAX_PATH, _TRUNCATE, L"%ls..\\Data\\Maps\\scda_*.scl", exe_dir);
            WIN32_FIND_DATAW ffd{};
            HANDLE hFind = FindFirstFileW(pattern, &ffd);
            if (hFind != INVALID_HANDLE_VALUE) {
                wchar_t found[32][64]{};
                int count = 0;
                do {
                    if ((ffd.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0) {
                        continue;
                    }
                    const wchar_t* dot = std::wcsrchr(ffd.cFileName, L'.');
                    const size_t stem_len = dot ? static_cast<size_t>(dot - ffd.cFileName) : std::wcslen(ffd.cFileName);
                    if (stem_len > 0 && stem_len < 64 && count < 32) {
                        wcsncpy_s(found[count], 64, ffd.cFileName, stem_len);
                        found[count][stem_len] = L'\0';
                        ++count;
                    }
                } while (FindNextFileW(hFind, &ffd));
                FindClose(hFind);

                for (int i = 0; i < count; ++i) {
                    for (int j = i + 1; j < count; ++j) {
                        if (_wcsicmp(found[i], found[j]) > 0) {
                            wchar_t tmp[64]{};
                            wcscpy_s(tmp, found[i]);
                            wcscpy_s(found[i], found[j]);
                            wcscpy_s(found[j], tmp);
                        }
                    }
                }

                const int scda_idx = idx - 7;
                if (scda_idx >= 0 && scda_idx < count) {
                    wcsncpy_s(out_buf, out_cap, found[scda_idx], _TRUNCATE);
                    return true;
                }
            }
        }
    }
    return false;
}

bool HasLocExtension(const wchar_t* s, size_t len) {
    static const wchar_t* kExts[] = {L".int", L".fra", L".deu", L".esp", L".ita", L".rus", L".pol", L".org"};
    if (!s || len < 4) {
        return false;
    }
    for (const wchar_t* ext : kExts) {
        if (_wcsicmp(s + len - 4, ext) == 0) {
            return true;
        }
    }
    return false;
}

struct UeFStringLite {
    wchar_t* data;
    int count;
    int max;
};

bool LocTextUnusable(const wchar_t* s) {
    if (!s || s[0] == L'\0' || _wcsicmp(s, L"(null)") == 0) {
        return true;
    }
    if (s[0] == L'<' && s[1] == L'?') {
        return true;
    }
    bool marks = false;
    for (const wchar_t* p = s; *p; ++p) {
        if (*p != L'.' && *p != L'…' && *p != L'-' && *p != L'_' && *p != L' ') {
            return false;
        }
        if (*p == L'.' || *p == L'…' || *p == L'-' || *p == L'_') {
            marks = true;
        }
    }
    return marks;
}

bool FormatFallbackInteractionLabel(const wchar_t* key, wchar_t* out, size_t cap) {
    if (!key || !out || cap == 0) {
        return false;
    }
    const wchar_t* p = key;
    if (_wcsnicmp(p, L"CIO_", 4) == 0 || _wcsnicmp(p, L"ECO_", 4) == 0) {
        p += 4;
    } else if (_wcsnicmp(p, L"Int", 3) == 0 && p[3] >= L'A' && p[3] <= L'Z') {
        p += 3;
    }
    size_t n = 0;
    bool prev_space = true;
    for (; *p && n + 2 < cap; ++p) {
        wchar_t ch = *p;
        if (ch == L'_' || ch == L'-' || ch == L'.') {
            if (!prev_space && n > 0) {
                out[n++] = L' ';
                prev_space = true;
            }
            continue;
        }
        if (ch >= L'A' && ch <= L'Z' && !prev_space && n > 0 && out[n - 1] >= L'a' && out[n - 1] <= L'z') {
            out[n++] = L' ';
        }
        out[n++] = ch;
        prev_space = (ch == L' ');
    }
    while (n > 0 && out[n - 1] == L' ') {
        --n;
    }
    if (n == 0) {
        wcsncpy_s(out, cap, L"Interact", _TRUNCATE);
    } else {
        out[n] = L'\0';
    }
    return true;
}

bool CompanionIntBase(const wchar_t* map, wchar_t* out, size_t cap) {
    const wchar_t* prefix = nullptr;
    const wchar_t* tail = nullptr;
    if (_wcsnicmp(map, L"scda_ice_", 9) == 0) {
        prefix = L"P_x01_coop_ice_";
        tail = map + 9;
    } else if (_wcsnicmp(map, L"scda_pris_", 10) == 0) {
        prefix = L"P_x02_coop_pris_";
        tail = map + 10;
    } else if (_wcsnicmp(map, L"scda_kin_", 9) == 0) {
        prefix = L"P_x03_coop_kin_";
        tail = map + 9;
    } else {
        return false;
    }
    return _snwprintf_s(out, cap, _TRUNCATE, L"%ls%ls", prefix, tail) > 0;
}

bool LookupLooseLocalization(const wchar_t* section, const wchar_t* key, const wchar_t* filename, wchar_t* out_buf,
                             size_t out_cap) {
    if (!section || !key || !filename || !out_buf || out_cap == 0) {
        return false;
    }

    const size_t flen = std::wcslen(filename);
    const bool ends_ini = flen >= 4 && _wcsicmp(filename + flen - 4, L".ini") == 0;
    const bool has_loc_hint = !ends_ini || std::wcsstr(filename, L"Localization") != nullptr ||
                              std::wcsstr(filename, L"scda_") != nullptr ||
                              std::wcsstr(filename, L"x01_coop_") != nullptr ||
                              std::wcsstr(filename, L"x02_coop_") != nullptr ||
                              std::wcsstr(filename, L"x03_coop_") != nullptr ||
                              std::wcsstr(filename, L"HUD") != nullptr;
    if (!has_loc_hint) {
        return false;
    }

    const wchar_t* exe_dir = GetExeDir();
    const bool ends_loc = HasLocExtension(filename, flen);
    const wchar_t* bs = std::wcsrchr(filename, L'\\');
    const wchar_t* fs = std::wcsrchr(filename, L'/');
    const wchar_t* base = filename;
    if (bs && (!fs || bs > fs)) {
        base = bs + 1;
    } else if (fs) {
        base = fs + 1;
    }

    wchar_t base_noext[MAX_PATH]{};
    wcsncpy_s(base_noext, MAX_PATH, base, _TRUNCATE);
    const size_t blen = std::wcslen(base_noext);
    if (HasLocExtension(base_noext, blen)) {
        base_noext[blen - 4] = L'\0';
    }

    wchar_t cands[6][MAX_PATH]{};
    int cand_count = 0;
    _snwprintf_s(cands[cand_count++], MAX_PATH, _TRUNCATE, ends_loc ? L"%ls%ls" : L"%ls%ls.int", exe_dir, filename);
    _snwprintf_s(cands[cand_count++], MAX_PATH, _TRUNCATE, L"%lsLocalization\\%ls.int", exe_dir, base_noext);
    if (g_active_scda_map[0] != L'\0') {
        _snwprintf_s(cands[cand_count++], MAX_PATH, _TRUNCATE, L"%lsLocalization\\%ls.int", exe_dir,
                     g_active_scda_map);
        wchar_t companion[96]{};
        if (CompanionIntBase(g_active_scda_map, companion, _countof(companion))) {
            _snwprintf_s(cands[cand_count++], MAX_PATH, _TRUNCATE, L"%lsLocalization\\%ls.int", exe_dir, companion);
        }
        _snwprintf_s(cands[cand_count++], MAX_PATH, _TRUNCATE, L"%lsLocalization\\scda_override.int", exe_dir);
    }

    for (int i = 0; i < cand_count; ++i) {
        if (GetFileAttributesW(cands[i]) == INVALID_FILE_ATTRIBUTES) {
            continue;
        }
        wchar_t got[2048]{};
        if (GetPrivateProfileStringW(section, key, L"", got, static_cast<DWORD>(_countof(got)), cands[i]) > 0 &&
            !LocTextUnusable(got)) {
            wcsncpy_s(out_buf, out_cap, got, _TRUNCATE);
            static LONG loc_logged = 0;
            if (InterlockedIncrement(&loc_logged) <= 40) {
                char sec_u8[64], key_u8[64], val_u8[128];
                WcsToUtf8(section, sec_u8, sizeof(sec_u8));
                WcsToUtf8(key, key_u8, sizeof(key_u8));
                WcsToUtf8(got, val_u8, sizeof(val_u8));
                ScdaLog("scda_loc [%s] %s=\"%s\"", sec_u8, key_u8, val_u8);
            }
            return true;
        }
    }
    return false;
}

int __fastcall Hook_ConfigGetString(void* self, void* edx, const wchar_t* section, const wchar_t* key, void* outFStr,
                                    const wchar_t* filename) {
    const int res = g_orig_config_get_string(self, edx, section, key, outFStr, filename);
    if (!filename || !section || !key) {
        return res;
    }
    if (res != 0) {
        const auto* fs = reinterpret_cast<const UeFStringLite*>(outFStr);
        if (!fs || !fs->data || fs->count <= 0 || fs->count > 8192 || !LocTextUnusable(fs->data)) {
            return res;
        }
    }

    auto assign_fstr = reinterpret_cast<FStrAssignFn>(g_exe_base + kRvaFStrAssign);

    if (IsMapRotationFilename(filename)) {
        wchar_t val_buf[256]{};
        if (LookupLooseMapRotation(section, key, val_buf, _countof(val_buf))) {
            assign_fstr(outFStr, nullptr, val_buf);
            static LONG maprot_logged = 0;
            if (InterlockedIncrement(&maprot_logged) <= 32) {
                char sec_u8[64], key_u8[64], val_u8[128];
                WcsToUtf8(section, sec_u8, sizeof(sec_u8));
                WcsToUtf8(key, key_u8, sizeof(key_u8));
                WcsToUtf8(val_buf, val_u8, sizeof(val_u8));
                ScdaLog("scda_maprot [%s] %s=\"%s\"", sec_u8, key_u8, val_u8);
            }
            return 1;
        }
        return res;
    }

    wchar_t wbuf[2048]{};
    if (LookupLooseLocalization(section, key, filename, wbuf, _countof(wbuf))) {
        assign_fstr(outFStr, nullptr, wbuf);
        return 1;
    }
    if (g_active_scda_map[0] != L'\0' && _wcsicmp(section, L"Interaction") == 0 &&
        FormatFallbackInteractionLabel(key, wbuf, _countof(wbuf))) {
        assign_fstr(outFStr, nullptr, wbuf);
        return 1;
    }
    return res;
}

int __fastcall Hook_ConfigGetStringBuf(void* self, void* edx, const wchar_t* section, const wchar_t* key,
                                       wchar_t* value, int size, const wchar_t* filename) {
    if (g_active_scda_map[0] != L'\0' && section && key) {
        ScdaNotifyLocalizedKey(section, key);
        if (value && size > 0 && ScdaOverrideInteractionLabel(section, key, value, static_cast<size_t>(size))) {
            return 1;
        }
    }

    const int res = g_orig_config_get_string_buf(self, edx, section, key, value, size, filename);
    if (!filename || !section || !key || !value || size <= 0) {
        return res;
    }
    if (res != 0 && !LocTextUnusable(value)) {
        return res;
    }

    if (IsMapRotationFilename(filename)) {
        return LookupLooseMapRotation(section, key, value, static_cast<size_t>(size)) ? 1 : res;
    }

    if (LookupLooseLocalization(section, key, filename, value, static_cast<size_t>(size))) {
        return 1;
    }
    if (g_active_scda_map[0] != L'\0' && _wcsicmp(section, L"Interaction") == 0 &&
        FormatFallbackInteractionLabel(key, value, static_cast<size_t>(size))) {
        return 1;
    }
    return res;
}

struct LocCacheEntry {
    unsigned hash;
    wchar_t text[768];
};

LocCacheEntry g_loc_cache[192]{};
volatile LONG g_loc_cache_used = 0;

unsigned LocKeyHash(const wchar_t* section, const wchar_t* key, const wchar_t* package) {
    unsigned h = 2166136261u;
    const wchar_t* parts[3] = {section, key, package};
    for (const wchar_t* s : parts) {
        if (!s) {
            continue;
        }
        for (; *s; ++s) {
            h ^= static_cast<unsigned>(*s);
            h *= 16777619u;
        }
        h ^= 0xFFFFu;
        h *= 16777619u;
    }
    return h;
}

const wchar_t* CacheResolvedLoc(const wchar_t* section, const wchar_t* key, const wchar_t* package, const wchar_t* text) {
    const uint32_t hash = LocKeyHash(section, key, package);
    const LONG used = g_loc_cache_used;
    for (LONG i = 0; i < used && i < static_cast<LONG>(_countof(g_loc_cache)); ++i) {
        if (g_loc_cache[i].hash == hash) {
            return g_loc_cache[i].text;
        }
    }
    const LONG slot = InterlockedIncrement(&g_loc_cache_used) - 1;
    if (slot < 0 || slot >= static_cast<LONG>(_countof(g_loc_cache))) {
        return nullptr;
    }
    g_loc_cache[slot].hash = hash;
    wcsncpy_s(g_loc_cache[slot].text, text, _TRUNCATE);
    return g_loc_cache[slot].text;
}

const wchar_t* __cdecl Hook_AppLocalize(const wchar_t* section, const wchar_t* key, const wchar_t* package,
                                        const wchar_t* lang_ext, int b_optional, int arg6) {
    const wchar_t* res = g_orig_app_localize(section, key, package, lang_ext, b_optional, arg6);
    if (g_active_scda_map[0] == L'\0' || !section || !key || (res && !LocTextUnusable(res))) {
        return res;
    }
    wchar_t resolved[2048]{};
    const wchar_t* file = (package && package[0] != L'\0') ? package : g_active_scda_map;
    bool found = LookupLooseLocalization(section, key, file, resolved, _countof(resolved));
    if (!found && file != g_active_scda_map) {
        found = LookupLooseLocalization(section, key, g_active_scda_map, resolved, _countof(resolved));
    }
    if (found) {
        if (const wchar_t* cached = CacheResolvedLoc(section, key, package, resolved)) {
            return cached;
        }
    }
    if (_wcsicmp(section, L"Interaction") == 0 && FormatFallbackInteractionLabel(key, resolved, _countof(resolved))) {
        if (const wchar_t* cached = CacheResolvedLoc(section, key, package, resolved)) {
            return cached;
        }
    }
    if (res && res[0] == L'<' && res[1] == L'?') {
        static LONG miss_logged = 0;
        if (InterlockedIncrement(&miss_logged) <= 40) {
            char res_u8[256];
            WcsToUtf8(res, res_u8, sizeof(res_u8));
            ScdaLog("scda_loc_miss %s", res_u8);
        }
    }
    return res;
}

// ---------------------------------------------------------------------------
// 2. Pattern package redirect (EchelonPattern.V* -> <map>_pat.V*)
// ---------------------------------------------------------------------------

void ClearActiveScdaMap() {
    if (g_active_scda_map[0] == L'\0') {
        return;
    }
    g_active_scda_map[0] = L'\0';
    g_snd_reported_map[0] = L'\0';
    ScdaLog("scda_active_map=<none>");
    OnScdaMapLoaded(g_active_scda_map);
}

void* __cdecl Hook_StaticLoadObject(void* cls, void* outer, const wchar_t* name, const wchar_t* filename, DWORD flags,
                                    void* sandbox) {
    // Set or clear the map before the original load so bank opens inside it see
    // the right file. Retail pattern and MyLevel loads used to leave the flag
    // set, because those maps come out of dynamic-pc.umd and never CreateFile a .scl.
    const bool is_vmenu = name && _wcsicmp(name, L"EchelonPattern.Vmenu") == 0;
    // Vgame is the parent of every map variable, including Vscda_*. It loads
    // while the mission is up. Vmenu is the pause/HUD pattern. Neither one is
    // a map change. Clearing the flag here made RewriteSoundPath keep retail
    // MAPS/STREAM (no scda_ice_b bank) and stopped the loose subtitle lookup.
    const bool is_vgame = name && _wcsicmp(name, L"EchelonPattern.Vgame") == 0;
    if (is_vmenu) {
        // Depth alone sends file opens inside this load back to the stock banks.
        // menu_pat.Vmenu does not exist; do not redirect the object load.
        ++g_vmenu_load_depth;
    } else if (g_vmenu_load_depth == 0 && name && std::wcsncmp(name, L"EchelonPattern.Vscda_", 21) == 0) {
        const wchar_t* vname = name + 16;  // points to scda_<map>
        if (std::wcslen(vname) < _countof(g_active_scda_map)) {
            wcscpy_s(g_active_scda_map, _countof(g_active_scda_map), vname);
            OnScdaMapLoaded(g_active_scda_map);
        }
    } else if (!is_vgame && name && std::wcsncmp(name, L"EchelonPattern.V", 16) == 0) {
        char nm_u8[128];
        WcsToUtf8(name, nm_u8, sizeof(nm_u8));
        ScdaLog("scda_map_clear pattern=%s", nm_u8);
        ClearActiveScdaMap();
    } else if (g_vmenu_load_depth == 0 && name && _wcsicmp(name, L"MyLevel") == 0 && filename && filename[0] != L'\0') {
        const wchar_t* bs = std::wcsrchr(filename, L'\\');
        const wchar_t* fs = std::wcsrchr(filename, L'/');
        const wchar_t* base = filename;
        if (bs && (!fs || bs > fs)) {
            base = bs + 1;
        } else if (fs) {
            base = fs + 1;
        }
        wchar_t stem[96]{};
        wcsncpy_s(stem, _countof(stem), base, _TRUNCATE);
        wchar_t* dot = std::wcsrchr(stem, L'.');
        if (dot && dot != stem) {
            *dot = L'\0';
        }
        if (stem[0] != L'\0' && _wcsnicmp(stem, L"scda_", 5) != 0) {
            ClearActiveScdaMap();
        }
    }
    void* res = g_orig_static_load_object(cls, outer, name, filename, flags, sandbox);
    if (is_vmenu) {
        --g_vmenu_load_depth;
    }
    if (!res && name && !is_vmenu && std::wcsncmp(name, L"EchelonPattern.V", 16) == 0) {
        const wchar_t* vname = name + 15;
        wchar_t alt[300]{};
        _snwprintf_s(alt, _countof(alt), _TRUNCATE, L"%ls_pat.%ls", vname + 1, vname);
        res = g_orig_static_load_object(cls, outer, alt, filename, flags, sandbox);
        char orig_u8[128], alt_u8[128];
        WcsToUtf8(name, orig_u8, sizeof(orig_u8));
        WcsToUtf8(alt, alt_u8, sizeof(alt_u8));
        ScdaLog("scda_slo_redirect from=%s to=%s ret=0x%p", orig_u8, alt_u8, res);
    }
    if (!res && g_vmenu_load_depth == 0 && name && _wcsnicmp(g_active_scda_map, L"scda_", 5) == 0) {
        wchar_t alt[384]{};
        if (_wcsnicmp(name, L"EchelonIngredient.EUAVHelicoGun", 31) == 0 && name[31] == L'\0') {
            wcscpy_s(alt, _countof(alt), L"EchelonIngredient.EUAVGun");
            res = g_orig_static_load_object(cls, outer, alt, filename, flags, sandbox);
        } else {
            static const wchar_t* const kDynPrefixes[] = {
                L"Ingredients_obj.",
                L"Ingredients_tex.",
                L"gameobjects_obj.",
                L"x03_coop_kin_ingredients_skel.",
            };
            for (const wchar_t* pfx : kDynPrefixes) {
                const size_t plen = std::wcslen(pfx);
                if (_wcsnicmp(name, pfx, plen) == 0) {
                    _snwprintf_s(alt, _countof(alt), _TRUNCATE, L"%ls_%ls", g_active_scda_map, name);
                    res = g_orig_static_load_object(cls, outer, alt, filename, flags, sandbox);
                    break;
                }
            }
            // Retail npc.Experienced / GenericSet is the set InitAnims links.
            // Only try the map package when that retail load failed.
            if (!res && _wcsnicmp(name, L"npc.", 4) == 0) {
                _snwprintf_s(alt, _countof(alt), _TRUNCATE, L"%ls_npc.%ls", g_active_scda_map, name + 4);
                res = g_orig_static_load_object(cls, outer, alt, filename, flags, sandbox);
            }
        }
    }
    if (res && name) {
        const bool is_mylevel = (_wcsicmp(name, L"MyLevel") == 0 && filename && filename[0] != L'\0');
        const bool is_vpat = (std::wcsncmp(name, L"EchelonPattern.V", 16) == 0);
        if (is_mylevel) {
            const wchar_t* bs = std::wcsrchr(filename, L'\\');
            const wchar_t* fs = std::wcsrchr(filename, L'/');
            const wchar_t* base = filename;
            if (bs && (!fs || bs > fs)) {
                base = bs + 1;
            } else if (fs) {
                base = fs + 1;
            }
            wchar_t stem[96]{};
            wcsncpy_s(stem, _countof(stem), base, _TRUNCATE);
            wchar_t* dot = std::wcsrchr(stem, L'.');
            if (dot && dot != stem) {
                *dot = L'\0';
            }
            if (_wcsicmp(stem, L"Entry") == 0 || _wcsnicmp(stem, L"Menu", 4) == 0) {
                InterlockedExchange(&g_mission_loaded, 0);
            } else if (stem[0] != L'\0') {
                InterlockedExchange(&g_mission_loaded, 1);
            }
        } else if (is_vpat) {
            if (is_vmenu) {
                InterlockedExchange(&g_mission_loaded, 0);
            } else if (!is_vgame) {
                InterlockedExchange(&g_mission_loaded, 1);
            }
        }
        if (IsTestMode() &&
            (is_mylevel || (is_vpat && !is_vmenu))) {
            const wchar_t* msrc = is_mylevel ? filename : (name + 16);
            char map_u8[96]{};
            WcsToUtf8(msrc, map_u8, sizeof(map_u8));
            char extra[128]{};
            std::snprintf(extra, sizeof(extra), "\"map\":\"%s\"", map_u8);
            EmitTestJsonl("map_loaded", extra);
        }
    }
    if (!res && name && std::wcschr(name, L'.') != nullptr && _wcsicmp(name, L"EchelonPattern.Vmenu") != 0) {
        char nm_u8[256], map_u8[64];
        WcsToUtf8(name, nm_u8, sizeof(nm_u8));
        WcsToUtf8(g_active_scda_map, map_u8, sizeof(map_u8));
        static LONG null_logged = 0;
        if (InterlockedIncrement(&null_logged) <= 48) {
            ScdaLog("scda_load_null name=%s map=%s", nm_u8, map_u8);
        }
        if (IsTestMode()) {
            char extra[384]{};
            std::snprintf(extra, sizeof(extra), "\"name\":\"%s\",\"map\":\"%s\"", nm_u8, map_u8);
            EmitTestJsonl("load_null", extra);
        }
    }
    return res;
}

// ---------------------------------------------------------------------------
// 3. Side-by-side DareAudio sound bank redirect (MAPS/STREAM -> SCDA_*)
// ---------------------------------------------------------------------------

struct SoundRedirect {
    const char* src_a;
    const char* dst_a;
    const wchar_t* src_w;
    const wchar_t* dst_w;
};

constexpr SoundRedirect kSoundRedirects[] = {
    {"MAPS.SM0", "SCDA_MAPS.SM0", L"MAPS.SM0", L"SCDA_MAPS.SM0"},
    {"MAPS.LM0", "SCDA_MAPS.LM0", L"MAPS.LM0", L"SCDA_MAPS.LM0"},
    {"STREAM.SS0", "SCDA_STREAM.SS0", L"STREAM.SS0", L"SCDA_STREAM.SS0"},
    {"STREAM.LS0", "SCDA_STREAM.LS0", L"STREAM.LS0", L"SCDA_STREAM.LS0"},
};

struct NarrowOps {
    using Char = char;
    static const char* LastSep(const char* p) {
        const char* bs = std::strrchr(p, '\\');
        const char* fs = std::strrchr(p, '/');
        return (!bs || (fs && fs > bs)) ? fs : bs;
    }
    static int ICmp(const char* a, const char* b) { return _stricmp(a, b); }
    static size_t Len(const char* p) { return std::strlen(p); }
    static void Copy(char* dst, const char* src) { std::strcpy(dst, src); }
    static bool Exists(const char* path) {
        char full[MAX_PATH]{};
        return GetFullPathNameA(path, MAX_PATH, full, nullptr) != 0 &&
               GetFileAttributesA(full) != INVALID_FILE_ATTRIBUTES;
    }
    static const char* Match(const char* base) {
        for (const SoundRedirect& r : kSoundRedirects) {
            if (ICmp(base, r.src_a) == 0) {
                return r.dst_a;
            }
        }
        return nullptr;
    }
};

struct WideOps {
    using Char = wchar_t;
    static const wchar_t* LastSep(const wchar_t* p) {
        const wchar_t* bs = std::wcsrchr(p, L'\\');
        const wchar_t* fs = std::wcsrchr(p, L'/');
        return (!bs || (fs && fs > bs)) ? fs : bs;
    }
    static int ICmp(const wchar_t* a, const wchar_t* b) { return _wcsicmp(a, b); }
    static size_t Len(const wchar_t* p) { return std::wcslen(p); }
    static void Copy(wchar_t* dst, const wchar_t* src) { std::wcscpy(dst, src); }
    static bool Exists(const wchar_t* path) {
        wchar_t full[MAX_PATH]{};
        return GetFullPathNameW(path, MAX_PATH, full, nullptr) != 0 &&
               GetFileAttributesW(full) != INVALID_FILE_ATTRIBUTES;
    }
    static const wchar_t* Match(const wchar_t* base) {
        for (const SoundRedirect& r : kSoundRedirects) {
            if (ICmp(base, r.src_w) == 0) {
                return r.dst_w;
            }
        }
        return nullptr;
    }
};

template <typename Ops>
const typename Ops::Char* RewriteSoundPath(const typename Ops::Char* path, typename Ops::Char out[MAX_PATH]) {
    if (!path) {
        return path;
    }
    if (g_vmenu_load_depth > 0 || !IsScdaOnlyDareMode() || g_active_scda_map[0] == L'\0' ||
        _wcsnicmp(g_active_scda_map, L"scda_", 5) != 0) {
        return path;
    }
    const typename Ops::Char* sep = Ops::LastSep(path);
    const typename Ops::Char* base = sep ? sep + 1 : path;
    const typename Ops::Char* repl = Ops::Match(base);
    if (!repl) {
        return path;
    }
    const size_t prefix = static_cast<size_t>(base - path);
    const size_t repl_len = Ops::Len(repl);
    if (prefix + repl_len + 1 >= MAX_PATH) {
        return path;
    }
    std::memcpy(out, path, prefix * sizeof(typename Ops::Char));
    Ops::Copy(out + prefix, repl);
    return Ops::Exists(out) ? out : path;
}

void LogSoundRedirect(const char* kind, const char* from, const char* to, bool redirected) {
    if (!redirected) {
        if (IsTestMode()) {
            static LONG open_logged = 0;
            if (InterlockedIncrement(&open_logged) <= 64) {
                char map_u8[64]{};
                WcsToUtf8(g_active_scda_map, map_u8, sizeof(map_u8));
                ScdaLog("scda_snd_open kind=%s path=\"%s\" map=%s", kind, from, map_u8[0] ? map_u8 : "<none>");
            }
        }
        return;
    }
    if (IsTestMode()) {
        char extra[512]{};
        std::snprintf(extra, sizeof(extra), "\"kind\":\"%s\",\"src\":\"%s\",\"dst\":\"%s\"", kind, from, to);
        EmitTestJsonl("dare_redirect", extra);
    }
    static LONG snd_logged = 0;
    if (InterlockedIncrement(&snd_logged) <= 32) {
        ScdaLog("scda_snd_redirect kind=%s from=\"%s\" to=\"%s\"", kind, from, to);
    }
}

bool LooksLikeBankOrStreamA(const char* p) {
    if (!p) return false;
    const size_t n = std::strlen(p);
    if (n < 4) return false;
    const char* ext = p + n - 4;
    return _stricmp(ext, ".sm0") == 0 || _stricmp(ext, ".lm0") == 0 ||
           _stricmp(ext, ".ss0") == 0 || _stricmp(ext, ".ls0") == 0;
}

bool LooksLikeBankOrStreamW(const wchar_t* p) {
    if (!p) return false;
    const size_t n = std::wcslen(p);
    if (n < 4) return false;
    const wchar_t* ext = p + n - 4;
    return _wcsicmp(ext, L".sm0") == 0 || _wcsicmp(ext, L".lm0") == 0 ||
           _wcsicmp(ext, L".ss0") == 0 || _wcsicmp(ext, L".ls0") == 0;
}

thread_local bool g_in_create_file = false;

HANDLE __stdcall Hook_OpenSndFile(const char* path) {
    char buf[MAX_PATH]{};
    const char* use = RewriteSoundPath<NarrowOps>(path, buf);
    if (use != path || LooksLikeBankOrStreamA(path)) {
        LogSoundRedirect("OpenSndFile", path ? path : "", use ? use : "", use != path);
    }
    return g_orig_open_snd_file(use);
}

HANDLE WINAPI Hook_CreateFileA(LPCSTR lpFileName, DWORD dwDesiredAccess, DWORD dwShareMode,
                               LPSECURITY_ATTRIBUTES lpSecurityAttributes, DWORD dwCreationDisposition,
                               DWORD dwFlagsAndAttributes, HANDLE hTemplateFile) {
    if (g_in_create_file || !g_orig_create_file_a) {
        return g_orig_create_file_a
                   ? g_orig_create_file_a(lpFileName, dwDesiredAccess, dwShareMode, lpSecurityAttributes,
                                          dwCreationDisposition, dwFlagsAndAttributes, hTemplateFile)
                   : INVALID_HANDLE_VALUE;
    }
    TrackActiveScdaMapFromAnsi(lpFileName);
    g_in_create_file = true;
    char buf[MAX_PATH]{};
    const char* use = RewriteSoundPath<NarrowOps>(lpFileName, buf);
    g_in_create_file = false;
    if (use != lpFileName || LooksLikeBankOrStreamA(lpFileName)) {
        LogSoundRedirect("CreateFileA", lpFileName ? lpFileName : "", use ? use : "", use != lpFileName);
    }
    return g_orig_create_file_a(use, dwDesiredAccess, dwShareMode, lpSecurityAttributes, dwCreationDisposition,
                                dwFlagsAndAttributes, hTemplateFile);
}

HANDLE WINAPI Hook_CreateFileW(LPCWSTR lpFileName, DWORD dwDesiredAccess, DWORD dwShareMode,
                               LPSECURITY_ATTRIBUTES lpSecurityAttributes, DWORD dwCreationDisposition,
                               DWORD dwFlagsAndAttributes, HANDLE hTemplateFile) {
    if (g_in_create_file || !g_orig_create_file_w) {
        return g_orig_create_file_w
                   ? g_orig_create_file_w(lpFileName, dwDesiredAccess, dwShareMode, lpSecurityAttributes,
                                          dwCreationDisposition, dwFlagsAndAttributes, hTemplateFile)
                   : INVALID_HANDLE_VALUE;
    }
    TrackActiveScdaMapFromWide(lpFileName);
    g_in_create_file = true;
    wchar_t buf[MAX_PATH]{};
    const wchar_t* use = RewriteSoundPath<WideOps>(lpFileName, buf);
    g_in_create_file = false;
    if (use != lpFileName || LooksLikeBankOrStreamW(lpFileName)) {
        char from_u8[MAX_PATH], to_u8[MAX_PATH];
        WcsToUtf8(lpFileName, from_u8, sizeof(from_u8));
        WcsToUtf8(use, to_u8, sizeof(to_u8));
        LogSoundRedirect("CreateFileW", from_u8, to_u8, use != lpFileName);
    }
    return g_orig_create_file_w(use, dwDesiredAccess, dwShareMode, lpSecurityAttributes, dwCreationDisposition,
                                dwFlagsAndAttributes, hTemplateFile);
}

// ---------------------------------------------------------------------------
// 4. Null-Anim & Null-Hash Safety Guards
// ---------------------------------------------------------------------------

void __declspec(naked) Hook_AnimLookup() {
    __asm {
        test ecx, ecx
        jnz call_orig
        mov eax, 0FFFFFFFFh
        ret 8
    call_orig:
        jmp dword ptr [g_orig_anim_lookup]
    }
}

void __declspec(naked) Hook_PlayAnimNull() {
    __asm {
        test ecx, ecx
        jnz call_orig
        mov eax, dword ptr [esp+0Ch]
        test eax, eax
        jz do_ret
        mov dword ptr [eax], 0FFFFFFFFh
    do_ret:
        xor eax, eax
        ret 24h
    call_orig:
        jmp dword ptr [g_orig_play_anim]
    }
}

void __declspec(naked) Hook_BlendNull() {
    __asm {
        test ecx, ecx
        jnz call_orig
        mov eax, dword ptr [esp+0Ch]
        test eax, eax
        jz do_ret
        mov dword ptr [eax], 0FFFFFFFFh
    do_ret:
        xor eax, eax
        ret 20h
    call_orig:
        jmp dword ptr [g_orig_anim_blend]
    }
}

void __declspec(naked) Hook_MeshUpdate() {
    __asm {
        test ecx, ecx
        jz skip
        jmp dword ptr [g_orig_mesh_update]
    skip:
        xor eax, eax
        ret 8
    }
}

void __declspec(naked) Hook_DyingNull() {
    __asm {
        test ebp, ebp
        jz skip
        jmp dword ptr [g_orig_dying_anim]
    skip:
        xor edi, edi
        xor eax, eax
        jmp dword ptr [g_dying_skip]
    }
}

// sub_10941aa0 (EAIController): self+0x3F8 is EAIPawn*, pawn+0x518 is CurrentNavMesh (ENavMesh*).
// If pawn or navmesh is null, miss instead of faulting at +0x41b81.
int __cdecl PrepareBoneTrace(void* self) {
    if (!self) {
        return 1;
    }
    auto* pawn = *reinterpret_cast<uint8_t**>(static_cast<uint8_t*>(self) + 0x3F8);
    if (!pawn) {
        return 1;
    }
    auto* navmesh = *reinterpret_cast<uint8_t**>(pawn + 0x518);
    if (!navmesh) {
        static LONG null_logs = 0;
        if (InterlockedIncrement(&null_logs) <= 8) {
            ScdaLog("scda_navmesh_null pawn=%p", pawn);
        }
        return 1;
    }
    return 0;
}

int(__cdecl* g_prepare_bone_trace)(void*) = &PrepareBoneTrace;

void __declspec(naked) Hook_BoneTrace() {
    __asm {
        push ecx
        push ecx
        call dword ptr [g_prepare_bone_trace]
        add esp, 4
        pop ecx
        test eax, eax
        jnz bone_miss
        jmp dword ptr [g_orig_bone_trace]
    bone_miss:
        xor eax, eax
        ret 18h
    }
}

void* g_orig_navmesh_find_path = nullptr;

void __declspec(naked) Hook_NavMeshFindPath() {
    __asm {
        test ecx, ecx
        jz nav_null
        jmp dword ptr [g_orig_navmesh_find_path]
    nav_null:
        xor eax, eax
        ret 24h
    }
}

#define DEFINE_NAVMESH_NULL_GUARD(NAME, ORIG_VAR, RET_IMM) \
    void* ORIG_VAR = nullptr;                              \
    void __declspec(naked) NAME() {                        \
        __asm { test ecx, ecx }                            \
        __asm { jz nav_null }                              \
        __asm { jmp dword ptr [ORIG_VAR] }                 \
        __asm { nav_null: }                                \
        __asm { xor eax, eax }                             \
        __asm { ret RET_IMM }                              \
    }

DEFINE_NAVMESH_NULL_GUARD(Hook_NavMesh9710, g_orig_navmesh_9710, 0x0C)
DEFINE_NAVMESH_NULL_GUARD(Hook_NavMesh8900, g_orig_navmesh_8900, 0x0C)
DEFINE_NAVMESH_NULL_GUARD(Hook_NavMesh8A50, g_orig_navmesh_8a50, 0x08)
DEFINE_NAVMESH_NULL_GUARD(Hook_NavMeshA160, g_orig_navmesh_a160, 0x08)
DEFINE_NAVMESH_NULL_GUARD(Hook_NavMeshB510, g_orig_navmesh_b510, 0x08)
#undef DEFINE_NAVMESH_NULL_GUARD

void __declspec(naked) Hook_NullHashNode() {
    __asm {
        test eax, eax
        jz empty
        cmp eax, ecx
        je empty
        cmp esi, dword ptr [eax+8]
        jmp dword ptr [g_hash_next]
    empty:
        jmp dword ptr [g_hash_empty]
    }
}

struct UeFArrayLite {
    void* data;
    int32_t count;
    int32_t max;
};

// POD-only SEH helpers (required under /EHsc).
bool BarkFArrayLooksSafe(const UeFArrayLite* src, int32_t* out_count, void** out_data) {
    if (!src) {
        return false;
    }
    __try {
        const int32_t n = src->count;
        void* p = src->data;
        if (out_count) {
            *out_count = n;
        }
        if (out_data) {
            *out_data = p;
        }
        if (n < 0 || n > 65536) {
            return false;
        }
        if (n == 0) {
            return true;
        }
        if (!p) {
            return false;
        }
        const auto* elems = reinterpret_cast<const volatile uint32_t*>(p);
        volatile uint32_t first = elems[0];
        volatile uint32_t last = elems[n - 1];
        (void)first;
        (void)last;
        return true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
}

void ClearFArrayCountSafe(UeFArrayLite* dst) {
    if (!dst) {
        return;
    }
    __try {
        dst->count = 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

void ClampBarkSpeakersSafe(void* bark_req, void* bark_event, bool* out_req_ok) {
    *out_req_ok = false;
    if (!bark_req || !bark_event) {
        return;
    }
    __try {
        const auto* ev_bytes = reinterpret_cast<const volatile uint8_t*>(bark_event);
        volatile uint8_t ev_probe = ev_bytes[0];
        volatile uint8_t ev_probe_end = ev_bytes[0x248u];
        (void)ev_probe;
        (void)ev_probe_end;
        auto** speakers = reinterpret_cast<uint8_t**>(bark_req);
        uint8_t* sp0 = speakers[0];
        uint8_t* sp1 = speakers[1];
        if (!sp0 && sp1) {
            return;
        }
        for (int i = 0; i < 2; ++i) {
            uint8_t* sp = speakers[i];
            if (!sp) {
                continue;
            }
            const uint8_t bank = sp[0x99Cu];
            if (bank >= 9u) {
                sp[0x99Cu] = 7u;  // BC_UsaExp (CT BarkClasses 0..8)
                static LONG clamp_logs = 0;
                if (InterlockedIncrement(&clamp_logs) <= 16) {
                    ScdaLog("scda_bark_clamp slot=%d old=%u new=7", i, static_cast<unsigned>(bank));
                }
            }
        }
        if (sp0 && sp1) {
            const uint8_t p0 = sp0[0x746u] & 1u;
            const uint8_t p1 = sp1[0x746u] & 1u;
            if (p0 != p1) {
                const uint8_t b1 = sp1[0x99Cu];
                if (p0 != 0 && b1 >= 8u) {
                    sp1[0x99Cu] = 7u;  // 7 + 1 = 8 < 9
                    static LONG parity_hi_logs = 0;
                    if (InterlockedIncrement(&parity_hi_logs) <= 16) {
                        ScdaLog("scda_bark_clamp_parity slot=1 old=%u new=7 dir=+1", static_cast<unsigned>(b1));
                    }
                } else if (p0 == 0 && b1 == 0u) {
                    sp1[0x99Cu] = 1u;  // 1 - 1 = 0 >= 0
                    static LONG parity_lo_logs = 0;
                    if (InterlockedIncrement(&parity_lo_logs) <= 16) {
                        ScdaLog("scda_bark_clamp_parity slot=1 old=0 new=1 dir=-1");
                    }
                }
            }
        }
        *out_req_ok = true;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        *out_req_ok = false;
    }
}

void* __fastcall Hook_BarkFArrayCopy(void* self, void* edx, const void* src) {
    if (src == self) {
        return self;
    }
    int32_t num = -1;
    void* data = nullptr;
    if (!BarkFArrayLooksSafe(reinterpret_cast<const UeFArrayLite*>(src), &num, &data)) {
        static LONG bad_logs = 0;
        if (InterlockedIncrement(&bad_logs) <= 16) {
            ScdaLog("scda_bark_bad_farray self=%p src=%p data=%p num=%d", self, src, data, num);
        }
        ClearFArrayCountSafe(reinterpret_cast<UeFArrayLite*>(self));
        return self;
    }
    return g_orig_bark_farray_copy(self, edx, src);
}

void __fastcall Hook_BarkFillSounds(void* self, void* edx, void* bark_req, void* bark_event) {
    bool req_ok = false;
    ClampBarkSpeakersSafe(bark_req, bark_event, &req_ok);
    if (!req_ok) {
        static LONG bad_req_logs = 0;
        if (InterlockedIncrement(&bad_req_logs) <= 8) {
            ScdaLog("scda_bark_bad_req req=%p ev=%p", bark_req, bark_event);
        }
        return;
    }
    g_orig_bark_fill_sounds(self, edx, bark_req, bark_event);
}

bool SafeReadWStr(const wchar_t* p, char* out, size_t cap) {
    if (!out || cap == 0) {
        return false;
    }
    out[0] = '\0';
    if (reinterpret_cast<uintptr_t>(p) < 0x10000u || reinterpret_cast<uintptr_t>(p) >= 0x7FFF0000u) {
        return false;
    }
    __try {
        wchar_t tmp[128]{};
        size_t i = 0;
        for (; i + 1 < _countof(tmp); ++i) {
            const wchar_t ch = p[i];
            if (ch == L'\0') {
                break;
            }
            if (ch < 0x20u || ch > 0x7Eu) {
                return false;
            }
            tmp[i] = ch;
        }
        tmp[i] = L'\0';
        WcsToUtf8(tmp, out, cap);
        return i > 0;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        out[0] = '\0';
        return false;
    }
}

void __cdecl Hook_SafeLoadError(const wchar_t* fmt, ...) {
    if (g_exe_base == 0) {
        return;
    }
    wchar_t* err_buf = reinterpret_cast<wchar_t*>(g_exe_base + kRvaGErrorHist);
    auto get_var_args = reinterpret_cast<void(__cdecl*)(wchar_t*, int, const void*)>(g_exe_base + kRvaAppGetVarArgs);
    get_var_args(err_buf, 0x1000, &fmt);
    static LONG ue_err_logged = 0;
    if (InterlockedIncrement(&ue_err_logged) <= 64) {
        char u8[512]{};
        WcsToUtf8(err_buf, u8, sizeof(u8));
        if (err_buf[0] == L'<' && err_buf[1] == L'?') {
            va_list ap;
            va_start(ap, fmt);
            const wchar_t* a1 = va_arg(ap, const wchar_t*);
            const wchar_t* a2 = va_arg(ap, const wchar_t*);
            va_end(ap);
            char a1_u8[128]{}, a2_u8[128]{};
            SafeReadWStr(a1, a1_u8, sizeof(a1_u8));
            SafeReadWStr(a2, a2_u8, sizeof(a2_u8));
            ScdaLog("scda_ue_err %s | a1=%s | a2=%s", u8, a1_u8, a2_u8);
        } else {
            ScdaLog("scda_ue_err %s", u8);
        }
    }
}

void __stdcall Hook_DareLogError(int code, const char* msg) {
    static LONG dare_err_logged = 0;
    if (InterlockedIncrement(&dare_err_logged) <= 64) {
        ScdaLog("scda_dare_err code=%d msg=\"%s\"", code, msg ? msg : "");
    }
    if (g_orig_dare_log_error) {
        g_orig_dare_log_error(code, msg);
    }
}

static int __stdcall IsValidDareResourcePtr(const void* p) {
    const uintptr_t addr = reinterpret_cast<uintptr_t>(p);
    if (addr < 0x10000u || addr >= 0x7FFF0000u) {
        return 0;
    }
    return IsBadReadPtr(p, 16) ? 0 : 1;
}

void __declspec(naked) Hook_DarePlayResource() {
    __asm {
        push ecx
        push edx
        push dword ptr [esp+12]
        call IsValidDareResourcePtr
        pop edx
        pop ecx
        test eax, eax
        jz bad_res
        jmp dword ptr [g_orig_dare_play_resource]
    bad_res:
        or eax, 0FFFFFFFFh
        ret
    }
}

float __fastcall Hook_ZoneGetAmbientNoise(void* zone, void* edx) {
    const float db = g_orig_zone_get_ambient_noise(zone, edx);
    if (g_active_scda_map[0] != L'\0' && db <= 0.0f) {
        return 35.0f;  // ~6.7/23 HUD ticks (~30% ambient floor for SCDA zones)
    }
    return db;
}

bool SafeReadUObjNameA(void* obj, char* out, size_t cap) {
    if (!out || cap == 0 || g_exe_base == 0) {
        return false;
    }
    out[0] = '\0';
    if (reinterpret_cast<uintptr_t>(obj) < 0x10000u || reinterpret_cast<uintptr_t>(obj) >= 0x7FFF0000u) {
        return false;
    }
    __try {
        const int32_t fname_idx = *reinterpret_cast<const int32_t*>(static_cast<const uint8_t*>(obj) + 0x20u);
        auto* names_arr = reinterpret_cast<const UeFArrayLite*>(g_exe_base + kRvaFNameNames);
        if (!names_arr || !names_arr->data || fname_idx < 0 || fname_idx >= names_arr->count) {
            return false;
        }
        auto** entries = reinterpret_cast<uint8_t**>(names_arr->data);
        uint8_t* entry = entries[fname_idx];
        if (reinterpret_cast<uintptr_t>(entry) < 0x10000u || reinterpret_cast<uintptr_t>(entry) >= 0x7FFF0000u) {
            return false;
        }
        const char* ansi = reinterpret_cast<const char*>(entry + 0x0C);
        strncpy_s(out, cap, ansi, _TRUNCATE);
        return out[0] != '\0';
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        out[0] = '\0';
        return false;
    }
}

void* __fastcall Hook_InteractGetDescription(void* self, void* edx, void* out_fstr) {
    void* ret = g_orig_interact_get_desc(self, edx, out_fstr);
    if (g_active_scda_map[0] == L'\0' || !out_fstr || g_exe_base == 0) {
        return ret;
    }
    const auto* fs = reinterpret_cast<const UeFStringLite*>(out_fstr);
    if (fs->data && fs->count > 1 && !LocTextUnusable(fs->data)) {
        return ret;
    }
    const wchar_t* label = L"Interact";
    if (reinterpret_cast<uintptr_t>(self) >= 0x10000u && reinterpret_cast<uintptr_t>(self) < 0x7FFF0000u) {
        char cls_u8[96]{};
        void* cls = nullptr;
        __try {
            cls = *reinterpret_cast<void**>(static_cast<uint8_t*>(self) + 0x24u);
        } __except (EXCEPTION_EXECUTE_HANDLER) {
            cls = nullptr;
        }
        if (SafeReadUObjNameA(cls, cls_u8, sizeof(cls_u8))) {
            if (std::strstr(cls_u8, "CardReader") != nullptr) {
                label = L"Use Card Reader";
            } else if (std::strstr(cls_u8, "KeyCard") != nullptr) {
                label = L"Take Keycard";
            } else if (std::strstr(cls_u8, "CutWire") != nullptr) {
                label = L"Cut Wire";
            } else if (std::strstr(cls_u8, "SaveCheckPoint") != nullptr) {
                label = L"Save Checkpoint";
            } else if (std::strstr(cls_u8, "Radio") != nullptr || std::strstr(cls_u8, "SoundInteraction") != nullptr) {
                label = L"Use Radio";
            } else if (std::strstr(cls_u8, "LegGrab") != nullptr) {
                label = L"Grab Ledge";
            }
        }
    }
    auto assign_fstr = reinterpret_cast<FStrAssignFn>(g_exe_base + kRvaFStrAssign);
    assign_fstr(out_fstr, nullptr, label);
    return ret;
}

bool ShouldDumpActorClass(const char* cls_u8) {
    if (!cls_u8 || cls_u8[0] == '\0') {
        return false;
    }
    return std::strcmp(cls_u8, "EchelonLevelInfo") == 0 ||
           std::strcmp(cls_u8, "EExperienced") == 0 ||
           std::strcmp(cls_u8, "EAIController") == 0 ||
           std::strcmp(cls_u8, "EBaseAIController") == 0 ||
           std::strcmp(cls_u8, "EPlayerController") == 0 ||
           std::strcmp(cls_u8, "EPawn") == 0 ||
           std::strcmp(cls_u8, "ESwingingDoor") == 0 ||
           std::strcmp(cls_u8, "EKeyPad") == 0 ||
           std::strcmp(cls_u8, "ECardReader") == 0 ||
           std::strcmp(cls_u8, "ECardReaderInteraction") == 0 ||
           std::strcmp(cls_u8, "EKeyCard") == 0 ||
           std::strcmp(cls_u8, "ECutWireInteraction") == 0 ||
           std::strcmp(cls_u8, "ERadio") == 0 ||
           std::strcmp(cls_u8, "ESoundInteraction") == 0 ||
           std::strcmp(cls_u8, "ESaveCheckPointVolume") == 0 ||
           std::strcmp(cls_u8, "ELambert") == 0 ||
           std::strcmp(cls_u8, "EAIZone") == 0 ||
           std::strcmp(cls_u8, "ENavMesh") == 0 ||
           std::strstr(cls_u8, "Soldier") != nullptr ||
           std::strstr(cls_u8, "Guard") != nullptr ||
           std::strstr(cls_u8, "NPC") != nullptr ||
           std::strncmp(cls_u8, "p_x01_", 6) == 0 ||
           std::strncmp(cls_u8, "P_x01_", 6) == 0 ||
           std::strncmp(cls_u8, "p_01_", 5) == 0 ||
           std::strncmp(cls_u8, "P_01_", 5) == 0 ||
           std::strcmp(cls_u8, "EPattern") == 0;
}

void DumpActorsSafe() {
    uint8_t* engine = GetGameEnginePtr();
    if (reinterpret_cast<uintptr_t>(engine) < 0x10000u || reinterpret_cast<uintptr_t>(engine) >= 0x7FFF0000u) {
        ScdaLog("scda_dump_actors no_engine");
        return;
    }
    __try {
        auto* glevel = *reinterpret_cast<uint8_t**>(engine + 0x17Cu);
        if (reinterpret_cast<uintptr_t>(glevel) < 0x10000u || reinterpret_cast<uintptr_t>(glevel) >= 0x7FFF0000u) {
            ScdaLog("scda_dump_actors no_level");
            return;
        }
        auto** actors = *reinterpret_cast<uint8_t***>(glevel + 0x28u);
        const int32_t num = *reinterpret_cast<const int32_t*>(glevel + 0x2Cu);
        if (!actors || num <= 0 || num > 32768) {
            ScdaLog("scda_dump_actors bad_actors num=%d", num);
            return;
        }
        int matched = 0;
        int samples = 0;
        char sample_buf[5][192]{};
        for (int32_t i = 0; i < num; ++i) {
            uint8_t* a = actors[i];
            if (reinterpret_cast<uintptr_t>(a) < 0x10000u || reinterpret_cast<uintptr_t>(a) >= 0x7FFF0000u) {
                continue;
            }
            uint8_t* cls = *reinterpret_cast<uint8_t**>(a + 0x24u);
            if (reinterpret_cast<uintptr_t>(cls) < 0x10000u || reinterpret_cast<uintptr_t>(cls) >= 0x7FFF0000u) {
                continue;
            }
            char cls_u8[96]{}, nm_u8[96]{};
            SafeReadUObjNameA(cls, cls_u8, sizeof(cls_u8));
            SafeReadUObjNameA(a, nm_u8, sizeof(nm_u8));
            if (samples < 5) {
                std::snprintf(sample_buf[samples], sizeof(sample_buf[samples]), "cls=%s name=%s", cls_u8, nm_u8);
                ++samples;
            }
            if (!ShouldDumpActorClass(cls_u8)) {
                continue;
            }
            ++matched;
            char state_u8[96]{"<none>"};
            uint8_t* sf = *reinterpret_cast<uint8_t**>(a + 0x0Cu);
            if (reinterpret_cast<uintptr_t>(sf) >= 0x10000u && reinterpret_cast<uintptr_t>(sf) < 0x7FFF0000u) {
                void* snode = *reinterpret_cast<void**>(sf + 0x04u);
                if (reinterpret_cast<uintptr_t>(snode) >= 0x10000u && reinterpret_cast<uintptr_t>(snode) < 0x7FFF0000u) {
                    char tmp_state[96]{};
                    if (SafeReadUObjNameA(snode, tmp_state, sizeof(tmp_state))) {
                        strncpy_s(state_u8, tmp_state, _TRUNCATE);
                    }
                }
            }
            const auto* loc = reinterpret_cast<const float*>(a + 0xE8u);
            void* p518 = *reinterpret_cast<void**>(a + 0x518u);
            ScdaLog("scda_actor cls=%s name=%s state=%s loc=(%.0f,%.0f,%.0f) p518=%p",
                    cls_u8, nm_u8, state_u8,
                    static_cast<double>(loc[0]), static_cast<double>(loc[1]), static_cast<double>(loc[2]),
                    p518);
        }
        if (matched == 0) {
            for (int s = 0; s < samples; ++s) {
                ScdaLog("scda_actor_sample idx=%d %s", s, sample_buf[s]);
            }
        }
        ScdaLog("scda_dump_actors total=%d matched=%d", num, matched);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        ScdaLog("scda_dump_actors fault=0x%08lX", static_cast<unsigned long>(GetExceptionCode()));
    }
}

uint8_t* ResolveRvaOrScan(uintptr_t exe_base, uintptr_t rva, const uint8_t* exp, size_t exp_len) {
    auto* primary = reinterpret_cast<uint8_t*>(exe_base + rva);
    if (std::memcmp(primary, exp, exp_len) == 0) {
        return primary;
    }
    const auto* dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(exe_base);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) {
        return nullptr;
    }
    const auto* nt = reinterpret_cast<const IMAGE_NT_HEADERS32*>(exe_base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) {
        return nullptr;
    }
    const auto* sec = IMAGE_FIRST_SECTION(nt);
    uint8_t* unique_hit = nullptr;
    for (WORD i = 0; i < nt->FileHeader.NumberOfSections; ++i, ++sec) {
        if ((sec->Characteristics & IMAGE_SCN_MEM_EXECUTE) == 0 || sec->Misc.VirtualSize < exp_len) {
            continue;
        }
        auto* start = reinterpret_cast<uint8_t*>(exe_base + sec->VirtualAddress);
        const size_t limit = sec->Misc.VirtualSize - exp_len;
        for (size_t off = 0; off <= limit; ++off) {
            if (std::memcmp(start + off, exp, exp_len) == 0) {
                if (unique_hit != nullptr) {
                    return nullptr;
                }
                unique_hit = start + off;
            }
        }
    }
    return unique_hit;
}

bool InstallCheckedRvaHook(const char* name, uintptr_t rva, const uint8_t* exp, size_t exp_len, void* detour,
                           void** orig) {
    uint8_t* target = ResolveRvaOrScan(g_exe_base, rva, exp, exp_len);
    if (!target) {
        auto* raw = reinterpret_cast<const uint8_t*>(g_exe_base + rva);
        ScdaLog("scda_hook_%s_prologue_mismatch rva=0x%06lX got=%02X_%02X_%02X_%02X", name,
                static_cast<unsigned long>(rva), raw[0], raw[1], raw[2], raw[3]);
        return false;
    }
    const MH_STATUS c = MH_CreateHook(target, detour, orig);
    const MH_STATUS e = (c == MH_OK) ? MH_EnableHook(target) : c;
    if (e != MH_OK) {
        ScdaLog("scda_hook_%s_err (%s)", name, MH_StatusToString(e));
        return false;
    }
    return true;
}

bool InstallKernelHook(const char* name, void* detour, void** orig) {
    void* target = nullptr;
    const MH_STATUS c = MH_CreateHookApiEx(L"kernel32.dll", name, detour, orig, &target);
    const MH_STATUS e = (c == MH_OK && target != nullptr) ? MH_EnableHook(target) : c;
    if (e != MH_OK) {
        ScdaLog("scda_hook_%s_err (%s)", name, MH_StatusToString(e));
        return false;
    }
    return true;
}

}  // namespace

void CallDareLoadMaps(void* fn, int which) {
    __try {
        reinterpret_cast<void*(__cdecl*)(int)>(fn)(which);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        ScdaLog("scda_snd_reopen_fault which=%d", which);
    }
}

void ScdaReopenDareBanks() {
    if (g_exe_base == 0) {
        return;
    }
    static LONG busy = 0;
    if (InterlockedCompareExchange(&busy, 1, 0) != 0) {
        return;
    }
    auto* flag_sm = reinterpret_cast<volatile uint32_t*>(g_exe_base + kRvaDareFlagSm0);
    auto* flag_lm = reinterpret_cast<volatile uint32_t*>(g_exe_base + kRvaDareFlagLm0);
    auto* hdr_sm = reinterpret_cast<uint8_t*>(g_exe_base + kRvaDareHdrSm0);
    auto* hdr_lm = reinterpret_cast<uint8_t*>(g_exe_base + kRvaDareHdrLm0);
    if (*flag_sm == 0 && *flag_lm == 0) {
        InterlockedExchange(&busy, 0);
        return;
    }
    auto drop = [](uint8_t* hdr, volatile uint32_t* flag) {
        if (*flag == 0) {
            return;
        }
        *flag = 0;
        *reinterpret_cast<void**>(hdr + 4) = nullptr;
    };
    drop(hdr_sm, flag_sm);
    drop(hdr_lm, flag_lm);
    auto* load = reinterpret_cast<void*>(g_exe_base + kRvaDareLoadMaps);
    CallDareLoadMaps(load, 0);
    CallDareLoadMaps(load, 1);
    char map_u8[64]{};
    WcsToUtf8(g_active_scda_map, map_u8, sizeof(map_u8));
    ScdaLog("scda_snd_reopen map=%s sm=%lu lm=%lu", map_u8[0] ? map_u8 : "<none>",
            static_cast<unsigned long>(*flag_sm), static_cast<unsigned long>(*flag_lm));
    if (g_active_scda_map[0] != L'\0' && *flag_sm == 1 && *flag_lm == 1) {
        wcscpy_s(g_snd_reported_map, _countof(g_snd_reported_map), g_active_scda_map);
    } else if (g_active_scda_map[0] == L'\0') {
        g_snd_reported_map[0] = L'\0';
    }
    InterlockedExchange(&busy, 0);
}

void ScdaNotifyDareBanksIfReady() {
    if (g_exe_base == 0 || g_active_scda_map[0] == L'\0') {
        return;
    }
    if (_wcsicmp(g_snd_reported_map, g_active_scda_map) == 0) {
        return;
    }
    auto* flag_sm = reinterpret_cast<volatile uint32_t*>(g_exe_base + kRvaDareFlagSm0);
    auto* flag_lm = reinterpret_cast<volatile uint32_t*>(g_exe_base + kRvaDareFlagLm0);
    if (*flag_sm == 1 && *flag_lm == 1) {
        wcscpy_s(g_snd_reported_map, _countof(g_snd_reported_map), g_active_scda_map);
        char map_u8[64]{};
        WcsToUtf8(g_active_scda_map, map_u8, sizeof(map_u8));
        ScdaLog("scda_snd_reopen map=%s sm=1 lm=1", map_u8);
    }
}

void ScdaLogInternal(const char* fmt, va_list ap) {
    if (!g_log_fn) {
        return;
    }
    char buf[512]{};
    _vsnprintf_s(buf, sizeof(buf), _TRUNCATE, fmt, ap);
    g_log_fn(buf);
}

const wchar_t* GetActiveScdaMap() {
    return g_active_scda_map;
}

void* ScdaStaticLoadObject(void* cls, void* outer, const wchar_t* name, const wchar_t* filename, uint32_t flags,
                           void* sandbox) {
    if (!g_orig_static_load_object) {
        return nullptr;
    }
    return g_orig_static_load_object(cls, outer, name, filename, flags, sandbox);
}

bool ScdaReadUObjNameA(const void* obj, char* out, size_t cap) {
    return SafeReadUObjNameA(const_cast<void*>(obj), out, cap);
}

void InstallScdaHooks(uintptr_t exe_base, ScdaLogFn log_fn) {
    if (exe_base == 0) {
        return;
    }
    g_exe_base = exe_base;
    g_log_fn = log_fn;
    g_dying_skip = exe_base + kRvaDyingSkip;
    g_hash_next = exe_base + kRvaNullHashNext;
    g_hash_empty = exe_base + kRvaNullHashEmpty;

    static const uint8_t exp_getstr[6] = {0x55, 0x8B, 0xEC, 0x83, 0xE4, 0xF8};
    static const uint8_t exp_getstr_buf[10] = {0x64, 0xA1, 0x00, 0x00, 0x00, 0x00, 0x6A, 0xFF, 0x68, 0xB0};
    static const uint8_t exp_apploc[10] = {0x81, 0xEC, 0x04, 0x02, 0x00, 0x00, 0xA1, 0xD0, 0x36, 0x1D};
    static const uint8_t exp_slo[6] = {0x8B, 0x0D, 0xE8, 0x1F, 0x31, 0x11};
    static const uint8_t exp_open[6] = {0x8B, 0x44, 0x24, 0x04, 0x6A, 0x00};
    static const uint8_t exp_lookup[8] = {0x53, 0x8B, 0x5C, 0x24, 0x0C, 0x83, 0xFB, 0xFF};
    static const uint8_t exp_play[6] = {0x81, 0xEC, 0xA0, 0x00, 0x00, 0x00};
    static const uint8_t exp_blend[6] = {0x81, 0xEC, 0x88, 0x00, 0x00, 0x00};
    static const uint8_t exp_mesh[7] = {0x8B, 0x44, 0x24, 0x08, 0x56, 0x8B, 0xF1};
    static const uint8_t exp_dying[7] = {0x8B, 0x45, 0x6C, 0x33, 0xFF, 0x85, 0xC0};
    static const uint8_t exp_hash[5] = {0x74, 0x4F, 0x3B, 0x70, 0x08};

    int ok_count = 0;
    if (InstallCheckedRvaHook("ConfigGetString", kRvaConfigGetString, exp_getstr, sizeof(exp_getstr),
                              reinterpret_cast<void*>(&Hook_ConfigGetString),
                              reinterpret_cast<void**>(&g_orig_config_get_string))) {
        ++ok_count;
    }
    if (InstallCheckedRvaHook("ConfigGetStringBuf", kRvaConfigGetStringBuf, exp_getstr_buf, sizeof(exp_getstr_buf),
                              reinterpret_cast<void*>(&Hook_ConfigGetStringBuf),
                              reinterpret_cast<void**>(&g_orig_config_get_string_buf))) {
        ++ok_count;
    }
    if (InstallCheckedRvaHook("AppLocalize", kRvaAppLocalize, exp_apploc, sizeof(exp_apploc),
                              reinterpret_cast<void*>(&Hook_AppLocalize),
                              reinterpret_cast<void**>(&g_orig_app_localize))) {
        ++ok_count;
    }
    if (InstallCheckedRvaHook("StaticLoadObject", kRvaStaticLoadObject, exp_slo, sizeof(exp_slo),
                              reinterpret_cast<void*>(&Hook_StaticLoadObject),
                              reinterpret_cast<void**>(&g_orig_static_load_object))) {
        ++ok_count;
    }
    if (InstallCheckedRvaHook("OpenSndFile", kRvaOpenSndFile, exp_open, sizeof(exp_open),
                              reinterpret_cast<void*>(&Hook_OpenSndFile),
                              reinterpret_cast<void**>(&g_orig_open_snd_file))) {
        ++ok_count;
    }
    if (InstallKernelHook("CreateFileA", reinterpret_cast<void*>(&Hook_CreateFileA),
                          reinterpret_cast<void**>(&g_orig_create_file_a))) {
        ++ok_count;
    }
    if (InstallKernelHook("CreateFileW", reinterpret_cast<void*>(&Hook_CreateFileW),
                          reinterpret_cast<void**>(&g_orig_create_file_w))) {
        ++ok_count;
    }
    if (InstallCheckedRvaHook("AnimLookup", kRvaAnimLookup, exp_lookup, sizeof(exp_lookup),
                              reinterpret_cast<void*>(&Hook_AnimLookup), &g_orig_anim_lookup)) {
        ++ok_count;
    }
    if (InstallCheckedRvaHook("PlayAnimCore", kRvaPlayAnimCore, exp_play, sizeof(exp_play),
                              reinterpret_cast<void*>(&Hook_PlayAnimNull), &g_orig_play_anim)) {
        ++ok_count;
    }
    if (InstallCheckedRvaHook("AnimBlend", kRvaAnimBlend, exp_blend, sizeof(exp_blend),
                              reinterpret_cast<void*>(&Hook_BlendNull), &g_orig_anim_blend)) {
        ++ok_count;
    }
    if (InstallCheckedRvaHook("MeshUpdate", kRvaMeshUpdate, exp_mesh, sizeof(exp_mesh),
                              reinterpret_cast<void*>(&Hook_MeshUpdate), &g_orig_mesh_update)) {
        ++ok_count;
    }
    if (InstallCheckedRvaHook("DyingAnim", kRvaDyingAnim, exp_dying, sizeof(exp_dying),
                              reinterpret_cast<void*>(&Hook_DyingNull), &g_orig_dying_anim)) {
        ++ok_count;
    }
    if (InstallCheckedRvaHook("NullHashNode", kRvaNullHashNode, exp_hash, sizeof(exp_hash),
                              reinterpret_cast<void*>(&Hook_NullHashNode), nullptr)) {
        ++ok_count;
    }
    static const uint8_t exp_bone[7] = {0x83, 0xEC, 0x34, 0x53, 0x55, 0x8B, 0xE9};
    if (InstallCheckedRvaHook("BoneTrace", kRvaBoneTrace, exp_bone, sizeof(exp_bone),
                              reinterpret_cast<void*>(&Hook_BoneTrace), &g_orig_bone_trace)) {
        ++ok_count;
    }
    static const uint8_t exp_nav[7] = {0x81, 0xEC, 0xC0, 0x00, 0x00, 0x00, 0x53};
    if (InstallCheckedRvaHook("NavMeshFindPath", kRvaNavMeshFindPath, exp_nav, sizeof(exp_nav),
                              reinterpret_cast<void*>(&Hook_NavMeshFindPath), &g_orig_navmesh_find_path)) {
        ++ok_count;
    }
    static const uint8_t exp_nav_9710[7] = {0x81, 0xEC, 0xE0, 0x00, 0x00, 0x00, 0x53};
    if (InstallCheckedRvaHook("NavMesh9710", kRvaNavMesh9710, exp_nav_9710, sizeof(exp_nav_9710),
                              reinterpret_cast<void*>(&Hook_NavMesh9710), &g_orig_navmesh_9710)) {
        ++ok_count;
    }
    static const uint8_t exp_nav_8900[7] = {0x83, 0xEC, 0x08, 0x8B, 0x44, 0x24, 0x14};
    if (InstallCheckedRvaHook("NavMesh8900", kRvaNavMesh8900, exp_nav_8900, sizeof(exp_nav_8900),
                              reinterpret_cast<void*>(&Hook_NavMesh8900), &g_orig_navmesh_8900)) {
        ++ok_count;
    }
    static const uint8_t exp_nav_8a50[7] = {0x8B, 0x49, 0x50, 0x8B, 0x44, 0x24, 0x04};
    if (InstallCheckedRvaHook("NavMesh8A50", kRvaNavMesh8A50, exp_nav_8a50, sizeof(exp_nav_8a50),
                              reinterpret_cast<void*>(&Hook_NavMesh8A50), &g_orig_navmesh_8a50)) {
        ++ok_count;
    }
    static const uint8_t exp_nav_a160[7] = {0x56, 0x8B, 0xB1, 0xC0, 0x01, 0x00, 0x00};
    if (InstallCheckedRvaHook("NavMeshA160", kRvaNavMeshA160, exp_nav_a160, sizeof(exp_nav_a160),
                              reinterpret_cast<void*>(&Hook_NavMeshA160), &g_orig_navmesh_a160)) {
        ++ok_count;
    }
    static const uint8_t exp_nav_b510[8] = {0x51, 0x53, 0x55, 0x8B, 0xA9, 0xB4, 0x01, 0x00};
    if (InstallCheckedRvaHook("NavMeshB510", kRvaNavMeshB510, exp_nav_b510, sizeof(exp_nav_b510),
                              reinterpret_cast<void*>(&Hook_NavMeshB510), &g_orig_navmesh_b510)) {
        ++ok_count;
    }
    static const uint8_t exp_bark_copy[8] = {0x53, 0x8B, 0x5C, 0x24, 0x08, 0x56, 0x8B, 0xF1};
    if (InstallCheckedRvaHook("BarkFArrayCopy", kRvaBarkFArrayCopy, exp_bark_copy, sizeof(exp_bark_copy),
                              reinterpret_cast<void*>(&Hook_BarkFArrayCopy),
                              reinterpret_cast<void**>(&g_orig_bark_farray_copy))) {
        ++ok_count;
    }
    static const uint8_t exp_bark_fill[10] = {0x55, 0x8B, 0x6C, 0x24, 0x0C, 0x56, 0x8B, 0x74, 0x24, 0x0C};
    if (InstallCheckedRvaHook("BarkFillSounds", kRvaBarkFillSounds, exp_bark_fill, sizeof(exp_bark_fill),
                              reinterpret_cast<void*>(&Hook_BarkFillSounds),
                              reinterpret_cast<void**>(&g_orig_bark_fill_sounds))) {
        ++ok_count;
    }
    static const uint8_t exp_safe_err[10] = {0x8D, 0x44, 0x24, 0x04, 0x50, 0x68, 0x00, 0x10, 0x00, 0x00};
    if (InstallCheckedRvaHook("SafeLoadError", kRvaSafeLoadError, exp_safe_err, sizeof(exp_safe_err),
                              reinterpret_cast<void*>(&Hook_SafeLoadError), &g_orig_safe_load_error)) {
        ++ok_count;
    }
    static const uint8_t exp_dare_err[10] = {0x8B, 0x44, 0x24, 0x08, 0x8B, 0x4C, 0x24, 0x04, 0x50, 0x51};
    if (InstallCheckedRvaHook("DareLogError", kRvaDareLogError, exp_dare_err, sizeof(exp_dare_err),
                              reinterpret_cast<void*>(&Hook_DareLogError),
                              reinterpret_cast<void**>(&g_orig_dare_log_error))) {
        ++ok_count;
    }
    static const uint8_t exp_dare_play[12] = {0x55, 0x8B, 0xEC, 0x83, 0xE4, 0xF8, 0x81, 0xEC, 0x88, 0x00, 0x00, 0x00};
    if (InstallCheckedRvaHook("DarePlayResource", kRvaDarePlayResource, exp_dare_play, sizeof(exp_dare_play),
                              reinterpret_cast<void*>(&Hook_DarePlayResource), &g_orig_dare_play_resource)) {
        ++ok_count;
    }
    static const uint8_t exp_zone_amb[12] = {0x56, 0x8B, 0xF1, 0x8B, 0x46, 0x7C, 0x8B, 0x48, 0x38, 0x8B, 0x49, 0x48};
    if (InstallCheckedRvaHook("ZoneGetAmbientNoise", kRvaZoneGetAmbientNoise, exp_zone_amb, sizeof(exp_zone_amb),
                              reinterpret_cast<void*>(&Hook_ZoneGetAmbientNoise),
                              reinterpret_cast<void**>(&g_orig_zone_get_ambient_noise))) {
        ++ok_count;
    }
    static const uint8_t exp_interact_desc[12] = {0x83, 0xEC, 0x0C, 0x53, 0x56, 0x57, 0x33, 0xFF, 0x57, 0x8D, 0x44, 0x24};
    if (InstallCheckedRvaHook("InteractGetDesc", kRvaInteractGetDesc, exp_interact_desc, sizeof(exp_interact_desc),
                              reinterpret_cast<void*>(&Hook_InteractGetDescription),
                              reinterpret_cast<void**>(&g_orig_interact_get_desc))) {
        ++ok_count;
    }

    const int gp_ok = InstallScdaGameplayHooks(exe_base);
    AddVectoredExceptionHandler(1, &ScdaVehHealPatternTable);
    ScdaLog("scda_hooks_ready count=%d/27 gameplay=%d", ok_count, gp_ok);
    if (IsTestMode()) {
        static LONG s_test_init = 0;
        if (InterlockedCompareExchange(&s_test_init, 1, 0) == 0) {
            SetUnhandledExceptionFilter([](EXCEPTION_POINTERS* ep) -> LONG {
                if (ep && ep->ExceptionRecord) {
                    const DWORD code = ep->ExceptionRecord->ExceptionCode;
                    const uintptr_t eip = reinterpret_cast<uintptr_t>(ep->ExceptionRecord->ExceptionAddress);
                    const uintptr_t rva = (eip >= g_exe_base && eip < g_exe_base + 0x02000000u)
                                              ? (eip - g_exe_base)
                                              : 0;
                    char extra[160]{};
                    std::snprintf(extra, sizeof(extra), "\"code\":\"0x%08lX\",\"eip\":\"0x%08lX\",\"rva\":\"0x%08lX\"",
                                  static_cast<unsigned long>(code), static_cast<unsigned long>(eip),
                                  static_cast<unsigned long>(rva));
                    EmitTestJsonl("veh_fault", extra);
                }
                TerminateProcess(GetCurrentProcess(), 0xDEAD0001u);
                return EXCEPTION_EXECUTE_HANDLER;
            });
            HANDLE th = CreateThread(nullptr, 0, [](LPVOID) -> DWORD {
                wchar_t pipe_name[128]{};
                DWORD pn = GetEnvironmentVariableW(L"SCCT_TEST_PIPE", pipe_name, _countof(pipe_name));
                if (pn == 0 || pn >= _countof(pipe_name)) {
                    _snwprintf_s(pipe_name, _countof(pipe_name), _TRUNCATE, L"\\\\.\\pipe\\scct_test_cmd_%lu",
                                 GetCurrentProcessId());
                }
                for (;;) {
                    HANDLE hp = CreateNamedPipeW(pipe_name, PIPE_ACCESS_DUPLEX,
                                                 PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT, 4, 4096, 4096, 0,
                                                 nullptr);
                    if (hp == INVALID_HANDLE_VALUE) {
                        Sleep(200);
                        continue;
                    }
                    if (ConnectNamedPipe(hp, nullptr) || GetLastError() == ERROR_PIPE_CONNECTED) {
                        char buf[1024]{};
                        DWORD got = 0;
                        while (ReadFile(hp, buf, sizeof(buf) - 1, &got, nullptr) && got > 0) {
                            buf[got] = '\0';
                            char* ctx = nullptr;
                            for (char* line = strtok_s(buf, "\r\n", &ctx); line != nullptr;
                                 line = strtok_s(nullptr, "\r\n", &ctx)) {
                                if (std::strcmp(line, "QUERY_STATE") == 0) {
                                    char map_u8[64]{};
                                    WcsToUtf8(g_active_scda_map, map_u8, sizeof(map_u8));
                                    char extra[128]{};
                                    std::snprintf(extra, sizeof(extra), "\"map\":\"%s\"", map_u8);
                                    EmitTestJsonl("state", extra);
                                } else if (std::strncmp(line, "KEY_TAP ", 8) == 0) {
                                    unsigned dik = 0, ms = 50;
                                    if (std::sscanf(line + 8, "%u %u", &dik, &ms) >= 1 && dik < 256) {
                                        // g_vk_state feeds GetKeyState/DI8 hooks; PostMessage feeds WndProc menus.
                                        InterlockedExchange8(reinterpret_cast<volatile CHAR*>(&g_vk_state[dik]), 0x80);
                                        ScdaPostVirtualKey(dik, true);
                                        Sleep(ms > 500 ? 500 : ms);
                                        InterlockedExchange8(reinterpret_cast<volatile CHAR*>(&g_vk_state[dik]), 0);
                                        ScdaPostVirtualKey(dik, false);
                                        char extra[32]{};
                                        std::snprintf(extra, sizeof(extra), "\"dik\":%u", dik);
                                        EmitTestJsonl("key_tap", extra);
                                    }
                                } else if (std::strncmp(line, "MOUSE_CLICK ", 12) == 0) {
                                    int mx = 0, my = 0;
                                    if (std::sscanf(line + 12, "%d %d", &mx, &my) >= 2) {
                                        INPUT inputs[3]{};
                                        // Move
                                        inputs[0].type = INPUT_MOUSE;
                                        inputs[0].mi.dx = static_cast<LONG>((static_cast<long>(mx) * 65535L) /
                                            static_cast<long>(GetSystemMetrics(SM_CXSCREEN)));
                                        inputs[0].mi.dy = static_cast<LONG>((static_cast<long>(my) * 65535L) /
                                            static_cast<long>(GetSystemMetrics(SM_CYSCREEN)));
                                        inputs[0].mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE;
                                        // Left down
                                        inputs[1].type = INPUT_MOUSE;
                                        inputs[1].mi.dwFlags = MOUSEEVENTF_LEFTDOWN;
                                        // Left up
                                        inputs[2].type = INPUT_MOUSE;
                                        inputs[2].mi.dwFlags = MOUSEEVENTF_LEFTUP;
                                        SendInput(3, inputs, sizeof(INPUT));
                                    }
                                } else if (std::strncmp(line, "TELEPORT ", 9) == 0) {
                                    float tx = 0.0f, ty = 0.0f, tz = 0.0f;
                                    if (std::sscanf(line + 9, "%f %f %f", &tx, &ty, &tz) >= 3) {
                                        uint8_t* pawn = nullptr;
                                        // Path A: use GetLocalEpc() (set by gameplay tick when near co-op volumes,
                                        // or discovered via Hook_GameEngineTick actor scan).
                                        uint8_t* epc = GetLocalEpc();
                                        if (reinterpret_cast<uintptr_t>(epc) >= 0x10000u &&
                                            reinterpret_cast<uintptr_t>(epc) < 0x7FFF0000u) {
                                            pawn = *reinterpret_cast<uint8_t**>(epc + 0x4A0);
                                        }
                                        // Path B: walk GetGameEnginePtr() (or net_mgr -> engine) -> client -> vps -> vp0.
                                        if (!(reinterpret_cast<uintptr_t>(pawn) >= 0x10000u &&
                                              reinterpret_cast<uintptr_t>(pawn) < 0x7FFF0000u)) {
                                            uint8_t* engine = GetGameEnginePtr();
                                            if (!(reinterpret_cast<uintptr_t>(engine) >= 0x10000u &&
                                                  reinterpret_cast<uintptr_t>(engine) < 0x7FFF0000u)) {
                                                uint8_t* net_mgr = *reinterpret_cast<uint8_t**>(0x111F5554);
                                                if (reinterpret_cast<uintptr_t>(net_mgr) >= 0x10000u &&
                                                    reinterpret_cast<uintptr_t>(net_mgr) < 0x7FFF0000u) {
                                                    engine = *reinterpret_cast<uint8_t**>(net_mgr + 0x44);
                                                }
                                            }
                                            if (reinterpret_cast<uintptr_t>(engine) >= 0x10000u &&
                                                reinterpret_cast<uintptr_t>(engine) < 0x7FFF0000u) {
                                                uint8_t* client = *reinterpret_cast<uint8_t**>(engine + 0x44);
                                                if (reinterpret_cast<uintptr_t>(client) >= 0x10000u &&
                                                    reinterpret_cast<uintptr_t>(client) < 0x7FFF0000u) {
                                                    const int32_t vp_count = *reinterpret_cast<const int32_t*>(client + 0x30);
                                                    uint8_t** vps = *reinterpret_cast<uint8_t***>(client + 0x2C);
                                                    if (vp_count > 0 &&
                                                        reinterpret_cast<uintptr_t>(vps) >= 0x10000u &&
                                                        reinterpret_cast<uintptr_t>(vps) < 0x7FFF0000u) {
                                                        uint8_t* vp0 = vps[0];
                                                        if (reinterpret_cast<uintptr_t>(vp0) >= 0x10000u &&
                                                            reinterpret_cast<uintptr_t>(vp0) < 0x7FFF0000u) {
                                                            uint8_t* player_mgr = *reinterpret_cast<uint8_t**>(vp0 + 0x64);
                                                            if (reinterpret_cast<uintptr_t>(player_mgr) >= 0x10000u &&
                                                                reinterpret_cast<uintptr_t>(player_mgr) < 0x7FFF0000u) {
                                                                using GetLocalControllerFn = uint8_t*(__thiscall*)(void*);
                                                                uint8_t* controller = reinterpret_cast<GetLocalControllerFn>(0x10A45AF0)(player_mgr);
                                                                if (reinterpret_cast<uintptr_t>(controller) >= 0x10000u &&
                                                                    reinterpret_cast<uintptr_t>(controller) < 0x7FFF0000u) {
                                                                    pawn = *reinterpret_cast<uint8_t**>(controller + 0x2B4);
                                                                }
                                                            }
                                                            if (!(reinterpret_cast<uintptr_t>(pawn) >= 0x10000u &&
                                                                  reinterpret_cast<uintptr_t>(pawn) < 0x7FFF0000u)) {
                                                                void* glevel = *reinterpret_cast<void**>(engine + 0x17C);
                                                                uint8_t* epc2 = *reinterpret_cast<uint8_t**>(vp0 + 0x30);
                                                                if (reinterpret_cast<uintptr_t>(epc2) >= 0x10000u &&
                                                                    reinterpret_cast<uintptr_t>(epc2) < 0x7FFF0000u &&
                                                                    *reinterpret_cast<void**>(epc2 + 0x7C) == glevel) {
                                                                    pawn = *reinterpret_cast<uint8_t**>(epc2 + 0x4A0);
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                        if (reinterpret_cast<uintptr_t>(pawn) >= 0x10000u &&
                                            reinterpret_cast<uintptr_t>(pawn) < 0x7FFF0000u) {
                                            *reinterpret_cast<float*>(pawn + 0xE8) = tx;
                                            *reinterpret_cast<float*>(pawn + 0xEC) = ty;
                                            *reinterpret_cast<float*>(pawn + 0xF0) = tz;
                                            // Zero velocity.
                                            *reinterpret_cast<int32_t*>(pawn + 0xF4) = 0;
                                            *reinterpret_cast<int32_t*>(pawn + 0xF8) = 0;
                                            *reinterpret_cast<int32_t*>(pawn + 0xFC) = 0;
                                            char extra[128]{};
                                            std::snprintf(extra, sizeof(extra),
                                                "\"x\":%.1f,\"y\":%.1f,\"z\":%.1f",
                                                static_cast<double>(tx),
                                                static_cast<double>(ty),
                                                static_cast<double>(tz));
                                            EmitTestJsonl("teleport", extra);
                                        }
                                    }
                                } else if (std::strncmp(line, "VOICE_TONE ", 11) == 0) {
                                    int hz = 0, ms = 0;
                                    if (std::sscanf(line + 11, "%d %d", &hz, &ms) >= 2) {
                                        VoiceAudioInjectTone(hz, ms);
                                        char extra[64]{};
                                        std::snprintf(extra, sizeof(extra), "\"hz\":%d,\"ms\":%d", hz, ms);
                                        EmitTestJsonl("voice_tone", extra);
                                    }
                                } else if (std::strcmp(line, "VOICE_MUTE") == 0) {
                                    VoiceAudioSetMuted(true);
                                    EmitTestJsonl("voice_mute", nullptr);
                                } else if (std::strncmp(line, "CAPTURE_FRAME ", 14) == 0) {
                                    MultiByteToWideChar(CP_UTF8, 0, line + 14, -1, g_test_capture_path, MAX_PATH);
                                    InterlockedExchange(&g_test_capture_pending, 1);
                                } else if (std::strcmp(line, "DUMP_ACTORS") == 0) {
                                    DumpActorsSafe();
                                }
                            }
                        }
                    }
                    DisconnectNamedPipe(hp);
                    CloseHandle(hp);
                }
                return 0;
            }, nullptr, 0, nullptr);
            if (th) CloseHandle(th);
        }
        const int ws_present = GetModuleHandleW(L"SplinterCellChaosTheory.WidescreenFix.asi") != nullptr ? 1 : 0;
        char extra[128]{};
        std::snprintf(extra, sizeof(extra), "\"scda_hooks\":%d,\"gameplay_hooks\":%d,\"widescreen_asi\":%s",
                      ok_count, gp_ok, ws_present ? "true" : "false");
        EmitTestJsonl("hooks_ready", extra);
    }
}

bool IsMissionMapLoaded() {
    return InterlockedCompareExchange(&g_mission_loaded, 0, 0) != 0;
}

void ScdaEmitTestJsonl(const char* event_name, const char* extra_fields) {
    EmitTestJsonl(event_name, extra_fields);
}

static int ScdaDikToVk(unsigned dik) {
    switch (dik) {
        case 1: return VK_ESCAPE;
        case 28: return VK_RETURN;
        case 57: return VK_SPACE;
        case 156: return VK_RETURN;
        case 199: return VK_HOME;
        case 200: return VK_UP;
        case 201: return VK_PRIOR;
        case 203: return VK_LEFT;
        case 205: return VK_RIGHT;
        case 207: return VK_END;
        case 208: return VK_DOWN;
        case 209: return VK_NEXT;
        case 210: return VK_INSERT;
        case 211: return VK_DELETE;
        default: break;
    }
    if (dik > 0 && dik < 0x80) {
        return static_cast<int>(MapVirtualKeyW(dik, MAPVK_VSC_TO_VK));
    }
    if (dik >= 0x80 && dik < 256) {
        return static_cast<int>(MapVirtualKeyW(0xE000u | (dik & 0x7Fu), MAPVK_VSC_TO_VK));
    }
    return 0;
}

static void ScdaPostVirtualKey(unsigned dik, bool down) {
    HWND hwnd = reinterpret_cast<HWND>(static_cast<uintptr_t>(
        InterlockedCompareExchange(reinterpret_cast<volatile LONG*>(&g_game_hwnd_raw), 0, 0)));
    const int vk = ScdaDikToVk(dik);
    if (!hwnd || !IsWindow(hwnd) || vk == 0) {
        return;
    }
    const LPARAM ext = (dik >= 0x80) ? (1L << 24) : 0L;
    const LPARAM sc = static_cast<LPARAM>(dik & 0x7Fu) << 16;
    if (down) {
        PostMessageW(hwnd, WM_KEYDOWN, static_cast<WPARAM>(vk), 1L | sc | ext);
    } else {
        PostMessageW(hwnd, WM_KEYUP, static_cast<WPARAM>(vk), 1L | sc | ext | (1L << 30) | (1L << 31));
    }
}

void ScdaSetGameHwnd(void* hwnd) {
    InterlockedExchange(reinterpret_cast<volatile LONG*>(&g_game_hwnd_raw),
                        static_cast<LONG>(reinterpret_cast<uintptr_t>(hwnd)));
}

bool ScdaConsumeCapturePath(wchar_t* out_path, size_t max_chars) {
    if (!out_path || max_chars == 0) return false;
    if (InterlockedCompareExchange(&g_test_capture_pending, 0, 1) == 1) {
        wcsncpy_s(out_path, max_chars, g_test_capture_path, _TRUNCATE);
        return out_path[0] != L'\0';
    }
    return false;
}
