#pragma once

#include <cstddef>
#include <cstdint>

using ScdaLogFn = void (*)(const char* msg);

// Install runtime compatibility hooks for zero-retail-mod SCDA ported maps
// (loose MapRotation.ini/.int lookup, scda_*_pat redirect, SCDA_* audio bank
// redirect, null-anim/null-hash safety guards, and SCDA gameplay hooks).
// Safe no-op when SCDA files are not present on disk.
void InstallScdaHooks(uintptr_t exe_base, ScdaLogFn log_fn);

// Returns the currently loaded SCDA map name (e.g. L"scda_ice_a") or L"" when
// running stock Chaos Theory maps.
const wchar_t* GetActiveScdaMap();

// Dare caches MAPS.SM0 / MAPS.LM0 at audio init, before any scda_* map is
// active, and never opens them again. Drop that cache and load again so
// OpenSndFile can select SCDA_MAPS while a ported map is current.
void ScdaReopenDareBanks();

// On cold SCCT_TEST_MAP boots, DareAudio initializes MAPS.* after OnScdaMapLoaded.
// Emits scda_snd_reopen once per SCDA map once both SM0 and LM0 flags are active.
void ScdaNotifyDareBanksIfReady();

// Shared helpers for scda_gameplay.cpp
void ScdaLogMsg(const char* fmt, ...);
void* ScdaStaticLoadObject(void* cls, void* outer, const wchar_t* name, const wchar_t* filename, uint32_t flags,
                           void* sandbox);
bool ScdaReadUObjNameA(const void* obj, char* out, size_t cap);

// Test-mode helpers (no-op unless SCCT_TEST_MODE=1)
bool IsMissionMapLoaded();
void ScdaEmitTestJsonl(const char* event_name, const char* extra_fields);
void ScdaSetGameHwnd(void* hwnd);
bool ScdaConsumeCapturePath(wchar_t* out_path, size_t max_chars);
