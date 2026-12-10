#pragma once

#include <stdint.h>

// Shared-memory IPC contract between Southbridge Python daemon (camera_sink.py)
// and both 32-bit/64-bit SouthbridgeCam DirectShow source filter DLLs.
// Always use Local\ namespace so non-elevated southbridged and browsers share it
// without SeCreateGlobalPrivilege.
#define SOUTHBRIDGE_CAM_SHM_NAME     L"Local\\SouthbridgeCameraV1"
#define SOUTHBRIDGE_CAM_MAGIC        0x4D434253u  // "SBCM" little-endian
#define SOUTHBRIDGE_CAM_VERSION      1u
#define SOUTHBRIDGE_CAM_FMT_BGR24    1u  // Bottom-up packed 24-bit BGR
#define SOUTHBRIDGE_CAM_FMT_NV12     2u  // Top-down 4:2:0 Y + interleaved UV
#define SOUTHBRIDGE_CAM_MAX_WIDTH    1920u
#define SOUTHBRIDGE_CAM_MAX_HEIGHT   1080u
#define SOUTHBRIDGE_CAM_MAX_SLOT     (6u * 1024u * 1024u)  // > 1920 * 1080 * 3? Wait: 1920*1080*3 = 6,220,800 <= 6,291,456!
#define SOUTHBRIDGE_CAM_SLOTS        2u
#define SOUTHBRIDGE_CAM_SHM_BYTES    (64u + SOUTHBRIDGE_CAM_SLOTS * SOUTHBRIDGE_CAM_MAX_SLOT)

#pragma pack(push, 8)
struct SouthbridgeCamShmHeader {
    uint32_t magic;
    uint32_t version;
    uint32_t width;
    uint32_t height;
    uint32_t fps_num;
    uint32_t fps_den;
    uint32_t format;
    uint32_t stride;
    uint32_t frame_bytes;
    uint32_t active_slot;
    uint64_t frame_seq;
    uint64_t timestamp_us;
    uint32_t owner_pid;
    uint32_t reserved;
};
#pragma pack(pop)

static_assert(sizeof(SouthbridgeCamShmHeader) == 64, "SouthbridgeCamShmHeader must be 64 bytes");
