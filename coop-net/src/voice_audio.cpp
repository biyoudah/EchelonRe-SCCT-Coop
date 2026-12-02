#include "voice_audio.h"

#include <winsock2.h>
#include <ws2tcpip.h>

#define MINIAUDIO_IMPLEMENTATION
#define MA_NO_ENCODING
#define MA_NO_DECODING
#define MA_NO_GENERATION
#include "miniaudio.h"

#include "opus.h"
#include "rnnoise.h"

#include <windows.h>

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <cstring>
#include <vector>

namespace {

constexpr int kSampleRate = 48000;
constexpr int kRnnFrame = 480;     // 10 ms @ 48 kHz
constexpr int kOpusFrame = 960;    // 20 ms @ 48 kHz (2x RNNoise frames)
constexpr int kOpusBitrate = 24000;
constexpr int kMaxOpusBytes = 256;
constexpr int kCaptureRingCap = kOpusFrame * 8;
constexpr int kJitterSlots = 6;    // 120 ms max, 2-3 frames (40-60 ms) prebuffer

struct JitterSlot {
    bool valid = false;
    uint16_t seq = 0;
    int len = 0;
    uint8_t data[kMaxOpusBytes]{};
};

CRITICAL_SECTION g_va_lock{};
bool g_va_lock_init = false;

ma_context g_ma_ctx{};
bool g_ma_ctx_init = false;
ma_device g_ma_dev{};
bool g_ma_dev_init = false;

DenoiseState* g_rnn = nullptr;
OpusEncoder* g_enc = nullptr;
OpusDecoder* g_dec = nullptr;
volatile long* g_peak_ptr = nullptr;

float g_cap_ring[kCaptureRingCap]{};
int g_cap_read = 0;
int g_cap_write = 0;
int g_cap_count = 0;

JitterSlot g_jitter[kJitterSlots]{};
uint16_t g_next_play_seq = 0;
bool g_jitter_primed = false;

float g_play_ring[kCaptureRingCap]{};
int g_play_read = 0;
int g_play_write = 0;
int g_play_count = 0;
ma_device g_play_dev{};
bool g_play_dev_init = false;

int g_tone_hz = 0;
int g_tone_left = 0;
double g_tone_phase = 0.0;
bool g_bypass_rnn = false;
volatile long g_send_muted = 0;
volatile long g_mute_announce = 0;
volatile long g_tone_thread_started = 0;
volatile long g_transport_started = 0;
volatile long g_transport_run = 0;

void PushCaptureSampleLocked(float sample) {
    if (g_cap_count >= kCaptureRingCap) {
        g_cap_read = (g_cap_read + 1) % kCaptureRingCap;
        --g_cap_count;
    }
    g_cap_ring[g_cap_write] = sample;
    g_cap_write = (g_cap_write + 1) % kCaptureRingCap;
    ++g_cap_count;
}

void PushPlaySampleLocked(float sample) {
    if (g_play_count >= kCaptureRingCap) {
        g_play_read = (g_play_read + 1) % kCaptureRingCap;
        --g_play_count;
    }
    g_play_ring[g_play_write] = sample;
    g_play_write = (g_play_write + 1) % kCaptureRingCap;
    ++g_play_count;
}

void ClearRemotePlaybackLocked() {
    g_play_read = 0;
    g_play_write = 0;
    g_play_count = 0;
    g_jitter_primed = false;
    g_next_play_seq = 0;
    for (auto& slot : g_jitter) {
        slot.valid = false;
    }
}

void EnsureLock() {
    if (!g_va_lock_init) {
        InitializeCriticalSection(&g_va_lock);
        g_va_lock_init = true;
    }
}

void EnsureCodecsLocked() {
    if (!g_rnn) {
        g_rnn = rnnoise_create(nullptr);
    }
    if (!g_enc) {
        int err = 0;
        g_enc = opus_encoder_create(kSampleRate, 1, OPUS_APPLICATION_VOIP, &err);
        if (g_enc && err == OPUS_OK) {
            opus_encoder_ctl(g_enc, OPUS_SET_BITRATE(kOpusBitrate));
            opus_encoder_ctl(g_enc, OPUS_SET_DTX(1));
            opus_encoder_ctl(g_enc, OPUS_SET_INBAND_FEC(1));
            opus_encoder_ctl(g_enc, OPUS_SET_SIGNAL(OPUS_SIGNAL_VOICE));
        }
    }
    if (!g_dec) {
        int err = 0;
        g_dec = opus_decoder_create(kSampleRate, 1, &err);
    }
}

void MaCaptureCallback(ma_device*, void*, const void* input, ma_uint32 frame_count) {
    if (!input || frame_count == 0) {
        return;
    }
    const auto* f = static_cast<const float*>(input);
    float peak = 0.0f;
    for (ma_uint32 i = 0; i < frame_count; ++i) {
        const float a = std::fabs(f[i]);
        if (a > peak) {
            peak = a;
        }
    }
    int scaled = static_cast<int>(peak * 200.0f);
    if (scaled > 100) {
        scaled = 100;
    }
    if (g_peak_ptr) {
        InterlockedExchange(g_peak_ptr, scaled);
    }

    EnterCriticalSection(&g_va_lock);
    if (g_tone_left > 0) {
        LeaveCriticalSection(&g_va_lock);
        return;
    }
    for (ma_uint32 i = 0; i < frame_count; ++i) {
        if (g_cap_count >= kCaptureRingCap) {
            g_cap_read = (g_cap_read + 1) % kCaptureRingCap;
            --g_cap_count;
        }
        g_cap_ring[g_cap_write] = f[i];
        g_cap_write = (g_cap_write + 1) % kCaptureRingCap;
        ++g_cap_count;
    }
    LeaveCriticalSection(&g_va_lock);
}

}  // namespace

bool VoiceAudioStartCapture(int device_id, volatile long* out_peak_0_to_100) {
    EnsureLock();
    EnterCriticalSection(&g_va_lock);
    if (g_ma_dev_init) {
        g_peak_ptr = out_peak_0_to_100;
        LeaveCriticalSection(&g_va_lock);
        return true;
    }
    EnsureCodecsLocked();
    g_peak_ptr = out_peak_0_to_100;
    g_cap_read = 0;
    g_cap_write = 0;
    g_cap_count = 0;

    if (!g_ma_ctx_init) {
        if (ma_context_init(nullptr, 0, nullptr, &g_ma_ctx) != MA_SUCCESS) {
            LeaveCriticalSection(&g_va_lock);
            return false;
        }
        g_ma_ctx_init = true;
    }

    ma_device_info* cap_infos = nullptr;
    ma_uint32 cap_count = 0;
    ma_context_get_devices(&g_ma_ctx, nullptr, nullptr, &cap_infos, &cap_count);
    if (cap_count == 0) {
        LeaveCriticalSection(&g_va_lock);
        return false;
    }

    ma_device_config cfg = ma_device_config_init(ma_device_type_capture);
    cfg.capture.format = ma_format_f32;
    cfg.capture.channels = 1;
    cfg.sampleRate = kSampleRate;
    cfg.periodSizeInFrames = kRnnFrame;
    cfg.dataCallback = MaCaptureCallback;
    if (device_id >= 0 && static_cast<ma_uint32>(device_id) < cap_count && cap_infos) {
        cfg.capture.pDeviceID = &cap_infos[device_id].id;
    }

    if (ma_device_init(&g_ma_ctx, &cfg, &g_ma_dev) != MA_SUCCESS) {
        LeaveCriticalSection(&g_va_lock);
        return false;
    }
    if (ma_device_start(&g_ma_dev) != MA_SUCCESS) {
        ma_device_uninit(&g_ma_dev);
        LeaveCriticalSection(&g_va_lock);
        return false;
    }
    g_ma_dev_init = true;
    LeaveCriticalSection(&g_va_lock);
    return true;
}

void VoiceAudioStopCapture() {
    EnsureLock();
    EnterCriticalSection(&g_va_lock);
    if (g_ma_dev_init) {
        ma_device_uninit(&g_ma_dev);
        g_ma_dev_init = false;
    }
    if (g_peak_ptr) {
        InterlockedExchange(g_peak_ptr, 0);
    }
    g_cap_read = 0;
    g_cap_write = 0;
    g_cap_count = 0;
    LeaveCriticalSection(&g_va_lock);
}

int VoiceAudioGetCaptureDeviceCount() {
    EnsureLock();
    EnterCriticalSection(&g_va_lock);
    if (!g_ma_ctx_init) {
        if (ma_context_init(nullptr, 0, nullptr, &g_ma_ctx) != MA_SUCCESS) {
            LeaveCriticalSection(&g_va_lock);
            return 0;
        }
        g_ma_ctx_init = true;
    }
    ma_device_info* cap_infos = nullptr;
    ma_uint32 cap_count = 0;
    ma_context_get_devices(&g_ma_ctx, nullptr, nullptr, &cap_infos, &cap_count);
    LeaveCriticalSection(&g_va_lock);
    return static_cast<int>(cap_count);
}

bool VoiceAudioGetCaptureDeviceName(int index, wchar_t* out_name, int out_cap) {
    if (!out_name || out_cap <= 0 || index < 0) {
        return false;
    }
    out_name[0] = L'\0';
    EnsureLock();
    EnterCriticalSection(&g_va_lock);
    if (!g_ma_ctx_init) {
        if (ma_context_init(nullptr, 0, nullptr, &g_ma_ctx) != MA_SUCCESS) {
            LeaveCriticalSection(&g_va_lock);
            return false;
        }
        g_ma_ctx_init = true;
    }
    ma_device_info* cap_infos = nullptr;
    ma_uint32 cap_count = 0;
    ma_context_get_devices(&g_ma_ctx, nullptr, nullptr, &cap_infos, &cap_count);
    bool ok = false;
    if (static_cast<ma_uint32>(index) < cap_count && cap_infos) {
        ok = MultiByteToWideChar(CP_UTF8, 0, cap_infos[index].name, -1, out_name, out_cap) > 0;
    }
    LeaveCriticalSection(&g_va_lock);
    return ok;
}

int VoiceAudioPopEncodedOpus(uint8_t* out_opus, int max_out) {
    if (!out_opus || max_out <= 0) {
        return -1;
    }
    EnsureLock();
    EnterCriticalSection(&g_va_lock);
    EnsureCodecsLocked();
    if (!g_enc || g_cap_count < kOpusFrame) {
        LeaveCriticalSection(&g_va_lock);
        return 0;
    }
    float pcm[kOpusFrame]{};
    for (int i = 0; i < kOpusFrame; ++i) {
        pcm[i] = g_cap_ring[g_cap_read];
        g_cap_read = (g_cap_read + 1) % kCaptureRingCap;
        --g_cap_count;
    }

    if (g_rnn && !g_bypass_rnn) {
        for (int half = 0; half < 2; ++half) {
            float rnn_buf[kRnnFrame]{};
            for (int i = 0; i < kRnnFrame; ++i) {
                rnn_buf[i] = pcm[half * kRnnFrame + i] * 32767.0f;
            }
            rnnoise_process_frame(g_rnn, rnn_buf, rnn_buf);
            for (int i = 0; i < kRnnFrame; ++i) {
                pcm[half * kRnnFrame + i] = std::max(-1.0f, std::min(1.0f, rnn_buf[i] / 32767.0f));
            }
        }
    }

    if (g_tone_left <= 0 && g_cap_count == 0) {
        g_bypass_rnn = false;
    }
    const int nbytes = opus_encode_float(g_enc, pcm, kOpusFrame, out_opus, max_out);
    LeaveCriticalSection(&g_va_lock);
    return nbytes;
}

bool VoiceAudioPushRemoteOpus(uint16_t seq, const uint8_t* opus_data, int opus_len) {
    if (!opus_data || opus_len <= 0 || opus_len > kMaxOpusBytes) {
        return false;
    }
    EnsureLock();
    EnterCriticalSection(&g_va_lock);
    if (!g_jitter_primed) {
        g_next_play_seq = seq;
    }
    JitterSlot& slot = g_jitter[seq % kJitterSlots];
    slot.valid = true;
    slot.seq = seq;
    slot.len = opus_len;
    std::memcpy(slot.data, opus_data, static_cast<size_t>(opus_len));

    int buffered = 0;
    for (const auto& s : g_jitter) {
        if (s.valid) {
            ++buffered;
        }
    }
    if (!g_jitter_primed && buffered >= 2) {
        g_jitter_primed = true;  // 40 ms pre-buffer target (2 x 20 ms frames)
    }
    LeaveCriticalSection(&g_va_lock);
    return true;
}

int VoiceAudioPopPlaybackPcm(int16_t* out_pcm_960, int max_samples) {
    if (!out_pcm_960 || max_samples < kOpusFrame) {
        return 0;
    }
    EnsureLock();
    EnterCriticalSection(&g_va_lock);
    EnsureCodecsLocked();
    if (!g_dec || !g_jitter_primed) {
        LeaveCriticalSection(&g_va_lock);
        return 0;
    }
    JitterSlot& slot = g_jitter[g_next_play_seq % kJitterSlots];
    int decoded = 0;
    if (slot.valid && slot.seq == g_next_play_seq) {
        decoded = opus_decode(g_dec, slot.data, slot.len, out_pcm_960, kOpusFrame, 0);
        slot.valid = false;
    } else {
        // PLC (packet loss concealment) for missing frame
        decoded = opus_decode(g_dec, nullptr, 0, out_pcm_960, kOpusFrame, 0);
    }
    ++g_next_play_seq;
    LeaveCriticalSection(&g_va_lock);
    return decoded > 0 ? decoded : 0;
}

namespace {

constexpr uint32_t kVoiceMagic = 0x53435456u;
constexpr uint16_t kVoicePortHost = 27921;
constexpr uint16_t kVoicePortGuest = 27922;

#pragma pack(push, 1)
struct VoicePkt {
    uint32_t magic;
    uint32_t pid;
    uint16_t seq;
    uint16_t type;
    uint16_t len;
    uint8_t data[kMaxOpusBytes];
};
#pragma pack(pop)

void MaPlaybackCallback(ma_device*, void* output, const void*, ma_uint32 frame_count) {
    auto* out = static_cast<float*>(output);
    if (!out) {
        return;
    }
    EnterCriticalSection(&g_va_lock);
    for (ma_uint32 i = 0; i < frame_count; ++i) {
        if (g_play_count > 0) {
            out[i] = g_play_ring[g_play_read];
            g_play_read = (g_play_read + 1) % kCaptureRingCap;
            --g_play_count;
        } else {
            out[i] = 0.0f;
        }
    }
    LeaveCriticalSection(&g_va_lock);
}

DWORD WINAPI ToneFillProc(LPVOID) {
    while (InterlockedCompareExchange(&g_transport_run, 0, 0) != 0) {
        Sleep(20);
        EnterCriticalSection(&g_va_lock);
        if (g_tone_left >= kOpusFrame && g_tone_hz > 0) {
            const double step = 6.283185307179586 * static_cast<double>(g_tone_hz) / static_cast<double>(kSampleRate);
            for (int i = 0; i < kOpusFrame; ++i) {
                const float sample = static_cast<float>(std::sin(g_tone_phase) * 0.9);
                g_tone_phase += step;
                if (g_tone_phase > 6.283185307179586) {
                    g_tone_phase -= 6.283185307179586;
                }
                PushCaptureSampleLocked(sample);
            }
            g_tone_left -= kOpusFrame;
        }
        LeaveCriticalSection(&g_va_lock);
    }
    return 0;
}

bool PlaybackFrameReady() {
    EnterCriticalSection(&g_va_lock);
    bool ready = false;
    if (g_jitter_primed) {
        const JitterSlot& slot = g_jitter[g_next_play_seq % kJitterSlots];
        ready = slot.valid && slot.seq == g_next_play_seq;
    }
    LeaveCriticalSection(&g_va_lock);
    return ready;
}

DWORD WINAPI VoiceTransportProc(LPVOID) {
    WSADATA wsa{};
    if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
        return 0;
    }
    SOCKET sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (sock == INVALID_SOCKET) {
        return 0;
    }
    char role[16]{};
    GetEnvironmentVariableA("SCCT_TEST_ROLE", role, sizeof(role));
    const bool guest = _stricmp(role, "guest") == 0;
    const uint16_t local_port = guest ? kVoicePortGuest : kVoicePortHost;
    const uint16_t peer_port = guest ? kVoicePortHost : kVoicePortGuest;

    sockaddr_in local{};
    local.sin_family = AF_INET;
    local.sin_port = htons(local_port);
    local.sin_addr.s_addr = htonl(INADDR_ANY);
    if (bind(sock, reinterpret_cast<sockaddr*>(&local), sizeof(local)) != 0) {
        closesocket(sock);
        return 0;
    }
    u_long nonblock = 1;
    ioctlsocket(sock, FIONBIO, &nonblock);

    sockaddr_in peer{};
    peer.sin_family = AF_INET;
    peer.sin_port = htons(peer_port);
    inet_pton(AF_INET, "127.0.0.1", &peer.sin_addr);

    if (!g_ma_ctx_init) {
        if (ma_context_init(nullptr, 0, nullptr, &g_ma_ctx) == MA_SUCCESS) {
            g_ma_ctx_init = true;
        }
    }
    if (g_ma_ctx_init && !g_play_dev_init) {
        ma_device_config cfg = ma_device_config_init(ma_device_type_playback);
        cfg.playback.format = ma_format_f32;
        cfg.playback.channels = 1;
        cfg.sampleRate = kSampleRate;
        cfg.periodSizeInFrames = kRnnFrame;
        cfg.dataCallback = MaPlaybackCallback;
        if (ma_device_init(&g_ma_ctx, &cfg, &g_play_dev) == MA_SUCCESS) {
            if (ma_device_start(&g_play_dev) == MA_SUCCESS) {
                g_play_dev_init = true;
            } else {
                ma_device_uninit(&g_play_dev);
            }
        }
    }

    uint16_t seq = 1;
    const uint32_t self_pid = GetCurrentProcessId();
    while (InterlockedCompareExchange(&g_transport_run, 0, 0) != 0) {
        Sleep(10);
        if (InterlockedCompareExchange(&g_send_muted, 0, 0) == 0) {
            uint8_t opus[kMaxOpusBytes]{};
            const int n = VoiceAudioPopEncodedOpus(opus, kMaxOpusBytes);
            if (n > 0) {
                VoicePkt pkt{};
                pkt.magic = kVoiceMagic;
                pkt.pid = self_pid;
                pkt.seq = seq++;
                pkt.type = 1;
                pkt.len = static_cast<uint16_t>(n);
                std::memcpy(pkt.data, opus, static_cast<size_t>(n));
                sendto(sock, reinterpret_cast<const char*>(&pkt), static_cast<int>(sizeof(pkt)), 0,
                       reinterpret_cast<sockaddr*>(&peer), sizeof(peer));
            }
        } else if (InterlockedExchange(&g_mute_announce, 0) == 1) {
            VoicePkt pkt{};
            pkt.magic = kVoiceMagic;
            pkt.pid = self_pid;
            pkt.seq = seq++;
            pkt.type = 2;
            sendto(sock, reinterpret_cast<const char*>(&pkt), static_cast<int>(sizeof(pkt)), 0,
                   reinterpret_cast<sockaddr*>(&peer), sizeof(peer));
        }

        for (;;) {
            VoicePkt pkt{};
            sockaddr_in from{};
            int from_len = sizeof(from);
            const int got = recvfrom(sock, reinterpret_cast<char*>(&pkt), sizeof(pkt), 0,
                                     reinterpret_cast<sockaddr*>(&from), &from_len);
            if (got < static_cast<int>(offsetof(VoicePkt, data))) {
                break;
            }
            if (pkt.magic != kVoiceMagic || pkt.pid == self_pid) {
                continue;
            }
            if (pkt.type == 2) {
                EnterCriticalSection(&g_va_lock);
                ClearRemotePlaybackLocked();
                LeaveCriticalSection(&g_va_lock);
                continue;
            }
            if (pkt.type == 1 && pkt.len > 0 && pkt.len <= kMaxOpusBytes) {
                VoiceAudioPushRemoteOpus(pkt.seq, pkt.data, pkt.len);
            }
        }

        if (PlaybackFrameReady()) {
            int16_t pcm[kOpusFrame]{};
            const int n = VoiceAudioPopPlaybackPcm(pcm, kOpusFrame);
            if (n > 0) {
                EnterCriticalSection(&g_va_lock);
                const int use = n < kOpusFrame ? n : kOpusFrame;
                for (int i = 0; i < use; ++i) {
                    PushPlaySampleLocked(static_cast<float>(pcm[i]) / 32768.0f);
                }
                LeaveCriticalSection(&g_va_lock);
            }
        }
    }
    if (g_play_dev_init) {
        ma_device_uninit(&g_play_dev);
        g_play_dev_init = false;
    }
    closesocket(sock);
    return 0;
}

}  // namespace

void VoiceAudioStartTestTransport() {
    char mode[8]{};
    char gate[8]{};
    if (GetEnvironmentVariableA("SCCT_TEST_MODE", mode, sizeof(mode)) != 1 || mode[0] != '1') {
        return;
    }
    if (GetEnvironmentVariableA("SCCT_VOICE_TRANSPORT", gate, sizeof(gate)) != 1 || gate[0] != '1') {
        return;
    }
    if (InterlockedCompareExchange(&g_transport_started, 1, 0) != 0) {
        return;
    }
    InterlockedExchange(&g_transport_run, 1);
    EnsureLock();
    HANDLE transport = CreateThread(nullptr, 0, VoiceTransportProc, nullptr, 0, nullptr);
    if (transport) {
        CloseHandle(transport);
    }
    if (InterlockedCompareExchange(&g_tone_thread_started, 1, 0) == 0) {
        HANDLE tone = CreateThread(nullptr, 0, ToneFillProc, nullptr, 0, nullptr);
        if (tone) {
            CloseHandle(tone);
        }
    }
}

void VoiceAudioInjectTone(int hz, int duration_ms) {
    if (hz < 50) {
        hz = 50;
    }
    if (hz > 4000) {
        hz = 4000;
    }
    if (duration_ms < 20) {
        duration_ms = 20;
    }
    if (duration_ms > 10000) {
        duration_ms = 10000;
    }
    VoiceAudioStartTestTransport();
    EnsureLock();
    EnterCriticalSection(&g_va_lock);
    EnsureCodecsLocked();
    if (g_enc) {
        opus_encoder_ctl(g_enc, OPUS_SET_DTX(0));
    }
    int samples = (kSampleRate * duration_ms) / 1000;
    samples = ((samples + kOpusFrame - 1) / kOpusFrame) * kOpusFrame;
    g_tone_hz = hz;
    g_tone_phase = 0.0;
    g_tone_left = samples;
    g_bypass_rnn = true;
    g_send_muted = 0;
    LeaveCriticalSection(&g_va_lock);
}

void VoiceAudioSetMuted(bool muted) {
    VoiceAudioStartTestTransport();
    InterlockedExchange(&g_send_muted, muted ? 1 : 0);
    if (!muted) {
        return;
    }
    InterlockedExchange(&g_mute_announce, 1);
    EnsureLock();
    EnterCriticalSection(&g_va_lock);
    g_tone_left = 0;
    g_cap_read = 0;
    g_cap_write = 0;
    g_cap_count = 0;
    LeaveCriticalSection(&g_va_lock);
}
