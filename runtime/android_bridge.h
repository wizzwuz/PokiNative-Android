#pragma once

#ifdef __cplusplus
extern "C" {
#endif

// Android JNI bridge for in-game menu actions (Lossless.dll picker, Save Export/Import,
// Audio output picker, GPU Turbo, tap haptics, and battery/thermal telemetry).
// All functions are safe no-ops on non-Android platforms.
int  android_bridge_available(void);
void android_open_lossless_picker(void);
void android_open_driver_picker(void);
void android_export_save(void);
void android_import_save(void);
void android_open_audio_picker(void);
void android_set_gpu_turbo(int on);
void android_tap_haptic(void);
int  android_battery_pct(void);    // 0..100, or -1 if unavailable
int  android_soc_temp_c(void);     // degrees C, or -1 if unavailable

#ifdef __cplusplus
}
#endif
