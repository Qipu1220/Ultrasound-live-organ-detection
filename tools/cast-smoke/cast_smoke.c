// cast_smoke — kiểm tra Clarius Cast SDK (C API) trên DGX Spark.
//
// Kết nối probe, nhận frame JPEG trong N giây, in fps/kích thước/microns-per-pixel,
// lưu vài frame mẫu ra đĩa, log nút đầu dò và freeze. Dùng đúng thứ tự gọi như
// ehp-edge: castInit → castSetFormat(Jpeg) → castSetOutputSize → castConnect.
//
// Usage: ./cast_smoke <probe_ip> <cast_port> [cert=research] [seconds=30] [out_dir=./out]

#include <errno.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "cast/cast.h"

#define OUT_W 640
#define OUT_H 480

static const char* g_out_dir = "./out";

static atomic_int g_connect_done = 0;
static atomic_int g_image_port = -1;
static atomic_int g_sw_match = -1;

static atomic_long g_frames = 0;
static atomic_long g_bytes = 0;
static atomic_long g_non_jpeg = 0;
static atomic_long g_max_gap_us = 0;
static atomic_long g_last_us = 0;
static atomic_long g_buttons = 0;

static pthread_mutex_t g_info_mu = PTHREAD_MUTEX_INITIALIZER;
static CusProcessedImageInfo g_last_info;
static int g_have_info = 0;

static long now_us(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000000L + ts.tv_nsec / 1000;
}

static void save_frame(const void* img, int size, long idx) {
    char path[512];
    snprintf(path, sizeof(path), "%s/frame_%06ld.jpg", g_out_dir, idx);
    FILE* f = fopen(path, "wb");
    if (!f) return;
    fwrite(img, 1, (size_t)size, f);
    fclose(f);
}

// ---- callbacks (gọi từ thread của SDK, không làm việc nặng ở đây) ----

static void on_connect(int image_port, int imu_port, int sw_rev_match) {
    (void)imu_port;
    atomic_store(&g_image_port, image_port);
    atomic_store(&g_sw_match, sw_rev_match);
    atomic_store(&g_connect_done, 1);
}

static void on_processed(const void* img, const CusProcessedImageInfo* nfo, int npos, const CusPosInfo* pos) {
    (void)npos; (void)pos;
    long t = now_us();
    long prev = atomic_exchange(&g_last_us, t);
    if (prev > 0) {
        long gap = t - prev;
        long cur = atomic_load(&g_max_gap_us);
        while (gap > cur && !atomic_compare_exchange_weak(&g_max_gap_us, &cur, gap)) {}
    }

    long idx = atomic_fetch_add(&g_frames, 1);
    atomic_fetch_add(&g_bytes, nfo->imageSize);
    if (nfo->format != Jpeg) atomic_fetch_add(&g_non_jpeg, 1);

    // Lưu 5 frame đầu và mỗi frame thứ 100.
    if (nfo->format == Jpeg && (idx < 5 || idx % 100 == 0)) save_frame(img, nfo->imageSize, idx);

    pthread_mutex_lock(&g_info_mu);
    g_last_info = *nfo;
    g_have_info = 1;
    pthread_mutex_unlock(&g_info_mu);
}

static void on_raw(const void* img, const CusRawImageInfo* nfo, int npos, const CusPosInfo* pos) {
    (void)img; (void)nfo; (void)npos; (void)pos;
}

static void on_spectral(const void* img, const CusSpectralImageInfo* nfo) { (void)img; (void)nfo; }
static void on_imu(const CusPosInfo* pos) { (void)pos; }
static void on_freeze(int state) { fprintf(stderr, "[freeze] %s\n", state ? "FROZEN" : "IMAGING"); }
static void on_progress(int p) { (void)p; }
static void on_error(const char* msg) { fprintf(stderr, "[sdk-error] %s\n", msg ? msg : "(null)"); }

static void on_button(CusButton btn, int clicks) {
    const char* name = btn == ButtonUp ? "UP" : btn == ButtonDown ? "DOWN" : btn == ButtonHandle ? "HANDLE" : "?";
    atomic_fetch_add(&g_buttons, 1);
    fprintf(stderr, "[button] %s clicks=%d\n", name, clicks);
}

static void on_disconnect(int ret) { fprintf(stderr, "[disconnect] ret=%d\n", ret); }

int main(int argc, char** argv) {
    if (argc < 3) {
        fprintf(stderr, "usage: %s <probe_ip> <cast_port> [cert=research] [seconds=30] [out_dir=./out]\n", argv[0]);
        return 2;
    }
    const char* ip = argv[1];
    unsigned port = (unsigned)atoi(argv[2]);
    const char* cert = argc > 3 ? argv[3] : "research";
    int seconds = argc > 4 ? atoi(argv[4]) : 30;
    if (argc > 5) g_out_dir = argv[5];

    if (mkdir(g_out_dir, 0755) != 0 && errno != EEXIST) { perror("mkdir out_dir"); return 1; }
    char store_dir[512];
    snprintf(store_dir, sizeof(store_dir), "%s/keys", g_out_dir);
    if (mkdir(store_dir, 0700) != 0 && errno != EEXIST) { perror("mkdir keys"); return 1; }

    char fw[128] = {0};
    if (castFwVersion(HD3, fw, sizeof(fw)) == 0) printf("[info] SDK firmware for HD3: %s\n", fw);

    CusInitParams p = castDefaultInitParams();
    p.args.argc = argc;
    p.args.argv = argv;
    p.storeDir = store_dir;
    p.newProcessedImageFn = on_processed;
    p.newRawImageFn = on_raw;
    p.newSpectralImageFn = on_spectral;
    p.newImuDataFn = on_imu;
    p.freezeFn = on_freeze;
    p.buttonFn = on_button;
    p.progressFn = on_progress;
    p.errorFn = on_error;
    p.width = OUT_W;
    p.height = OUT_H;

    printf("[step] castInit\n");
    if (castInit(&p) != 0) { fprintf(stderr, "FAIL castInit\n"); return 1; }

    if (castSetFormat(Jpeg) != 0) fprintf(stderr, "WARN castSetFormat(Jpeg) failed\n");
    if (castSetOutputSize(OUT_W, OUT_H) != 0) fprintf(stderr, "WARN castSetOutputSize failed\n");

    printf("[step] castConnect %s:%u cert=%s\n", ip, port, cert);
    if (castConnect(ip, port, cert, on_connect) != 0) {
        fprintf(stderr, "FAIL castConnect returned -1 (sai IP/port, chưa cùng mạng với probe?)\n");
        castDestroy();
        return 1;
    }
    for (int i = 0; i < 150 && !atomic_load(&g_connect_done); i++) usleep(100 * 1000);
    if (!atomic_load(&g_connect_done)) { fprintf(stderr, "FAIL connect callback timeout (15s)\n"); castDestroy(); return 1; }
    if (atomic_load(&g_image_port) < 0) { fprintf(stderr, "FAIL connect callback báo lỗi\n"); castDestroy(); return 1; }
    printf("[ok] connected: udp image port=%d, sw_rev_match=%s\n",
           atomic_load(&g_image_port), atomic_load(&g_sw_match) == 0 ? "YES" : "NO (khác version Clarius App)");

    CusProbeInfo pi;
    if (castProbeInfo(&pi) == 0)
        printf("[info] probe: version=%d elements=%d pitch=%d radius=%dmm freq=%dHz\n",
               pi.version, pi.elements, pi.pitch, pi.radius, pi.frequency);

    printf("[step] streaming %ds — bấm nút trên đầu dò để test button callback\n", seconds);
    long t0 = now_us();
    long last_frames = 0;
    for (int s = 1; s <= seconds; s++) {
        sleep(1);
        long f = atomic_load(&g_frames);
        printf("  t=%2ds frames=%ld (+%ld/s) connected=%d\n", s, f, f - last_frames, castIsConnected());
        last_frames = f;
    }
    double elapsed = (now_us() - t0) / 1e6;

    long frames = atomic_load(&g_frames);
    printf("\n===== KẾT QUẢ =====\n");
    printf("frames        : %ld\n", frames);
    printf("avg fps       : %.1f\n", frames / elapsed);
    printf("max gap       : %.1f ms\n", atomic_load(&g_max_gap_us) / 1000.0);
    printf("avg size      : %.1f KB\n", frames ? atomic_load(&g_bytes) / (double)frames / 1024.0 : 0);
    printf("non-JPEG      : %ld\n", atomic_load(&g_non_jpeg));
    printf("button events : %ld\n", atomic_load(&g_buttons));
    pthread_mutex_lock(&g_info_mu);
    if (g_have_info)
        printf("last frame    : %dx%d bpp=%d um/px=%.2f fps(sdk)=%.1f format=%d\n",
               g_last_info.width, g_last_info.height, g_last_info.bitsPerPixel,
               g_last_info.micronsPerPixel, g_last_info.fps, (int)g_last_info.format);
    pthread_mutex_unlock(&g_info_mu);
    printf("samples       : %s/frame_*.jpg\n", g_out_dir);

    castDisconnect(on_disconnect);
    usleep(500 * 1000);
    castDestroy();
    printf("%s\n", frames > 0 ? "PASS" : "FAIL: không nhận được frame nào (kiểm tra firewall UDP, xem README)");
    return frames > 0 ? 0 : 1;
}
