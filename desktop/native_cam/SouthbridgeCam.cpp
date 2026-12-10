// Southbridge Camera — pure-COM Win32 DirectShow Video Capture Source Filter (MIT)
// Compiles cleanly with LLVM-MinGW (x64 and x86) with zero MSVC BaseClasses dependency.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <windows.h>
#include <objbase.h>
#include <dshow.h>
#include <vfwmsgs.h>
#include <olectl.h>

#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstring>
#include <new>
#include <vector>

#include "SouthbridgeCam.h"

#ifndef VFW_S_CANT_CUE
#define VFW_S_CANT_CUE ((HRESULT)0x00040268)
#endif

// {7E3F9C41-8A52-4F6B-B8E1-29D4A1F7C301}
static const GUID CLSID_SouthbridgeCamera = {
    0x7e3f9c41, 0x8a52, 0x4f6b, {0xb8, 0xe1, 0x29, 0xd4, 0xa1, 0xf7, 0xc3, 0x01}
};

static const wchar_t kFilterName[] = L"Southbridge Camera";
static const wchar_t kClsidStr[]   = L"{7E3F9C41-8A52-4F6B-B8E1-29D4A1F7C301}";
static const wchar_t kPinName[]    = L"Capture";

static HMODULE g_hModule = nullptr;
static std::atomic<long> g_dllRefCount{0};

struct MediaCap {
    int width;
    int height;
    int fps;
    bool nv12;  // false = MEDIASUBTYPE_RGB24 (positive height, bottom-up BGR24)
};

static const MediaCap kCapabilities[] = {
    {1280, 720, 30, true},
    {1280, 720, 30, false},
    {640,  480, 30, true},
    {640,  480, 30, false},
};
static const int kCapCount = static_cast<int>(sizeof(kCapabilities) / sizeof(kCapabilities[0]));

static inline uint8_t ClampU8(int v) {
    return static_cast<uint8_t>(v < 0 ? 0 : (v > 255 ? 255 : v));
}

static HRESULT FillVideoMediaType(AM_MEDIA_TYPE* pmt, const MediaCap& cap) {
    if (!pmt) return E_POINTER;
    std::memset(pmt, 0, sizeof(AM_MEDIA_TYPE));
    auto* vih = static_cast<VIDEOINFOHEADER*>(CoTaskMemAlloc(sizeof(VIDEOINFOHEADER)));
    if (!vih) return E_OUTOFMEMORY;
    std::memset(vih, 0, sizeof(VIDEOINFOHEADER));

    const DWORD stride = cap.nv12
        ? static_cast<DWORD>(cap.width)
        : static_cast<DWORD>((cap.width * 3 + 3) & ~3);
    const DWORD sampleSize = cap.nv12
        ? static_cast<DWORD>(cap.width * cap.height * 3 / 2)
        : stride * static_cast<DWORD>(cap.height);

    vih->rcSource = {0, 0, cap.width, cap.height};
    vih->rcTarget = {0, 0, cap.width, cap.height};
    vih->AvgTimePerFrame = 10000000LL / cap.fps;
    vih->dwBitRate = sampleSize * static_cast<DWORD>(cap.fps) * 8u;
    vih->bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    vih->bmiHeader.biWidth = cap.width;
    vih->bmiHeader.biHeight = cap.height;  // Always positive: bottom-up for RGB24, standard for NV12
    vih->bmiHeader.biPlanes = 1;
    vih->bmiHeader.biBitCount = cap.nv12 ? 12 : 24;
    vih->bmiHeader.biCompression = cap.nv12 ? MAKEFOURCC('N', 'V', '1', '2') : BI_RGB;
    vih->bmiHeader.biSizeImage = sampleSize;

    pmt->majortype = MEDIATYPE_Video;
    pmt->subtype = cap.nv12 ? MEDIASUBTYPE_NV12 : MEDIASUBTYPE_RGB24;
    pmt->bFixedSizeSamples = TRUE;
    pmt->bTemporalCompression = FALSE;
    pmt->lSampleSize = sampleSize;
    pmt->formattype = FORMAT_VideoInfo;
    pmt->cbFormat = sizeof(VIDEOINFOHEADER);
    pmt->pbFormat = reinterpret_cast<BYTE*>(vih);
    return S_OK;
}

static HRESULT CopyMediaType(AM_MEDIA_TYPE* dst, const AM_MEDIA_TYPE* src) {
    if (!dst || !src) return E_POINTER;
    *dst = *src;
    dst->pUnk = nullptr;
    if (src->cbFormat > 0 && src->pbFormat) {
        dst->pbFormat = static_cast<BYTE*>(CoTaskMemAlloc(src->cbFormat));
        if (!dst->pbFormat) {
            dst->cbFormat = 0;
            return E_OUTOFMEMORY;
        }
        std::memcpy(dst->pbFormat, src->pbFormat, src->cbFormat);
    } else {
        dst->pbFormat = nullptr;
        dst->cbFormat = 0;
    }
    return S_OK;
}

static void FreeMediaTypeMembers(AM_MEDIA_TYPE* pmt) {
    if (!pmt) return;
    if (pmt->cbFormat != 0 && pmt->pbFormat) {
        CoTaskMemFree(pmt->pbFormat);
        pmt->pbFormat = nullptr;
        pmt->cbFormat = 0;
    }
    if (pmt->pUnk) {
        pmt->pUnk->Release();
        pmt->pUnk = nullptr;
    }
}

static bool MatchCapFromMediaType(const AM_MEDIA_TYPE* pmt, MediaCap* outCap) {
    if (!pmt) return false;
    if (!IsEqualGUID(pmt->majortype, MEDIATYPE_Video)) return false;
    bool isNv12 = IsEqualGUID(pmt->subtype, MEDIASUBTYPE_NV12);
    bool isRgb24 = IsEqualGUID(pmt->subtype, MEDIASUBTYPE_RGB24);
    if (!isNv12 && !isRgb24) return false;
    if (!IsEqualGUID(pmt->formattype, FORMAT_VideoInfo) || !pmt->pbFormat || pmt->cbFormat < sizeof(VIDEOINFOHEADER)) {
        return false;
    }
    const auto* vih = reinterpret_cast<const VIDEOINFOHEADER*>(pmt->pbFormat);
    const int w = vih->bmiHeader.biWidth;
    const int h = vih->bmiHeader.biHeight;
    if (w <= 0 || h <= 0 || w > static_cast<int>(SOUTHBRIDGE_CAM_MAX_WIDTH) || h > static_cast<int>(SOUTHBRIDGE_CAM_MAX_HEIGHT)) {
        return false;
    }
    if (isNv12 && ((w & 1) != 0 || (h & 1) != 0)) return false;
    int fps = 30;
    if (vih->AvgTimePerFrame > 0) {
        fps = static_cast<int>(std::max<LONGLONG>(1, std::min<LONGLONG>(60, 10000000LL / vih->AvgTimePerFrame)));
    }
    if (outCap) {
        *outCap = {w, h, fps, isNv12};
    }
    return true;
}

// Convert/scale helpers feeding downstream IMediaSample buffers cleanly.
static void FillStandbyFrame(BYTE* dst, const MediaCap& outCap) {
    // Obsidian Silicon dark slate (#0B0E14 -> R=11, G=14, B=20; Y=17, U=130, V=126)
    if (outCap.nv12) {
        const size_t yBytes = static_cast<size_t>(outCap.width) * outCap.height;
        std::memset(dst, 17, yBytes);
        BYTE* uv = dst + yBytes;
        const size_t uvPairs = (static_cast<size_t>(outCap.width) * outCap.height) / 4;
        for (size_t i = 0; i < uvPairs; ++i) {
            uv[i * 2] = 130;
            uv[i * 2 + 1] = 126;
        }
    } else {
        const size_t stride = (static_cast<size_t>(outCap.width) * 3 + 3) & ~size_t(3);
        for (int y = 0; y < outCap.height; ++y) {
            BYTE* row = dst + static_cast<size_t>(y) * stride;
            for (int x = 0; x < outCap.width; ++x) {
                row[x * 3 + 0] = 20;  // B
                row[x * 3 + 1] = 14;  // G
                row[x * 3 + 2] = 11;  // R
            }
        }
    }
}

static void BlitNv12ToOutput(
    const BYTE* src,
    uint32_t srcW,
    uint32_t srcH,
    uint32_t srcStride,
    BYTE* dst,
    const MediaCap& outCap
) {
    const int dstW = outCap.width;
    const int dstH = outCap.height;
    const BYTE* srcY = src;
    const BYTE* srcUV = src + static_cast<size_t>(srcStride) * srcH;

    if (outCap.nv12) {
        if (static_cast<int>(srcW) == dstW && static_cast<int>(srcH) == dstH && srcStride == static_cast<uint32_t>(dstW)) {
            std::memcpy(dst, src, static_cast<size_t>(dstW) * dstH * 3 / 2);
            return;
        }
        BYTE* dstY = dst;
        for (int y = 0; y < dstH; ++y) {
            const uint32_t sy = (static_cast<uint32_t>(y) * srcH) / static_cast<uint32_t>(dstH);
            const BYTE* row = srcY + static_cast<size_t>(sy) * srcStride;
            BYTE* drow = dstY + static_cast<size_t>(y) * dstW;
            for (int x = 0; x < dstW; ++x) {
                const uint32_t sx = (static_cast<uint32_t>(x) * srcW) / static_cast<uint32_t>(dstW);
                drow[x] = row[sx];
            }
        }
        BYTE* dstUV = dst + static_cast<size_t>(dstW) * dstH;
        for (int y = 0; y < dstH / 2; ++y) {
            const uint32_t sy = (static_cast<uint32_t>(y) * (srcH / 2)) / static_cast<uint32_t>(dstH / 2);
            const BYTE* uvRow = srcUV + static_cast<size_t>(sy) * srcStride;
            BYTE* duvRow = dstUV + static_cast<size_t>(y) * dstW;
            for (int x = 0; x < dstW; x += 2) {
                const uint32_t sxPair = ((static_cast<uint32_t>(x) * srcW) / static_cast<uint32_t>(dstW)) & ~1u;
                duvRow[x] = uvRow[sxPair];
                duvRow[x + 1] = uvRow[sxPair + 1];
            }
        }
        return;
    }

    // NV12 top-down -> RGB24 bottom-up (positive biHeight)
    const size_t dstStride = (static_cast<size_t>(dstW) * 3 + 3) & ~size_t(3);
    const bool sameSize = (static_cast<int>(srcW) == dstW && static_cast<int>(srcH) == dstH);
    for (int y = 0; y < dstH; ++y) {
        const uint32_t sy = sameSize ? static_cast<uint32_t>(y) : (static_cast<uint32_t>(y) * srcH) / static_cast<uint32_t>(dstH);
        const BYTE* yRow = srcY + static_cast<size_t>(sy) * srcStride;
        const BYTE* uvRow = srcUV + static_cast<size_t>(sy >> 1) * srcStride;
        BYTE* dstRow = dst + static_cast<size_t>(dstH - 1 - y) * dstStride;
        for (int x = 0; x < dstW; ++x) {
            const uint32_t sx = sameSize ? static_cast<uint32_t>(x) : (static_cast<uint32_t>(x) * srcW) / static_cast<uint32_t>(dstW);
            const uint32_t uvIdx = sx & ~1u;
            const int c = static_cast<int>(yRow[sx]) - 16;
            const int d = static_cast<int>(uvRow[uvIdx]) - 128;
            const int e = static_cast<int>(uvRow[uvIdx + 1]) - 128;
            const int r = (298 * c + 409 * e + 128) >> 8;
            const int g = (298 * c - 100 * d - 208 * e + 128) >> 8;
            const int b = (298 * c + 516 * d + 128) >> 8;
            dstRow[x * 3 + 0] = ClampU8(b);
            dstRow[x * 3 + 1] = ClampU8(g);
            dstRow[x * 3 + 2] = ClampU8(r);
        }
    }
}

static void BlitBgr24ToOutput(
    const BYTE* src,
    uint32_t srcW,
    uint32_t srcH,
    uint32_t srcStride,
    BYTE* dst,
    const MediaCap& outCap
) {
    const int dstW = outCap.width;
    const int dstH = outCap.height;
    if (!outCap.nv12) {
        const size_t dstStride = (static_cast<size_t>(dstW) * 3 + 3) & ~size_t(3);
        if (static_cast<int>(srcW) == dstW && static_cast<int>(srcH) == dstH && srcStride == dstStride) {
            std::memcpy(dst, src, static_cast<size_t>(dstH) * dstStride);
            return;
        }
        for (int y = 0; y < dstH; ++y) {
            const uint32_t sy = (static_cast<uint32_t>(y) * srcH) / static_cast<uint32_t>(dstH);
            const BYTE* srow = src + static_cast<size_t>(sy) * srcStride;
            BYTE* drow = dst + static_cast<size_t>(y) * dstStride;
            for (int x = 0; x < dstW; ++x) {
                const uint32_t sx = (static_cast<uint32_t>(x) * srcW) / static_cast<uint32_t>(dstW);
                drow[x * 3 + 0] = srow[sx * 3 + 0];
                drow[x * 3 + 1] = srow[sx * 3 + 1];
                drow[x * 3 + 2] = srow[sx * 3 + 2];
            }
        }
        return;
    }

    // Bottom-up BGR24 -> top-down NV12
    BYTE* dstY = dst;
    BYTE* dstUV = dst + static_cast<size_t>(dstW) * dstH;
    for (int y = 0; y < dstH; ++y) {
        const uint32_t syTopDown = (static_cast<uint32_t>(y) * srcH) / static_cast<uint32_t>(dstH);
        const uint32_t syBottomUp = (srcH - 1u) - syTopDown;
        const BYTE* srow = src + static_cast<size_t>(syBottomUp) * srcStride;
        BYTE* yRow = dstY + static_cast<size_t>(y) * dstW;
        BYTE* uvRow = ((y & 1) == 0) ? (dstUV + static_cast<size_t>(y >> 1) * dstW) : nullptr;
        for (int x = 0; x < dstW; ++x) {
            const uint32_t sx = (static_cast<uint32_t>(x) * srcW) / static_cast<uint32_t>(dstW);
            const int b = srow[sx * 3 + 0];
            const int g = srow[sx * 3 + 1];
            const int r = srow[sx * 3 + 2];
            yRow[x] = ClampU8(((66 * r + 129 * g + 25 * b + 128) >> 8) + 16);
            if (uvRow && (x & 1) == 0) {
                uvRow[x] = ClampU8(((-38 * r - 74 * g + 112 * b + 128) >> 8) + 128);
                uvRow[x + 1] = ClampU8(((112 * r - 94 * g - 18 * b + 128) >> 8) + 128);
            }
        }
    }
}

class SouthbridgeFilter;

class SouthbridgeMediaTypeEnum final : public IEnumMediaTypes {
public:
    explicit SouthbridgeMediaTypeEnum(ULONG pos = 0) : m_ref(1), m_pos(pos) {
        g_dllRefCount.fetch_add(1, std::memory_order_relaxed);
    }
    ~SouthbridgeMediaTypeEnum() {
        g_dllRefCount.fetch_sub(1, std::memory_order_relaxed);
    }

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IEnumMediaTypes)) {
            *ppv = static_cast<IEnumMediaTypes*>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override {
        return static_cast<ULONG>(m_ref.fetch_add(1, std::memory_order_relaxed) + 1);
    }
    ULONG STDMETHODCALLTYPE Release() override {
        long r = m_ref.fetch_sub(1, std::memory_order_acq_rel) - 1;
        if (r == 0) delete this;
        return static_cast<ULONG>(r);
    }

    HRESULT STDMETHODCALLTYPE Next(ULONG cMediaTypes, AM_MEDIA_TYPE** ppMediaTypes, ULONG* pcFetched) override {
        if (!ppMediaTypes) return E_POINTER;
        if (cMediaTypes != 1 && !pcFetched) return E_INVALIDARG;
        ULONG fetched = 0;
        while (fetched < cMediaTypes && m_pos < static_cast<ULONG>(kCapCount)) {
            auto* pmt = static_cast<AM_MEDIA_TYPE*>(CoTaskMemAlloc(sizeof(AM_MEDIA_TYPE)));
            if (!pmt) break;
            if (FAILED(FillVideoMediaType(pmt, kCapabilities[m_pos]))) {
                CoTaskMemFree(pmt);
                break;
            }
            ppMediaTypes[fetched] = pmt;
            ++fetched;
            ++m_pos;
        }
        if (pcFetched) *pcFetched = fetched;
        return (fetched == cMediaTypes) ? S_OK : S_FALSE;
    }
    HRESULT STDMETHODCALLTYPE Skip(ULONG cMediaTypes) override {
        m_pos = std::min<ULONG>(static_cast<ULONG>(kCapCount), m_pos + cMediaTypes);
        return (m_pos < static_cast<ULONG>(kCapCount)) ? S_OK : S_FALSE;
    }
    HRESULT STDMETHODCALLTYPE Reset() override {
        m_pos = 0;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE Clone(IEnumMediaTypes** ppEnum) override {
        if (!ppEnum) return E_POINTER;
        auto* clone = new (std::nothrow) SouthbridgeMediaTypeEnum(m_pos);
        if (!clone) return E_OUTOFMEMORY;
        *ppEnum = static_cast<IEnumMediaTypes*>(clone);
        return S_OK;
    }

private:
    std::atomic<long> m_ref;
    ULONG m_pos;
};

class SouthbridgePin final : public IPin, public IAMStreamConfig, public IKsPropertySet, public IQualityControl {
public:
    explicit SouthbridgePin(SouthbridgeFilter* filter)
        : m_filter(filter), m_cap(kCapabilities[0]) {
        InitializeCriticalSection(&m_cs);
        std::memset(&m_mt, 0, sizeof(m_mt));
        FillVideoMediaType(&m_mt, m_cap);
        m_stopEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr);
    }
    ~SouthbridgePin() {
        StopStreaming();
        FreeMediaTypeMembers(&m_mt);
        if (m_connected) m_connected->Release();
        if (m_memInput) m_memInput->Release();
        if (m_allocator) m_allocator->Release();
        if (m_stopEvent) CloseHandle(m_stopEvent);
        DeleteCriticalSection(&m_cs);
    }

    // Forward IUnknown to owning filter (DirectShow aggregate lifetime model).
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppv) override;
    ULONG STDMETHODCALLTYPE AddRef() override;
    ULONG STDMETHODCALLTYPE Release() override;

    // IPin
    HRESULT STDMETHODCALLTYPE Connect(IPin* pReceivePin, const AM_MEDIA_TYPE* pmt) override {
        if (!pReceivePin) return E_POINTER;
        EnterCriticalSection(&m_cs);
        if (m_connected) {
            LeaveCriticalSection(&m_cs);
            return VFW_E_ALREADY_CONNECTED;
        }
        MediaCap chosen = m_cap;
        AM_MEDIA_TYPE chosenMt{};
        bool matched = false;
        if (pmt) {
            if (!MatchCapFromMediaType(pmt, &chosen)) {
                LeaveCriticalSection(&m_cs);
                return VFW_E_TYPE_NOT_ACCEPTED;
            }
            if (FAILED(FillVideoMediaType(&chosenMt, chosen))) {
                LeaveCriticalSection(&m_cs);
                return E_OUTOFMEMORY;
            }
            if (SUCCEEDED(pReceivePin->ReceiveConnection(static_cast<IPin*>(this), &chosenMt))) {
                matched = true;
            } else {
                FreeMediaTypeMembers(&chosenMt);
            }
        } else {
            // Try custom cap first, then advertised capabilities
            if (SUCCEEDED(FillVideoMediaType(&chosenMt, m_cap))) {
                if (SUCCEEDED(pReceivePin->ReceiveConnection(static_cast<IPin*>(this), &chosenMt))) {
                    chosen = m_cap;
                    matched = true;
                } else {
                    FreeMediaTypeMembers(&chosenMt);
                }
            }
            for (int i = 0; !matched && i < kCapCount; ++i) {
                if (FAILED(FillVideoMediaType(&chosenMt, kCapabilities[i]))) continue;
                if (SUCCEEDED(pReceivePin->ReceiveConnection(static_cast<IPin*>(this), &chosenMt))) {
                    chosen = kCapabilities[i];
                    matched = true;
                } else {
                    FreeMediaTypeMembers(&chosenMt);
                }
            }
        }
        if (!matched) {
            LeaveCriticalSection(&m_cs);
            return VFW_E_NO_ACCEPTABLE_TYPES;
        }

        IMemInputPin* memInput = nullptr;
        if (FAILED(pReceivePin->QueryInterface(IID_IMemInputPin, reinterpret_cast<void**>(&memInput))) || !memInput) {
            pReceivePin->Disconnect();
            FreeMediaTypeMembers(&chosenMt);
            LeaveCriticalSection(&m_cs);
            return VFW_E_NO_TRANSPORT;
        }

        IMemAllocator* alloc = nullptr;
        if (FAILED(memInput->GetAllocator(&alloc)) || !alloc) {
            CoCreateInstance(CLSID_MemoryAllocator, nullptr, CLSCTX_INPROC_SERVER, IID_IMemAllocator, reinterpret_cast<void**>(&alloc));
        }
        if (!alloc) {
            memInput->Release();
            pReceivePin->Disconnect();
            FreeMediaTypeMembers(&chosenMt);
            LeaveCriticalSection(&m_cs);
            return E_FAIL;
        }

        ALLOCATOR_PROPERTIES req{};
        memInput->GetAllocatorRequirements(&req);
        ALLOCATOR_PROPERTIES props{};
        props.cBuffers = std::max<long>(2, req.cBuffers);
        props.cbBuffer = std::max<long>(static_cast<long>(chosenMt.lSampleSize), req.cbBuffer);
        props.cbAlign = std::max<long>(1, req.cbAlign);
        props.cbPrefix = std::max<long>(0, req.cbPrefix);
        ALLOCATOR_PROPERTIES actual{};
        HRESULT hr = alloc->SetProperties(&props, &actual);
        if (FAILED(hr)) {
            alloc->Release();
            memInput->Release();
            pReceivePin->Disconnect();
            FreeMediaTypeMembers(&chosenMt);
            LeaveCriticalSection(&m_cs);
            return hr;
        }
        hr = memInput->NotifyAllocator(alloc, FALSE);
        if (FAILED(hr)) {
            alloc->Release();
            memInput->Release();
            pReceivePin->Disconnect();
            FreeMediaTypeMembers(&chosenMt);
            LeaveCriticalSection(&m_cs);
            return hr;
        }

        FreeMediaTypeMembers(&m_mt);
        m_mt = chosenMt;
        m_cap = chosen;
        m_connected = pReceivePin;
        m_connected->AddRef();
        m_memInput = memInput;
        m_allocator = alloc;
        LeaveCriticalSection(&m_cs);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE ReceiveConnection(IPin*, const AM_MEDIA_TYPE*) override {
        return E_UNEXPECTED;
    }

    HRESULT STDMETHODCALLTYPE Disconnect() override {
        EnterCriticalSection(&m_cs);
        if (!m_connected) {
            LeaveCriticalSection(&m_cs);
            return S_FALSE;
        }
        if (m_allocator) {
            m_allocator->Release();
            m_allocator = nullptr;
        }
        if (m_memInput) {
            m_memInput->Release();
            m_memInput = nullptr;
        }
        m_connected->Release();
        m_connected = nullptr;
        LeaveCriticalSection(&m_cs);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE ConnectedTo(IPin** pPin) override {
        if (!pPin) return E_POINTER;
        EnterCriticalSection(&m_cs);
        *pPin = m_connected;
        if (m_connected) m_connected->AddRef();
        HRESULT hr = m_connected ? S_OK : VFW_E_NOT_CONNECTED;
        LeaveCriticalSection(&m_cs);
        return hr;
    }

    HRESULT STDMETHODCALLTYPE ConnectionMediaType(AM_MEDIA_TYPE* pmt) override {
        if (!pmt) return E_POINTER;
        EnterCriticalSection(&m_cs);
        HRESULT hr = m_connected ? CopyMediaType(pmt, &m_mt) : VFW_E_NOT_CONNECTED;
        LeaveCriticalSection(&m_cs);
        return hr;
    }

    HRESULT STDMETHODCALLTYPE QueryPinInfo(PIN_INFO* pInfo) override;
    HRESULT STDMETHODCALLTYPE QueryDirection(PIN_DIRECTION* pPinDir) override {
        if (!pPinDir) return E_POINTER;
        *pPinDir = PINDIR_OUTPUT;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE QueryId(LPWSTR* Id) override {
        if (!Id) return E_POINTER;
        auto* s = static_cast<wchar_t*>(CoTaskMemAlloc(sizeof(kPinName)));
        if (!s) return E_OUTOFMEMORY;
        std::memcpy(s, kPinName, sizeof(kPinName));
        *Id = s;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE QueryAccept(const AM_MEDIA_TYPE* pmt) override {
        return MatchCapFromMediaType(pmt, nullptr) ? S_OK : S_FALSE;
    }
    HRESULT STDMETHODCALLTYPE EnumMediaTypes(IEnumMediaTypes** ppEnum) override {
        if (!ppEnum) return E_POINTER;
        auto* e = new (std::nothrow) SouthbridgeMediaTypeEnum(0);
        if (!e) return E_OUTOFMEMORY;
        *ppEnum = static_cast<IEnumMediaTypes*>(e);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE QueryInternalConnections(IPin**, ULONG*) override { return E_NOTIMPL; }
    HRESULT STDMETHODCALLTYPE EndOfStream() override { return S_OK; }
    HRESULT STDMETHODCALLTYPE BeginFlush() override { return S_OK; }
    HRESULT STDMETHODCALLTYPE EndFlush() override { return S_OK; }
    HRESULT STDMETHODCALLTYPE NewSegment(REFERENCE_TIME, REFERENCE_TIME, double) override { return S_OK; }

    // IAMStreamConfig
    HRESULT STDMETHODCALLTYPE SetFormat(AM_MEDIA_TYPE* pmt) override {
        if (!pmt) return E_POINTER;
        MediaCap next{};
        if (!MatchCapFromMediaType(pmt, &next)) return VFW_E_INVALIDMEDIATYPE;
        EnterCriticalSection(&m_cs);
        if (m_connected) {
            LeaveCriticalSection(&m_cs);
            return VFW_E_WRONG_STATE;
        }
        FreeMediaTypeMembers(&m_mt);
        HRESULT hr = FillVideoMediaType(&m_mt, next);
        if (SUCCEEDED(hr)) m_cap = next;
        LeaveCriticalSection(&m_cs);
        return hr;
    }
    HRESULT STDMETHODCALLTYPE GetFormat(AM_MEDIA_TYPE** ppmt) override {
        if (!ppmt) return E_POINTER;
        auto* pmt = static_cast<AM_MEDIA_TYPE*>(CoTaskMemAlloc(sizeof(AM_MEDIA_TYPE)));
        if (!pmt) return E_OUTOFMEMORY;
        EnterCriticalSection(&m_cs);
        HRESULT hr = CopyMediaType(pmt, &m_mt);
        LeaveCriticalSection(&m_cs);
        if (FAILED(hr)) {
            CoTaskMemFree(pmt);
            return hr;
        }
        *ppmt = pmt;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GetNumberOfCapabilities(int* piCount, int* piSize) override {
        if (!piCount || !piSize) return E_POINTER;
        *piCount = kCapCount;
        *piSize = sizeof(VIDEO_STREAM_CONFIG_CAPS);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GetStreamCaps(int iIndex, AM_MEDIA_TYPE** ppmt, BYTE* pSCC) override {
        if (iIndex < 0 || iIndex >= kCapCount) return S_FALSE;
        if (!ppmt || !pSCC) return E_POINTER;
        const MediaCap& cap = kCapabilities[iIndex];
        auto* pmt = static_cast<AM_MEDIA_TYPE*>(CoTaskMemAlloc(sizeof(AM_MEDIA_TYPE)));
        if (!pmt) return E_OUTOFMEMORY;
        HRESULT hr = FillVideoMediaType(pmt, cap);
        if (FAILED(hr)) {
            CoTaskMemFree(pmt);
            return hr;
        }
        auto* scc = reinterpret_cast<VIDEO_STREAM_CONFIG_CAPS*>(pSCC);
        std::memset(scc, 0, sizeof(VIDEO_STREAM_CONFIG_CAPS));
        scc->guid = FORMAT_VideoInfo;
        scc->VideoStandard = AnalogVideo_None;
        scc->InputSize = {cap.width, cap.height};
        scc->MinCroppingSize = {cap.width, cap.height};
        scc->MaxCroppingSize = {cap.width, cap.height};
        scc->CropGranularityX = 1;
        scc->CropGranularityY = 1;
        scc->MinOutputSize = {cap.width, cap.height};
        scc->MaxOutputSize = {cap.width, cap.height};
        scc->OutputGranularityX = 1;
        scc->OutputGranularityY = 1;
        scc->MinFrameInterval = 10000000LL / 60;
        scc->MaxFrameInterval = 10000000LL;
        *ppmt = pmt;
        return S_OK;
    }

    // IKsPropertySet (Discord/Chrome require PIN_CATEGORY_CAPTURE)
    HRESULT STDMETHODCALLTYPE Set(REFGUID, DWORD, LPVOID, DWORD, LPVOID, DWORD) override {
        return E_NOTIMPL;
    }
    HRESULT STDMETHODCALLTYPE Get(
        REFGUID guidPropSet,
        DWORD dwPropID,
        LPVOID,
        DWORD,
        LPVOID pPropData,
        DWORD cbPropData,
        DWORD* pcbReturned
    ) override {
        if (!IsEqualGUID(guidPropSet, AMPROPSETID_Pin)) return E_PROP_SET_UNSUPPORTED;
        if (dwPropID != AMPROPERTY_PIN_CATEGORY) return E_PROP_ID_UNSUPPORTED;
        if (pcbReturned) *pcbReturned = sizeof(GUID);
        if (!pPropData) return S_OK;
        if (cbPropData < sizeof(GUID)) return E_UNEXPECTED;
        *reinterpret_cast<GUID*>(pPropData) = PIN_CATEGORY_CAPTURE;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE QuerySupported(REFGUID guidPropSet, DWORD dwPropID, DWORD* pTypeSupport) override {
        if (!IsEqualGUID(guidPropSet, AMPROPSETID_Pin)) return E_PROP_SET_UNSUPPORTED;
        if (dwPropID != AMPROPERTY_PIN_CATEGORY) return E_PROP_ID_UNSUPPORTED;
        if (pTypeSupport) *pTypeSupport = KSPROPERTY_SUPPORT_GET;
        return S_OK;
    }

    // IQualityControl
    HRESULT STDMETHODCALLTYPE Notify(IBaseFilter*, Quality) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE SetSink(IQualityControl*) override { return S_OK; }

    void StartStreaming() {
        EnterCriticalSection(&m_cs);
        if (m_thread || !m_connected || !m_allocator || !m_memInput) {
            LeaveCriticalSection(&m_cs);
            return;
        }
        ResetEvent(m_stopEvent);
        m_allocator->Commit();
        m_thread = CreateThread(nullptr, 0, &SouthbridgePin::StreamThreadProc, this, 0, nullptr);
        LeaveCriticalSection(&m_cs);
    }

    void StopStreaming() {
        HANDLE thread = nullptr;
        EnterCriticalSection(&m_cs);
        if (m_stopEvent) SetEvent(m_stopEvent);
        if (m_allocator) m_allocator->Decommit();
        thread = m_thread;
        m_thread = nullptr;
        LeaveCriticalSection(&m_cs);
        if (thread) {
            WaitForSingleObject(thread, 2500);
            CloseHandle(thread);
        }
    }

private:
    static DWORD WINAPI StreamThreadProc(LPVOID param) {
        static_cast<SouthbridgePin*>(param)->RunLoop();
        return 0;
    }

    void RunLoop() {
        CoInitializeEx(nullptr, COINIT_MULTITHREADED);

        HANDLE hMap = nullptr;
        const BYTE* mapView = nullptr;
        std::vector<BYTE> scratch(SOUTHBRIDGE_CAM_MAX_SLOT);
        LONGLONG pts = 0;
        const MediaCap outCap = m_cap;
        const LONGLONG frameDur100ns = 10000000LL / std::max(1, outCap.fps);
        const DWORD frameBytesExpected = outCap.nv12
            ? static_cast<DWORD>(outCap.width * outCap.height * 3 / 2)
            : static_cast<DWORD>(((outCap.width * 3 + 3) & ~3) * outCap.height);
        ULONGLONG nextTickMs = GetTickCount64();

        while (WaitForSingleObject(m_stopEvent, 0) != WAIT_OBJECT_0) {
            IMediaSample* sample = nullptr;
            if (!m_allocator || FAILED(m_allocator->GetBuffer(&sample, nullptr, nullptr, 0)) || !sample) {
                if (WaitForSingleObject(m_stopEvent, 10) == WAIT_OBJECT_0) break;
                continue;
            }

            BYTE* dst = nullptr;
            if (FAILED(sample->GetPointer(&dst)) || !dst) {
                sample->Release();
                break;
            }
            const long capBytes = sample->GetSize();
            if (capBytes < static_cast<long>(frameBytesExpected)) {
                sample->Release();
                break;
            }

            if (!mapView) {
                hMap = OpenFileMappingW(FILE_MAP_READ, FALSE, SOUTHBRIDGE_CAM_SHM_NAME);
                if (hMap) {
                    mapView = static_cast<const BYTE*>(
                        MapViewOfFile(hMap, FILE_MAP_READ, 0, 0, SOUTHBRIDGE_CAM_SHM_BYTES)
                    );
                    if (!mapView) {
                        CloseHandle(hMap);
                        hMap = nullptr;
                    }
                }
            }

            bool gotLive = false;
            if (mapView) {
                const auto* hdr = reinterpret_cast<const SouthbridgeCamShmHeader*>(mapView);
                uint64_t seq1 = __atomic_load_n(&hdr->frame_seq, __ATOMIC_ACQUIRE);
                uint32_t magic = hdr->magic;
                uint32_t ver = hdr->version;
                uint32_t pid = hdr->owner_pid;
                uint64_t tsUs = hdr->timestamp_us;
                uint32_t slot = __atomic_load_n(&hdr->active_slot, __ATOMIC_ACQUIRE);
                uint32_t srcW = hdr->width;
                uint32_t srcH = hdr->height;
                uint32_t fmt = hdr->format;
                uint32_t stride = hdr->stride;
                uint32_t fbytes = hdr->frame_bytes;
                const ULONGLONG nowUs = GetTickCount64() * 1000ULL;

                if (magic == SOUTHBRIDGE_CAM_MAGIC &&
                    ver == SOUTHBRIDGE_CAM_VERSION &&
                    pid != 0 &&
                    seq1 != 0 &&
                    slot < SOUTHBRIDGE_CAM_SLOTS &&
                    srcW > 0 && srcW <= SOUTHBRIDGE_CAM_MAX_WIDTH &&
                    srcH > 0 && srcH <= SOUTHBRIDGE_CAM_MAX_HEIGHT &&
                    fbytes > 0 && fbytes <= SOUTHBRIDGE_CAM_MAX_SLOT &&
                    (nowUs >= tsUs && (nowUs - tsUs) <= 1500000ULL)) {
                    const BYTE* slotPtr = mapView + 64 + static_cast<size_t>(slot) * SOUTHBRIDGE_CAM_MAX_SLOT;
                    std::memcpy(scratch.data(), slotPtr, fbytes);
                    __atomic_thread_fence(__ATOMIC_ACQUIRE);
                    uint64_t seq2 = __atomic_load_n(&hdr->frame_seq, __ATOMIC_ACQUIRE);
                    if (seq1 == seq2) {
                        if (fmt == SOUTHBRIDGE_CAM_FMT_NV12) {
                            BlitNv12ToOutput(scratch.data(), srcW, srcH, stride, dst, outCap);
                            gotLive = true;
                        } else if (fmt == SOUTHBRIDGE_CAM_FMT_BGR24) {
                            BlitBgr24ToOutput(scratch.data(), srcW, srcH, stride, dst, outCap);
                            gotLive = true;
                        }
                    }
                } else if (magic == SOUTHBRIDGE_CAM_MAGIC && pid == 0) {
                    UnmapViewOfFile(mapView);
                    mapView = nullptr;
                    CloseHandle(hMap);
                    hMap = nullptr;
                }
            }

            if (!gotLive) {
                FillStandbyFrame(dst, outCap);
            }

            sample->SetActualDataLength(static_cast<long>(frameBytesExpected));
            sample->SetSyncPoint(TRUE);
            LONGLONG start = pts;
            LONGLONG stop = pts + frameDur100ns;
            sample->SetTime(&start, &stop);
            pts = stop;

            HRESULT hr = m_memInput ? m_memInput->Receive(sample) : E_FAIL;
            sample->Release();
            if (FAILED(hr)) break;

            nextTickMs += static_cast<ULONGLONG>(std::max(1, 1000 / std::max(1, outCap.fps)));
            ULONGLONG nowMs = GetTickCount64();
            if (nextTickMs > nowMs) {
                DWORD sleepMs = static_cast<DWORD>(std::min<ULONGLONG>(200ULL, nextTickMs - nowMs));
                if (WaitForSingleObject(m_stopEvent, sleepMs) == WAIT_OBJECT_0) break;
            } else if (nowMs - nextTickMs > 250ULL) {
                nextTickMs = nowMs;
            }
        }

        if (mapView) UnmapViewOfFile(mapView);
        if (hMap) CloseHandle(hMap);
        CoUninitialize();
    }

    SouthbridgeFilter* m_filter;
    CRITICAL_SECTION m_cs{};
    MediaCap m_cap;
    AM_MEDIA_TYPE m_mt{};
    IPin* m_connected = nullptr;
    IMemInputPin* m_memInput = nullptr;
    IMemAllocator* m_allocator = nullptr;
    HANDLE m_stopEvent = nullptr;
    HANDLE m_thread = nullptr;
};

class SouthbridgePinEnum final : public IEnumPins {
public:
    explicit SouthbridgePinEnum(IPin* pin, ULONG pos = 0) : m_ref(1), m_pin(pin), m_pos(pos) {
        if (m_pin) m_pin->AddRef();
        g_dllRefCount.fetch_add(1, std::memory_order_relaxed);
    }
    ~SouthbridgePinEnum() {
        if (m_pin) m_pin->Release();
        g_dllRefCount.fetch_sub(1, std::memory_order_relaxed);
    }

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IEnumPins)) {
            *ppv = static_cast<IEnumPins*>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override {
        return static_cast<ULONG>(m_ref.fetch_add(1, std::memory_order_relaxed) + 1);
    }
    ULONG STDMETHODCALLTYPE Release() override {
        long r = m_ref.fetch_sub(1, std::memory_order_acq_rel) - 1;
        if (r == 0) delete this;
        return static_cast<ULONG>(r);
    }

    HRESULT STDMETHODCALLTYPE Next(ULONG cPins, IPin** ppPins, ULONG* pcFetched) override {
        if (!ppPins) return E_POINTER;
        if (cPins != 1 && !pcFetched) return E_INVALIDARG;
        ULONG fetched = 0;
        if (m_pos == 0 && cPins >= 1 && m_pin) {
            ppPins[0] = m_pin;
            m_pin->AddRef();
            m_pos = 1;
            fetched = 1;
        }
        if (pcFetched) *pcFetched = fetched;
        return (fetched == cPins) ? S_OK : S_FALSE;
    }
    HRESULT STDMETHODCALLTYPE Skip(ULONG cPins) override {
        if (cPins > 0) m_pos = 1;
        return (m_pos == 0) ? S_OK : S_FALSE;
    }
    HRESULT STDMETHODCALLTYPE Reset() override {
        m_pos = 0;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE Clone(IEnumPins** ppEnum) override {
        if (!ppEnum) return E_POINTER;
        auto* e = new (std::nothrow) SouthbridgePinEnum(m_pin, m_pos);
        if (!e) return E_OUTOFMEMORY;
        *ppEnum = static_cast<IEnumPins*>(e);
        return S_OK;
    }

private:
    std::atomic<long> m_ref;
    IPin* m_pin;
    ULONG m_pos;
};

class SouthbridgeFilter final : public IBaseFilter, public IAMFilterMiscFlags {
public:
    SouthbridgeFilter() : m_pin(this) {
        g_dllRefCount.fetch_add(1, std::memory_order_relaxed);
        InitializeCriticalSection(&m_cs);
        std::memset(m_name, 0, sizeof(m_name));
        std::wcsncpy(m_name, kFilterName, 127);
    }
    ~SouthbridgeFilter() {
        m_pin.StopStreaming();
        if (m_clock) m_clock->Release();
        DeleteCriticalSection(&m_cs);
        g_dllRefCount.fetch_sub(1, std::memory_order_relaxed);
    }

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IPersist) ||
            IsEqualIID(riid, IID_IMediaFilter) || IsEqualIID(riid, IID_IBaseFilter)) {
            *ppv = static_cast<IBaseFilter*>(this);
            AddRef();
            return S_OK;
        }
        if (IsEqualIID(riid, IID_IAMFilterMiscFlags)) {
            *ppv = static_cast<IAMFilterMiscFlags*>(this);
            AddRef();
            return S_OK;
        }
        if (IsEqualIID(riid, IID_IPin)) {
            *ppv = static_cast<IPin*>(&m_pin);
            AddRef();
            return S_OK;
        }
        if (IsEqualIID(riid, IID_IAMStreamConfig)) {
            *ppv = static_cast<IAMStreamConfig*>(&m_pin);
            AddRef();
            return S_OK;
        }
        if (IsEqualIID(riid, IID_IKsPropertySet)) {
            *ppv = static_cast<IKsPropertySet*>(&m_pin);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override {
        return static_cast<ULONG>(m_ref.fetch_add(1, std::memory_order_relaxed) + 1);
    }
    ULONG STDMETHODCALLTYPE Release() override {
        long r = m_ref.fetch_sub(1, std::memory_order_acq_rel) - 1;
        if (r == 0) delete this;
        return static_cast<ULONG>(r);
    }

    // IPersist
    HRESULT STDMETHODCALLTYPE GetClassID(CLSID* pClsID) override {
        if (!pClsID) return E_POINTER;
        *pClsID = CLSID_SouthbridgeCamera;
        return S_OK;
    }

    // IMediaFilter
    HRESULT STDMETHODCALLTYPE Stop() override {
        EnterCriticalSection(&m_cs);
        m_state = State_Stopped;
        LeaveCriticalSection(&m_cs);
        m_pin.StopStreaming();
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE Pause() override {
        EnterCriticalSection(&m_cs);
        FILTER_STATE prev = m_state;
        m_state = State_Paused;
        LeaveCriticalSection(&m_cs);
        if (prev == State_Running) m_pin.StopStreaming();
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE Run(REFERENCE_TIME) override {
        EnterCriticalSection(&m_cs);
        m_state = State_Running;
        LeaveCriticalSection(&m_cs);
        m_pin.StartStreaming();
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GetState(DWORD, FILTER_STATE* State) override {
        if (!State) return E_POINTER;
        EnterCriticalSection(&m_cs);
        *State = m_state;
        LeaveCriticalSection(&m_cs);
        return (*State == State_Paused) ? VFW_S_CANT_CUE : S_OK;
    }
    HRESULT STDMETHODCALLTYPE SetSyncSource(IReferenceClock* pClock) override {
        EnterCriticalSection(&m_cs);
        if (m_clock) m_clock->Release();
        m_clock = pClock;
        if (m_clock) m_clock->AddRef();
        LeaveCriticalSection(&m_cs);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GetSyncSource(IReferenceClock** pClock) override {
        if (!pClock) return E_POINTER;
        EnterCriticalSection(&m_cs);
        *pClock = m_clock;
        if (m_clock) m_clock->AddRef();
        LeaveCriticalSection(&m_cs);
        return S_OK;
    }

    // IBaseFilter
    HRESULT STDMETHODCALLTYPE EnumPins(IEnumPins** ppEnum) override {
        if (!ppEnum) return E_POINTER;
        auto* e = new (std::nothrow) SouthbridgePinEnum(static_cast<IPin*>(&m_pin), 0);
        if (!e) return E_OUTOFMEMORY;
        *ppEnum = static_cast<IEnumPins*>(e);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE FindPin(LPCWSTR Id, IPin** ppPin) override {
        if (!Id || !ppPin) return E_POINTER;
        if (std::wcscmp(Id, kPinName) == 0) {
            *ppPin = static_cast<IPin*>(&m_pin);
            (*ppPin)->AddRef();
            return S_OK;
        }
        *ppPin = nullptr;
        return VFW_E_NOT_FOUND;
    }
    HRESULT STDMETHODCALLTYPE QueryFilterInfo(FILTER_INFO* pInfo) override {
        if (!pInfo) return E_POINTER;
        EnterCriticalSection(&m_cs);
        std::wcsncpy(pInfo->achName, m_name, MAX_FILTER_NAME);
        pInfo->achName[MAX_FILTER_NAME - 1] = L'\0';
        pInfo->pGraph = m_graph;
        if (m_graph) m_graph->AddRef();
        LeaveCriticalSection(&m_cs);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE JoinFilterGraph(IFilterGraph* pGraph, LPCWSTR pName) override {
        EnterCriticalSection(&m_cs);
        m_graph = pGraph;  // Non-AddRef pointer per DirectShow specification (avoids ref cycle).
        if (pName) {
            std::wcsncpy(m_name, pName, MAX_FILTER_NAME - 1);
            m_name[MAX_FILTER_NAME - 1] = L'\0';
        } else {
            std::wcsncpy(m_name, kFilterName, MAX_FILTER_NAME - 1);
            m_name[MAX_FILTER_NAME - 1] = L'\0';
        }
        LeaveCriticalSection(&m_cs);
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE QueryVendorInfo(LPWSTR* pVendorInfo) override {
        if (!pVendorInfo) return E_POINTER;
        const wchar_t vendor[] = L"Southbridge";
        auto* out = static_cast<wchar_t*>(CoTaskMemAlloc(sizeof(vendor)));
        if (!out) return E_OUTOFMEMORY;
        std::memcpy(out, vendor, sizeof(vendor));
        *pVendorInfo = out;
        return S_OK;
    }

    // IAMFilterMiscFlags
    ULONG STDMETHODCALLTYPE GetMiscFlags() override {
        return AM_FILTER_MISC_FLAGS_IS_SOURCE;
    }

private:
    std::atomic<long> m_ref{1};
    CRITICAL_SECTION m_cs{};
    FILTER_STATE m_state = State_Stopped;
    IReferenceClock* m_clock = nullptr;
    IFilterGraph* m_graph = nullptr;
    wchar_t m_name[MAX_FILTER_NAME]{};
    SouthbridgePin m_pin;
};

HRESULT STDMETHODCALLTYPE SouthbridgePin::QueryInterface(REFIID riid, void** ppv) {
    if (!ppv) return E_POINTER;
    if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IPin)) {
        *ppv = static_cast<IPin*>(this);
        AddRef();
        return S_OK;
    }
    if (IsEqualIID(riid, IID_IAMStreamConfig)) {
        *ppv = static_cast<IAMStreamConfig*>(this);
        AddRef();
        return S_OK;
    }
    if (IsEqualIID(riid, IID_IKsPropertySet)) {
        *ppv = static_cast<IKsPropertySet*>(this);
        AddRef();
        return S_OK;
    }
    if (IsEqualIID(riid, IID_IQualityControl)) {
        *ppv = static_cast<IQualityControl*>(this);
        AddRef();
        return S_OK;
    }
    return m_filter->QueryInterface(riid, ppv);
}
ULONG STDMETHODCALLTYPE SouthbridgePin::AddRef() { return m_filter->AddRef(); }
ULONG STDMETHODCALLTYPE SouthbridgePin::Release() { return m_filter->Release(); }
HRESULT STDMETHODCALLTYPE SouthbridgePin::QueryPinInfo(PIN_INFO* pInfo) {
    if (!pInfo) return E_POINTER;
    pInfo->pFilter = static_cast<IBaseFilter*>(m_filter);
    pInfo->pFilter->AddRef();
    pInfo->dir = PINDIR_OUTPUT;
    std::wcsncpy(pInfo->achName, kPinName, MAX_PIN_NAME);
    pInfo->achName[MAX_PIN_NAME - 1] = L'\0';
    return S_OK;
}

class SouthbridgeClassFactory final : public IClassFactory {
public:
    SouthbridgeClassFactory() { g_dllRefCount.fetch_add(1, std::memory_order_relaxed); }
    ~SouthbridgeClassFactory() { g_dllRefCount.fetch_sub(1, std::memory_order_relaxed); }

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_POINTER;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IClassFactory)) {
            *ppv = static_cast<IClassFactory*>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }
    ULONG STDMETHODCALLTYPE AddRef() override {
        return static_cast<ULONG>(m_ref.fetch_add(1, std::memory_order_relaxed) + 1);
    }
    ULONG STDMETHODCALLTYPE Release() override {
        long r = m_ref.fetch_sub(1, std::memory_order_acq_rel) - 1;
        if (r == 0) delete this;
        return static_cast<ULONG>(r);
    }
    HRESULT STDMETHODCALLTYPE CreateInstance(IUnknown* pUnkOuter, REFIID riid, void** ppv) override {
        if (pUnkOuter) return CLASS_E_NOAGGREGATION;
        auto* filter = new (std::nothrow) SouthbridgeFilter();
        if (!filter) return E_OUTOFMEMORY;
        HRESULT hr = filter->QueryInterface(riid, ppv);
        filter->Release();
        return hr;
    }
    HRESULT STDMETHODCALLTYPE LockServer(BOOL fLock) override {
        if (fLock) g_dllRefCount.fetch_add(1, std::memory_order_relaxed);
        else g_dllRefCount.fetch_sub(1, std::memory_order_relaxed);
        return S_OK;
    }

private:
    std::atomic<long> m_ref{1};
};

static bool WriteRegSz(HKEY root, const wchar_t* subkey, const wchar_t* name, const wchar_t* value) {
    HKEY hKey = nullptr;
    if (RegCreateKeyExW(root, subkey, 0, nullptr, REG_OPTION_NON_VOLATILE, KEY_WRITE, nullptr, &hKey, nullptr) != ERROR_SUCCESS) {
        return false;
    }
    DWORD bytes = static_cast<DWORD>((std::wcslen(value) + 1) * sizeof(wchar_t));
    LONG rc = RegSetValueExW(hKey, name, 0, REG_SZ, reinterpret_cast<const BYTE*>(value), bytes);
    RegCloseKey(hKey);
    return rc == ERROR_SUCCESS;
}

extern "C" BOOL WINAPI DllMain(HINSTANCE hinstDLL, DWORD fdwReason, LPVOID) {
    if (fdwReason == DLL_PROCESS_ATTACH) {
        g_hModule = hinstDLL;
        DisableThreadLibraryCalls(hinstDLL);
    }
    return TRUE;
}

extern "C" HRESULT STDAPICALLTYPE DllCanUnloadNow() {
    return (g_dllRefCount.load(std::memory_order_acquire) == 0) ? S_OK : S_FALSE;
}

extern "C" HRESULT STDAPICALLTYPE DllGetClassObject(REFCLSID rclsid, REFIID riid, void** ppv) {
    if (!ppv) return E_POINTER;
    if (!IsEqualCLSID(rclsid, CLSID_SouthbridgeCamera)) return CLASS_E_CLASSNOTAVAILABLE;
    auto* factory = new (std::nothrow) SouthbridgeClassFactory();
    if (!factory) return E_OUTOFMEMORY;
    HRESULT hr = factory->QueryInterface(riid, ppv);
    factory->Release();
    return hr;
}

extern "C" HRESULT STDAPICALLTYPE DllRegisterServer() {
    wchar_t dllPath[MAX_PATH]{};
    DWORD n = GetModuleFileNameW(g_hModule, dllPath, MAX_PATH);
    if (n == 0 || n >= MAX_PATH) return SELFREG_E_CLASS;

    wchar_t clsidPath[256]{};
    swprintf_s(clsidPath, L"CLSID\\%ls", kClsidStr);
    if (!WriteRegSz(HKEY_CLASSES_ROOT, clsidPath, nullptr, kFilterName)) return SELFREG_E_CLASS;

    wchar_t inprocPath[256]{};
    swprintf_s(inprocPath, L"CLSID\\%ls\\InprocServer32", kClsidStr);
    if (!WriteRegSz(HKEY_CLASSES_ROOT, inprocPath, nullptr, dllPath)) return SELFREG_E_CLASS;
    if (!WriteRegSz(HKEY_CLASSES_ROOT, inprocPath, L"ThreadingModel", L"Both")) return SELFREG_E_CLASS;

    HRESULT initHr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    bool shouldUninit = (initHr == S_OK || initHr == S_FALSE);

    IFilterMapper2* mapper = nullptr;
    HRESULT hr = CoCreateInstance(
        CLSID_FilterMapper2,
        nullptr,
        CLSCTX_INPROC_SERVER,
        IID_IFilterMapper2,
        reinterpret_cast<void**>(&mapper)
    );
    if (SUCCEEDED(hr) && mapper) {
        const REGPINTYPES pinTypes[] = {
            {&MEDIATYPE_Video, &MEDIASUBTYPE_NV12},
            {&MEDIATYPE_Video, &MEDIASUBTYPE_RGB24},
        };
        REGFILTERPINS2 pinReg{};
        pinReg.dwFlags = REG_PINFLAG_B_OUTPUT;
        pinReg.cInstances = 1;
        pinReg.nMediaTypes = 2;
        pinReg.lpMediaType = pinTypes;
        pinReg.nMediums = 0;
        pinReg.lpMedium = nullptr;
        pinReg.clsPinCategory = &PIN_CATEGORY_CAPTURE;

        REGFILTER2 rf2{};
        rf2.dwVersion = 2;
        rf2.dwMerit = MERIT_DO_NOT_USE;
        rf2.cPins2 = 1;
        rf2.rgPins2 = &pinReg;

        IMoniker* moniker = nullptr;
        hr = mapper->RegisterFilter(
            CLSID_SouthbridgeCamera,
            kFilterName,
            &moniker,
            &CLSID_VideoInputDeviceCategory,
            kFilterName,
            &rf2
        );
        if (moniker) moniker->Release();
        mapper->Release();
    }

    if (shouldUninit) CoUninitialize();
    return SUCCEEDED(hr) ? S_OK : hr;
}

extern "C" HRESULT STDAPICALLTYPE DllUnregisterServer() {
    HRESULT initHr = CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    bool shouldUninit = (initHr == S_OK || initHr == S_FALSE);

    IFilterMapper2* mapper = nullptr;
    HRESULT hr = CoCreateInstance(
        CLSID_FilterMapper2,
        nullptr,
        CLSCTX_INPROC_SERVER,
        IID_IFilterMapper2,
        reinterpret_cast<void**>(&mapper)
    );
    if (SUCCEEDED(hr) && mapper) {
        mapper->UnregisterFilter(&CLSID_VideoInputDeviceCategory, kFilterName, CLSID_SouthbridgeCamera);
        mapper->Release();
    }
    if (shouldUninit) CoUninitialize();

    wchar_t clsidPath[256]{};
    swprintf_s(clsidPath, L"CLSID\\%ls", kClsidStr);
    RegDeleteTreeW(HKEY_CLASSES_ROOT, clsidPath);
    return S_OK;
}
